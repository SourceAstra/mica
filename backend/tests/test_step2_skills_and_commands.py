"""Step 2 综合验证：声明式 SKILL.md 注册表与 HTTP CRUD、备份往返、IM 统一命令注册表与下沉领域服务。"""

from __future__ import annotations

import hashlib
import json
import types
import zipfile
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from mica import backup
from mica.api.skills import skill_routes
from mica.channels.commands import (
    ActionContext,
    ChannelCommandRegistry,
    IntentContext,
    handle_skill_command,
    parse_skill_command,
)
from mica.core.primitives import WorkspaceError
from mica.knowledge.gate import VerificationGate
from mica.knowledge.reader_prompts import render_markdown_prompt
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.studio_service import prepare_synthesis_context
from mica.knowledge.workspace import WorkspaceStore
from mica.skills import SkillRegistry


VALID_CUSTOM_SKILL = """---
name: custom_memo
title: 自定义芯片架构备忘录
description: 面向芯片与互连研发团队的极简备忘录模板。
version: 1.2
output_format: markdown
match_hints: [chip, interconnect]
---
请按以下三段输出：
1. 核心瓶颈
2. 架构取舍
3. 工程结论
"""


def _build_skill_test_app(tmp_path: Path) -> Starlette:
    async def ws_err(_request, exc: WorkspaceError):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    app = Starlette(
        routes=skill_routes(),
        exception_handlers={WorkspaceError: ws_err},
    )
    app.state.skills = SkillRegistry(tmp_path)
    return app


def test_builtin_skills_load_cleanly(tmp_path: Path) -> None:
    registry = SkillRegistry(tmp_path)
    listing = registry.list_skills()
    assert listing["errors"] == []
    assert {s["name"] for s in listing["slots"]["reader"]} == {
        "default_tech",
        "academic_paper",
        "earnings_report",
    }
    assert {
        "research_memo",
        "deep_article",
        "slide_deck",
        "tech_doc",
        "architecture_rfc",
        "paper_review",
        "comparison",
        "wechat_article",
    }.issubset({s["name"] for s in listing["slots"]["studio"]})
    assert "briefing" not in listing["slots"]
    assert "ppt" in listing["slots"]
    assert registry.resolve("reader").name == "default_tech"
    assert registry.resolve("studio").name == "research_memo"


def test_user_skill_override_delete_fallback_and_broken_isolation(tmp_path: Path) -> None:
    registry = SkillRegistry(tmp_path)

    # 1. 用户同名覆盖内置技能
    override_md = """---
title: 我的专属精读
description: 覆盖默认技术伴读。
version: 2.0
---
优先列出延迟、带宽与功耗三项定量指标。
"""
    saved = registry.save_user_skill("reader", "default_tech", override_md)
    assert saved.source == "user"
    resolved = registry.resolve("reader", "default_tech")
    assert resolved.source == "user"
    assert "延迟、带宽与功耗" in resolved.body

    # 2. 放入一个损坏的用户 SKILL.md，验证隔离不拖垮健康技能
    broken_path = tmp_path / "skills" / "reader" / "broken_one" / "SKILL.md"
    broken_path.parent.mkdir(parents=True, exist_ok=True)
    broken_path.write_text("没有 frontmatter 的坏文件", encoding="utf-8")

    listing = registry.list_skills("reader", force=True)
    assert len(listing["errors"]) == 1
    assert any(s["name"] == "default_tech" and s["source"] == "user" for s in listing["slots"]["reader"])

    # 3. 删除用户覆盖后回落内置版本；再删纯内置版本应 400 拒绝
    registry.delete_user_skill("reader", "default_tech")
    reverted = registry.resolve("reader", "default_tech")
    assert reverted.source == "builtin"
    with pytest.raises(WorkspaceError) as exc_info:
        registry.delete_user_skill("reader", "default_tech")
    assert exc_info.value.status == 400


