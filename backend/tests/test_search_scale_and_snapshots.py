"""10W 规模检索防饿死、伴读报告双语关联索引、网页快照保结构与精读扩窗回归测试。"""

from __future__ import annotations

import json
from pathlib import Path

from mica.knowledge.reading_reports import PROCESSOR_VERSION, ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge.source_excerpt import extract_article_markdown
from mica.knowledge.workspace import WorkspaceStore
from mica.search.pipeline import get_search_runtime
from mica.search.port import IndexDocument, RetrievalFilter
from mica.search.primitives import chunk_document


def test_html_snapshot_preserves_headings_tables_and_handles_singlefile_svg() -> None:
    huge_svg = "<svg>" + "<path d='M0 0 L10 10'/>" * 3000 + "</svg>"
    huge_css = "<style>" + ".a{color:red;}" * 2000 + "</style>"
    raw_html = f"""
    <html>
      <head><title>CPO 评测</title>{huge_css}</head>
      <body>
        <nav>首页 | 登录</nav>
        <article class="article-content">
          <h1>共封装光学 CPO 评测</h1>
          {huge_svg}
          <p>在 1.6T 速率下，铜缆传输损耗显著上升。</p>
          <h2>功耗对照表</h2>
          <table>
            <tr><th>方案</th><th>功耗</th></tr>
            <tr><td>CPO 共封装</td><td>9W</td></tr>
          </table>
        </article>
        <footer>Copyright 2026</footer>
      </body>
    </html>
    """
    md = extract_article_markdown(raw_html)
    assert "# 共封装光学 CPO 评测" in md
    assert "## 功耗对照表" in md
    assert "| 方案 | 功耗 |" in md and "| --- | --- |" in md and "| CPO 共封装 | 9W |" in md
    assert "Copyright 2026" not in md
    chunks = chunk_document(md, title="CPO 评测")
    assert any("功耗对照表" in c.section_path for c in chunks)


def test_chunking_fixes_abbreviations_overlap_and_table_header(tmp_path: Path) -> None:
    pdf_para = (
        "As shown in Fig. 1 and Table 2, e.g. 448G PAM4 link\n"
        "achieves 3.14 pJ/bit (Smith et al. 2025). "
    ) * 14
    chunks = chunk_document(pdf_para, target_chars=300, overlap_chars=80)
    assert len(chunks) >= 2
    assert all(not pdf_para[c.char_start : c.char_end].endswith(("Fig.", "e.g.", "et al.")) for c in chunks)

    short_paras = "## Analysis\n\n" + "\n\n".join(
        f"第 {i} 段结论：硅光引擎降低延迟 {i * 3}%，链路误码率稳定。" + ("补充数据说明。" * 8)
        for i in range(1, 13)
    )
    p_chunks = chunk_document(short_paras, target_chars=320, overlap_chars=90)
    assert len(p_chunks) >= 3
    assert any(p_chunks[i + 1].char_start < p_chunks[i].char_end for i in range(len(p_chunks) - 1))

    # 超长表格命中续行时自动补回表头两行
    ws = WorkspaceStore(tmp_path / "ws_tbl")
    ws.open()
    rows = ["| ChipModel | Bandwidth | PowerW | Notes |", "| --- | --- | --- | --- |"]
    rows += [f"| ASIC-{i:03d} | 51.2Tbps | {300 + i}W | UltraRareMarker{i:03d} row |" for i in range(60)]
    tbl_md = "## Benchmark\n\n" + "\n".join(rows)
    ws.import_item(filename="bench.md", title="ASIC Benchmark", domain="交换芯片", media_type="text/markdown", data=tbl_md.encode(), text=tbl_md)
    res = get_search_runtime(ws).pipeline.search_chunks("UltraRareMarker055", RetrievalFilter(), limit=3, max_excerpt_chars=2200)
    assert res.hits and "| ChipModel | Bandwidth | PowerW | Notes |" in res.hits[0].excerpt


