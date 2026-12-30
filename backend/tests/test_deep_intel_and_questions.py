"""定向深挖、检索底座补强与问题追踪闭环回归单测（纯本地替身，不触外网）。"""

from __future__ import annotations

import json
import threading
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mica.ingest.doc_extract import _collect_pdf_pages
from mica.knowledge import deep_intel as deep_intel_mod
from mica.knowledge.deep_intel import (
    MAX_EXTRA_KEYWORDS,
    DeepIntelService,
    _build_public_queries,
    _resolve_academic_engines,
    branch_base_terms,
    normalize_keywords,
)
from mica.knowledge.delivery import DeliveryStore
from mica.knowledge.gate import VerificationGate
from mica.knowledge.questions import QuestionStore
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.search.pipeline import get_search_runtime
from mica.search.port import RetrievalFilter


def _setup(tmp_path: Path) -> SimpleNamespace:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    branches = DomainBranchStore(ws)
    branches.open()
    questions = QuestionStore(ws, knowledge)
    questions.open()
    # 本文件不提交评价，rate_article 给个不会被调用的替身即可
    delivery = DeliveryStore(ws, settings, usage, rate_article=lambda *_a, **_k: {"feedback": {}})
    delivery.open()
    questions.add_satisfied_hook(delivery.on_question_satisfied)
    deep_intel = DeepIntelService(ws, settings, sources, knowledge)
    deep_intel.open()
    return SimpleNamespace(
        workspace=ws,
        settings=settings,
        knowledge=knowledge,
        sources=sources,
        branches=branches,
        questions=questions,
        delivery=delivery,
        deep_intel=deep_intel,
    )


