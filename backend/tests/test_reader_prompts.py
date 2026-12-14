"""伴读提示词单一事实源（skills/builtin/reader/）与热重载回归测试。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mica.knowledge import reader_prompts
from mica.knowledge.reader_prompts import (
    DOC_KINDS,
    REPORT_KEYS,
    SYSTEM_PROMPT_KEYS,
    TASTE_PROFILE_LABELS,
    load_reader_prompts,
    prompts_for,
    render_markdown_prompt,
    render_prompt,
    render_system_prompt,
)


def test_builtin_reader_skills_provide_all_prompts_and_presets(tmp_path: Path) -> None:
    cfg = load_reader_prompts(tmp_path)
    for key in SYSTEM_PROMPT_KEYS:
        assert isinstance(cfg[key], str) and cfg[key].strip()
        assert "{context_block}" in cfg[key]
    assert set(cfg["report"]) == set(REPORT_KEYS)
    for rk in REPORT_KEYS:
        assert isinstance(cfg["report"][rk], str) and cfg["report"][rk].strip()
    assert "## 1. 核心论点" in cfg["report"]["markdown_web"]
    assert "## 2. 核心论点" in cfg["report"]["markdown_paper"]
    assert set(cfg["presets"]) == {
        "plain_language",
        "formulas_metrics",
        "engineering_tradeoffs",
        "value_assessment",
    }
    assert "{taste_context}" in cfg["presets"]["value_assessment"]["instruction"]
    assert "topics" in TASTE_PROFILE_LABELS


def test_reader_prompts_builtin_py_removed() -> None:
    knowledge_dir = Path(reader_prompts.__file__).resolve().parent
    assert not (knowledge_dir / "reader_prompts_builtin.py").exists()


def test_render_prompt_and_system_prompt_preserve_unknown_braces() -> None:
    out = render_prompt("Hello {name}, keep {unknown} and {\"json\": 1}", {"name": "Mica"})
    assert out == 'Hello Mica, keep {unknown} and {"json": 1}'
    sys_out = render_system_prompt(
        "role={role_hint} domains={domains_hint}\n{context_block}",
        role_hint="芯片架构师",
        domains_hint="光互连",
        context_block="原文正文",
    )
    assert "芯片架构师" in sys_out and "光互连" in sys_out and "原文正文" in sys_out


def test_render_markdown_prompt_routes_by_doc_kind_and_explicit_skill(tmp_path: Path) -> None:
    class _Store:
        root = tmp_path

    for kind in DOC_KINDS:
        out = render_markdown_prompt(
            _Store(),
            doc_kind=kind,
            source_reference="测试原文",
            coverage_hint="全部 5 段",
        )
        assert "测试原文" in out
        assert "全部 5 段" in out
        assert "核心论点" in out

    earnings = render_markdown_prompt(
        _Store(),
        doc_kind="web",
        source_reference="Q4 财报",
        coverage_hint="全文",
        skill_name="earnings_report",
    )
    assert "资本开支与产能信号" in earnings


def test_reader_skill_extra_dir_override_and_mtime_hot_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    extra = tmp_path / "extra_skills"
    target = extra / "reader" / "default_tech"
    (target / "references").mkdir(parents=True, exist_ok=True)
    skill_md = target / "SKILL.md"
    skill_md.write_text(
        """---
name: default_tech
title: 自定义伴读 V1
description: 测试伴读覆盖与热重载。
presets:
  - id: custom_p1
    label: 自定义追问
    instruction: 重点检查时延预算
---
第一版报告模板：{source_reference} / {coverage_hint}
""",
        encoding="utf-8",
    )
    (target / "references" / "chat_system.md").write_text(
        "第一版追问系统提示：{context_block}", encoding="utf-8"
    )

    monkeypatch.setenv("MICA_EXTRA_SKILLS_DIR", str(extra))
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir(parents=True, exist_ok=True)

    cfg1 = load_reader_prompts(ws_dir)
    assert cfg1["report"]["markdown_web"].startswith("第一版报告模板")
    assert cfg1["system_prompt_web"].startswith("第一版追问系统提示")
    assert "custom_p1" in cfg1["presets"]

    # 更新 SKILL.md 并推进 mtime_ns 后无需重启自动热重载
    skill_md.write_text(
        skill_md.read_text(encoding="utf-8").replace("第一版报告模板", "第二版报告模板"),
        encoding="utf-8",
    )
    st = skill_md.stat()
    os.utime(skill_md, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
    cfg2 = load_reader_prompts(ws_dir)
    assert cfg2["report"]["markdown_web"].startswith("第二版报告模板")


def test_prompts_for_workspace_root_and_no_root(tmp_path: Path) -> None:
    class _Store:
        root = tmp_path

    class _NoRoot:
        pass

    assert prompts_for(_Store())["system_prompt_web"]
    assert prompts_for(_NoRoot())["system_prompt_paper"]


def test_partial_skill_override_preserves_builtin_chat_prompt_and_presets(tmp_path: Path) -> None:
    """回归门禁：用户仅覆盖 .data/skills/reader/default_tech/SKILL.md 报告正文时，
    伴读对话提示词不得退化为 FALLBACK_SYSTEM_PROMPT，4 个内置快捷预设不得归零。
    """
    from mica.knowledge.reader_prompts import FALLBACK_SYSTEM_PROMPT, load_reader_prompts

    custom_dir = tmp_path / "skills" / "reader" / "default_tech"
    custom_dir.mkdir(parents=True, exist_ok=True)
    (custom_dir / "SKILL.md").write_text(
        "---\nname: default_tech\ndescription: Custom report template only\n---\n\n# 我的定制精读报告模板\n只输出三点核心结论。\n",
        encoding="utf-8",
    )

    cfg = load_reader_prompts(tmp_path)
    assert "我的定制精读报告模板" in cfg["report"]["markdown_web"]
    assert cfg["system_prompt_web"] != FALLBACK_SYSTEM_PROMPT
    assert "{role_hint}" in cfg["system_prompt_web"]
    assert "{domains_hint}" in cfg["system_prompt_web"]
    assert len(cfg["system_prompt_web"]) >= 250
    assert len(cfg["presets"]) == 4
