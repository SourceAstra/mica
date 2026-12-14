"""v5.1 架构审查修复固化回归：codex 定向探针 22 项转 pytest + 三项新契约显式测试。

覆盖：归档饥饿、过滤矩阵防吞错、visibility 落索引、冷索引补建、撤回全形态、
原地归档触发器水位线、等长编辑伴读、对话证据作品去重与三键契约、
向量插件装配校验、备份敏感键拦截。查询词用非词典 token（zqxwv/gyjhk 等）避免分词歧义。
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

import mica.search.plugins.lexical.sqlite_fts5 as fts_mod
from mica import backup
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.reading_reports import PROCESSOR_VERSION, ReadingReports, _cited_ids, _verify_markdown_evidence, all_passages
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.relations import unified_library
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.search.pipeline import get_search_runtime
from mica.search.port import RetrievalFilter


def _import_doc(
    ws: WorkspaceStore,
    *,
    title: str,
    text: str,
    domain: str = "Probe",
    visibility: str = "local_only",
) -> dict[str, Any]:
    return ws.import_item(
        filename=f"{title}.md",
        title=title,
        domain=domain,
        media_type="text/markdown",
        data=text.encode("utf-8"),
        text=text,
        visibility=visibility,
    )


def _archive_row(ws: WorkspaceStore, item: dict[str, Any], batch: str) -> None:
    """绕过 API 直插归档裁决，验证触发器水位线仍能被对账感知。"""
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO library_curation VALUES (?,?,?,?,?,?,?,?)",
            (item["id"], item["revision_id"], batch, "archive", None, "test", "[]", "2026-12-13T00:00:00Z"),
        )


def _keys(res: Any) -> list[str]:
    return [h.doc_key for h in res.hits]


def _works(res: Any) -> set[str]:
    return {h.work_key for h in res.hits}


class _Usage:
    """unified_library 的最小用法桩：无评价数据。"""

    def evaluation_map_for_keys(self, keys: Any) -> dict[str, Any]:
        return {}

    def __getattr__(self, name: str) -> Any:
        return lambda *a, **k: {}


def _chat(ws: WorkspaceStore, ks: KnowledgeStore, rt: Any) -> ResearchChatService:
    return ResearchChatService(ws, ks, None, retrieval_getter=lambda: rt.pipeline)


# ---------- A. 归档洪泛不得饿死活动资料（默认 scope 过滤进 JOIN，而非取回后截断） ----------

def test_archived_flood_does_not_starve_active_scope(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    rt = get_search_runtime(ws)
    archived = [_import_doc(ws, title=f"arch-{i}", text=f"zqxwv 归档资料 {i}", domain="Starve") for i in range(260)]
    for it in archived:
        _archive_row(ws, it, "batch-a")
    ws.sync_search(reconcile=True)
    active = _import_doc(ws, title="active-one", text="zqxwv 活动资料 " + "正文很长。" * 400, domain="Starve")
    rt.coordinator.ensure_indexed()

    docs = rt.pipeline.search_docs("zqxwv", RetrievalFilter(), limit=5)
    assert _keys(docs) == [f"item:{active['id']}"], f"A1 默认检索被归档资料饿死: {_keys(docs)}"
    chunks = rt.pipeline.search_chunks("zqxwv", RetrievalFilter(), limit=5)
    assert _works(chunks) == {active["id"]}, f"A2 块检索被饿死: {_works(chunks)}"
    assert len(rt.pipeline.search_docs("zqxwv", RetrievalFilter(scope="all"), limit=400).hits) == 261, "A3 scope=all 应召回全部 261"
    assert len(rt.pipeline.search_docs("zqxwv", RetrievalFilter(scope="archived"), limit=400).hits) == 260, "A4 scope=archived 应恰为 260"


# ---------- G. 过滤组合矩阵：替换 sqlite3 使 except sqlite3.Error 无法吞掉真实 SQL 错误 ----------

class _NoSwallow:
    """除 sqlite3.Error 换成异类，真实 OperationalError 直接冒泡。"""

    class Error(Exception):
        pass

    def __getattr__(self, item: str) -> Any:
        return getattr(fts_mod._real_sqlite3, item)


def test_filter_matrix_never_swallows_sql_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fts_mod, "_real_sqlite3", fts_mod.sqlite3, raising=False)
    monkeypatch.setattr(fts_mod, "sqlite3", _NoSwallow())
    ws = WorkspaceStore(tmp_path)
    ws.open()
    rt = get_search_runtime(ws)
    keep = _import_doc(ws, title="keep-one", text="zqxwv 活动正文")
    pub = _import_doc(ws, title="pub-one", text="gyjhk 公开正文", visibility="public_source")
    gone = _import_doc(ws, title="gone-one", text="zqxwv 归档正文")
    _archive_row(ws, gone, "batch-g")
    rt.coordinator.ensure_indexed()

    combos = [
        RetrievalFilter(),
        RetrievalFilter(scope="all"),
        RetrievalFilter(scope="core"),
        RetrievalFilter(scope="archived"),
        RetrievalFilter(domains=("Starve",)),
        RetrievalFilter(visibility="public_source"),
        RetrievalFilter(exclude_work_keys=(keep["id"],)),
        RetrievalFilter(doc_keys=(f"item:{keep['id']}",)),
        RetrievalFilter(domains=("Probe",), visibility="local_only", scope="all", exclude_work_keys=("x",)),
    ]
    assert rt.pipeline.search_docs("zqxwv", RetrievalFilter(), limit=5).hits, "前提：默认检索应有命中"
    for flt in combos:
        for q in ("zqxwv", "zqxwv 资料不存在词", "共封装"):
            try:
                rt.pipeline.search_docs(q, flt, limit=5)
                rt.pipeline.search_chunks(q, flt, limit=5)
            except Exception as exc:  # noqa: BLE001
                pytest.fail(f"过滤 {flt} × 查询 {q!r} 抛错: {exc!r}")
    only_pub = rt.pipeline.search_docs("gyjhk", RetrievalFilter(visibility="public_source"), limit=5)
    assert _works(only_pub) == {pub["id"]}, "visibility=public_source 过滤应只剩公开资料"


# ---------- B. visibility 真实落索引 + 对话入口公开/私有召回 ----------

def test_visibility_indexed_and_public_chat_recall(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    rt = get_search_runtime(ws)
    pub = _import_doc(ws, title="pub-one", text="公开来源资料 gyjhk 第一条", visibility="public_source")
    priv = _import_doc(ws, title="priv-one", text="私有资料 gyjhk 第二条")
    rt.coordinator.ensure_indexed()

    vis = {h.work_key: h.meta.get("visibility") for h in rt.pipeline.search_docs("gyjhk", RetrievalFilter(), limit=5).hits}
    assert vis.get(pub["id"]) == "public_source", f"B1 公开资料索引 meta 错: {vis}"
    assert vis.get(priv["id"]) == "local_only", f"B2 私有资料索引 meta 错: {vis}"
    assert _works(rt.pipeline.search_docs("gyjhk", RetrievalFilter(visibility="public_source"), limit=5)) == {pub["id"]}, "B3"

    chat = _chat(ws, ks, rt)
    pub_hits = chat._retrieve_context("gyjhk", public_only=True, limit=5)
    assert [d["id"] for d in pub_hits] == [pub["id"]], f"B4 IM 公开对话召回错: {[d['id'] for d in pub_hits]}"
    any_hits = chat._retrieve_context("gyjhk", public_only=False, limit=5)
    assert {d["id"] for d in any_hits} == {pub["id"], priv["id"]}, "B5 普通对话应公开+私有都召回"


# ---------- H. 升级后索引库为空，对话入口自动补建 ----------

def test_cold_index_rebuild_via_chat_entry(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    rt = get_search_runtime(ws)
    for i in range(5):
        _import_doc(ws, title=f"old-{i}", text=f"历史资料 wbvts 第 {i} 篇")
    rt.coordinator.ensure_indexed()
    rt.catalog.invalidate()
    rt2 = get_search_runtime(ws)
    assert rt2.coordinator.maintenance("estimate").get("docs", 0) == 0, "H0 前提：索引库应已清空"
    chat = _chat(ws, ks, rt2)
    cold = chat._retrieve_context("wbvts", limit=10)
    assert len(cold) == 5, f"H1 冷索引对话入口应补建并召回 5 篇: got {len(cold)}"


# ---------- C. 撤回全形态链路：原件+伴读报告+知识页发布后撤回，五种出口全部消失 ----------

def test_withdraw_removes_every_document_form(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    rs = ReadingSources(ws)
    rs.open()
    rr = ReadingReports(ws, settings=None)
    rr.open()
    rt = get_search_runtime(ws)
    pub = _import_doc(ws, title="pub-one", text="公开来源资料 gyjhk 第一条", visibility="public_source")
    src = rs.item_source("item", pub["id"], register=True)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO reading_reports VALUES(?,?,?,?,?,?,?,?,?)",
            ("row-pub", src.id, "zh", PROCESSOR_VERSION, "ready", "", 0,
             json.dumps({"id": "rep-pub", "markdown": "# 公开来源资料精读\n\n gyjhk 的中文解读段落。"}, ensure_ascii=False),
             "2026-12-13T01:00:00Z"),
        )
    rr._sync_search_for_source(src.id)
    rev = ws.review_item(pub["id"], revision_id=pub["revision_id"], excerpt="公开来源资料 gyjhk 第一条")
    ks.publish(item_id=pub["id"], item_revision_id=rev["revision_id"], conditions="c1", request_id="req-pub", confirm=True, title="公开页")
    rt.coordinator.ensure_indexed()

    kinds_before = _keys(rt.pipeline.search_docs("gyjhk", RetrievalFilter(scope="all"), limit=10))
    assert kinds_before and any(k.endswith((":" + pub["id"], pub["id"])) for k in kinds_before), f"C0 撤回前应可检索: {kinds_before}"

    ws.withdraw_item(pub["id"], revision_id=rev["revision_id"], reason="测试撤回")
    chat = _chat(ws, ks, rt)
    assert not any(h.work_key == pub["id"] for h in rt.pipeline.search_docs("gyjhk", RetrievalFilter(scope="all"), limit=10).hits), "C1 文档检索应清空"
    assert not any(h.work_key == pub["id"] for h in rt.pipeline.search_chunks("gyjhk", RetrievalFilter(scope="all"), limit=10).hits), "C2 块检索应清空"
    chat_after = chat._retrieve_context("gyjhk", limit=10)
    assert pub["id"] not in {d["source_item_id"] for d in chat_after}, "C3 对话入口应不再召回"
    assert f"item:{pub['id']}" not in _keys(rt.pipeline.search_docs("公开来源资料", RetrievalFilter(scope="all"), limit=50)), "C4 索引库应移除该文档"
    lib_blob = json.dumps(unified_library(ws, ks, _Usage(), query="gyjhk", limit=100).get("documents") or [], ensure_ascii=False)
    assert pub["id"] not in lib_blob, "C5 智库页应不再列出已撤回资料"


# ---------- D. 直插归档后普通对账（触发器水位线）即可感知 ----------

def test_inplace_archive_perceived_by_watermark(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    rt = get_search_runtime(ws)
    victim = _import_doc(ws, title="inplace", text="mklnb 原地更新目标")
    rt.coordinator.ensure_indexed()
    assert any(h.work_key == victim["id"] for h in rt.pipeline.search_docs("mklnb", RetrievalFilter(), limit=5).hits), "D0 前提：目标应可检索"
    _archive_row(ws, victim, "batch-d")
    rt.coordinator.ensure_indexed()
    assert not any(h.work_key == victim["id"] for h in rt.pipeline.search_docs("mklnb", RetrievalFilter(), limit=5).hits), "D1 触发器水位线未感知原地归档"


# ---------- F. 等长编辑伴读：新旧内容翻转 ----------

def test_equal_length_report_edit_swaps_search_content(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    rs = ReadingSources(ws)
    rs.open()
    rt = get_search_runtime(ws)
    tgt = _import_doc(ws, title="edit-target", text="等长编辑目标 qwer")
    src = rs.item_source("item", tgt["id"], register=True)
    ext = rs.external_report("item", tgt["id"])
    saved = rs.save_external_report("item", tgt["id"], revision=ext["external_revision"], markdown="# 甲报告\n\n猫在屋顶。")
    rt.coordinator.ensure_indexed()

    def _hits(q: str) -> int:
        return len([h for h in rt.pipeline.search_docs(q, RetrievalFilter(), limit=5).hits if h.work_key == tgt["id"]])

    assert _hits("猫在屋顶") == 1, "F1 前提：初版伴读应可检索"
    rs.edit_report(
        "item", tgt["id"], kind="external", revision=ext["external_revision"], version=saved["external_report"]["updated_at"],
        markdown="# 甲报告\n\n狗在院内。",
    )
    rt.coordinator.ensure_indexed()
    assert _hits("狗在院内") == 1 and _hits("猫在屋顶") == 0, "F1 等长编辑后新旧内容应翻转"


# ---------- I. 对话证据按作品去重 + doc_key/revision_id/evidence_kind 三键契约 ----------

def test_chat_evidence_work_dedup_and_contract_keys(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    rs = ReadingSources(ws)
    rs.open()
    rr = ReadingReports(ws, settings=None)
    rr.open()
    rt = get_search_runtime(ws)
    tgt = _import_doc(ws, title="dedup-target", text="去重目标资料 gyjhk 原文正文")
    src = rs.item_source("item", tgt["id"], register=True)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO reading_reports VALUES(?,?,?,?,?,?,?,?,?)",
            ("row-dd", src.id, "zh", PROCESSOR_VERSION, "ready", "", 0,
             json.dumps({"id": "rep-dd", "markdown": "# 去重目标伴读\n\n gyjhk 解读段落。"}, ensure_ascii=False),
             "2026-12-13T01:00:00Z"),
        )
    rr._sync_search_for_source(src.id)
    rt.coordinator.ensure_indexed()

    # 检索层按 work_key 兄弟去重只出 1 条，两形态是否都落索引须直查协调器
    assert rt.coordinator.read_document(f"item:{tgt['id']}") is not None, "前提：原件文档应已建索引"
    assert rt.coordinator.read_document(f"report:{tgt['id']}") is not None, "前提：伴读兄弟文档应已建索引"
    chat = _chat(ws, ks, rt)
    ev = chat._retrieve_context("gyjhk", limit=10)
    mine = [d for d in ev if d["source_item_id"] == tgt["id"]]
    assert len(mine) == 1, f"同一作品应只出一条证据（原件与报告去重）: {len(mine)}"
    assert {"doc_key", "revision_id", "evidence_kind"} <= set(mine[0].keys()), f"证据项缺三新键: {mine[0].keys()}"
    assert mine[0]["evidence_kind"] in ("item", "report", "page", "knowledge_page"), f"evidence_kind 非法: {mine[0]['evidence_kind']}"


# ---------- 向量插件装配契约：缺方法必须被预检拒绝且不影响在线检索 ----------

def test_vector_plugin_assembly_contract_rejected(tmp_path: Path) -> None:
    from mica.search.manager import PluginConfigError, SearchPluginManager
    from mica.search.port import DEFAULT_REGISTRY, PluginCapabilities

    class HoleyVectorPlugin:
        capabilities = PluginCapabilities(
            name="holey_vector_test",
            slot="vector",
            requires_model=False,
            description="缺 search_chunks 的坏向量插件",
            source="custom",
        )

        def health_check(self) -> dict[str, Any]:
            return {"ok": True}

        def upsert_doc(self, doc: Any, chunks: Any, chunk_ids: Any) -> None:
            return None

        def delete_doc(self, doc_key: str, work_key: str) -> None:
            return None

        def search_docs(self, pq: Any, flt: Any, *, limit: int = 100) -> list[Any]:
            return []
        # 故意不实现 search_chunks

    DEFAULT_REGISTRY.register(
        "vector", "holey_vector_test", lambda **_: HoleyVectorPlugin(), HoleyVectorPlugin.capabilities
    )
    ws = WorkspaceStore(tmp_path)
    ws.open()
    item = _import_doc(ws, title="assembly-guard", text="坏向量插件装配被拒后在线词法检索必须持续可用")
    mgr = SearchPluginManager(ws)
    mgr.ensure_runtime()
    with pytest.raises(PluginConfigError, match="向量插件未实现文档写入与双路检索契约"):
        mgr.apply_config({"vector": {"name": "holey_vector_test", "config": {}}})
    assert mgr.load_config()["vector"]["name"] == "none", "装配失败后配置不得被改写"
    res = get_search_runtime(ws).pipeline.search_docs("装配被拒")
    assert any(h.meta.get("source_id") == item["id"] for h in res.hits), "在线检索应不受装配失败影响"


# ---------- 备份敏感键：token 结尾变体一律剥除，max_tokens 放行 ----------

LEAKY_TOML_TMPL = """
id = "leaky_vendor"
name = "Leaky Vendor"
provider = "leaky_vendor"
protocol = "openai"
base_url = "https://api.leaky.example/v1"