def test_skill_validation_blocks_path_traversal_and_bad_frontmatter(tmp_path: Path) -> None:
    registry = SkillRegistry(tmp_path)
    for bad_name in ("../evil", "a/b", "UpperCase", "bad name", ""):
        with pytest.raises(WorkspaceError) as exc_info:
            registry.save_user_skill("studio", bad_name, VALID_CUSTOM_SKILL)
        assert exc_info.value.status == 400

    with pytest.raises(WorkspaceError) as exc_info:
        registry.save_user_skill("unknown_slot", "ok_name", VALID_CUSTOM_SKILL)
    assert exc_info.value.status == 400

    # 缺少 description -> 422
    with pytest.raises(WorkspaceError) as exc_info:
        registry.save_user_skill("studio", "no_desc", "---\ntitle: X\n---\nbody")
    assert exc_info.value.status == 422


def test_skills_http_readonly_end_to_end(tmp_path: Path) -> None:
    app = _build_skill_test_app(tmp_path)
    client = TestClient(app)

    r_list = client.get("/api/v1/skills")
    assert r_list.status_code == 200
    assert len(r_list.json()["slots"]["studio"]) >= 8

    r_get = client.get("/api/v1/skills/studio/research_memo")
    assert r_get.status_code == 200
    assert r_get.json()["source"] == "builtin"

    r_404 = client.get("/api/v1/skills/studio/nonexistent_skill")
    assert r_404.status_code == 404

    # v5.0 明确不向前端开放写磁盘配置接口，PUT/DELETE 必须返回 405
    assert client.put("/api/v1/skills/studio/custom_memo", json={"raw_markdown": VALID_CUSTOM_SKILL}).status_code == 405
    assert client.delete("/api/v1/skills/studio/research_memo").status_code == 405


def test_backup_v2_roundtrips_user_skills_and_blocks_evil_skill_path(tmp_path: Path) -> None:
    src = tmp_path / "src_ws"
    ws = WorkspaceStore(src)
    ws.open()
    registry = SkillRegistry(src)
    registry.save_user_skill("studio", "custom_memo", VALID_CUSTOM_SKILL)

    archive = tmp_path / "ws-skills.zip"
    created = backup.create(archive, src)
    assert "skills" in created["includes"]

    restored = tmp_path / "restored_ws"
    backup.restore(archive, restored)
    restored_md = (restored / "skills" / "studio" / "custom_memo" / "SKILL.md").read_text(encoding="utf-8")
    assert "自定义芯片架构备忘录" in restored_md

    # 非白名单文件注入 skills/studio/custom_memo/evil.py 必须被拒绝
    evil_zip = tmp_path / "evil-skills.zip"
    with zipfile.ZipFile(archive, "r") as zin, zipfile.ZipFile(evil_zip, "w") as zout:
        manifest = json.loads(zin.read("manifest.json"))
        evil_bytes = b"print('evil')"
        manifest["files"]["skills/studio/custom_memo/evil.py"] = {
            "size": len(evil_bytes),
            "sha256": hashlib.sha256(evil_bytes).hexdigest(),
        }
        zout.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        for info in zin.infolist():
            if info.filename != "manifest.json":
                zout.writestr(info.filename, zin.read(info.filename))
        zout.writestr("skills/studio/custom_memo/evil.py", evil_bytes)
    with pytest.raises(backup.BackupError):
        backup.verify(evil_zip)


def test_reader_prompts_and_studio_service_skill_injection_without_http(tmp_path: Path) -> None:
    ws = WorkspaceStore(tmp_path)
    ws.open()
    settings = SettingsStore(ws)
    settings.open()
    gate = VerificationGate(ws)
    gate.open()
    knowledge = KnowledgeStore(ws, gate)
    knowledge.open()
    skills = SkillRegistry(tmp_path)

    # 1. reader_prompts 显式 skill_name 走 SkillRegistry，不传保持原有内置模板
    paper_prompt = render_markdown_prompt(
        ws,
        doc_kind="paper",
        source_reference="arXiv:2601.00001",
        coverage_hint="全文",
        skill_name="academic_paper",
    )
    assert "研究问题与假设" in paper_prompt
    default_prompt = render_markdown_prompt(
        ws,
        doc_kind="web",
        source_reference="https://example.com",
        coverage_hint="全文",
    )
    assert default_prompt.strip() != ""

    # 2. studio_service 不依赖 Starlette Request 即可直接调用并注入声明式 Skill
    fake_state = types.SimpleNamespace(
        workspace=ws,
        knowledge=knowledge,
        settings=settings,
        skills=skills,
    )
    ctx = prepare_synthesis_context(
        fake_state,
        page_ids=[],
        item_ids=[],
        note_ids=[],
        doc_type="tech_doc",
        custom_title="超以太网演进",
        audience="架构师",
        instructions="聚焦拥塞控制",
        skill_name="slide_deck",
    )
    assert ctx["skill"]["name"] == "slide_deck"
    assert "一页一结论" in ctx["sys_prompt"]


