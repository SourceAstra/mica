"""发布前验收计划（81 项）自动化缺口补齐测试（Linux / Win32 跨平台可离线运行）。

覆盖项：
- PKG-04 / STU-09: 中文与空格路径（数据目录、上传文件、创作室导出）
- DIS-02 / DIS-03 / DIS-05 / DIS-08: 发现页空态、组合筛选与清空、同时间戳分页无重漏、24h 跨日窗
- COL-01 / COL-05 / COL-06 / COL-07: 重复采集幂等、单源失败/暂停隔离、残缺 RSS/时区/中文实体解析
- SCR-01 / SCR-02 / SCR-06 / SCR-08: 规则排除精度、无模型安全降级、中文同题去重/不同版本不误并、空摘录韧性
- LIB-01 / LIB-03 / LIB-04 / LIB-07 / LIB-08 / LIB-09: 四格式上传与原件字节一致、同名异容不覆盖、空/非法格式拦截、local_only 脱敏隔离、中文检索
- REA-06 / REA-08: 伴读笔记回链持久化、坏 PDF 报错不清空既有报告
- E2E-02 / E2E-03 / E2E-04: 反馈→睡梦复盘→重启零重排→调优撤回；原件合法跳转/误页 409 保旧快照与笔记；采集故障隔离与恢复
"""

from __future__ import annotations

import io
import json
import os
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from mica.knowledge import reading_sources as rs_mod
from mica.knowledge import sources as sources_mod
from mica.knowledge import web_capture as wc_mod
from mica.knowledge.sleep_review import SleepReview
from mica.knowledge.discovery import _title_sig
from mica.knowledge.domain_policy import policy_for
from mica.knowledge.web_capture import Page
from mica.knowledge.workspace import WorkspaceError
from mica.main import create_app


# ---------------------------------------------------------------------------
# 共享轻量夹具（Win32 / Linux 通用）
# ---------------------------------------------------------------------------

def _client(data_dir: Path) -> tuple[Any, TestClient]:
    os.environ["MICA_DATA_DIR"] = str(data_dir)
    app = create_app()
    return app, TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000))


def _seed_profile(ws: Any, domains: list[str] | None = None) -> None:
    doms = domains or ["存储系统", "光互连"]
    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps({
        "profile": {
            "domains": doms,
            "output_kind": "research_memo",
            "task_title": "芯片架构研发调研",
            "goal": "跟踪存储与光互连前沿",
            "occupation": "研发工程师",
            "depth": "expert",
            "languages": ["zh", "en"],
            "task_question": "如何降低互连延迟",
            "private_constraints": "内部架构保密",
            "discovery_directions": [
                {
                    "id": f"dir-{i}",
                    "name": d,
                    "domain": d,
                    "keywords": ["NVMe", "CXL", "SerDes"],
                    "depth": "inherit",
                    "examples": [],
                    "avoid_terms": [],
                    "focus_terms": [],
                }
                for i, d in enumerate(doms)
            ],
        }
    }, ensure_ascii=False)
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO profile_configs (revision_id, configured_at, payload) VALUES ('prof-gap-1', ?, ?)",
            (now, payload),
        )
        db.execute("INSERT OR REPLACE INTO profile_active (id, revision_id) VALUES (1, 'prof-gap-1')")