[[reasoning_rules]]
pattern = "^lk-1"
wire = "payload_map"
levels = ["low", "medium", "high"]

  [reasoning_rules.payload_map.on]
  {key} = "plain-random-credential-value"
  max_tokens = 4096

  [reasoning_rules.payload_map.off]
  {key} = "plain-random-credential-value"
"""


@pytest.mark.parametrize("leak_key", ["api_token", "auth_token", "id_token"])
def test_backup_strips_sensitive_token_variants(tmp_path: Path, leak_key: str) -> None:
    data = tmp_path / "data"
    data.mkdir()
    WorkspaceStore(data).open()  # backup.create 要求 runtime.sqlite 存在
    pdir = data / "llm_providers"
    pdir.mkdir()
    (pdir / "a_normal.toml").write_text(
        """
id = "normal_vendor"
name = "Normal Vendor"
provider = "normal_vendor"
protocol = "openai"
base_url = "https://api.normal.example/v1"

[[reasoning_rules]]
pattern = "^nr-1"
wire = "payload_map"
levels = ["low", "medium", "high"]

  [reasoning_rules.payload_map.on]
  max_tokens = 4096
""".strip(),
        encoding="utf-8",
    )
    (pdir / "b_leaky.toml").write_text(LEAKY_TOML_TMPL.format(key=leak_key).strip(), encoding="utf-8")
    archive = tmp_path / "ws.zip"
    created = backup.create(archive, data)
    with zipfile.ZipFile(archive) as zf:
        assert backup.PROVIDER_FILE in zf.namelist(), "备份包应含 providers.json"
        blob = zf.read(backup.PROVIDER_FILE).decode("utf-8")
    assert "plain-random-credential-value" not in blob, f"{leak_key} 凭据泄漏进备份包"
    # fail-closed 契约：含凭据形字段的厂商整厂剔除出备份并记入 excluded 清单
    assert "leaky_vendor" not in blob, "含凭据厂商应整厂剔除而非部分导出"
    assert any("b_leaky" in str(x) for x in created.get("excluded", [])), "被剔除厂商应记入 excluded 清单"
    assert "normal_vendor" in blob and "max_tokens" in blob, "正常厂商及其 max_tokens 不得被 token$ 判定误伤"
    restored = tmp_path / "restored"
    backup.restore(archive, restored)
    assert (restored / backup.PROVIDER_FILE).read_text("utf-8") == blob, "恢复应与包内逐字节一致"


# ---------- 伴读校验：区间引用按逐段展开（真实模型用 [pA]-[pB] 表示连续多段） ----------

def test_report_verification_expands_range_citations() -> None:
    """只取区间两端点会把引文缩成两个碎片，核心论点里的对照表述随即被误判为矛盾。"""
    passages = all_passages("维度\n\n传统 SAST 工具\n\nLLM 二次验证\n\n原生 GitHub Action")
    assert _cited_ids("| 对比传统 SAST 差异 | 误报率：高→低(LLM验证) | [p1]-[p4] |") == ["p1", "p2", "p3", "p4"]
    markdown = "## 核心论点\n| 对比传统 SAST 差异 | 误报率：高→低(LLM验证) | [p1]-[p4] |\n"
    _verify_markdown_evidence(markdown, passages, doc_kind="web", had_verified=False)
    with pytest.raises(WorkspaceError, match="不存在的原文段落"):
        _verify_markdown_evidence(markdown.replace("[p1]-[p4]", "[p1]-[p9]"), passages, doc_kind="web", had_verified=False)


def test_report_verification_guards_relations_only_in_core_claims() -> None:
    passages = [{"id": "p1", "quote": "模型甲的误报率为 5%，比模型乙的 20% 低 15 个百分点。"},
                {"id": "p2", "quote": "Codex Security 用 LLM 对每个候选发现做二次验证，大幅降低误报率。"}]
    report = (
        "## 核心论点\n- {claim} [p1]\n| 对比传统 SAST 差异 | 误报率：高→低 |\n"
        "> 原文逐字引文：Codex Security 用 LLM 对每个候选发现做二次验证，大幅降低误报率。 [p2]\n\n"
        "## 论据\n- 论据 [p1]\n\n## 检视\n- 无基准测试数据（如对比 SonarQube/Checkmarx 具体数值）支撑 [p2]\n\n"
        "## 局限\n- 局限 [p1]\n\n## 参考\n- 参考 [p1]\n"
    )

    def verify(claim: str) -> list[dict[str, str]]:
        return _verify_markdown_evidence(report.format(claim=claim), passages, doc_kind="web", had_verified=True)

    assert len(verify("主张甲")) == 1  # 照抄的标签、表格后的引文块、检视节的否定句都不误杀，证据也认标签引文
    with pytest.raises(WorkspaceError, match="基线关系不符"):
        verify("模型乙的误报率比模型甲低 15 个百分点")  # 核心论点里对调基线仍拦