def test_channel_command_registry_dynamic_extension_and_skill_command(tmp_path: Path) -> None:
    reg = ChannelCommandRegistry()
    seen: list[str] = []

    reg.register_intent("custom_ping", lambda ctx: seen.append(f"ping:{ctx.cid}"))
    reg.register_action("custom.echo", lambda ctx: f"echo:{ctx.params.get('msg')}")

    assert reg.dispatch_intent(
        "custom_ping",
        IntentContext(plugin=None, msg=None, cfg={}, cid="feishu", limit=5, llm_on=False),
    )
    assert seen == ["ping:feishu"]
    assert not reg.dispatch_intent(
        "unknown_intent",
        IntentContext(plugin=None, msg=None, cfg={}, cid="feishu", limit=5, llm_on=False),
    )

    assert (
        reg.dispatch_action("custom.echo", ActionContext(params={"msg": "ok"}, current_channel_id="feishu"))
        == "echo:ok"
    )
    assert reg.dispatch_action("unregistered.op", ActionContext(params={}, current_channel_id="feishu")) is None

    # /skill 命令解析与响应
    assert parse_skill_command("/skill") == {"op": "list", "slot": ""}
    assert parse_skill_command("/skill list reader") == {"op": "list", "slot": "reader"}
    assert parse_skill_command("/skill studio/slide_deck") == {"op": "show", "slot": "studio", "name": "slide_deck"}
    assert parse_skill_command("普通消息") is None

    fake_state = types.SimpleNamespace(skills=SkillRegistry(tmp_path))
    list_reply = handle_skill_command(fake_state, {"op": "list", "slot": "reader"})
    assert "reader/academic_paper" in list_reply
    show_reply = handle_skill_command(fake_state, {"op": "show", "slot": "studio", "name": "slide_deck"})
    assert "一页一结论" in show_reply
    err_reply = handle_skill_command(fake_state, {"op": "show", "slot": "studio", "name": "missing_one"})
    assert "技能指令执行失败" in err_reply


def test_backup_restore_preserves_ppt_skill(tmp_path: Path) -> None:
    """回归门禁：工作区备份与恢复必须保留 reader/studio/ppt 三个域的自定义 SKILL.md。"""
    from mica import backup
    from mica.knowledge.workspace import WorkspaceStore

    src = tmp_path / "src"
    dst = tmp_path / "dst"
    archive = tmp_path / "workspace.zip"

    ws = WorkspaceStore(src)
    ws.open()
    for slot in ("reader", "studio", "ppt"):
        skill_dir = src / "skills" / slot / f"custom_{slot}_skill"
        (skill_dir / "references").mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: custom_{slot}_skill\ndescription: Custom {slot} skill\n---\n# {slot}\n",
            encoding="utf-8",
        )
        (skill_dir / "references" / "chat_system.md").write_text(
            f"# {slot} custom chat system prompt\n",
            encoding="utf-8",
        )

    backup.create(archive, src)
    backup.verify(archive)
    backup.restore(archive, dst)

    for slot in ("reader", "studio", "ppt"):
        restored = dst / "skills" / slot / f"custom_{slot}_skill" / "SKILL.md"
        restored_ref = dst / "skills" / slot / f"custom_{slot}_skill" / "references" / "chat_system.md"
        assert restored.is_file(), f"Restored backup missing {slot} skill: {restored}"
        assert restored_ref.is_file(), f"Restored backup missing {slot} reference: {restored_ref}"
