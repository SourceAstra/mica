"""脉格（Mica）v5 插件化检索与强关联底座验收测试集。"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from mica import backup, library_curation
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.relations import related_documents, unified_library
from mica.knowledge.releases import KnowledgeStore
from mica.search.pipeline import (
    RetrievalPipeline,
    SearchRuntime,
    get_search_runtime,
    reset_search_runtime,
)
from mica.search.port import (
    ChunkSpec,
    IndexDocument,
    ParsedQuery,
    PluginCapabilities,
    RetrievalFilter,
    ScoredCandidate,
    SearchPluginRegistry,
)
from mica.knowledge.settings import SettingsStore
from mica.knowledge.storage import StorageService
from mica.search.plugins.processor.default_text import DefaultTextProcessor
from mica.search.plugins.vector.null import NullVectorPlugin
from mica.knowledge.workspace import WorkspaceStore


def _import_doc(
    ws: WorkspaceStore,
    *,
    title: str,
    text: str,
    domain: str = "智算网络",
    topics: list[str] | None = None,
    filename: str = "doc.md",
) -> dict[str, Any]:
    return ws.import_item(
        filename=filename,
        title=title,
        domain=domain,
        media_type="text/markdown",
        data=text.encode("utf-8"),
        text=text,
        topics=topics or [domain],
    )


def test_two_char_chinese_and_natural_language_recall(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    item = _import_doc(
        ws,
        title="RoCEv2 拥塞控制与 PFC 死锁根因拆解",
        text="# 背景\n十万卡智算集群中，RoCEv2 网络在微突发负载下容易触发 PFC 死锁。\n# 解法\n通过 ECN 精细阈值调优避免队列溢出。",
        domain="智算网络",
    )

    rt = get_search_runtime(ws)
    # 1. 2 字中文精准召回（彻底消除旧版 trigram len>=3 盲区）
    res_2char = rt.pipeline.search_docs("死锁", RetrievalFilter(scope="active"))
    assert any(h.meta.get("source_id") == item["id"] for h in res_2char.hits)

    # 2. 自然语言长问句召回
    res_nl = rt.pipeline.search_chunks(
        "十万卡集群里怎么避免 PFC 死锁和队列溢出？",
        RetrievalFilter(scope="active"),
    )
    assert len(res_nl.hits) >= 1
    assert res_nl.hits[0].source_id == item["id"]
    assert "死锁" in res_nl.hits[0].excerpt or "ECN" in res_nl.hits[0].excerpt

    # 3. list_items 同样支持 2 字中文检索
    listed = ws.list_items(query="死锁", topic="", offset=0, scope="active")
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == item["id"]


def test_long_doc_tail_offset_hydration_without_text_copy(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    filler = "这是一段用于填充长文前部的常规背景说明文字，不包含特殊尾部暗语。\n" * 600
    tail_section = (
        "\n## 第七章 尾部极端故障复盘\n"
        "当光模块温度超过 78 摄氏度时，激光器发生跳模现象，导致独有代号 ZIRCON_9941 触发链路降速。\n"
    )
    full_text = "# 第一章 概述\n" + filler + tail_section
    assert len(full_text) > 18_000

    item = _import_doc(
        ws,
        title="超长智算光互连排障手册",
        text=full_text,
        domain="光互连",
    )

    rt = get_search_runtime(ws)
    # 验证 chunks 表不存正文副本（仅存偏移）
    with rt.catalog.connection() as db:
        cols = {r[1] for r in db.execute("PRAGMA table_info(chunks)").fetchall()}
    assert {"char_start", "char_end", "section_path", "passage_id"} <= cols
    assert "text" not in cols and "content" not in cols

    # 验证尾部 18,000+ 字符处的精准命中与 CAS 按偏移窗口回读
    res = rt.pipeline.search_chunks("ZIRCON_9941 跳模", RetrievalFilter(scope="active"))
    assert len(res.hits) >= 1
    top = res.hits[0]
    assert top.source_id == item["id"]
    assert "ZIRCON_9941" in top.excerpt
    assert "第七章" in top.section_path


def test_scope_disposition_withdraw_and_visibility_contracts(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    settings = SettingsStore(ws)
    settings.open()

    active_item = _import_doc(
        ws,
        title="NVLink Switch 架构演进",
        text="NVLink Switch 在多机柜互连中提供超高带宽，支持铜缆与光互连协同。",
        domain="智算网络",
        topics=["智算网络", "互连拓扑"],
        filename="a.md",
    )
    archived_item = _import_doc(
        ws,
        title="NVLink 旧版归档笔记",
        text="NVLink 早期版本测试归档记录。",
        domain="智算网络",
        filename="b.md",
    )
    withdrawn_item = _import_doc(
        ws,
        title="NVLink 撤回机密文档",
        text="NVLink 内部未公开测试数据，稍后将被撤回。",
        domain="智算网络",
        filename="c.md",
    )

    # 通过 library_curation 将 archived_item 标记为 archive
    with ws.connection() as db:
        live_rows = db.execute(
            "SELECT i.id,i.revision_id,i.source_hash,i.primary_topic,r.text_hash FROM items i JOIN item_revisions r ON r.revision_id=i.revision_id"
        ).fetchall()
    plan = {
        "format": library_curation.FORMAT,
        "expected_count": len(live_rows),
        "decisions": [
            {
                "item_id": r["id"],
                "revision_id": r["revision_id"],
                "source_hash": r["source_hash"],
                "text_hash": r["text_hash"],
                "domain": r["primary_topic"],
                "disposition": "archive" if r["id"] == archived_item["id"] else "keep",
                "canonical_item_id": None,
                "reason": "过时归档" if r["id"] == archived_item["id"] else "保留",
                "evidence": {"source": "test"},
            }
            for r in live_rows
        ],
    }
    library_curation.apply(ws, plan, batch="batch-1")

    # 撤回 withdrawn_item
    ws.withdraw_item(
        withdrawn_item["id"],
        revision_id=withdrawn_item["revision_id"],
        reason="撤回授权",
    )

    rt = get_search_runtime(ws)
    # active 仅命中 active_item
    res_active = rt.pipeline.search_docs("NVLink", RetrievalFilter(scope="active"))
    active_ids = {h.meta.get("source_id") for h in res_active.hits}
    assert active_item["id"] in active_ids
    assert archived_item["id"] not in active_ids
    assert withdrawn_item["id"] not in active_ids

    # archived 可命中 archived_item，但仍不含 withdrawn_item
    res_arch = rt.pipeline.search_docs("NVLink", RetrievalFilter(scope="archived"))
    arch_ids = {h.meta.get("source_id") for h in res_arch.hits}
    assert archived_item["id"] in arch_ids
    assert withdrawn_item["id"] not in arch_ids

    # 多专题过滤命中第二专题 "互连拓扑"
    res_topic = rt.pipeline.search_docs(
        "NVLink", RetrievalFilter(domains=("互连拓扑",), scope="active")
    )
    assert any(h.meta.get("source_id") == active_item["id"] for h in res_topic.hits)

    # ResearchChatService public_only=True 严格过滤 local_only 资料
    chat = ResearchChatService(ws, ks, settings)
    chat.open()
    public_hits = chat._retrieve_context("NVLink", public_only=True)
    assert public_hits == []
    local_hits = chat._retrieve_context("NVLink", public_only=False)
    assert any(h["source_item_id"] == active_item["id"] for h in local_hits)


def test_strict_high_relevance_cap_and_zero_weak_filler(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()

    # 1. 构造 1 篇目标文章 + 3 篇强关联文章 + 12 篇同专栏但完全无关的填充文章
    target = _import_doc(
        ws,
        title="Co-Packaged Optics CPO 硅光引擎散热瓶颈",
        text="# 散热\nCPO 硅光引擎与热插拔光模块在共封装场景下面临激光器热串扰与微环调制器漂移。",
        domain="光互连",
        filename="target.md",
    )
    strong_ids: set[str] = set()
    for i in range(3):
        it = _import_doc(
            ws,
            title=f"硅光引擎微环调制器热漂移控制方案 {i + 1}",
            text=f"# 方案 {i + 1}\n针对 CPO 硅光引擎的激光器热串扰与微环调制器温控补偿实验报告 {i + 1}。",
            domain="光互连",
            filename=f"strong_{i}.md",
        )
        strong_ids.add(it["id"])

    weak_ids: set[str] = set()
    unrelated_topics = [
        ("水下光纤海缆防鲨鱼咬伤护套材料", "海底电缆聚乙烯铠装层与深海压力测试工艺。"),
        ("室内多模跳线清洁笔维护规范", "机房跳线端面灰尘擦拭与日常巡检台账流程。"),
        ("园区弱电井桥架布线防火封堵", "大楼弱电井阻燃泥封堵验收标准与施工规范。"),
        ("卫星激光通信大气湍流补偿", "星地链路自适应光学波前校正系统仿真。"),
        ("家庭宽带 FTTR 隐形光纤施工", "住宅装修阶段隐形光缆拐角弯折半径指南。"),
        ("工业相机光纤延长器抗干扰", "产线视觉检测设备长距离传输供电方案。"),
        ("量子密钥分发光纤偏振态稳定", "城域网量子保密通信单光子探测效率评估。"),
        ("光纤陀螺仪在惯性导航中的漂移", "航空航天保偏光纤环绕制张力控制技术。"),
        ("分布式光纤传感周界安防告警", "长输油气管道振动信号识别与误报抑制。"),
        ("医用内窥镜传像光纤束清洗消毒", "微创手术器械光学通道灭菌寿命追踪。"),
        ("舞台灯光塑料光纤装饰布光", "商业空间吊顶星空灯导光束排布设计。"),
        ("车载 MOST 总线塑料光纤连接器", "汽车座舱多媒体音频环网线束防松脱设计。"),
    ]
    for idx, (t, body) in enumerate(unrelated_topics):
        it = _import_doc(
            ws,
            title=t,
            text=body,
            domain="光互连",
            filename=f"weak_{idx}.md",
        )
        weak_ids.add(it["id"])

    # 即使前端请求 limit=24，也只返回强关联的 3 篇，绝不拿同专栏无关文章凑数！
    rels = related_documents(
        ws, ks, target_type="item", target_id=target["id"], limit=24
    )
    rel_ids = {r["id"] for r in rels}
    assert rel_ids == strong_ids
    assert rel_ids.isdisjoint(weak_ids)
    assert all(len(r.get("evidence_sections") or []) <= 2 for r in rels)

    # 孤立文档无强关联时允许返回 0 篇（宁缺毋滥）
    isolated = _import_doc(
        ws,
        title="完全孤立的南极冰芯同位素测年记录",
        text="南极冰盖钻孔冰芯氧同位素比值与古气候重建样本。",
        domain="光互连",
        filename="iso.md",
    )
    iso_rels = related_documents(
        ws, ks, target_type="item", target_id=isolated["id"], limit=24
    )
    assert iso_rels == []

    # 即使强关联候选有 14 篇，也严格封顶 <= 10 篇
    for i in range(11):
        _import_doc(
            ws,
            title=f"CPO 硅光引擎激光器热串扰深度对比 {i + 10}",
            text=f"# 对比 {i + 10}\n深入分析 CPO 硅光引擎与微环调制器在高密度共封装下的激光器热串扰问题 {i + 10}。",
            domain="光互连",
            filename=f"more_strong_{i}.md",
        )
    capped_rels = related_documents(
        ws, ks, target_type="item", target_id=target["id"], limit=24
    )
    assert 5 <= len(capped_rels) <= 10


def test_studio_scoped_chunking_and_one_hop_expand_related(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()

    seed = _import_doc(
        ws,
        title="224G SerDes PAM4 均衡器架构",
        text=(
            "# 概述\n" + ("通用链路介绍背景段落。\n" * 200)
            + "\n## 关键章节 ADC-DSP 功耗墙\n"
            + "在 224G SerDes 系统中，ADC-DSP 接收机面临严重的功耗墙与串扰挑战，需结合线性驱动 LPO 评估。\n"
        ),
        domain="高速互连",
        filename="seed.md",
    )
    hop1 = _import_doc(
        ws,
        title="LPO 线性驱动与 224G SerDes 功耗对比",
        text="# 对比\n对比 224G SerDes 的 ADC-DSP 功耗墙与 LPO 线性驱动方案在短距互连中的能效表现。",
        domain="高速互连",
        filename="hop1.md",
    )

    rt = get_search_runtime(ws)
    # 1. 钉选长文定向抽段（仅扫描 seed 文档，精准抽到尾部 ADC-DSP 功耗墙章节）
    scoped = rt.pipeline.search_chunks(
        "ADC-DSP 功耗墙 LPO",
        RetrievalFilter(doc_keys=(f"item:{seed['id']}",), scope="all"),
        limit=2,
    )
    assert len(scoped.hits) >= 1
    assert all(h.doc_key == f"item:{seed['id']}" for h in scoped.hits)
    assert any("ADC-DSP" in h.excerpt for h in scoped.hits)

    # 2. 工坊 1 跳强关联扩展（排除 seed 自身）
    expanded = rt.pipeline.expand_related((seed["id"],), RetrievalFilter(scope="active"), limit=8)
    assert any(rw.source_id == hop1["id"] for rw in expanded.hits)
    assert all(rw.work_key != seed["id"] for rw in expanded.hits)


def test_pluggable_in_memory_lexical_hot_swap(tmp_path: Path) -> None:
    """验证 RetrievalPipeline 与 ResearchChatService 彻底解耦 SQLite，可热插拔替换为任意插件。"""

    class InMemoryLexicalPlugin:
        capabilities = PluginCapabilities(
            name="in_memory_mock",
            slot="lexical",
            requires_model=False,
            recommended_max_docs=1000,
        )

        def __init__(self) -> None:
            self._docs: dict[str, tuple[IndexDocument, list[ChunkSpec]]] = {}

        def upsert_doc(self, doc: IndexDocument, chunks: list[ChunkSpec], **_: Any) -> list[int]:
            self._docs[doc.doc_key] = (doc, chunks)
            return list(range(1, len(chunks) + 1))

        def delete_doc(self, doc_key: str) -> None:
            self._docs.pop(doc_key, None)

        def search_docs(self, pq: ParsedQuery, flt: RetrievalFilter, *, limit: int = 100) -> list[ScoredCandidate]:
            return []

        def search_chunks(
            self,
            pq: ParsedQuery,
            flt: RetrievalFilter,
            *,
            limit: int = 120,
            candidate_doc_keys: tuple[str, ...] = (),
        ) -> list[ScoredCandidate]:
            out: list[ScoredCandidate] = []
            for idx, (dk, (doc, chunks)) in enumerate(self._docs.items(), 1):
                if any(t in doc.text.lower() or t in doc.title.lower() for t in pq.terms):
                    ch = chunks[0]
                    out.append(
                        ScoredCandidate(
                            item_id=idx,
                            doc_key=dk,
                            work_key=doc.work_key,
                            score=10.0,
                            channel="in_memory",
                            meta={
                                "source_type": doc.source_type,
                                "source_id": doc.source_id,
                                "title": doc.title,
                                "domain": doc.domains[0] if doc.domains else "",
                                "trust_tier": doc.trust_tier,
                                "visibility": doc.visibility,
                                "section_path": ch.section_path,
                                "passage_id": ch.passage_id,
                                "char_start": ch.char_start,
                                "char_end": ch.char_end,
                                "summary": doc.summary,
                                "updated_at": doc.updated_at,
                            },
                        )
                    )
            return out[:limit]

        def maintenance(self, action: str) -> dict[str, Any]:
            return {"docs": len(self._docs)}

    reg = SearchPluginRegistry()
    mem = InMemoryLexicalPlugin()
    reg.register("lexical", "in_memory_mock", lambda **_: mem, mem.capabilities)

    proc = DefaultTextProcessor()
    doc = IndexDocument(
        doc_key="item:mem1",
        work_key="mem1",
        source_type="item",
        source_id="mem1",
        revision_id="r1",
        title="内存插件热替换验证文档",
        text="这是一份完全由 InMemoryLexicalPlugin 服务的量子纠错实验记录。",
        domains=("量子计算",),
        summary="量子纠错实验摘要",
    )
    mem.upsert_doc(doc, proc.chunk(doc))

    pipeline = RetrievalPipeline(
        processor=proc,
        lexical=reg.create("lexical", "in_memory_mock"),
        vector=NullVectorPlugin(),
        text_loader=lambda _dk, _h: doc.text,
    )
    res = pipeline.search_chunks("量子纠错")
    assert len(res.hits) == 1
    assert res.hits[0].source_id == "mem1"
    assert res.trace["plugins"]["lexical"] == "in_memory_mock"

    # 直接注入 ResearchChatService，无需触碰 SQLite search_index.db
    ws = WorkspaceStore(tmp_path)
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    settings = SettingsStore(ws)
    settings.open()
    chat = ResearchChatService(ws, ks, settings, retrieval=pipeline)
    ctx = chat._retrieve_context("量子纠错")
    assert len(ctx) == 1
    assert ctx[0]["id"] == "mem1"


def test_backup_restore_and_storage_maintenance_with_independent_index(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    ws = WorkspaceStore(src_dir)
    ws.open()
    item = _import_doc(
        ws,
        title="备份恢复独立索引验证",
        text="验证 backup.restore 不会携带脏 search_index.db，且恢复后可自动再生索引。",
        domain="系统测试",
    )
    assert (src_dir / "search_index.db").exists()

    # storage 维护不依赖 item_search
    st = StorageService(ws)
    st.open()
    with ws.connection() as db:
        reclaim = st._estimate_db_reclaim(db)
    assert isinstance(reclaim, int) and reclaim >= 0

    # 备份与恢复到新目录
    archive = tmp_path / "mica-backup.zip"
    backup.create(archive, src_dir)
    restored_dir = tmp_path / "restored"
    backup.restore(archive, restored_dir)
    assert not (restored_dir / "search_index.db").exists()

    ws2 = WorkspaceStore(restored_dir)
    ws2.open()
    listed = ws2.list_items(query="自动再生", topic="", offset=0, scope="active")
    assert listed["total"] == 1
    assert listed["items"][0]["id"] == item["id"]
    assert (restored_dir / "search_index.db").exists()


def test_static_zero_leakage_architecture_guard() -> None:
    root = Path(__file__).resolve().parents[1] / "mica"
    for rel in (
        "knowledge/workspace.py",
        "knowledge/releases.py",
        "knowledge/chat.py",
        "knowledge/relations.py",
        "api/studio.py",
    ):
        text = (root / rel).read_text(encoding="utf-8")
        assert "item_search" not in text, f"{rel} 不应再出现遗留 item_search 引用"

    # 上层业务模块不应直接导入 SQLite 检索插件实现
    for rel in ("knowledge/chat.py", "knowledge/relations.py", "api/studio.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "search.plugins.lexical" not in text and "search.plugins.relation" not in text, (
            f"{rel} 违反插件隔离边界，直接耦合了具体后端插件"
        )
    # 无状态精排插件应彻底零 SQLite 耦合
    ranker_text = (root / "search/plugins/ranker/builtin.py").read_text(encoding="utf-8")
    assert "sqlite" not in ranker_text.lower(), "ranker/builtin.py 应保持无状态零数据库耦合"


def test_synthetic_scale_smoke_latency(tmp_path: Path) -> None:
    """500 篇合成文档基准：验证两级 FTS5 与按偏移切片在多文档规模下的低延迟与零崩溃。"""
    ws = WorkspaceStore(tmp_path)
    ws.open()
    rt = get_search_runtime(ws)
    for i in range(500):
        doc = IndexDocument(
            doc_key=f"item:s{i}",
            work_key=f"s{i}",
            source_type="item",
            source_id=f"s{i}",
            revision_id=f"r{i}",
            title=f"合成智算架构评测报告 #{i} - {'RoCEv2 死锁' if i == 321 else '通用集群优化'}",
            text=(
                f"# 概述\n第 {i} 份评测报告讨论集群调度与网络吞吐。\n"
                + ("## 稀缺命中段落\n专门记录 RARE_NEEDLE_448G 故障定位与 ECN 调参细节。\n" if i == 321 else "## 常规分析\n常规吞吐测试数据记录。\n")
            ),
            domains=(f"专题{i % 10}",),
            updated_at=f"2026-12-12T00:{i % 60:02d}:00Z",
        )
        rt.coordinator.upsert_document(doc, sync_relations=False)

    t0 = time.perf_counter()
    res = rt.pipeline.search_chunks("RARE_NEEDLE_448G 故障定位", RetrievalFilter(scope="active"))
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert len(res.hits) >= 1
    assert res.hits[0].source_id == "s321"
    assert elapsed_ms < 150.0, f"查询耗时过高: {elapsed_ms:.1f}ms"


def test_plugin_manager_dropin_discovery_and_config_persistence(tmp_path: Path) -> None:
    """验证 <data_dir>/plugins/search/*.py 热发现 + 配置持久化到 workspace_settings 并在重启后恢复。"""
    from mica.search.manager import SearchPluginManager
    from mica.search.port import SearchPluginRegistry
    import mica.search.plugins as _builtin_plugins  # noqa: F401

    ws = WorkspaceStore(tmp_path)
    ws.open()
    _import_doc(
        ws,
        title="外部插件热发现验证文档",
        text="验证 drop-in 外部精排插件可以被自动扫描注册并持久化生效。",
        domain="系统测试",
    )

    dropin_dir = tmp_path / "plugins" / "search"
    dropin_dir.mkdir(parents=True)
    (dropin_dir / "custom_boost.py").write_text(
        """from mica.search.port import PluginCapabilities, ScoredCandidate

class CustomBoostRanker:
    capabilities = PluginCapabilities(
        name="custom_boost",
        slot="ranker",
        requires_model=False,
        recommended_max_docs=1_000_000,
        description="本地测试外部精排插件",
        source="local_file",
    )

    def health_check(self):
        return {"ok": True}

    def rank(self, pq, channels, flt, *, limit):
        cands = channels.get("ranked") or next(iter(channels.values()), [])
        return [
            ScoredCandidate(
                item_id=c.item_id,
                doc_key=c.doc_key,
                work_key=c.work_key,
                score=round(c.score * 1.5, 4),
                channel=c.channel,
                meta=c.meta,
            )
            for c in cands[:limit]
        ]

def register(registry):
    registry.register("ranker", "custom_boost", lambda **_: CustomBoostRanker(), CustomBoostRanker.capabilities)
""",
        encoding="utf-8",
    )

    # 使用独立隔离的 Registry 避免污染全局测试
    from mica.search.port import DEFAULT_REGISTRY

    mgr = SearchPluginManager(ws, registry=DEFAULT_REGISTRY)
    disc = mgr.discover_plugins()
    assert disc["local_files_loaded"] == 1
    assert DEFAULT_REGISTRY.has("ranker", "custom_boost")

    res = mgr.apply_config(
        {
            "rankers": [
                {"name": "bm25_business", "config": {"max_chunks_per_work": 2}},
                {"name": "custom_boost", "config": {}},
            ]
        }
    )
    assert res["requires_reindex"] is False
    assert [r["name"] for r in res["active"]["rankers"]] == ["bm25_business", "custom_boost"]

    # 模拟服务重启：新 WorkspaceStore + 新 SearchPluginManager 从 workspace_settings 恢复配置
    ws_restarted = WorkspaceStore(tmp_path)
    ws_restarted.open()
    mgr2 = SearchPluginManager(ws_restarted, registry=DEFAULT_REGISTRY)
    rt2 = mgr2.ensure_runtime()
    assert [r.capabilities.name for r in rt2.rankers] == ["bm25_business", "custom_boost"]
    hits = rt2.pipeline.search_chunks("外部精排插件")
    assert len(hits.hits) == 1
    assert "custom_boost" in hits.trace["plugins"]["rankers"]


def test_plugin_manager_preflight_failure_rollback(tmp_path: Path) -> None:
    """验证插件预检失败时自动回滚，既不覆盖配置也不影响在线检索。"""
    from mica.search.manager import PluginConfigError, SearchPluginManager
    from mica.search.port import DEFAULT_REGISTRY

    class BrokenVectorPlugin:
        capabilities = PluginCapabilities(
            name="broken_vector_test",
            slot="vector",
            requires_model=True,
            description="故意失败的测试向量插件",
            source="custom",
        )

        def health_check(self) -> dict[str, Any]:
            return {"ok": False, "error": "embedding endpoint unreachable"}

        def upsert_doc(self, doc, chunks, chunk_ids) -> None:
            return None

        def delete_doc(self, doc_key: str, work_key: str) -> None:
            return None

        def search_docs(self, pq, flt, *, limit: int = 100) -> list[Any]:
            return []

        def search_chunks(self, pq, flt, *, limit: int = 120, candidate_doc_keys=()) -> list[Any]:
            return []

    DEFAULT_REGISTRY.register(
        "vector", "broken_vector_test", lambda **_: BrokenVectorPlugin(), BrokenVectorPlugin.capabilities
    )

    ws = WorkspaceStore(tmp_path)
    ws.open()
    item = _import_doc(
        ws,
        title="回滚保护在线检索文档",
        text="即使切换坏插件失败，在线词法检索也必须持续可用。",
        domain="系统测试",
    )
    mgr = SearchPluginManager(ws)
    mgr.ensure_runtime()

    with pytest.raises(PluginConfigError, match="embedding endpoint unreachable"):
        mgr.apply_config({"vector": {"name": "broken_vector_test", "config": {}}})

    # 配置未变且在线检索正常
    assert mgr.load_config()["vector"]["name"] == "none"
    res = get_search_runtime(ws).pipeline.search_docs("回滚保护")
    assert any(h.meta.get("source_id") == item["id"] for h in res.hits)


def test_search_plugins_http_api_crud_and_reindex(tmp_path: Path) -> None:
    """验证 GET/PUT /api/v1/search/plugins 与 POST /api/v1/search/plugins/reindex 管理接口。"""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from mica.api.search import search_routes
    from mica.search.manager import get_plugin_manager

    ws = WorkspaceStore(tmp_path)
    ws.open()
    item = _import_doc(
        ws,
        title="HTTP 插件管理接口验收文档",
        text="通过 /api/v1/search/plugins 查看五槽位能力并触发全量重建。",
        domain="系统测试",
    )

    app = Starlette(routes=search_routes())
    app.state.workspace = ws
    app.state.search = get_plugin_manager(ws).ensure_runtime()

    with TestClient(app) as client:
        r_get = client.get("/api/v1/search/plugins")
        assert r_get.status_code == 200
        body = r_get.json()
        assert set(body["slots"].keys()) == {"processor", "lexical", "vector", "ranker", "relation"}
        assert body["active"]["lexical"]["name"] == "sqlite_fts5"
        assert body["active"]["vector"]["name"] == "none"
        assert body["index"]["doc_count"] >= 1

        # 非法插件名返回 422 且不破坏在线状态
        r_bad = client.put("/api/v1/search/plugins", json={"lexical": {"name": "nonexistent_engine"}})
        assert r_bad.status_code == 422

        # 合法调整 ranker 配置返回 200
        r_put = client.put(
            "/api/v1/search/plugins",
            json={"rankers": [{"name": "bm25_business", "config": {"max_chunks_per_work": 3}}]},
        )
        assert r_put.status_code == 200
        assert r_put.json()["active"]["rankers"][0]["config"]["max_chunks_per_work"] == 3

        # 触发全量重建返回 200 且重建后搜索仍命中
        r_re = client.post("/api/v1/search/plugins/reindex", json={"full_rebuild": True})
        assert r_re.status_code == 200
        assert r_re.json()["indexed"] >= 1

    res = get_search_runtime(ws).pipeline.search_docs("全量重建")
    assert any(h.meta.get("source_id") == item["id"] for h in res.hits)


# ---------------------------------------------------------------------------
# 对抗性 QA 与端到端回归测试（防线上隐蔽 Bug）
# ---------------------------------------------------------------------------

def _imp(ws: WorkspaceStore, *, title: str, text: str, domain: str = "general", filename: str = "doc.md") -> dict:
    return ws.import_item(
        filename=filename,
        title=title,
        domain=domain,
        media_type="text/markdown",
        data=text.encode("utf-8"),
        text=text,
    )


def _make_full_app(data_dir: Path):
    import os
    from mica.main import create_app

    old = os.environ.get("MICA_DATA_DIR")
    os.environ["MICA_DATA_DIR"] = str(data_dir)
    try:
        return create_app()
    finally:
        if old is None:
            os.environ.pop("MICA_DATA_DIR", None)
        else:
            os.environ["MICA_DATA_DIR"] = old


def _local_client(app):
    from starlette.testclient import TestClient

    return TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


def _seed_active_profile(ws: WorkspaceStore) -> None:
    import json
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(
        {
            "profile": {
                "domains": ["AI Network", "Networking"],
                "output_kind": "research_memo",
                "task_title": "Test",
                "goal": "Test",
                "occupation": "Engineer",
                "depth": "expert",
                "languages": ["zh", "en"],
                "task_question": "Q",
                "private_constraints": "",
                "discovery_directions": [],
            }
        },
        ensure_ascii=False,
    )
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('prof-qa-1', ?, ?)",
            (now, payload),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'prof-qa-1')")


def test_adversarial_query_fuzzing_never_crashes(tmp_path: Path):
    ws = WorkspaceStore(tmp_path)
    ws.open()
    _imp(ws, title="C++ RoCEv2 & NVLink5 互连", text="讨论 C++20 协程、RoCEv2 拥塞控制与 NVLink 5 带宽。")
    rt = get_search_runtime(ws)
    rt.coordinator.ensure_indexed()

    nasty_queries = [
        "",
        "   \t\n  ",
        "AND OR NOT NEAR",
        '"" "" """',
        "title:foo AND (bar OR *baz)",
        "'; DROP TABLE docs; --",
        "\x00\x01\x02\x03",
        "C++20 / C# / .NET / A&B / (a+b)*c",
        "🔥🚀🧠💡",
        "a",
        "的 了 在 是 和",
        "!" * 64,
        "RoCEv2 " * 70,  # ~490 chars
        "NEAR/5(a b)",
        "^prefix* -exclude",
        "中文+English_123-456:789",
        "[[[[((((",
        ")))) ]]]]",
        "\n\r\t",
        "NULL None undefined NaN",
        "OR NOT AND",
    ]
    for q in nasty_queries:
        rt.pipeline.search_docs(q, RetrievalFilter(scope="active"), limit=10)
        rt.pipeline.search_chunks(q, RetrievalFilter(scope="active"), limit=10)
        ws.list_items(topic="", query=q, offset=0)


def test_concurrent_multithread_reads_and_writes(tmp_path: Path):
    import threading

    ws = WorkspaceStore(tmp_path)
    ws.open()
    rt = get_search_runtime(ws)
    errors: list[Exception] = []

    def writer(tid: int) -> None:
        try:
            for idx in range(10):
                _imp(
                    ws,
                    title=f"Concurrent Switch T{tid}-{idx}",
                    text=f"Thread {tid} document {idx} covering 51.2T Ethernet SerDes and CPO photonics.",
                    domain="Networking",
                )
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(20):
                rt.pipeline.search_docs("51.2T Ethernet SerDes", RetrievalFilter(scope="active"), limit=5)
                rt.pipeline.search_chunks("CPO photonics", RetrievalFilter(scope="active"), limit=5)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(3)]
    threads += [threading.Thread(target=reader) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Concurrent errors: {errors}"
    rt.coordinator.drain_relation_queue(max_works=100)
    res = rt.pipeline.search_docs("51.2T Ethernet SerDes", RetrievalFilter(scope="active"), limit=50)
    assert len(res.hits) == 30


def test_legacy_v0110_upgrade_db_bloat_and_backup_restore(tmp_path: Path):
    import sqlite3
    import zipfile
    from mica import backup

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    conn = sqlite3.connect(str(data_dir / "runtime.sqlite"))
    conn.execute("CREATE VIRTUAL TABLE item_search USING fts5(item_id UNINDEXED, title, summary, body)")
    conn.execute("INSERT INTO item_search (item_id, title, summary, body) VALUES ('old1', 'Legacy', 'Sum', 'Body')")
    conn.commit()
    conn.close()

    app = _make_full_app(data_dir)
    with _local_client(app) as client:
        assert (data_dir / "search_index.db").exists()
        ws = app.state.workspace
        _seed_active_profile(ws)
        imp = _imp(
            ws,
            title="Co-Packaged Optics Thermal Budget",
            text="CPO switches integrate silicon photonics engines near ASICs to cut SerDes power by 40%.",
            domain="AI Network",
        )
        r = client.get("/api/v1/library/unified", params={"query": "silicon photonics"})
        assert r.status_code == 200
        assert any(d["id"] == imp["id"] for d in r.json().get("documents", []))

        app.state.storage.cleanup_execute(categories=["db_bloat"], confirm=True)
        with ws.connection() as db:
            assert db.execute("SELECT name FROM sqlite_master WHERE name='item_search'").fetchone() is None

        archive = tmp_path / "backup.zip"
        backup.create(archive, data_dir=data_dir)
        with zipfile.ZipFile(archive) as zf:
            assert not any("search_index.db" in n for n in zf.namelist())

        restored_dir = tmp_path / "restored"
        backup.restore(archive, restored_dir)
        assert not (restored_dir / "search_index.db").exists()

        app2 = _make_full_app(restored_dir)
        with _local_client(app2) as client2:
            assert (restored_dir / "search_index.db").exists()
            r2 = client2.get("/api/v1/library/unified", params={"query": "silicon photonics"})
            assert r2.status_code == 200
            assert any(d["id"] == imp["id"] for d in r2.json().get("documents", []))


def test_knowledge_page_full_lifecycle_and_anti_self_loop(tmp_path: Path):
    data_dir = tmp_path / "data"
    app = _make_full_app(data_dir)
    with _local_client(app) as client:
        ws = app.state.workspace
        ks = app.state.knowledge
        _seed_active_profile(ws)
        rt = get_search_runtime(ws)

        imp1 = _imp(
            ws,
            title="UEC Ultra Ethernet Transport Spec",
            text="Ultra Ethernet Consortium defines packet spraying and out-of-order delivery for RoCEv2 replacement in AI clusters.",
            domain="Networking",
        )
        imp2 = _imp(
            ws,
            title="Spectrum-X Adaptive Routing Notes",
            text="Ultra Ethernet packet spraying compares directly with adaptive routing and congestion control in AI clusters.",
            domain="Networking",
        )
        rev1 = ws.review_item(imp1["id"], revision_id=imp1["revision_id"], excerpt="packet spraying and out-of-order delivery")
        pub = ks.publish(
            item_id=imp1["id"],
            item_revision_id=rev1["revision_id"],
            conditions="AI training cluster >= 1000 GPUs",
            request_id="req-pub-1",
            confirm=True,
            title="UEC Packet Spraying Architecture",
        )
        page_id = pub["id"]
        page_rev = pub["revision_id"]

        assert any(h.doc_key == f"page:{page_id}" for h in rt.pipeline.search_docs("packet spraying", RetrievalFilter(scope="active"), limit=5).hits)

        rt.coordinator.drain_relation_queue(max_works=50)
        r_rel = client.get("/api/v1/library/related", params={"target_type": "knowledge_page", "target_id": page_id})
        assert r_rel.status_code == 200
        rel_ids = {x["id"] for x in r_rel.json().get("related", [])}
        assert page_id not in rel_ids
        assert imp1["id"] not in rel_ids

        ks.rename_title(page_id, "UEC Multipath Spraying Deep Dive")
        assert any(h.doc_key == f"page:{page_id}" for h in rt.pipeline.search_docs("Multipath Spraying Deep Dive", RetrievalFilter(scope="active"), limit=5).hits)

        ks.update_page_topics(page_id, topics=["Interconnect", "AI Fabric"])
        assert any(h.doc_key == f"page:{page_id}" for h in rt.pipeline.search_docs("AI Fabric", RetrievalFilter(scope="active"), limit=5).hits)

        ver = ks.verify_to_l3(page_id, revision_id=page_rev)
        page_rev = ver.get("revision_id") or page_rev
        assert any(h.doc_key == f"page:{page_id}" for h in rt.pipeline.search_docs("Multipath Spraying", RetrievalFilter(scope="active"), limit=5).hits)

        ks.retract(page_id, revision_id=page_rev, reason="Superseded", confirm=True, request_id="req-ret-1")
        assert not any(h.doc_key == f"page:{page_id}" for h in rt.pipeline.search_docs("Multipath Spraying", RetrievalFilter(scope="active"), limit=5).hits)

        rev2 = ws.review_item(imp2["id"], revision_id=imp2["revision_id"], excerpt="adaptive routing and congestion control")
        pub2 = ks.publish(
            item_id=imp2["id"],
            item_revision_id=rev2["revision_id"],
            conditions="Clos fabric",
            request_id="req-pub-2",
            confirm=True,
            title="Spectrum-X Clos Routing",
        )
        p2 = pub2["id"]
        assert any(h.doc_key == f"page:{p2}" for h in rt.pipeline.search_docs("Spectrum-X Clos", RetrievalFilter(scope="active"), limit=5).hits)
        ks.delete_page(p2)
        assert not any(h.doc_key == f"page:{p2}" for h in rt.pipeline.search_docs("Spectrum-X Clos", RetrievalFilter(scope="active"), limit=5).hits)


def test_full_http_e2e_broken_dropin_isolation_and_qa(tmp_path: Path):
    data_dir = tmp_path / "data"
    dropin_dir = data_dir / "plugins" / "search"
    dropin_dir.mkdir(parents=True)
    (dropin_dir / "broken_syntax.py").write_text("def oops(:\n  pass\n", encoding="utf-8")
    (dropin_dir / "broken_runtime.py").write_text("raise RuntimeError('kaboom')\n", encoding="utf-8")
    (dropin_dir / "custom_boost.py").write_text(
        "from mica.search.port import PluginCapabilities\n"
        "class CustomBoostRanker:\n"
        "  capabilities = PluginCapabilities(slot='ranker', name='custom_boost', version='0.1.0', description='Custom Boost')\n"
        "  def __init__(self, **kw): pass\n"
        "  def rank(self, pq, channels, flt, *, limit):\n"
        "    cands = channels.get('ranked') or next(iter(channels.values()), [])\n"
        "    return [c for c in cands if c.score > 0][:limit]\n"
        "  def health_check(self): return {'ok': True}\n"
        "def register(registry):\n"
        "  registry.register('ranker', 'custom_boost', CustomBoostRanker, CustomBoostRanker.capabilities)\n",
        encoding="utf-8",
    )

    app = _make_full_app(data_dir)
    with _local_client(app) as client:
        ws = app.state.workspace
        _seed_active_profile(ws)

        # 1. Broken drop-ins are isolated, valid drop-in loads, and errors do NOT duplicate across repeated GETs
        r1 = client.get("/api/v1/search/plugins")
        assert r1.status_code == 200
        data1 = r1.json()
        assert "custom_boost" in [p["name"] for p in data1["slots"]["ranker"]]
        assert len(data1["discovery_errors"]) == 2

        r2 = client.get("/api/v1/search/plugins")
        assert len(r2.json()["discovery_errors"]) == 2

        # 2. Bad JSON -> 400, unknown plugin -> 422, empty rankers -> 200, hot-swap -> 200
        assert client.put("/api/v1/search/plugins", content="{bad", headers={"Content-Type": "application/json"}).status_code == 400
        assert client.put("/api/v1/search/plugins", json={"lexical": {"name": "no_such_engine"}}).status_code == 422
        assert client.put("/api/v1/search/plugins", json={"rankers": []}).json()["active"]["rankers"] == []
        r_sw = client.put("/api/v1/search/plugins", json={"rankers": [{"name": "custom_boost"}]})
        assert r_sw.status_code == 200
        assert [x["name"] for x in r_sw.json()["active"]["rankers"]] == ["custom_boost"]

        # 3. Related docs & Knowledge QA (regression check for releases.py qa query var)
        i1 = _imp(ws, title="NVLink 5 Switch Architecture in Blackwell", text="NVLink 5 switch trays deliver 1.8 TB/s bidirectional bandwidth per GPU across 72 Blackwell GPUs in an NVL72 rack.")
        i2 = _imp(ws, title="Blackwell NVL72 Rack Topology", text="NVLink 5 switch trays connect 72 Blackwell GPUs with 1.8 TB/s bidirectional bandwidth per GPU in a single NVL72 domain.")
        i3 = _imp(ws, title="Sourdough Bread Starter Guide", text="Fermentation temperature and hydration ratio for artisan sourdough bread baking.")
        get_search_runtime(ws).coordinator.drain_relation_queue(max_works=50)

        r_rel = client.get("/api/v1/library/related", params={"target_type": "item", "target_id": i1["id"]})
        assert r_rel.status_code == 200
        rel_ids = {x["id"] for x in r_rel.json().get("related", [])}
        assert i2["id"] in rel_ids
        assert i3["id"] not in rel_ids

        r_qa = client.post("/api/v1/knowledge/qa", json={"query": "NVLink 5 bidirectional bandwidth"})
        assert r_qa.status_code == 200
        assert r_qa.json().get("citations")


def test_studio_scoped_chunk_retrieves_tail_and_midprocess_unlink_recovers(tmp_path: Path):
    data_dir = tmp_path / "data"
    app = _make_full_app(data_dir)
    with _local_client(app) as client:
        ws = app.state.workspace
        _seed_active_profile(ws)
        rt = get_search_runtime(ws)

        filler = "General background paragraph about cloud computing and software engineering. " * 150
        tail_secret = "\n\n## Thermal Limit\nThe maximum junction temperature for the CPO optical engine is 78.5 degrees Celsius."
        imp = _imp(ws, title="Long Optics Spec", text=filler + tail_secret)
        rt.coordinator.ensure_indexed()

        res = rt.pipeline.search_chunks(
            "CPO optical engine junction temperature",
            RetrievalFilter(doc_keys=(f"item:{imp['id']}",), scope="all"),
            limit=3,
            max_excerpt_chars=1200,
        )
        assert res.hits and "78.5" in "\n".join(h.excerpt for h in res.hits)

        # Item rename & delete sync
        ws.rename_item_title(imp["id"], "Renamed Optics Spec")
        assert any(h.doc_key == f"item:{imp['id']}" for h in rt.pipeline.search_docs("Renamed Optics Spec", RetrievalFilter(scope="active"), limit=5).hits)
        ws.delete_item(imp["id"])
        assert not any(h.doc_key == f"item:{imp['id']}" for h in rt.pipeline.search_docs("Renamed Optics Spec", RetrievalFilter(scope="active"), limit=5).hits)

        # Mid-process search_index.db deletion + reindex recovery
        i2 = _imp(ws, title="Gamma Switch ASIC", text="51.2T Ethernet switch silicon with 512 lanes of 112G SerDes.")
        (data_dir / "search_index.db").unlink()
        r_re = client.post("/api/v1/search/plugins/reindex", json={"full_rebuild": True})
        assert r_re.status_code == 200
        assert any(h.doc_key == f"item:{i2['id']}" for h in rt.pipeline.search_docs("51.2T Ethernet", RetrievalFilter(scope="active"), limit=5).hits)