def _publish_page(
    env: SimpleNamespace,
    *,
    title: str,
    excerpt: str,
    conditions: str,
    domain: str,
    req_id: str,
    claims: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    item = env.workspace.import_item(
        filename=f"{req_id}.txt",
        title=title,
        domain=domain,
        media_type="text/plain",
        data=excerpt.encode("utf-8"),
        text=excerpt,
        origin="user_provided",
        origin_url=f"https://example.org/{req_id}",
        visibility="public_source",
    )
    rev = env.workspace.review_item(item["id"], revision_id=item["revision_id"], excerpt=excerpt)
    return env.knowledge.publish(
        item_id=item["id"],
        item_revision_id=rev["revision_id"],
        conditions=conditions,
        title=title,
        request_id=req_id,
        confirm=True,
        claims=claims,
    )


def test_branch_hunt_fixes_500_injects_baseline_and_protects_p01(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _setup(tmp_path)
    page = _publish_page(
        env,
        title="SRv6 uSID 压缩头实测基线",
        excerpt="实测 16-bit uSID 容器单跳转发延迟为 420ns。",
        conditions="400G 骨干网拓扑",
        domain="芯片架构",
        req_id="base-srv6",
        claims=[{"subject": "SRv6 uSID", "assertion": "16-bit uSID 延迟 420ns", "qualifiers": "400G", "is_key": True}],
    )
    branch = env.branches.attach_baseline("芯片架构", "SRv6 uSID", page["id"])
    # 已确认问题：仅 public_query 进上下文，私有 text 绝不泄露；未确认 suggested 问题不参与
    env.questions.create(text="私有内网拓扑SECRET_INTERNAL_99", keyword="uSID MRC", domain="芯片架构")
    env.questions.suggest(text="未确认私密问题SECRET_UNCONFIRMED", public_query="UNCONFIRMED_TOKEN", domain="芯片架构")

    captured: dict[str, Any] = {}
    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: True)
    monkeypatch.setattr(
        env.settings,
        "search_query",
        lambda q, **_kw: {"results": [{"title": "SRv6 MRC 实测", "url": "https://example.org/mrc", "content": "MRC 降低 35% 封装开销"}]},
    )
    monkeypatch.setattr(
        deep_intel_mod.ArxivAdapter,
        "fetch",
        lambda _self, _url: [
            {"title": "SRv6 uSID Overhead Study", "url": "https://arxiv.org/abs/2501.12345v1", "excerpt": "uSID reduces header 35%"},
            {"title": "SRv6 uSID Overhead Study", "url": "https://arxiv.org/pdf/2501.12345v2", "excerpt": "v2 pdf mirror"},
        ],
    )
    monkeypatch.setattr(
        env.settings,
        "get_model_pool",
        lambda: {"models": [{"uid": "m1", "enabled": True, "api_key_configured": True}]},
    )

    def fake_invoke(**kwargs: Any) -> dict[str, Any]:
        captured["payload"] = json.loads(kwargs["messages"][0]["content"])
        return {
            "reply": json.dumps({
                "items": [{
                    "url": "https://arxiv.org/abs/2501.12345",
                    "title": "SRv6 uSID 开销新实测",
                    "impact": "data_update",
                    "evidence_level": "primary",
                    "key_params": "35% header reduction",
                    "summary": "补充最新实验数据",
                    "why_relevant": "推进基线指标",
                }]
            })
        }

    monkeypatch.setattr(env.settings, "invoke_pool_model", fake_invoke)

    res = env.deep_intel.hunt(target_type="branch", target_id=branch["id"])
    assert res["status"] == "found" and res["found"] == 1
    assert "16-bit uSID 延迟 420ns" in captured["payload"]["known_baseline"]
    serialized = json.dumps(captured["payload"], ensure_ascii=False)
    assert "SECRET_INTERNAL_99" not in serialized
    assert "UNCONFIRMED_TOKEN" not in serialized
    # arXiv v1/v2/pdf 规范合并去重后仅保留 1 条 arXiv 候选 + 1 条公开搜索
    assert len(captured["payload"]["candidates"]) == 2
    assert res["items"][0]["url"] == "https://arxiv.org/abs/2501.12345"


def test_engine_routing_no_channel_and_orthogonal_queries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _resolve_academic_engines("auto", "宏观财经", "美联储利率") == set()
    assert _resolve_academic_engines("auto", "芯片架构", "CXL 交换机") == {"arxiv"}
    assert _resolve_academic_engines("auto", "临床医学", "NSCLC 靶向") == {"pubmed"}
    pairs = _build_public_queries("CXL Switch", "芯片架构", "HBM4 延迟")
    # 合并查询（英文 >=2 词时不混拼中文修辞词，arXiv 仍挂首条）→ 缺口查询；不重复生成冗余子专题
    assert "AND%20%28" in pairs[0][1] and pairs[0][0] == "CXL Switch" and pairs[1][0].startswith("HBM4")
    assert [q for q, _ in _build_public_queries("广域与数据中心路由架构：SRv6 uSID、VXLAN 与 MRC", "路由与网络织构", "")] == [
        "SRv6 uSID VXLAN MRC",
        "SRv6 uSID",
        "SRv6 VXLAN",
        "SRv6 MRC",
    ]
    assert [q for q, _ in _build_public_queries("HBM4 堆叠演进", "存储与先进封装", "")] == ["HBM4 堆叠演进"]

    env = _setup(tmp_path)
    branch = env.branches.create(domain="宏观财经", name="制造业PMI")
    res = env.deep_intel.hunt(target_type="branch", target_id=branch["id"])
    assert res["status"] == "no_channel"

    # SearXNG 仅需 endpoint 不需要 API key；Tavily 全进小黑屋时判定不可用
    env.settings.update_search({"provider": "searxng", "enabled": True, "endpoint": "https://searx.example.org/search"})
    assert env.deep_intel._web_search_available() is True
    env.settings.update_search({"provider": "tavily", "enabled": True})
    monkeypatch.setattr(env.settings, "get_tavily_pool_status", lambda: {"available_keys": 0, "total_keys": 1})
    assert env.deep_intel._web_search_available() is False


def test_subtopic_queries_reach_model_even_when_list_is_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup(tmp_path)
    branch = env.branches.create(domain="宏观财经", name="PMI PPI CPI M2 OPR 汇率")
    names = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta")
    seen: list[str] = []

    def fake_search(q: str, **_kw: Any) -> dict[str, Any]:
        seen.append(q)
        return {"results": [
            {"title": f"{name}{len(seen)}", "url": f"https://example.org/{len(seen)}/{i}", "content": "指标 x" * 200}
            for i, name in enumerate(names)
        ]}

    captured: dict[str, Any] = {}

    def fake_invoke(**kwargs: Any) -> dict[str, Any]:
        payload = json.loads(kwargs["messages"][0]["content"])
        if "candidates" in payload:
            captured["candidates"] = payload["candidates"]
            return {"reply": '{"items": []}'}
        return {"reply": '{"queries": []}'}

    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: True)
    monkeypatch.setattr(env.settings, "search_query", fake_search)
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": [{"uid": "m1", "enabled": True, "api_key_configured": True}]})
    monkeypatch.setattr(env.settings, "invoke_pool_model", fake_invoke)

    res = env.deep_intel.hunt(target_type="branch", target_id=branch["id"])
    assert res["status"] == "no_delta"
    assert seen == ["PMI PPI CPI M2 OPR", "PMI PPI", "PMI CPI", "PMI M2", "PMI OPR"]
    urls = [c["url"] for c in captured["candidates"]]
    # 30 条候选送 24 条：按各查询名次轮流取，末位子专题的前 4 条都在；摘录截到 300 字
    assert len(urls) == 24 and all(f"https://example.org/5/{i}" in urls for i in range(4))
    assert max(len(c["excerpt"]) for c in captured["candidates"]) == 300


