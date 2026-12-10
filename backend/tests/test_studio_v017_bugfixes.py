"""v0.1.7 创作工坊 5 个实测 Bug 回归测试。"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

import asyncio
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from mica.api.studio import import_draft
from mica.knowledge.gate import VerificationGate
from mica.knowledge.settings import SettingsStore
from mica.knowledge.studio import StudioStore
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)

TASK_PROFILE: dict[str, Any] = {
    "revision_id": "profile-rev-1",
    "profile": {
        "task_title": "技术写作",
        "goal": "成稿",
        "occupation": "工程师",
        "domains": ["存储系统"],
        "depth": "practical",
        "languages": ["zh"],
        "task_question": "Tigon 与 Rust 实测",
        "private_constraints": "",
    },
}


def _studio(tmp_path: Path) -> tuple[WorkspaceStore, SettingsStore, StudioStore]:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    gate = VerificationGate(ws)
    gate.open()
    usage = UsageStore(ws)
    usage.open()
    settings = SettingsStore(ws)
    settings.open()
    studio = StudioStore(ws, gate, usage, settings=settings)
    studio.open()
    return ws, settings, studio


def _make_draft(ws: WorkspaceStore, body: str, *, author_mode: str = "manual") -> dict[str, Any]:
    doc = ws.create_output(
        kind="research_memo",
        title="Tigon 论文实测笔记",
        source_id=None,
        request_id=f"req-{hashlib.sha256(body.encode()).hexdigest()[:12]}",
        task_profile=TASK_PROFILE,
        generated_body=body,
        author_mode=author_mode,
    )
    return ws.get_output(doc["output"]["id"])["output"]


# ---- Bug 1: 定稿配图冻结、禁删保护与导出缺图校验 ----

def test_bug1_finalized_figure_frozen_protected_and_export_checks_missing(tmp_path: Path) -> None:
    ws, _settings, studio = _studio(tmp_path)
    out = _make_draft(ws, "## 初始正文\n\n准备插图。\n")
    oid = out["id"]

    fig = ws.save_figure(oid, filename="tigon_cover.png", data=PNG_1X1)
    fig_name = fig["name"]
    fig_path = fig["path"]

    updated = ws.update_output(
        oid,
        revision_id=out["revision_id"],
        title=out["title"],
        body=f"## 摘要\n\n![Tigon 首页]({fig_path})\n\n正文引用该配图。\n",
    )
    rev = updated["output"]["revision_id"]

    audit = studio.audit(oid, revision_id=rev, mode="human", verdict="pass")
    release = studio.finalize(oid, revision_id=rev, audit_id=audit["id"], confirm=True)

    # 1) 在工坊删除已被定稿引用的配图 -> 必须 409 拦截
    with pytest.raises(WorkspaceError) as exc_del:
        ws.delete_figure(oid, fig_name)
    assert exc_del.value.status == 409

    # 3) 正常未缺图时导出成功
    md_bytes, media_type, _ = studio.export(oid, release["id"], format="markdown")
    assert media_type == "text/markdown"
    assert fig_path in md_bytes.decode("utf-8")

    # 4) 若底层文件被外部意外移除，export() 也必须检测缺图并 409 阻断，绝不能返回 200
    ws.get_figure_path(oid, fig_name).unlink()
    with pytest.raises(WorkspaceError) as exc_exp:
        studio.export(oid, release["id"], format="markdown")
    assert exc_exp.value.status == 409
    assert "本地插图缺失" in str(exc_exp.value)


# ---- Bug 2: 旧窗口导入 Markdown 必须校验 revision_id 并返回 409 ----

def test_bug2_import_draft_optimistic_concurrency(tmp_path: Path) -> None:
    ws, _settings, _studio_store = _studio(tmp_path)

    async def _ws_err(_req, exc: WorkspaceError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    app = Starlette(
        routes=[Route("/api/v1/outputs/{output_id}/import-draft", import_draft, methods=["POST"])],
        exception_handlers={WorkspaceError: _ws_err},
    )
    app.state.workspace = ws
    app.state.upload_slot = asyncio.Semaphore(4)
    with TestClient(app) as client:
        out = _make_draft(ws, "## v1\n\n初始内容。\n")
        oid = out["id"]
        stale_rev = out["revision_id"]

        # 新窗口先保存为 v2
        v2 = ws.update_output(
            oid,
            revision_id=stale_rev,
            title=out["title"],
            body="## v2\n\n新窗口已保存的重要修改。\n",
        )
        fresh_rev = v2["output"]["revision_id"]

        # 不带 revision_id -> 422
        resp_missing = client.post(
            f"/api/v1/outputs/{oid}/import-draft",
            files={"file": ("draft.md", b"# old\n", "text/markdown")},
        )
        assert resp_missing.status_code == 422

        # 旧窗口携带 stale_rev 导入 -> 必须 409 冲突，不能覆盖 v2
        resp_stale = client.post(
            f"/api/v1/outputs/{oid}/import-draft",
            data={"revision_id": stale_rev},
            files={"file": ("old.md", b"## stale import\n", "text/markdown")},
        )
        assert resp_stale.status_code == 409
        assert ws.get_output(oid)["body"] == "## v2\n\n新窗口已保存的重要修改。\n"

        # 刷新后携带 fresh_rev 导入 -> 200 成功
        resp_ok = client.post(
            f"/api/v1/outputs/{oid}/import-draft",
            data={"revision_id": fresh_rev},
            files={"file": ("new.md", "## v3\n\n刷新后导入成功。\n".encode("utf-8"), "text/markdown")},
        )
        assert resp_ok.status_code == 200
        assert "刷新后导入成功" in ws.get_output(oid)["body"]


# ---- Bug 3: 三个渠道 HTML 预览正确渲染 Markdown 链接与表格 ----

def test_bug3_channel_html_previews_render_links_and_tables(tmp_path: Path) -> None:
    ws, _settings, studio = _studio(tmp_path)
    md_body = (
        "## 性能对比\n\n"
        "参考 [Rust 1.99.1 发布说明](https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/) 与 **Tigon** 实测。\n\n"
        "| 方案 | 吞吐提升 | 备注 |\n"
        "| --- | --- | --- |\n"
        "| CXL | 2.5x | 低延迟 |\n"
        "| RDMA | 18.5x | 跨节点 |\n\n"
        "![不安全链接](javascript:alert)\n"
    )
    out = _make_draft(ws, md_body)
    oid, rev = out["id"], out["revision_id"]
    audit = studio.audit(oid, revision_id=rev, mode="human", verdict="pass")
    release = studio.finalize(oid, revision_id=rev, audit_id=audit["id"], confirm=True)

    for ch in ("wechat_official_account", "markdown_blog", "weibo"):
        variant = studio.create_variant(output_id=oid, release_id=release["id"], channel=ch)
        rendered = studio.render_variant_html(variant["id"])
        safe_html = rendered["safe_html"]
        assert '<a href="https://blog.rust-lang.org/2026/10/15/Rust-1.99.1/"' in safe_html
        assert "[Rust 1.99.1 发布说明](" not in safe_html
        assert "<table" in safe_html
        assert "<th" in safe_html and "<td" in safe_html
        assert "| 方案 | 吞吐提升 |" not in safe_html
        assert "<strong>Tigon</strong>" in safe_html
        assert "<img" not in safe_html
        assert "javascript:alert" not in safe_html


# ---- Bug 4: 已授权渠道稿重跑预检保留 approved，实质变化才降级 ----

def test_bug4_preflight_preserves_approval_unless_substantive_change(tmp_path: Path) -> None:
    ws, settings, studio = _studio(tmp_path)
    out = _make_draft(ws, "## 渠道正文\n\n可公开发布的技术总结。\n")
    oid, rev = out["id"], out["revision_id"]
    audit = studio.audit(oid, revision_id=rev, mode="human", verdict="pass")
    release = studio.finalize(oid, revision_id=rev, audit_id=audit["id"], confirm=True)

    # 1) Markdown 博客：预检 -> 授权 -> 再次预检（内容未变）应保持 approved
    v_blog = studio.create_variant(output_id=oid, release_id=release["id"], channel="markdown_blog")
    v_blog = studio.preflight_variant(v_blog["id"])
    assert v_blog["status"] == "preflight_passed"
    v_blog = studio.approve_variant(v_blog["id"], account_label="个人技术博客", confirm=True)
    assert v_blog["status"] == "approved"
    v_blog_recheck = studio.preflight_variant(v_blog["id"])
    assert v_blog_recheck["status"] == "approved"
    assert v_blog_recheck["approval"]["account_label"] == "个人技术博客"

    # 若正文发生实质变化，重检后应要求重新授权（降回 preflight_passed）
    with ws.connection(write=True) as db:
        db.execute(
            "UPDATE channel_variants SET body=? WHERE id=?",
            ("## 渠道正文\n\n新增了一段重要结论。\n", v_blog["id"]),
        )
    v_blog_changed = studio.preflight_variant(v_blog["id"])
    assert v_blog_changed["status"] == "preflight_passed"

    # 2) 微信公众号：账号未变保持 approved，切换 AppID 后降级为 preflight_passed
    settings.update_wechat_mp({"app_id": "wx_account_A", "app_secret": "secret_A"})
    v_wx = studio.create_variant(output_id=oid, release_id=release["id"], channel="wechat_official_account")
    v_wx = studio.preflight_variant(v_wx["id"])
    v_wx = studio.approve_variant(v_wx["id"], account_label="主公众号", confirm=True)
    assert v_wx["status"] == "approved"
    assert studio.preflight_variant(v_wx["id"])["status"] == "approved"

    settings.update_wechat_mp({"app_id": "wx_account_B", "app_secret": "secret_B"})
    assert studio.preflight_variant(v_wx["id"])["status"] == "preflight_passed"


# ---- Bug 5: 重审追加新审计记录，不改写定稿引用 + 兼容旧库 UNIQUE 迁移 ----

def test_bug5_reaudit_appends_immutable_record(tmp_path: Path) -> None:
    ws, _settings, studio = _studio(tmp_path)

    out = _make_draft(ws, "## 结论\n\n首轮通过后定稿，再重审为需修改。\n")
    oid, rev = out["id"], out["revision_id"]

    a1 = studio.audit(oid, revision_id=rev, mode="human", verdict="pass", note="首轮通过")
    rel = studio.finalize(oid, revision_id=rev, audit_id=a1["id"], confirm=True)
    assert rel["audit_id"] == a1["id"]

    # 同一修订重审为 revise
    a2 = studio.audit(oid, revision_id=rev, mode="human", verdict="revise", note="二轮要求修改")
    assert a2["id"] != a1["id"]
    assert a2["status"] == "revise"

    # 定稿引用的审计记录必须依然是首轮 pass，未被改写
    bound = studio.get_audit_by_id(rel["audit_id"])
    assert bound is not None
    assert bound["id"] == a1["id"]
    assert bound["status"] == "pass"
    assert bound["summary"] == "首轮通过"

    # 当前最新审计返回二轮 revise
    latest = studio.get_audit(oid)
    assert latest is not None
    assert latest["id"] == a2["id"]
    assert latest["status"] == "revise"