def test_small_domain_no_starvation_neighbor_expand_and_watermark(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path / "ws")
    ws.open()
    rt = get_search_runtime(ws)

    entries = []
    for i in range(250):
        doc = IndexDocument(
            doc_key=f"item:big_{i}", work_key=f"big_{i}", source_type="item", source_id=f"big_{i}",
            revision_id="r1", title=f"大模型推理功耗功耗分析 {i}",
            text=f"大模型推理功耗功耗功耗控制第 {i} 篇。", summary="GPU 功耗", domains=("AI通用",),
        )
        chunks = rt.processor.chunk(doc)
        entries.append({
            "doc": doc, "chunks": chunks, "concepts": rt.processor.extract_concepts(doc),
            "title_tokens": rt.processor.tokenize(doc.title), "headings_tokens": "",
            "summary_tokens": rt.processor.tokenize(doc.summary), "concepts_tokens": rt.processor.tokenize("AI通用"),
        })
    long_sec = (
        "## 热设计\n\n"
        + ("前置背景：800G 硅光收发器在交换机面板面临散热约束。" * 8) + "\n\n"
        + ("核心实测：CPO 引擎在 40C 下单端口功耗仅 8.5W。" * 6) + "\n\n"
        + ("后续验证：连续拷机 1000 小时光功率漂移小于 0.2dB。" * 8)
    )
    ws.import_item(filename="cpo.md", title="硅光引擎热设计实测", domain="光互联", media_type="text/markdown", data=long_sec.encode(), text=long_sec)
    rt.lexical.upsert_docs_batch(entries)

    flt = RetrievalFilter(domains=("光互联",))
    # 小域文档搜索（即使词仅在正文深处）与分段搜索均不饿死
    assert rt.pipeline.search_docs("功耗", flt, limit=10).hits
    cres = rt.pipeline.search_chunks("功耗", flt, limit=5, max_excerpt_chars=2200)
    assert cres.hits and "8.5W" in cres.hits[0].excerpt
    assert ("前置背景" in cres.hits[0].excerpt) or ("连续拷机 1000 小时" in cres.hits[0].excerpt)
    # 混合查询中含未入库口语词仍可命中
    assert rt.pipeline.search_chunks("随便聊聊 硅光引擎 功耗", flt, limit=5).hits
    # 纯 SQLite 水位线跳过重复全表扫描
    rt.coordinator.ensure_indexed(sync_relations=False)
    assert rt.coordinator._synced_watermark is not None
    assert rt.coordinator.ensure_indexed(sync_relations=False)["indexed"] == 0


def test_english_pdf_searchable_in_chinese_via_linked_reading_report(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path / "ws_pdf")
    ws.open()
    ReadingSources(ws).open()
    ReadingReports(ws, settings=None).open()

    item = ws.import_item(
        filename="cpo_paper.pdf",
        title="Co-Packaged Optics for High-Radix AI Clusters",
        domain="光互联",
        media_type="application/pdf",
        data=b"%PDF-1.4\nfake",
        text="Co-Packaged Optics cuts copper insertion loss at 224G SerDes links.",
    )
    item_id = item["id"]
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO reading_source_revisions(id,source_hash,text_hash,url,title,coverage,created_at) VALUES (?,?,?,?,?,?,?)",
            ("src-1", item["source_sha256"], "th-1", "", item["title"], "full_text", "2026-12-13T00:00:00Z"),
        )
        db.execute(
            "INSERT INTO reading_item_sources(item_id,item_source_hash,source_id) VALUES (?,?,?)",
            (item_id, item["source_sha256"], "src-1"),
        )
        report_payload = {
            "id": "rep-v1",
            "markdown": "# 共封装光学架构精读\n\n## 核心机制\n\n论文展示了共封装光学如何大幅降低 224G 铜缆插损与整机功耗。",
            "concepts": ["共封装光学", "铜缆插损", "224G"],
        }
        db.execute(
            "INSERT INTO reading_reports(id,source_id,language,processor_version,status,lease_token,lease_until,report_json,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ("rr-1", "src-1", "zh-CN", PROCESSOR_VERSION, "ready", "tok", 0.0, json.dumps(report_payload, ensure_ascii=False), "2026-12-13T00:01:00Z"),
        )

    rt = get_search_runtime(ws)
    rt.coordinator.ensure_indexed(sync_relations=False)

    # 中文搜英文 PDF：搜索框（search_docs）与伴读对话（search_chunks）均精准命中并关联回同一原文 item_id
    doc_res = rt.pipeline.search_docs("共封装光学 铜缆插损", RetrievalFilter(), limit=5)
    assert len(doc_res.hits) == 1
    assert doc_res.hits[0].work_key == item_id
    assert doc_res.hits[0].meta["source_item_id"] == item_id

    chunk_res = rt.pipeline.search_chunks("共封装光学 铜缆插损", RetrievalFilter(), limit=5)
    assert chunk_res.hits
    assert chunk_res.hits[0].work_key == item_id
    assert chunk_res.hits[0].source_id == item_id
    assert "共封装光学" in chunk_res.hits[0].excerpt