def test_question_hunt_and_arxiv_pdf_keep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup(tmp_path)
    q = env.questions.create(text="448G SerDes 功耗边界？", keyword="448G SerDes", domain="芯片架构")
    sug = env.questions.suggest(text="未确认问题", public_query="448G PAM4", domain="芯片架构")
    with pytest.raises(WorkspaceError):
        env.deep_intel.hunt(target_type="question", target_id=sug["id"])

    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: False)
    monkeypatch.setattr(
        deep_intel_mod.ArxivAdapter,
        "fetch",
        lambda _self, _url: [
            {"title": "448G SerDes Power Study", "url": "https://arxiv.org/abs/2601.00001v1", "excerpt": "448G SerDes 3.2 pJ/bit"}
        ],
    )
    res = env.deep_intel.hunt(target_type="question", target_id=q["id"])
    assert res["status"] == "found" and res["found"] == 1
    fid = res["items"][0]["id"]

    monkeypatch.setattr(deep_intel_mod, "download_arxiv_pdf_bytes", lambda _u, _t="": (b"%PDF-1.4\n%%EOF", "arxiv-2601.00001.pdf"))
    monkeypatch.setattr(deep_intel_mod, "extract_pdf_structured", lambda _b: _collect_pdf_pages(["448G SerDes full PDF text"], 2 ** 21, "test"))
    kept = env.deep_intel.keep_finding(fid)
    assert kept["kept_item_id"] == kept["item"]["id"]
    assert kept["item"]["media_type"] == "application/pdf"
    listed = env.deep_intel.list_findings(target_type="question")
    assert listed[0]["kept_item_id"] == kept["kept_item_id"]