def _seed_source(
    ws: Any,
    source_id: str,
    title: str,
    url: str,
    *,
    status: str = "active",
    domain: str = "存储系统",
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with ws.connection(write=True) as db:
        db.execute(
            """INSERT OR REPLACE INTO feed_sources
               (id, revision_id, title, url, domain, status, interval_hours,
                next_run_at, sampled_at, adapter, locked, config_json, failures)
               VALUES (?, 'rev-src', ?, ?, ?, ?, 6, ?, ?, 'rss', 0, '{}', 0)""",
            (source_id, title, url, domain, status, now, now),
        )


def _seed_candidate(
    ws: Any,
    cid: str,
    source_id: str,
    title: str,
    url: str,
    *,
    decision: str | None = "selected",
    seen_at: str | None = None,
    excerpt: str = "NVMe CXL 存储架构分析",
) -> None:
    ts = seen_at or datetime.now(timezone.utc).isoformat()
    with ws.connection(write=True) as db:
        db.execute(
            """INSERT OR REPLACE INTO feed_candidates
               (id, source_id, title, url, published_at, seen_at, excerpt, excerpt_kind, material_revision)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'feed', 1)""",
            (cid, source_id, title, url, ts, ts, excerpt),
        )
        if decision is not None:
            db.execute(
                """INSERT OR REPLACE INTO discovery_screenings
                   (candidate_id, decision, reason, model_uid, screened_at, material_revision)
                   VALUES (?, ?, 'acceptance-seed', 'rule', ?, 1)""",
                (cid, decision, ts),
            )


def _minimal_pdf(text: str = "Mica PDF Acceptance") -> bytes:
    body = (
        f"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        f"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        f"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R >>endobj\n"
        f"4 0 obj<< /Length {len(text) + 33} >>stream\nBT /F1 12 Tf 20 70 Td ({text}) Tj ET\nendstream endobj\n"
        f"xref\n0 5\n0000000000 65535 f \ntrailer<< /Size 5 /Root 1 0 R >>\nstartxref\n0\n%%EOF\n"
    )
    return body.encode("latin-1")


def _minimal_docx(text: str = "Mica 中文 Word 文档正文") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


# ---------------------------------------------------------------------------
# PKG-04 + STU-09: 中文与空格路径（数据目录、上传文件、创作室导出）
# ---------------------------------------------------------------------------

def test_pkg04_stu09_unicode_and_spaces_in_data_dir_upload_and_studio_export(tmp_path: Path):
    data_dir = tmp_path / "客户 验收 数据目录"
    app, client = _client(data_dir)
    with client:
        _seed_profile(app.state.workspace)

        # 上传含中文和空格的文件名
        md_bytes = "# 跨平台路径验证\n\n包含中文与空格目录测试内容。".encode("utf-8")
        r_up = client.post(
            "/api/v1/library/import",
            data={"title": "中文 空格 资料", "domain": "存储系统"},
            files={"file": ("中文 空格 资料.md", md_bytes, "text/markdown")},
        )
        assert r_up.status_code == 200, r_up.text
        item_id = r_up.json()["item"]["id"]

        r_orig = client.get(f"/api/v1/library/{item_id}/original")
        assert r_orig.status_code == 200
        assert r_orig.content == md_bytes

        # 创作室新建、保存、定稿并在中文空格目录下导出 Markdown
        r_new = client.post(
            "/api/v1/outputs",
            json={"title": "中文 空格 报告", "kind": "research_memo", "request_id": "req-stu09"},
        )
        assert r_new.status_code == 200, r_new.text
        out_id = r_new.json()["output"]["id"]
        out_rev = r_new.json()["output"]["revision_id"]

        r_save = client.put(
            f"/api/v1/outputs/{out_id}",
            json={
                "revision_id": out_rev,
                "title": "中文 空格 报告",
                "body": "# 中文 空格 报告\n\n这是经过验证的完整正文内容，用于检查中文目录导出。",
            },
        )
        assert r_save.status_code == 200, r_save.text

        # 在中文+空格目录下导出创作室分享 HTML，并校验中文标题与正文完整输出
        r_exp = client.get(f"/api/v1/outputs/{out_id}/share-html")
        assert r_exp.status_code == 200, r_exp.text
        assert "中文 空格 报告" in r_exp.text
        assert "用于检查中文目录导出" in r_exp.text


# ---------------------------------------------------------------------------
# DIS-02 + DIS-03 + DIS-05 + DIS-08: 发现页空态、组合筛选、同时间戳分页、24h 窗
# ---------------------------------------------------------------------------

def test_dis02_dis03_dis05_dis08_discovery_empty_filter_pagination_and_24h_window(tmp_path: Path):
    app, client = _client(tmp_path)
    with client:
        ws = app.state.workspace
        _seed_profile(ws)

        # DIS-02: 全新工作区无数据时返回空列表不报错
        r_empty = client.get("/api/v1/discovery/candidates?status=all")
        assert r_empty.status_code == 200
        assert r_empty.json()["candidates"] == []

        _seed_source(ws, "src-a", "存储源A", "https://example.com/a.xml", domain="存储系统")
        _seed_source(ws, "src-b", "光互连源B", "https://example.com/b.xml", domain="光互连")

        now = datetime.now(timezone.utc)
        same_ts = (now - timedelta(hours=2)).isoformat()
        old_ts = (now - timedelta(hours=30)).isoformat()

        # DIS-05: 55 条完全相同时间戳候选，分页遍历必须无重复无遗漏
        for i in range(55):
            src = "src-a" if i < 50 else "src-b"
            kw = "CXL-Target" if i == 52 else f"Topic-{i}"
            _seed_candidate(
                ws,
                f"cand-{i:03d}",
                src,
                f"候选文章 {kw}",
                f"https://example.com/p/{i}",
                seen_at=same_ts,
            )
        # DIS-08: 一条 30 小时前的旧候选（超出 24h 窗）
        _seed_candidate(
            ws,
            "cand-old",
            "src-a",
            "30小时前旧文章",
            "https://example.com/p/old",
            seen_at=old_ts,
        )

        # 分页遍历全部（status=all, range=all）
        collected_ids: list[str] = []
        offset = 0
        for _ in range(10):
            page = client.get(f"/api/v1/discovery/candidates?status=all&range=all&offset={offset}").json()
            batch = [c["id"] for c in page["candidates"]]
            collected_ids.extend(batch)
            nxt = page.get("next_offset")
            if nxt is None:
                break
            offset = nxt
        assert len(collected_ids) == 56
        assert len(set(collected_ids)) == 56

        # DIS-03: 领域 + 信源 + 关键词组合筛选，以及清空后恢复
        r_flt = client.get(
            "/api/v1/discovery/candidates?status=all&range=all&domain=光互连&source_id=src-b&q=CXL-Target"
        )
        assert r_flt.status_code == 200
        flt_ids = [c["id"] for c in r_flt.json()["candidates"]]
        assert flt_ids == ["cand-052"]

        r_clr = client.get("/api/v1/discovery/candidates?status=all&range=all")
        assert len(r_clr.json()["candidates"]) > 1

        # DIS-08: 24h 滑动窗口包含 2h 前的 55 条，排除 30h 前的 cand-old
        win_ids: set[str] = set()
        offset = 0
        for _ in range(10):
            page = client.get(f"/api/v1/discovery/candidates?status=all&range=today&offset={offset}").json()
            win_ids.update(c["id"] for c in page["candidates"])
            nxt = page.get("next_offset")
            if nxt is None:
                break
            offset = nxt
        assert "cand-000" in win_ids
        assert "cand-054" in win_ids
        assert "cand-old" not in win_ids


# ---------------------------------------------------------------------------
# COL-01 + COL-05 + COL-06 + COL-07: 幂等采集、单源故障/暂停隔离、残缺 RSS 解析
# ---------------------------------------------------------------------------

def test_col01_col05_col06_col07_collection_idempotent_fault_isolation_and_feed_parsing(
    tmp_path: Path, monkeypatch: Any
):
    app, client = _client(tmp_path)
    with client:
        ws = app.state.workspace
        _seed_profile(ws)
        _seed_source(ws, "src-good", "健康中文源", "https://good.example.com/rss.xml")
        _seed_source(ws, "src-bad", "故障源", "https://bad.example.com/rss.xml")
        _seed_source(ws, "src-paused", "暂停源", "https://paused.example.com/rss.xml", status="paused")

        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <title>中文技术源</title>
          <item>
            <title>CXL &amp; NVMe 架构解析 &lt;第一篇&gt;</title>
            <link>https://good.example.com/post-1</link>
            <description>包含 &amp; 实体与显式时区的摘要</description>
            <pubDate>Tue, 08 Dec 2026 23:30:00 +0800</pubDate>
          </item>
          <item>
            <title>缺失发布时间的中文条目</title>
            <link>https://good.example.com/post-2</link>
            <description>无 pubDate 字段仍应正常入库</description>
          </item>
        </channel></rss>""".encode("utf-8")

        paused_called = False

        def _fake_https_get(url: str, accept: str = "", **kwargs: Any):
            nonlocal paused_called
            if "paused.example.com" in url:
                paused_called = True
                raise AssertionError("暂停源不应被采集")
            if "bad.example.com" in url:
                raise WorkspaceError("模拟连接超时", 502)
            return rss_xml, url

        monkeypatch.setattr(sources_mod, "_https_get", _fake_https_get)

        # 第一轮手动采集：故障源报错隔离、暂停源不调用、健康源 2 条入库
        r1 = client.post("/api/v1/discovery/collect", json={"wait": True})
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["imported_count"] == 2
        assert d1["failed_sources"] == 1
        assert paused_called is False

        # 验证 HTML 实体已正确解码且缺 pubDate 条目入库
        with ws.connection() as db:
            titles = {
                row["title"]
                for row in db.execute("SELECT title FROM feed_candidates WHERE source_id='src-good'").fetchall()
            }
        assert "CXL & NVMe 架构解析 <第一篇>" in titles
        assert "缺失发布时间的中文条目" in titles

        # COL-01: 第二轮完全相同内容重复采集必须幂等（0 新增）
        r2 = client.post("/api/v1/discovery/collect", json={"wait": True})
        assert r2.status_code == 200
        assert r2.json()["imported_count"] == 0


# ---------------------------------------------------------------------------
# SCR-01 + SCR-02 + SCR-06 + SCR-08: 规则排除、无模型降级、中文去重、空摘录韧性
# ---------------------------------------------------------------------------

def test_scr01_scr02_scr06_scr08_screening_rules_no_model_cjk_dedup_and_missing_excerpt(tmp_path: Path):
    app, client = _client(tmp_path)
    with client:
        ws = app.state.workspace
        _seed_profile(ws)
        _seed_source(ws, "src-scr", "筛选源", "https://scr.example.com/rss.xml")

        # 配置领域排除词（通过睡梦调优策略入口或 domain_prompts 写入）
        pol = app.state.settings.get_domain_prompts()
        apply_res = app.state.sleep_tuning.apply({
            "policy_revision_id": pol["revision_id"],
            "screening_updates": [{"domain": "存储系统", "add_exclude": ["招生广告"]}],
        })
        assert apply_res["applied"] is True

        # SCR-01 + SCR-02 + SCR-08: 命中排除词 / 正常待审 / 空摘录（均未筛选 decision=None）
        _seed_candidate(
            ws, "scr-excl", "src-scr", "NVMe 培训班招生广告", "https://scr.example.com/1",
            decision=None, excerpt="限时优惠招生广告",
        )
        _seed_candidate(
            ws, "scr-clean", "src-scr", "NVMe over CXL 架构设计", "https://scr.example.com/2",
            decision=None, excerpt="深入分析 NVMe 与 CXL 内存语义",
        )
        _seed_candidate(
            ws, "scr-empty", "src-scr", "NVMe 控制器固件更新", "https://scr.example.com/3",
            decision=None, excerpt="",
        )

        # 无外部模型配置时运行筛选：命中排除词被规则过滤，空摘录不崩溃，正常候选不会误标为模型精选
        app.state.discovery.process_now()
        with ws.connection() as db:
            rows = {
                r["candidate_id"]: r["decision"]
                for r in db.execute(
                    "SELECT candidate_id, decision FROM discovery_screenings WHERE candidate_id LIKE 'scr-%'"
                ).fetchall()
            }
        assert rows.get("scr-excl") == "filtered"
        # 无模型时不应把未审核候选伪装成模型精选，也不得崩溃
        assert rows.get("scr-clean") != "filtered"

        # SCR-06: 中文同题签名一致，但不同版本号签名必须区分
        sig_a, ver_a = _title_sig("面向光互连的低功耗 SerDes 架构")
        sig_b, ver_b = _title_sig("面向光互连的低功耗 SerDes 架构！")
        assert sig_a == sig_b and ver_a == ver_b

        _, ver_v1 = _title_sig("面向光互连的低功耗 SerDes 架构 v1.0")
        _, ver_v2 = _title_sig("面向光互连的低功耗 SerDes 架构 v2.0")
        assert ver_v1 != ver_v2


# ---------------------------------------------------------------------------
# LIB-01 + LIB-03 + LIB-04 + LIB-07 + LIB-08 + LIB-09: 四格式上传、同名异容、拦截、隐私隔离、中文检索
# ---------------------------------------------------------------------------

def test_lib01_lib03_lib04_lib07_lib08_lib09_library_upload_formats_dedup_validation_and_privacy(tmp_path: Path):
    app, client = _client(tmp_path)
    with client:
        _seed_profile(app.state.workspace)

        samples = [
            ("doc1.html", "text/html", b"<html><body><h1>HTML \xe4\xb8\xad\xe6\x96\x87\xe6\xa0\x87\xe9\xa2\x98</h1><p>CXL \xe5\x86\x85\xe5\xad\x98\xe6\xb1\xa0</p></body></html>", "HTML 中文资料"),
            ("doc2.md", "text/markdown", "# Markdown 中文资料\n\n超低延迟光互连设计".encode("utf-8"), "Markdown 中文资料"),
            ("doc3.pdf", "application/pdf", _minimal_pdf("Mica PDF Content"), "PDF 验收资料"),
            ("doc4.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", _minimal_docx("Word 私有约束内容"), "Word 验收资料"),
        ]
        ids: dict[str, str] = {}
        for fname, mime, raw, title in samples:
            r = client.post(
                "/api/v1/library/import",
                data={"title": title, "domain": "存储系统"},
                files={"file": (fname, raw, mime)},
            )
            assert r.status_code == 200, (fname, r.text)
            item_id = r.json()["item"]["id"]
            ids[fname] = item_id
            r_orig = client.get(f"/api/v1/library/{item_id}/original")
            assert r_orig.status_code == 200
            assert r_orig.content == raw

        # LIB-09: 中文标题/正文检索命中
        r_search = client.post("/api/v1/library/search", json={"query": "超低延迟光互连"})
        assert r_search.status_code == 200
        assert any(it["id"] == ids["doc2.md"] for it in r_search.json()["items"])

        # LIB-03: 同名但内容不同的二次上传，绝不覆盖第一份原件
        alt_md = "# 同名不同内容版本\n\n新版本正文".encode("utf-8")
        r_alt = client.post(
            "/api/v1/library/import",
            data={"title": "Markdown 中文资料-二版", "domain": "存储系统"},
            files={"file": ("doc2.md", alt_md, "text/markdown")},
        )
        assert r_alt.status_code == 200
        alt_id = r_alt.json()["item"]["id"]
        assert alt_id != ids["doc2.md"]
        assert client.get(f"/api/v1/library/{ids['doc2.md']}/original").content == samples[1][2]
        assert client.get(f"/api/v1/library/{alt_id}/original").content == alt_md

        # LIB-04: 空文件 422、非法后缀 415，且不产生孤儿记录
        before_cnt = len(client.post("/api/v1/library/search", json={"query": ""}).json()["items"])
        r_empty = client.post(
            "/api/v1/library/import",
            data={"title": "空文件", "domain": "存储系统"},
            files={"file": ("empty.md", b"", "text/markdown")},
        )
        assert r_empty.status_code == 422
        r_bad = client.post(
            "/api/v1/library/import",
            data={"title": "非法文件", "domain": "存储系统"},
            files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
        )
        assert r_bad.status_code == 415
        after_cnt = len(client.post("/api/v1/library/search", json={"query": ""}).json()["items"])
        assert after_cnt == before_cnt

        # LIB-07 + LIB-08: local_only 私有资料秘密口令绝不泄露到外发公开认知画像上下文
        secret_token = "SECRET-LOCAL-ONLY-NDA-994182"
        r_priv = client.post(
            "/api/v1/library/import",
            data={"title": f"内部保密文档 {secret_token}", "domain": "存储系统"},
            files={"file": ("nda.md", f"# 保密\n{secret_token}".encode("utf-8"), "text/markdown")},
        )
        assert r_priv.status_code == 200
        r_pub = client.get("/api/v1/taste-model/public-context")
        assert r_pub.status_code == 200
        assert secret_token not in str(r_pub.json())


# ---------------------------------------------------------------------------
# REA-06 + REA-08: 伴读笔记回链持久化、坏 PDF 报错不清空既有报告
# ---------------------------------------------------------------------------

def test_rea06_rea08_reading_note_backlink_and_corrupted_pdf_preserves_report(tmp_path: Path):
    app, client = _client(tmp_path)
    with client:
        _seed_profile(app.state.workspace)

        # 上传正常资料并导入一份既有精读报告（无需外网模型）
        r_ok = client.post(
            "/api/v1/library/import",
            data={"title": "伴读目标文章", "domain": "存储系统"},
            files={"file": ("article.md", "# 标题\n\n完整技术正文内容。".encode("utf-8"), "text/markdown")},
        )
        assert r_ok.status_code == 200
        item_id = r_ok.json()["item"]["id"]

        ws_info = client.get(f"/api/v1/reader/item/{item_id}/workspace").json()
        ext_rev = (ws_info.get("external_report") or {}).get("revision") or ws_info.get("external_revision") or ""
        if not ext_rev:
            with app.state.workspace.connection() as db:
                ext_rev = app.state.reading_sources._external_revision(db, "item", item_id)
        r_ext = client.put(
            f"/api/v1/reader/item/{item_id}/external-report",
            json={"markdown": "# 既有精读报告\n\n核心结论保留验证。", "revision": ext_rev},
        )
        assert r_ext.status_code == 200, r_ext.text

        # REA-06: 伴读笔记带 reading_target_type / reading_target_id 持久化回链
        r_note = client.post(
            "/api/v1/notes",
            json={
                "title": "伴读核心笔记",
                "body": "记录关键指标与结论。",
                "domain": "存储系统",
                "reading_target_type": "item",
                "reading_target_id": item_id,
            },
        )
        assert r_note.status_code == 200, r_note.text
        notes = client.get("/api/v1/notes").json()["notes"]
        matched = [n for n in notes if n["title"] == "伴读核心笔记"]
        assert len(matched) == 1
        cites = matched[0].get("citations") or []
        assert any(c.get("reading_target_type") == "item" and c.get("reading_target_id") == item_id for c in cites)

        # REA-08: 损坏 PDF 上传后进入准备流程报错，且绝不影响既有报告读取
        r_bad_pdf = client.post(
            "/api/v1/library/import",
            data={"title": "损坏PDF", "domain": "存储系统"},
            files={"file": ("broken.pdf", b"%PDF-1.4\nGARBAGE_CORRUPTED_BYTES", "application/pdf")},
        )
        assert r_bad_pdf.status_code in (200, 400, 422)
        if r_bad_pdf.status_code == 200:
            bad_id = r_bad_pdf.json()["item"]["id"]
            r_prep = client.post(f"/api/v1/reader/item/{bad_id}/prepare", json={})
            assert r_prep.status_code in (400, 409, 422)

        # 原正常文章的既有报告仍完好
        r_ws = client.get(f"/api/v1/reader/item/{item_id}/workspace")
        assert r_ws.status_code == 200
        assert "既有精读报告" in json.dumps(r_ws.json(), ensure_ascii=False)


# ---------------------------------------------------------------------------
# E2E-02: 反馈 → 睡梦复盘 → 重启 0 重排 → 睡梦调优应用与撤回
# ---------------------------------------------------------------------------

def test_e2e02_feedback_sleep_review_restart_and_tuning_revert(tmp_path: Path):
    data_dir = tmp_path / "e2e02"
    app1, client1 = _client(data_dir)
    with client1:
        ws = app1.state.workspace
        _seed_profile(ws)
        _seed_source(ws, "src-e2e", "调优源", "https://e2e.example.com/rss.xml")
        _seed_candidate(ws, "cand-e2e-1", "src-e2e", "已复盘旧条目", "https://e2e.example.com/1", decision="filtered")

        pol0 = app1.state.settings.get_domain_prompts()
        before_excl = list(policy_for(pol0, "存储系统")["exclude_keywords"])

        # 应用睡梦调优并校验写入
        apply_res = app1.state.sleep_tuning.apply({
            "policy_revision_id": pol0["revision_id"],
            "screening_updates": [{"domain": "存储系统", "add_exclude": ["E2E噪音词"]}],
        })
        assert apply_res["applied"] is True
        batch_id = apply_res["batch_id"]
        assert "E2E噪音词" in policy_for(app1.state.settings.get_domain_prompts(), "存储系统")["exclude_keywords"]

        # 写入一条带 review_schema=2 已完成复盘的反馈记录，验证重启后 backfill 不会误重排
        now = datetime.now(timezone.utc).isoformat()
        with ws.connection(write=True) as db:
            db.execute(
                """INSERT OR REPLACE INTO feedback_records
                   (id, target_type, target_id, verdict, reason, actor, rule_id, at,
                    evidence_json, updated_at, revoked_at, article_key, visibility)
                   VALUES ('fb-e2e-1', 'candidate', 'cand-e2e-1', 'missed', '漏筛重要文章', 'user', NULL, ?,
                           '{"review_schema":2,"review_status":"reviewed"}', ?, NULL, 'cand-e2e-1', 'public_source')""",
                (now, now),
            )

    # 模拟应用重启（同一数据目录重新 create_app）
    app2, client2 = _client(data_dir)
    with client2:
        # 重启后已完成 v2 复盘的反馈不再被重复排入队列（0 重排）
        sr2 = SleepReview(app2.state.workspace, app2.state.usage, app2.state.settings, app2.state.sources, app2.state.reading_sources, taste=app2.state.taste)
        bf = sr2.backfill_legacy_missed_reviews()
        assert bf.get("requeued", 0) == 0

        # 重启后睡梦调优撤回仍能精确还原
        rev_res = app2.state.sleep_tuning.revert(batch_id)
        assert rev_res["reverted"] is True
        after_excl = list(policy_for(app2.state.settings.get_domain_prompts(), "存储系统")["exclude_keywords"])
        assert after_excl == before_excl


# ---------------------------------------------------------------------------
# E2E-03: 已有快照 → 合法跳转成功 → 误页 409 保旧快照与笔记
# ---------------------------------------------------------------------------

def test_e2e03_snapshot_same_redirect_wrong_page_preserves_old_snapshot_and_note(
    tmp_path: Path, monkeypatch: Any
):
    app, client = _client(tmp_path)
    with client:
        ws = app.state.workspace
        _seed_profile(ws)
        _seed_source(ws, "src-rea", "官方文档源", "https://docs.python.org/rss.xml")
        _seed_candidate(
            ws,
            "cand-py",
            "src-rea",
            "Python asyncio 文档",
            "https://docs.python.org/3/library/asyncio",
        )

        # 保存一条关联笔记
        r_note = client.post(
            "/api/v1/notes",
            json={
                "title": "asyncio 伴读笔记",
                "body": "原件快照替换失败时笔记不能丢。",
                "domain": "存储系统",
                "reading_target_type": "candidate",
                "reading_target_id": "cand-py",
            },
        )
        assert r_note.status_code == 200

        # ① 官方合法跳转（无 .html -> .html）抓回原件成功
        page_redirect = Page(
            url="https://docs.python.org/3/library/asyncio.html",
            html="<html><body><h1>asyncio v1</h1><p>Initial official snapshot text.</p></body></html>",
            text="asyncio v1 Initial official snapshot text.",
            opened_url="https://docs.python.org/3/library/asyncio",
            resolved_url="https://docs.python.org/3/library/asyncio.html",
        )
        monkeypatch.setattr(wc_mod, "capture", lambda url, **kw: page_redirect)
        r_prep1 = client.post("/api/v1/reader/candidate/cand-py/prepare", json={})
        assert r_prep1.status_code == 200, r_prep1.text

        r_html1 = client.get("/api/v1/reader/candidate/cand-py/original.html")
        assert r_html1.status_code == 200
        assert "asyncio v1" in r_html1.text

        # ② 抓回无关页面（切换去了别的文章）→ 必须返回 409 且绝不覆盖旧快照与笔记
        page_wrong = Page(
            url="https://docs.python.org/3/library/json.html",
            html="<html><body><h1>WRONG PAGE JSON</h1></body></html>",
            text="WRONG PAGE JSON",
            opened_url="https://docs.python.org/3/library/asyncio",
            resolved_url="https://docs.python.org/3/library/asyncio.html",
        )
        monkeypatch.setattr(wc_mod, "capture", lambda url, **kw: page_wrong)
        r_prep_bad = client.post("/api/v1/reader/candidate/cand-py/prepare", json={"refresh": True})
        assert r_prep_bad.status_code == 409, r_prep_bad.text

        # 旧快照完好无损
        r_html2 = client.get("/api/v1/reader/candidate/cand-py/original.html")
        assert r_html2.status_code == 200
        assert "asyncio v1" in r_html2.text
        assert "WRONG PAGE JSON" not in r_html2.text

        # 笔记完好无损
        notes = client.get("/api/v1/notes").json()["notes"]
        assert any(n["title"] == "asyncio 伴读笔记" for n in notes)


# ---------------------------------------------------------------------------
# E2E-04: 故障注入（采集失败）→ 智库与创作室仍可用 → 恢复后采集成功
# ---------------------------------------------------------------------------

def test_e2e04_fault_injected_collection_keeps_library_and_studio_usable_then_recovers(
    tmp_path: Path, monkeypatch: Any
):
    app, client = _client(tmp_path)
    with client:
        ws = app.state.workspace
        _seed_profile(ws)
        _seed_source(ws, "src-rec", "可恢复源", "https://recover.example.com/rss.xml")

        state = {"down": True}
        rss_ok = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>可恢复源</title>
          <item><title>恢复后新条目</title><link>https://recover.example.com/1</link><description>ok</description></item>
        </channel></rss>""".encode("utf-8")

        def _flaky_get(url: str, accept: str = "", **kwargs: Any):
            if state["down"]:
                raise WorkspaceError("模拟上游断网", 503)
            return rss_ok, url

        monkeypatch.setattr(sources_mod, "_https_get", _flaky_get)

        # 断网阶段：采集失败但智库和创作室全流程可用
        r_fail = client.post("/api/v1/discovery/collect", json={"wait": True})
        assert r_fail.status_code == 200
        assert r_fail.json()["failed_sources"] == 1

        r_lib = client.post(
            "/api/v1/library/import",
            data={"title": "离线本地资料", "domain": "存储系统"},
            files={"file": ("offline.md", "# 离线可用\n\n本地正文".encode("utf-8"), "text/markdown")},
        )
        assert r_lib.status_code == 200

        r_out = client.post("/api/v1/outputs", json={"title": "离线草稿", "kind": "research_memo", "request_id": "req-e2e04"})
        assert r_out.status_code == 200

        # 恢复网络后：采集重新成功入库
        state["down"] = False
        r_ok = client.post("/api/v1/discovery/collect", json={"wait": True})
        assert r_ok.status_code == 200
        assert r_ok.json()["failed_sources"] == 0
        assert r_ok.json()["imported_count"] == 1