def test_end_to_end_article_and_reading_report_lifecycle(tmp_path: Path):
    """完整端到端验证：入库时无伴读 -> 后续生成内置伴读 -> 编辑内置伴读 -> 外部伴读导入/编辑/删除 -> 发布知识页去重。"""
    from mica.knowledge.releases import KnowledgeStore
    from mica.knowledge.reading_reports import ReadingReports, PROCESSOR_VERSION
    from mica.knowledge.reading_sources import ReadingSources

    ws = WorkspaceStore(tmp_path / "data")
    ws.open()
    ks = KnowledgeStore(ws)
    ks.open()
    rs = ReadingSources(ws)
    rs.open()
    rr = ReadingReports(ws, settings=None)
    rr.open()
    rt = get_search_runtime(ws)

    # 1. 直接上传英文 PDF（此时没有任何伴读，也没有发布到 knowledge_pages）
    pdf_item = ws.import_item(
        data=b"%PDF-1.4\n%Co-Packaged Optics paper bytes",
        text="Co-Packaged Optics reduces SerDes equalization power for 51.2T switch ASICs.",
        filename="cpo_51t.pdf",
        media_type="application/pdf",
        title="Co-Packaged Optics for 51.2T Switch",
        domain="Optical",
    )
    pdf_id = pdf_item["id"]
    # 入库瞬间已进搜索索引（英文命中），但中文伴读未生成故不命中
    assert any(h.work_key == pdf_id for h in rt.pipeline.search_docs("Co-Packaged Optics", RetrievalFilter(), limit=5).hits)
    assert not any(h.work_key == pdf_id for h in rt.pipeline.search_docs("共封装光学", RetrievalFilter(), limit=5).hits)

    # 2. 事后打开文章生成内置 AI 伴读（注意：直接入库的文章没有 reading_item_sources 记录，走 reading_source_revisions 绑定）
    src_obj = rs.item_source("item", pdf_id, register=True)
    rep_v1 = {"id": "rep-v1", "markdown": "# 共封装光学精读\n\n本文分析 51.2T 交换芯片采用共封装光学降低 SerDes 均衡功耗。"}
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO reading_reports VALUES(?,?,?,?,?,?,?,?,?)",
            ("row-v1", src_obj.id, "zh", PROCESSOR_VERSION, "ready", "", 0, json.dumps(rep_v1, ensure_ascii=False), "2026-12-13T01:00:00Z"),
        )
    rr._sync_search_for_source(src_obj.id)
    hits_zh = rt.pipeline.search_docs("共封装光学", RetrievalFilter(), limit=5).hits
    assert len([h for h in hits_zh if h.work_key == pdf_id]) == 1

    # 3. 事后编辑内置伴读（写入 edited_markdown 并更换 report.id）
    rs.edit_report(
        "item", pdf_id, kind="internal", revision=src_obj.id, version="rep-v1",
        markdown="# 共封装光学精读（修订版）\n\n补充结论：硅光引擎在液冷机柜下的热漂移补偿是关键。",
    )
    assert any(h.work_key == pdf_id for h in rt.pipeline.search_docs("热漂移补偿", RetrievalFilter(), limit=5).hits)

    # 4. 另一篇英文网页快照：无内置伴读，通过外部伴读导入 -> 编辑 -> 删除
    web_item = ws.import_item(
        data=b"<html><body><h1>KV Cache Eviction</h1><p>H2O heavy-hitter oracle.</p></body></html>",
        text="# KV Cache Eviction\n\nH2O heavy-hitter oracle for long context inference.",
        filename="kv_eviction.html",
        media_type="text/html",
        title="KV Cache Eviction",
        domain="LLM",
    )
    web_id = web_item["id"]
    ext_info = rs.external_report("item", web_id)
    ext_rev = ext_info["external_revision"]
    saved = rs.save_external_report(
        "item", web_id, revision=ext_rev,
        markdown="# 显存驱逐算法伴读\n\n通过保留高频注意力词元缓解长上下文显存瓶颈。",
    )
    assert any(h.work_key == web_id for h in rt.pipeline.search_docs("显存驱逐", RetrievalFilter(), limit=5).hits)

    rs.edit_report(
        "item", web_id, kind="external", revision=ext_rev, version=saved["external_report"]["updated_at"],
        markdown="# 显存驱逐算法伴读\n\n更新补充：对比了滑窗淘汰与注意力稀疏剪枝。",
    )
    assert any(h.work_key == web_id for h in rt.pipeline.search_docs("注意力稀疏剪枝", RetrievalFilter(), limit=5).hits)

    rs.save_external_report("item", web_id, revision=ext_rev, markdown=None)
    assert not any(h.work_key == web_id for h in rt.pipeline.search_docs("注意力稀疏剪枝", RetrievalFilter(), limit=5).hits)

    # 5. 将 PDF 正式发布为知识页（knowledge_pages）：page/item/report 三者共享同一 work_key，搜索去重只出 1 条
    rev = ws.review_item(pdf_id, revision_id=pdf_item["revision_id"], excerpt="Co-Packaged Optics reduces SerDes equalization power")
    ks.publish(
        item_id=pdf_id, item_revision_id=rev["revision_id"],
        conditions="51.2T switch cluster", request_id="req-pub-cpo", confirm=True,
        title="CPO Architecture Note",
    )
    rt.coordinator.ensure_indexed()
    pub_zh = [h for h in rt.pipeline.search_docs("热漂移补偿", RetrievalFilter(), limit=10).hits if h.work_key == pdf_id]
    pub_en = [h for h in rt.pipeline.search_docs("Co-Packaged Optics", RetrievalFilter(), limit=10).hits if h.work_key == pdf_id]
    assert len(pub_zh) == 1 and len(pub_en) == 1