def test_keep_downloads_non_arxiv_pdf_attachment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """证据是公开 PDF（非 arXiv，如会议讲义）：暂存即取回原件，不存成摘要快照。"""
    env = _setup(tmp_path)
    branch = env.branches.create(domain="路由与网络织构", name="SRv6 与 MRC")
    url = "https://storage.googleapis.com/meetings/NANOG98/Styszynski_Srv6_And_Mrc.pdf"
    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: True)
    monkeypatch.setattr(env.settings, "search_query", lambda q, **_kw: {"results": [{"title": "SRv6 and MRC", "url": url, "content": "MRC 讲义"}]})
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": [{"uid": "m1", "enabled": True, "api_key_configured": True}]})
    monkeypatch.setattr(env.settings, "invoke_pool_model", lambda **_kw: {"reply": json.dumps({"items": [{
        "url": url, "title": "SRv6 and MRC", "impact": "new_evidence", "evidence_level": "primary",
        "key_params": "", "summary": "讲义", "why_relevant": "补证", "suggested_action": "",
    }]})})
    res = env.deep_intel.hunt(target_type="branch", target_id=branch["id"])
    assert res["status"] == "found"

    fetched: list[str] = []

    def fake_download(u: str, _t: str = "") -> tuple[bytes, str]:
        fetched.append(u)
        return b"%PDF-1.4\n%%EOF", "original.pdf"

    monkeypatch.setattr(deep_intel_mod, "download_arxiv_pdf_bytes", fake_download)
    monkeypatch.setattr(deep_intel_mod, "extract_pdf_structured", lambda _b: _collect_pdf_pages(["448G full PDF text"], 2 ** 21, "test"))
    kept = env.deep_intel.keep_finding(res["items"][0]["id"])
    assert fetched == [url] and kept["item"]["media_type"] == "application/pdf"
    assert env.workspace.get_item(kept["item"]["id"])["text"] == "448G full PDF text"


