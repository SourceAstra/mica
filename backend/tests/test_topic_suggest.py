"""专栏 AI 提炼立项（TopicColumnService）与外发边界回归（纯本地替身，不触外网）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from mica.knowledge.deep_intel import DeepIntelService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.reading_reports import ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import DomainBranchStore, SourceStore, list_active_domain_branches
from mica.knowledge.topic_column import read_scope
from mica.knowledge.topic_research import TopicResearchService
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

DOMAIN = "AI 工程"
COLUMN = "推理服务性能"
ANGLE = "在线推理服务面对相同突发流量时，开启动态批处理是否比关闭时增加 P99 延迟？"
TEST_CRITERIA = "找同模型、同硬件、同请求序列的开关对照及排队记录，若开启后延迟与排队时间均上升则支持排队解释。"
THESIS = "开启动态批处理在稳定流量下提升吞吐。"
FINDING_LINE = "实验未报告突发流量下的 P99 延迟。"


def _setup(tmp_path: Any) -> SimpleNamespace:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    settings = SettingsStore(ws)
    settings.open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    sources = SourceStore(ws, settings=settings)
    sources.open()
    branches = DomainBranchStore(ws)
    branches.open()
    deep_intel = DeepIntelService(ws, settings, sources, knowledge)
    deep_intel.open()
    research = TopicResearchService(ws, branches, deep_intel, settings)
    research.open()
    ReadingSources(ws).open()
    ReadingReports(ws, settings=None).open()
    return SimpleNamespace(
        workspace=ws, settings=settings, knowledge=knowledge, sources=sources,
        branches=branches, deep_intel=deep_intel, research=research, columns=research.columns,
    )


def _add_doc(env: SimpleNamespace, *, column: str, title: str, excerpt: str, req_id: str, visibility: str = "public_source") -> dict[str, Any]:
    # import 即写 summary=text：短摘口径与正文一致，无需 review
    return env.workspace.import_item(
        filename=f"{req_id}.txt", title=title, domain=DOMAIN, media_type="text/plain",
        data=excerpt.encode("utf-8"), text=excerpt, origin="user_provided",
        origin_url=f"https://example.org/{req_id}", visibility=visibility, topics=[column],
    )


def _suggest_reply(*topics: dict[str, Any]) -> str:
    return json.dumps({"topics": list(topics), "empty_reason": ""}, ensure_ascii=False)


def _doc_ids(env: SimpleNamespace, column: str = COLUMN) -> dict[str, int]:
    """按取样后的实送顺序解析「标题 → 模型可见编号」（取样按更新时间排序，与导入顺序无关）。"""
    from mica.knowledge.topic_column import _read_docs, _sample

    with env.workspace.connection() as db:
        return {d["title"]: i + 1 for i, d in enumerate(_sample(_read_docs(db, column)))}


def _candidate(name: str, doc_id: int, quote: str, angle: str = ANGLE) -> dict[str, Any]:
    return {
        "name": name, "angle": angle, "test": TEST_CRITERIA,
        "keywords": ["inference dynamic batching burst p99", "dynamic batching queueing delay"],
        "evidence": [{"id": doc_id, "quote": quote}],
    }


def _route_mock(settings: Any, monkeypatch: Any, replies: dict[str, str], captured: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """按 system 提示词前缀路由替身回复，并记录每次调用入参。"""
    seen = captured if captured is not None else []

    def fake_invoke(**kw: Any) -> dict[str, Any]:
        seen.append(kw)
        for prefix, reply in replies.items():
            if kw["system"].startswith(prefix):
                return {"reply": reply}
        raise AssertionError(f"未预期的模型调用：{kw['system'][:24]}")

    monkeypatch.setattr(settings, "invoke_pool_model", fake_invoke)
    return seen


def test_include_counts_counts_sorted_and_excludes_empty(tmp_path: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _add_doc(env, column="零碎收藏", title="收藏一篇", excerpt=FINDING_LINE, req_id="d2")
    counts = {c["topic"]: c["count"] for c in env.columns.columns()}
    assert counts == {COLUMN: 1, "零碎收藏": 1}
    plain = env.workspace.list_library_topics()
    assert all(set(row) == {"topic", "domain"} for row in plain)
    assert {row["topic"] for row in plain} == {COLUMN, "零碎收藏"}


def test_suggest_insufficient_evidence_without_model(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    item = env.workspace.import_item(
        filename="t.txt", title="仅有标题", domain=DOMAIN, media_type="text/plain",
        data=b"x", text="x", origin="user_provided", origin_url="https://example.org/t",
        visibility="public_source", topics=[COLUMN],
    )
    # 构造仅标题资料：清空 summary/excerpt 短摘（import 恒写 summary=text，这里模拟无短摘存量）
    with env.workspace.connection(write=True) as db:
        row = db.execute("SELECT metadata, revision_id FROM item_revisions WHERE item_id=?", (item["id"],)).fetchone()
        meta = json.loads(row["metadata"])
        meta["summary"] = ""
        meta["excerpt"] = None
        db.execute("UPDATE item_revisions SET metadata=? WHERE revision_id=?", (json.dumps(meta, ensure_ascii=False), row["revision_id"]))

    def no_model(**_kw: Any) -> dict[str, Any]:
        raise AssertionError("仅标题资料不应调用模型")

    monkeypatch.setattr(env.settings, "invoke_pool_model", no_model)
    result = env.columns.suggest_from_column(column_name=COLUMN, count=4)
    assert result["empty_reason"] == "insufficient_evidence"
    assert result["total_docs"] == 1 and result["sampled_docs"] == 0
    assert result["candidates"] == []


def test_suggest_success_cache_reuse_and_refresh(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))})
    first = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert first["cached"] is False and len(first["candidates"]) == 1
    cand = first["candidates"][0]
    assert cand["angle"] == ANGLE and cand["test"] == TEST_CRITERIA
    assert cand["evidence"][0]["quote"] == FINDING_LINE
    assert cand["evidence"][0]["brief_kind"] == "summary"
    second = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert second["cached"] is True and second["result_id"] == first["result_id"]
    assert len(seen) == 1
    refreshed = env.columns.suggest_from_column(column_name=COLUMN, count=2, refresh=True)
    assert refreshed["cached"] is False and refreshed["result_id"] != first["result_id"]
    assert len(seen) == 2
    assert refreshed["candidates"][0]["candidate_id"] != first["candidates"][0]["candidate_id"]


def test_suggest_cross_doc_quote_rejected(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _add_doc(env, column=COLUMN, title="离线推理成本", excerpt="离线任务按每批的总计算时间核算成本。", req_id="d2")
    # 引文串篇：把「离线成本」篇的话挂到「批处理实验」篇的编号上 → 引文对不上原件，整体拒绝
    ids = _doc_ids(env)
    bad = _candidate("串篇候选", ids["动态批处理实验"], "离线任务按每批的总计算时间核算成本。")
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(bad)})
    with pytest.raises(Exception) as exc:
        env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert "可核验" in str(exc.value)
    assert len(seen) == 1


def test_suggest_partial_rejection_keeps_valid(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _add_doc(env, column=COLUMN, title="离线推理成本", excerpt="离线任务按每批的总计算时间核算成本。", req_id="d2")
    ids = _doc_ids(env)
    good = _candidate("突发尾延迟", ids["动态批处理实验"], FINDING_LINE)
    bad = _candidate("凑数候选", ids["离线推理成本"], "这段话不在第 2 篇短摘里。")
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(good, bad)})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert result["rejected_count"] == 1
    assert [c["name"] for c in result["candidates"]] == ["突发尾延迟"]


def test_suggest_empty_answer_covered_then_cached(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": json.dumps({"topics": [], "empty_reason": "covered"}, ensure_ascii=False)})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert result["empty_reason"] == "covered" and result["candidates"] == []
    again = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert again["cached"] is True and again["empty_reason"] == "covered"
    assert len(seen) == 1


def test_suggest_params_validation(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    for kwargs in (
        {"column_name": ""},
        {"column_name": COLUMN, "count": 0},
        {"column_name": COLUMN, "count": 6},
        {"column_name": COLUMN, "refresh": "yes"},
        {"column_name": COLUMN, "privacy_mode": "悄悄"},
        {"column_name": COLUMN, "research_use": "unknown"},
        {"column_name": COLUMN, "public_goal": "x" * 201},
    ):
        with pytest.raises(Exception) as exc:
            env.columns.suggest_from_column(**{**kwargs, "column_name": kwargs.get("column_name", COLUMN)})
        assert getattr(exc.value, "status", 0) == 422


def test_suggest_dedup_against_active_and_archived_names(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    reply = _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": reply})
    branch = env.branches.create(domain=DOMAIN, name="突发尾延迟", column_name=COLUMN)
    with pytest.raises(Exception) as exc:
        env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert "可核验" in str(exc.value)
    env.branches.archive(branch["id"])
    with pytest.raises(WorkspaceError, match="可核验") as exc:
        env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert exc.value.status == 502
    assert len(seen) == 2  # 归档同名同样参与排重，两次都调了模型但候选被拒


def test_suggest_reading_brief_from_structured_report(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    rev = _add_doc(env, column=COLUMN, title="在线推理实验记录", excerpt=FINDING_LINE, req_id="d1")
    with env.workspace.connection() as db:
        row = db.execute("SELECT metadata, text_hash FROM item_revisions WHERE item_id=?", (rev["id"],)).fetchone()
        src_sha = json.loads(row["metadata"])["source_sha256"]
    source_id = f"src-{rev['id']}"
    ts = datetime.now(timezone.utc).isoformat()
    with env.workspace.connection(write=True) as db:
        db.execute(
            "INSERT INTO reading_source_revisions (id,source_hash,text_hash,url,title,coverage,created_at) VALUES (?,?,?,?,?,?,?)",
            (source_id, src_sha, row["text_hash"], "https://example.org/d1", "在线推理实验记录", "full_text", ts),
        )
        db.execute(
            "INSERT INTO reading_item_sources (item_id,item_source_hash,source_id) VALUES (?,?,?)",
            (rev["id"], src_sha, source_id),
        )
        db.execute(
            "INSERT INTO reading_reports (id,source_id,language,processor_version,status,lease_token,lease_until,report_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (f"rr-{rev['id']}", source_id, "zh", 1, "ready", "", 0.0,
             json.dumps({"thesis": {"text": THESIS}, "findings": [{"text": FINDING_LINE}]}, ensure_ascii=False), ts),
        )
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("伴读追问", 1, FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert result["candidates"][0]["evidence"][0]["brief_kind"] == "reading"
    payload = json.loads(seen[0]["messages"][0]["content"])
    assert payload["documents"][0]["brief"] == f"{THESIS} {FINDING_LINE}"
    # 版本对齐的内置伴读不改变公开属性：公开资料 + reading 短摘 → 仍按公开判定
    assert result["private"] is False


def test_suggest_privacy_local_only_and_public_only_mode(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _add_doc(env, column=COLUMN, title="内部部署纪要", excerpt="内部集群的部署纪要摘录。", req_id="d2", visibility="local_only")
    # 替身按当次 payload 的实际编号引用公开文档：default 模式含 2 篇，public_only 只剩公开篇
    seen: list[dict[str, Any]] = []

    def fake_invoke(**kw: Any) -> dict[str, Any]:
        seen.append(kw)
        payload = json.loads(kw["messages"][0]["content"])
        idx = next(d["id"] for d in payload["documents"] if d["title"] == "动态批处理实验")
        return {"reply": _suggest_reply(_candidate("混合边界", idx, FINDING_LINE))}

    monkeypatch.setattr(env.settings, "invoke_pool_model", fake_invoke)
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert result["private"] is True and result["sampled_docs"] == 2
    assert seen[0]["has_local_only"] is True and seen[0]["allow_local"] is False
    pub = env.columns.suggest_from_column(column_name=COLUMN, count=2, refresh=True, privacy_mode="public_only")
    assert pub["public_only"] is True and pub["private"] is False
    assert pub["sampled_docs"] == 1 and pub["total_docs"] == 2
    payload = json.loads(seen[-1]["messages"][0]["content"])
    assert all(doc["id"] == 1 for doc in payload["documents"])


def test_create_batch_persists_scope_and_clears_cache(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _add_doc(env, column=COLUMN, title="排队记录", excerpt="突发流量下启用动态批处理的服务出现排队。", req_id="d2")
    ids = _doc_ids(env)
    good1 = _candidate("突发尾延迟", ids["动态批处理实验"], FINDING_LINE)
    good2 = _candidate(
        "排队对照缺失", ids["排队记录"], "突发流量下启用动态批处理的服务出现排队。",
        angle="突发流量下启用动态批处理的排队效应，是否缺少关闭批处理的对照数据？",
    )
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(good1, good2)})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    created = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[c["candidate_id"] for c in result["candidates"]],
    )
    assert len(created) == 2
    for branch in created:
        assert branch["locked"] is False and branch["subtopic_title"] == ""
        assert branch["column_name"] == COLUMN and branch["domain"] == DOMAIN
    with env.workspace.connection() as db:
        rows = db.execute("SELECT branch_id, scope_json FROM topic_research_scope").fetchall()
        assert db.execute("SELECT COUNT(*) FROM topic_column_suggest_cache").fetchone()[0] == 0
    assert len(rows) == 2
    angles = set()
    for row in rows:
        scope = json.loads(row["scope_json"])
        assert scope["v"] == 1 and scope["test"] == TEST_CRITERIA
        assert scope["private"] is False and scope["refs"]
        angles.add(scope["angle"])
        ref = scope["refs"][0]
        assert set(ref) == {"item_id", "revision_id", "brief_kind", "visibility", "brief_hash", "start", "end"}
    assert angles == {ANGLE, "突发流量下启用动态批处理的排队效应，是否缺少关闭批处理的对照数据？"}


def test_create_result_id_mismatch_and_duplicate_ids(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    cid = result["candidates"][0]["candidate_id"]
    with pytest.raises(Exception) as exc:
        env.columns.create_from_column(column_name=COLUMN, result_id="expired", candidate_ids=[cid])
    assert getattr(exc.value, "status", 0) == 409
    for bad_ids in ([], ["", cid], [cid, cid], "cid", [123]):
        with pytest.raises(Exception) as exc:
            env.columns.create_from_column(column_name=COLUMN, result_id=result["result_id"], candidate_ids=bad_ids)
        assert getattr(exc.value, "status", 0) == 422
    assert len(env.branches.list()) == 0


def test_create_material_changed_rolls_back_whole_batch(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    rev = _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=f"{FINDING_LINE}记录未提供关闭批处理的对照。", req_id="d1")
    _add_doc(env, column=COLUMN, title="排队记录", excerpt="突发流量下启用动态批处理的服务出现排队。", req_id="d2")
    ids = _doc_ids(env)
    c1 = _candidate("突发尾延迟", ids["动态批处理实验"], FINDING_LINE)
    c2 = _candidate("排队对照缺失", ids["排队记录"], "突发流量下启用动态批处理的服务出现排队。")
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(c1, c2)})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    env.workspace.review_item(rev["id"], revision_id=rev["revision_id"], excerpt=FINDING_LINE)
    with pytest.raises(Exception) as exc:
        env.columns.create_from_column(
            column_name=COLUMN, result_id=result["result_id"],
            candidate_ids=[c["candidate_id"] for c in result["candidates"]],
        )
    assert getattr(exc.value, "status", 0) == 409
    assert len(env.branches.list()) == 0
    with env.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM topic_research_scope").fetchone()[0] == 0


def test_get_topic_scope_evidence_then_stale(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    rev = _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=f"{FINDING_LINE}记录未提供关闭批处理的对照。", req_id="d1")
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    created = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[result["candidates"][0]["candidate_id"]],
    )[0]
    topic = env.research.get_topic(created["id"])
    scope_view = topic["research_scope"]
    assert scope_view["angle"] == ANGLE and scope_view["test"] == TEST_CRITERIA
    assert scope_view["stale"] is False and scope_view["private"] is False
    assert len(topic["vault_evidence"]) == 1
    doc = topic["vault_evidence"][0]
    assert doc["summary"] == FINDING_LINE and doc["brief_kind"] == "summary"
    assert doc["id"] == rev["id"]
    env.workspace.review_item(rev["id"], revision_id=rev["revision_id"], excerpt=FINDING_LINE)
    stale = env.research.get_topic(created["id"])
    assert stale["research_scope"]["stale"] is True
    assert stale["vault_evidence"] == []
    manual = env.branches.create(domain=DOMAIN, name="手动专题", column_name=COLUMN)
    untouched = env.research.get_topic(manual["id"])
    assert untouched["research_scope"] is None


def test_synthesize_uses_scope_question_and_criteria(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    seen = _route_mock(env.settings, monkeypatch, {
        "你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE)),
        "你是个人知识库专题研究合流研判助手": json.dumps(
            {"overview": {"headline": "h", "bullets": []}, "deep": {"headline": "d", "bullets": []},
             "debate": {"headline": "b", "bullets": []}, "comparison_matrix": []}, ensure_ascii=False),
    })
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    branch = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[result["candidates"][0]["candidate_id"]],
    )[0]
    res = env.research.synthesize_topic(branch["id"])
    assert res["cached"] is False
    synth_call = next(kw for kw in seen if kw["system"].startswith("你是个人知识库专题研究合流研判助手"))
    assert synth_call["has_local_only"] is False and synth_call["allow_local"] is False
    payload = json.loads(synth_call["messages"][0]["content"])
    assert payload["core_question"] == ANGLE
    assert payload["gaps_to_verify"] == TEST_CRITERIA


def test_synthesize_stale_scope_blocked_before_model(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    rev = _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=f"{FINDING_LINE}记录未提供关闭批处理的对照。", req_id="d1")
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    branch = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[result["candidates"][0]["candidate_id"]],
    )[0]
    env.workspace.review_item(rev["id"], revision_id=rev["revision_id"], excerpt=FINDING_LINE)
    with pytest.raises(Exception) as exc:
        env.research.synthesize_topic(branch["id"])
    assert getattr(exc.value, "status", 0) == 409
    assert len(seen) == 1


def test_plan_public_queries_payload_excludes_private_fields(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    captured: dict[str, Any] = {}

    def fake_invoke(**kw: Any) -> dict[str, Any]:
        captured.update(kw)
        return {"reply": json.dumps({"queries": ["dynamic batching burst p99 benchmark"]})}

    monkeypatch.setattr(env.settings, "invoke_pool_model", fake_invoke)
    ctx = {
        "title": "突发流量下动态批处理的尾延迟", "domain": DOMAIN, "column_name": COLUMN,
        "subtopic_title": "", "gaps": "", "extra_keywords": ["inference batching"],
        "research_scope": {"angle": ANGLE, "test": TEST_CRITERIA, "public_goal": "确定验证边界",
                           "research_use": "engineering", "private": False, "stale": False},
    }
    queries = env.deep_intel._plan_public_queries(ctx, intent="auto", model_uid="", enabled={"m1": {"uid": "m1"}})
    assert queries
    content = captured["messages"][0]["content"]
    assert ANGLE not in content and TEST_CRITERIA not in content and "确定验证边界" not in content


def _make_scope_branch(tmp_path: Any, monkeypatch: Any) -> SimpleNamespace:
    """立项一个公开依据的研究专题，供深挖链路测试复用。"""
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    seen = _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    branch = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[result["candidates"][0]["candidate_id"]],
    )[0]
    monkeypatch.setattr(env.deep_intel, "_web_search_available", lambda: True)
    monkeypatch.setattr(env.deep_intel, "_plan_public_queries", lambda *a, **k: [])
    monkeypatch.setattr("mica.knowledge.deep_intel._resolve_academic_engines", lambda *a, **k: set())
    return SimpleNamespace(env=env, branch=branch, seen=seen, result=result)


def test_hunt_scope_requires_model(tmp_path: Any, monkeypatch: Any) -> None:
    bag = _make_scope_branch(tmp_path, monkeypatch)
    env = bag.env
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": []})
    monkeypatch.setattr(env.settings, "search_query", lambda q, **kw: {"results": [
        {"title": "开关对照报告", "url": "https://example.com/r1", "content": FINDING_LINE, "published_date": "2026-12-01"},
    ]})
    with pytest.raises(Exception) as exc:
        list(env.deep_intel.hunt_stream(target_type="branch", target_id=bag.branch["id"]))
    assert getattr(exc.value, "status", 0) == 409


def test_hunt_all_channels_fail_raises_not_silent(tmp_path: Any, monkeypatch: Any) -> None:
    bag = _make_scope_branch(tmp_path, monkeypatch)
    env = bag.env
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": [{"uid": "m-test", "enabled": True, "api_key_configured": True}]})

    def fail_query(q: str, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("网络不可用")

    monkeypatch.setattr(env.settings, "search_query", fail_query)
    with pytest.raises(Exception) as exc:
        list(env.deep_intel.hunt_stream(target_type="branch", target_id=bag.branch["id"]))
    assert getattr(exc.value, "status", 0) == 502
    assert "所有检索渠道均失败" in str(exc.value)


def test_hunt_success_marks_steps_and_curates_with_scope(tmp_path: Any, monkeypatch: Any) -> None:
    bag = _make_scope_branch(tmp_path, monkeypatch)
    env = bag.env
    excerpt = "对照实验显示开启批处理后 P99 延迟上升 12%，负载与基线一致。"
    monkeypatch.setattr(env.settings, "get_model_pool", lambda: {"models": [{"uid": "m-test", "enabled": True, "api_key_configured": True}]})
    monkeypatch.setattr(env.settings, "search_query", lambda q, **kw: {"results": [
        {"title": "开关对照报告", "url": "https://example.com/r1", "content": excerpt, "published_date": "2026-12-01"},
    ]})
    curate = json.dumps({"items": [{
        "url": "https://example.com/r1", "title": "开关对照报告", "source": "公开检索",
        "published_at": "2026-12-01", "impact": "gap_fill", "evidence_level": "primary",
        "key_params": "开启批处理后 P99 延迟上升 12%", "summary": "开关对照支持排队解释。",
        "why_relevant": "补上了缺失的开关对照", "suggested_action": "核对原文后纳入基线",
    }]}, ensure_ascii=False)
    seen = _route_mock(env.settings, monkeypatch, {"你是个人 AI 智库的高级专业情报分析师": curate})
    events = list(env.deep_intel.hunt_stream(target_type="branch", target_id=bag.branch["id"]))
    steps = [e for e in events if e.get("type") == "search_step"]
    assert steps and all(e["success"] is True for e in steps)
    done = events[-1]
    assert done["type"] == "done" and done["found"] == 1 and done["queries_used"]
    curate_call = next(kw for kw in seen if kw["system"].startswith("你是个人 AI 智库的高级专业情报分析师"))
    payload = json.loads(curate_call["messages"][0]["content"])
    assert payload["core_question"] == ANGLE
    assert payload["gaps_to_verify"] == TEST_CRITERIA
    assert "库内提炼" in payload["known_baseline"] and FINDING_LINE in payload["known_baseline"]
    assert payload["candidates"][0]["excerpt"].startswith("对照实验显示")
    finding = done["items"][0]
    assert finding["impact"] == "gap_fill" and finding["key_params"] == "开启批处理后 P99 延迟上升 12%"


def test_withdraw_retires_scope_and_clears_cache(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    rev = _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("突发尾延迟", 1, FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    branch = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[result["candidates"][0]["candidate_id"]],
    )[0]
    with env.workspace.connection() as db:
        assert read_scope(db, branch["id"], COLUMN)["stale"] is False
        # 立项成功即清空建议缓存（create_from_column 末尾删除）
        assert db.execute("SELECT COUNT(*) FROM topic_column_suggest_cache").fetchone()[0] == 0
    env.workspace.withdraw_item(rev["id"], revision_id=rev["revision_id"], reason="授权撤回")
    with env.workspace.connection() as db:
        scope = read_scope(db, branch["id"], COLUMN)
        assert scope["stale"] is True and scope["evidence"] == []
        assert db.execute("SELECT COUNT(*) FROM topic_column_suggest_cache").fetchone()[0] == 0


def test_private_scope_hidden_from_public_listings(tmp_path: Any, monkeypatch: Any) -> None:
    env = _setup(tmp_path)
    _add_doc(env, column=COLUMN, title="动态批处理实验", excerpt=FINDING_LINE, req_id="d1")
    _add_doc(env, column=COLUMN, title="内部部署纪要", excerpt="内部集群的部署纪要摘录。", req_id="d2", visibility="local_only")
    ids = _doc_ids(env)
    _route_mock(env.settings, monkeypatch, {"你负责从一个知识专栏": _suggest_reply(_candidate("混合边界", ids["动态批处理实验"], FINDING_LINE))})
    result = env.columns.suggest_from_column(column_name=COLUMN, count=2)
    assert result["private"] is True
    branch = env.columns.create_from_column(
        column_name=COLUMN, result_id=result["result_id"],
        candidate_ids=[result["candidates"][0]["candidate_id"]],
    )[0]
    assert env.branches.list(public_only=True) == []
    assert [b["id"] for b in env.branches.list()] == [branch["id"]]
    with env.workspace.connection() as db:
        assert list_active_domain_branches(db) == []
        assert env.research.topic_has_local(env.research.get_topic(branch["id"])) is True