def test_keep_finding_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重复暂存（慢网重试/并发双击）直接返回已有资料：不重复下载、不重复记用量；已暂存资料被删则重新入库。"""
    env = _setup(tmp_path)

    def add_finding(fid: str, url: str) -> None:
        with env.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO deep_intel_findings (id,target_type,target_id,target_title,domain,title,url,source,"
                "published_at,impact,summary,why_relevant,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (fid, "branch", "b1", "SRv6", "路由与网络织构", "讲义", url, "web", "2026-01-01",
                 "new_evidence", "摘要", "补证", "2026-01-01"),
            )

    downloads: list[str] = []
    actions: list[str] = []

    def slow_download(url: str, _t: str = "") -> tuple[bytes, str]:
        downloads.append(url)
        time.sleep(0.2)  # 拉长并发窗口：没有串行化时两个请求都会走到这里
        return f"%PDF-1.4 {url} %%EOF".encode(), "original.pdf"

    monkeypatch.setattr(deep_intel_mod, "download_arxiv_pdf_bytes", slow_download)
    monkeypatch.setattr(deep_intel_mod, "extract_pdf_structured", lambda _b: _collect_pdf_pages(["PDF full text"], 2 ** 21, "test"))
    keep = partial(env.deep_intel.keep_finding, on_action=lambda _db, _f: actions.append("keep"))

    url1 = "https://example.com/a.pdf"
    add_finding("f1", url1)
    first, second = keep("f1"), keep("f1")
    assert first["already_kept"] is False and second["already_kept"] is True
    assert second["kept_item_id"] == first["kept_item_id"] == second["item"]["id"]
    assert downloads == [url1] and actions == ["keep"]

    retoped = env.deep_intel.keep_finding("f1", topics=["SRv6"])  # 超时后改专题重试：补挂到已有资料，不重新下载
    assert retoped["already_kept"] is True and retoped["item"]["topics"] == ["SRv6"]
    assert downloads == [url1]

    url2 = "https://example.com/b.pdf"
    add_finding("f2", url2)
    outcomes: list[dict[str, Any]] = []
    workers = [threading.Thread(target=lambda: outcomes.append(keep("f2"))) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(5)
    assert sorted(o["already_kept"] for o in outcomes) == [False, True]
    assert len({o["kept_item_id"] for o in outcomes}) == 1
    assert downloads == [url1, url2] and actions == ["keep", "keep"]

    env.workspace.delete_item(first["kept_item_id"])
    again = keep("f1")
    assert again["already_kept"] is False and again["kept_item_id"] != first["kept_item_id"]
    assert downloads == [url1, url2, url1]


def test_branch_extra_keywords_run_verbatim_after_baseline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """补充关键字原样各成一条检索，排在基线检索之后、不挤占它们；进模型提示与无模型兜底；老库启动自动补列。"""
    assert normalize_keywords([" MRC OCP ", "mrc ocp", "", 7]) == ["MRC OCP", "7"]
    with pytest.raises(WorkspaceError):
        normalize_keywords([f"k{i}" for i in range(MAX_EXTRA_KEYWORDS + 1)])

    old = WorkspaceStore(tmp_path / "old")
    old.open()
    with old.connection(write=True) as db:
        db.execute("CREATE TABLE domain_branches (id TEXT PRIMARY KEY, domain TEXT NOT NULL, name TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 0, baseline_page_id TEXT, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO domain_branches VALUES ('b1','宏观财经','旧专题',0,NULL,'2026-01-01')")
    DomainBranchStore(old).open()
    assert DomainBranchStore(old).list()[0]["keywords"] == []

    env = _setup(tmp_path)
    branch = env.branches.create(domain="宏观财经", name="SRv6 uSID VXLAN MRC")
    extras = ["Multipath Reliable Connection MRC OCP", "OCP RaMP"]
    assert branch_base_terms(branch["name"], branch["domain"]) == ["SRv6", "uSID", "VXLAN", "MRC", "宏观财经"]
    assert env.branches.set_keywords(branch["id"], extras)["keywords"] == extras
    seen: list[str] = []
    captured: dict[str, Any] = {}

    def fake_invoke(**kwargs: Any) -> dict[str, Any]:
        payload = json.loads(kwargs["messages"][0]["content"])
        if "candidates" in payload:
            captured["payload"] = payload
            return {"reply": '{"items": []}'}
        return {"reply": '{"queries": []}'}

    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: True)
    monkeypatch.setattr(env.settings, "search_query", lambda q, **_kw: seen.append(q) or {"results": [
        {"title": "OCP RaMP spec", "url": "https://example.org/ocp", "content": "35% gain"},
    ]})
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": [{"uid": "m1", "enabled": True, "api_key_configured": True}]})
    monkeypatch.setattr(env.settings, "invoke_pool_model", fake_invoke)

    env.deep_intel.hunt(target_type="branch", target_id=branch["id"])
    assert seen == ["SRv6 uSID VXLAN MRC", "SRv6 uSID", "SRv6 VXLAN", "SRv6 MRC", *extras]
    assert captured["payload"]["extra_keywords"] == extras
    hit = {"title": "OCP RaMP spec", "excerpt": "35% gain", "source": "公开检索", "url": "https://example.org/r", "published_at": None}
    ctx = {"title": "SRv6", "gaps": "", "extra_keywords": extras}
    assert DeepIntelService._fallback_filter([hit], ctx) and not DeepIntelService._fallback_filter([hit], {**ctx, "extra_keywords": []})


def test_search_source_types_question_coverage_and_unattended_echo(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    # 1. 四字中文短语不因插字漏召回，且 source_types=("knowledge_page",) 不被 item 吞掉
    page = _publish_page(
        env,
        title="采用液冷的交换芯片实测",
        excerpt="102.4T 液冷交换芯片单机柜功耗下降 28%，thermal 稳态 42C。",
        conditions="智算中心液冷机柜",
        domain="芯片架构",
        req_id="lq-switch",
    )
    noise = _publish_page(
        env,
        title="通用交换芯片市场综述",
        excerpt="交换芯片出货量稳步提升，暂无散热实测数据。",
        conditions="行业年报",
        domain="芯片架构",
        req_id="noise-switch",
    )
    rt = get_search_runtime(env.workspace)
    rt.coordinator.ensure_indexed(sync_relations=False)
    hits = rt.pipeline.search_docs("液冷交换芯片", RetrievalFilter(domains=("芯片架构",), source_types=("knowledge_page",)), limit=10).hits
    assert any(h.doc_key == f"page:{page['id']}" for h in hits)
    assert all(h.meta.get("source_type") == "knowledge_page" for h in hits)

    # 2. 问题追踪：覆盖率门槛挡掉仅含泛词“交换芯片”的噪音页，命中实测页并无人值守触发 T0 R4 推送
    q = env.questions.create(text="102.4T 液冷交换芯片功耗如何？", keyword="102.4T 液冷交换芯片", domain="芯片架构")
    checked = env.questions.check(q["id"], revision_id=q["revision_id"])
    assert checked["status"] == "candidate"
    matched_ids = [m["id"] for m in checked["matches"]]
    assert page["id"] in matched_ids and noise["id"] not in matched_ids

    with env.workspace.connection() as db:
        deliveries = db.execute("SELECT rule_id, target_id, title FROM delivery_items WHERE rule_id='R4'").fetchall()
    assert len(deliveries) == 1 and deliveries[0]["target_id"] == page["id"]

    # 3. 同一修订重复 check / list_questions 遵守水位线，不重复推送
    checked2 = env.questions.check(q["id"], revision_id=checked["revision_id"])
    assert checked2["matches"][0]["id"] == page["id"]
    with env.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM delivery_items WHERE rule_id='R4'").fetchone()[0] == 1
    assert env.questions.list_questions(refresh=True)["questions"][0]["id"] == q["id"]


def test_question_check_bilingual_and_cross_domain_recall(tmp_path: Path) -> None:
    env = _setup(tmp_path)
    # 1. 发布一篇纯英文知识页到 224G Serdes，另在交换芯片技术放 1 篇弱相关文档
    cpo_item = env.workspace.import_item(
        filename="broadcom-cpo.txt",
        title="Broadcom CPO Paper: 6.4Tb/s Optical Engine ASIC at 4.2pJ/b",
        domain="224G Serdes",
        media_type="text/plain",
        data="Broadcom 6.4Tb/s optical engine ASIC achieves 4.2pJ/b efficiency for CPO.".encode("utf-8"),
        text="Broadcom 6.4Tb/s optical engine ASIC achieves 4.2pJ/b efficiency for CPO.",
        origin="user_provided",
        visibility="public_source",
    )
    cpo_rev = env.workspace.review_item(
        cpo_item["id"],
        revision_id=cpo_item["revision_id"],
        excerpt="Broadcom 6.4Tb/s optical engine ASIC achieves 4.2pJ/b efficiency for CPO.",
    )
    cpo_page = env.knowledge.publish(
        item_id=cpo_item["id"],
        item_revision_id=cpo_rev["revision_id"],
        conditions="6.4Tb/s CPO 光学引擎实测",
        title="Broadcom CPO Paper: 6.4Tb/s Optical Engine ASIC at 4.2pJ/b",
        request_id="req-cpo-en",
        confirm=True,
    )
    env.workspace.import_item(
        filename="switch-weak.txt",
        title="十万卡以太网与 MRC uSID 初探",
        domain="交换芯片技术",
        media_type="text/plain",
        data="讨论交换芯片在十万卡集群中对 MRC 与 uSID 的初步需求。".encode("utf-8"),
        text="讨论交换芯片在十万卡集群中对 MRC 与 uSID 的初步需求。",
        origin="user_provided",
        visibility="public_source",
    )
    mrc_item = env.workspace.import_item(
        filename="mrc-usid.txt",
        title="SRv6 uSID and MRC for AI Data Centers",
        domain="MRC",
        media_type="text/plain",
        data="Detailed analysis of MRC and SRv6 uSID packet spraying.".encode("utf-8"),
        text="Detailed analysis of MRC and SRv6 uSID packet spraying.",
        origin="user_provided",
        visibility="public_source",
    )

    # 2. 中英混合查询（含「深度拆解：」）必须命中纯英文知识页，不被中文前缀覆盖率误杀
    q_en = env.questions.create(
        text="深度拆解：Broadcom CPO Paper: 6.4Tb/s Optical Engine ASIC at 4.2pJ/b",
        keyword="深度拆解：Broadcom CPO Paper: 6.4Tb/s Optical Engine ASIC at 4.2pJ/b",
        domain="交换芯片技术",
    )
    chk_en = env.questions.check(q_en["id"], revision_id=q_en["revision_id"])
    assert any(m["id"] == cpo_page["id"] for m in chk_en["matches"])

    # 3. 同域存在 1 条弱命中时，仍应同时召回跨专栏精准文献，且同域排前
    q_mrc = env.questions.create(text="MRC新动向", keyword="MRC uSID", domain="交换芯片技术")
    chk_mrc = env.questions.check(q_mrc["id"], revision_id=q_mrc["revision_id"])
    ids_mrc = [m["id"] for m in chk_mrc["matches"]]
    assert mrc_item["id"] in ids_mrc and len(ids_mrc) >= 2


def test_question_echo_r4_links_item_hit_as_item(tmp_path: Path) -> None:
    """命中只有资料库条目时，R4 回响深链按 item 发，不再指向不存在的知识页。"""
    env = _setup(tmp_path)
    mrc_item = env.workspace.import_item(
        filename="mrc-usid.txt",
        title="SRv6 uSID and MRC for AI Data Centers",
        domain="MRC",
        media_type="text/plain",
        data="Detailed analysis of MRC and SRv6 uSID packet spraying.".encode("utf-8"),
        text="Detailed analysis of MRC and SRv6 uSID packet spraying.",
        origin="user_provided",
        visibility="public_source",
    )
    q = env.questions.create(text="MRC新动向", keyword="MRC uSID", domain="交换芯片技术")
    checked = env.questions.check(q["id"], revision_id=q["revision_id"])
    assert [m["id"] for m in checked["matches"]] == [mrc_item["id"]]
    with env.workspace.connection() as db:
        rows = db.execute("SELECT target_type, target_id FROM delivery_items WHERE rule_id='R4'").fetchall()
    assert len(rows) == 1 and rows[0]["target_type"] == "item" and rows[0]["target_id"] == mrc_item["id"]


def test_deep_intel_query_planner_p01_and_tavily_time_range(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _setup(tmp_path)
    branch = env.branches.create(
        domain="高速物理层",
        name="448G 时代的物理撕裂：电接口 PAM6 与光接口 NRZ",
        column_name="224G Serdes",
    )
    seen_web: list[tuple[str, str]] = []
    planner_payloads: list[dict[str, Any]] = []

    def fake_search(q: str, **kw: Any) -> dict[str, Any]:
        seen_web.append((q, str(kw.get("topic") or "")))
        return {"results": [{"title": "IEEE Std 802.3dj approved", "url": "https://convergedigest.com/ieee-802-3dj", "content": "200G/lane 1.6T"}]}

    def fake_invoke(**kwargs: Any) -> dict[str, Any]:
        payload = json.loads(kwargs["messages"][0]["content"])
        if "candidates" not in payload:
            planner_payloads.append(payload)
            return {"reply": '{"queries": ["IEEE 802.3dj 1.6T Ethernet", "P802.3dv 400G lane"]}'}
        return {"reply": '{"items": []}'}

    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: True)
    monkeypatch.setattr(env.settings, "search_query", fake_search)
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": [{"uid": "m1", "enabled": True, "api_key_configured": True}]})
    monkeypatch.setattr(env.settings, "invoke_pool_model", fake_invoke)

    env.deep_intel.hunt(target_type="branch", target_id=branch["id"], intent="latest")
    assert planner_payloads and "known_baseline" not in planner_payloads[0]
    assert planner_payloads[0]["column_name"] == "224G Serdes"
    assert any("IEEE 802.3dj" in q for q, _ in seen_web)
    assert any(topic == "news" for _, topic in seen_web[:2])

    # Tavily general 模式须按 days 转换为 time_range
    captured_req: dict[str, Any] = {}
    env.settings._write_secrets({"search_api_key": "tvly-test-key"})

    class _FakeResp:
        status_code = 200
        def json(self) -> dict[str, Any]:
            return {"results": []}

    class _FakeClient:
        def post(self, _url: str, *, headers=None, json=None):
            captured_req.update(json or {})
            return _FakeResp()
        def close(self) -> None:
            pass

    monkeypatch.setattr(env.settings, "_build_http_client", lambda *_a, **_kw: _FakeClient())
    env.settings.tavily_search("IEEE 802.3dj", topic="general", days=30, consume_budget=False)
    assert captured_req.get("time_range") == "month"
