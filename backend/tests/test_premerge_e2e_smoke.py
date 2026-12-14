"""合并前核心 HTTP 主链路行为级冒烟测试与 Step 1 回归门禁。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mica.core.primitives import WorkspaceError
from mica.knowledge import model_pricing, model_reasoning, studio_service, workspace_service
from mica.llm.providers import (
    clear_custom_providers,
    list_provider_presets,
    sync_provider_directory,
)
from mica.main import create_app
from mica.skills import SkillRegistry

_TASK_PROFILE: dict[str, Any] = {
    "revision_id": "profile-rev-1",
    "profile": {
        "task_title": "技术写作",
        "goal": "成稿",
        "occupation": "工程师",
        "domains": ["光互连"],
        "depth": "practical",
        "languages": ["zh"],
        "task_question": "如何选型",
        "private_constraints": "",
    },
}



def _activate_profile(app) -> None:
    snap = app.state.profiles.save(profile=_TASK_PROFILE["profile"], revision_id=None)
    reviewed = app.state.profiles.review(revision_id=snap["draft"]["revision_id"])
    app.state.profiles.activate(revision_id=reviewed["draft"]["revision_id"])

@pytest.fixture()
def app_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("MICA_DATA_DIR", str(data_dir))
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000)) as client:
        yield app, client


def test_onboarding_interpret_and_suggest_sources_http_smoke(app_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """P0 回归门禁：Onboarding /interpret 与 /suggest-sources 不再出现封装签名 TypeError 500。"""
    _app, client = app_client

    r_interp = client.post(
        "/api/v1/onboarding/interpret",
        json={
            "description": "我是一名高速互连芯片架构师，重点关注 224G/448G SerDes、Scale-Up 网络与光互连。",
            "use_model": False,
        },
    )
    assert r_interp.status_code == 200, r_interp.text
    payload = r_interp.json()
    assert payload.get("draft") is not None
    rev_id = payload["draft"]["revision_id"]

    monkeypatch.setattr(
        workspace_service,
        "recommend_sources_for_profile",
        lambda *_a, **_kw: {"sources": [], "raw_count": 0, "accepted_count": 0, "verified_count": 0, "dropped_unverified_count": 0, "model_uid": "mock"},
    )
    r_suggest = client.post(
        "/api/v1/onboarding/suggest-sources",
        json={"revision_id": rev_id},
    )
    assert r_suggest.status_code == 200, r_suggest.text
    s_payload = r_suggest.json()
    assert "recommended_sources" in s_payload


def test_studio_ppt_status_download_and_preview_urls_not_404(app_client) -> None:
    """P1 回归门禁：_ppt_file_info 生成的 download_url 与 preview_url 必须真实可访问（200，非 404）。"""
    app, client = app_client
    _activate_profile(app)
    created = app.state.workspace.create_output(
        kind="research_memo",
        title="Scale-Up 光互连汇报",
        source_id=None,
        request_id="req-ppt-smoke-1",
        task_profile=_TASK_PROFILE,
        generated_body="## 核心结论\n\nCPO 与铜缆在 448G 世代的分界点取决于机柜功耗预算。\n",
        author_mode="ai",
    )
    output_id = created["output"]["id"]

    # 在 figures/ 目录落盘一个最小合法 PDF 演示文件，验证 status -> download -> preview 完整 HTTP 链路
    fig_dir = app.state.workspace._figure_dir(output_id, create=True)
    fig_dir.mkdir(parents=True, exist_ok=True)
    deck_path = fig_dir / "slides.pdf"
    deck_path.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")

    r_status = client.get(f"/api/v1/outputs/{output_id}/ppt")
    assert r_status.status_code == 200, r_status.text
    st = r_status.json()
    assert len(st["decks"]) == 1
    deck = st["decks"][0]
    assert deck["download_url"].startswith(f"/api/v1/outputs/{output_id}/figures/")
    assert deck["preview_url"].startswith(f"/api/v1/outputs/{output_id}/ppt/preview")

    r_dl = client.get(deck["download_url"])
    assert r_dl.status_code == 200
    assert r_dl.content.startswith(b"%PDF-1.4")

    r_prev = client.get(deck["preview_url"])
    assert r_prev.status_code == 200
    assert r_prev.content.startswith(b"%PDF-1.4")


def test_studio_wechat_draft_push_http_smoke(app_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """核心 HTTP 冒烟：工坊稿件推送微信公众号草稿箱完整链路。"""
    app, client = app_client
    _activate_profile(app)
    created = app.state.workspace.create_output(
        kind="research_memo",
        title="超以太网拥塞控制演进",
        source_id=None,
        request_id="req-wx-smoke-1",
        task_profile=_TASK_PROFILE,
        generated_body="## 结论\n\nUEC 在大规模 AI 集群中降低了长尾延迟。\n",
        author_mode="ai",
    )
    output_id = created["output"]["id"]
    rev_id = app.state.workspace.get_output(output_id)["output"]["revision_id"]
    audit = app.state.studio.audit(output_id, revision_id=rev_id, mode="human", verdict="pass", note="smoke pass")
    app.state.studio.finalize(output_id, revision_id=rev_id, audit_id=audit["id"], confirm=True)

    app.state.settings.update_wechat_mp(
        {"enabled": True, "app_id": "wx_test_appid", "app_secret": "wx_test_secret"}
    )

    class _FakeWeChatClient:
        @staticmethod
        def push_draft(**kwargs: Any) -> dict[str, Any]:
            before_submit = kwargs.get("before_submit")
            if callable(before_submit):
                before_submit()
            assert kwargs.get("title") == "超以太网拥塞控制演进"
            return {"media_id": "draft_media_999", "thumb_media_id": "thumb_preset_001", "pushed_at": "2026-12-12T23:00:00Z", "title": kwargs["title"]}

    monkeypatch.setattr(studio_service, "WeChatMPClient", _FakeWeChatClient)

    r_push = client.post(
        f"/api/v1/outputs/{output_id}/wechat-draft",
        json={"confirm_public": True, "thumb_media_id": "thumb_preset_001"},
    )
    assert r_push.status_code == 200, r_push.text
    body = r_push.json()
    assert body["media_id"] == "draft_media_999"


def test_providers_lifecycle_pricing_alias_delete_and_idempotency(tmp_path: Path) -> None:
    """P1 回归门禁：llm/providers.py 兼容 input_per_m 别名、支持删文件反注册、重复扫描不叠加规则。"""
    clear_custom_providers()
    try:
        pdir = tmp_path / "llm_providers"
        pdir.mkdir(parents=True, exist_ok=True)
        cfg = pdir / "demo_vendor.toml"
        cfg.write_text(
            """
id = "demo_vendor"
name = "Demo Vendor"
provider = "demo_vendor"
protocol = "openai"
base_url = "https://api.demo-vendor.example/v1"

[[reasoning_rules]]
pattern = "^demo-r1"
wire = "effort"
levels = ["low", "medium", "high"]

[[pricing]]
prefix = "demo-r1"
input_per_m = 2.5
output_per_m = 10.0
""".strip(),
            encoding="utf-8",
        )

        # 连续扫描两次验证幂等性
        loaded1 = sync_provider_directory(tmp_path)
        loaded2 = sync_provider_directory(tmp_path, force=True)
        assert len(loaded1) == 1
        assert len(loaded2) == 1
        assert any(p["id"] == "demo_vendor" for p in list_provider_presets())

        # 验证 input_per_m / output_per_m 别名没有静默归零
        rate = model_pricing.resolve_pricing("demo-r1-preview")
        assert rate.input_per_1m == pytest.approx(2.5)
        assert rate.output_per_1m == pytest.approx(10.0)

        _, by_vendor = model_reasoning._PROVIDER_REASONING["demo_vendor"]
        rules = by_vendor["demo_vendor"]
        assert sum(1 for pat, _ in rules if pat == "^demo-r1") == 1
        request = ("https://api.demo-vendor.example/v1", "openai", "demo-r1-preview", "on", "high", 4096)
        assert model_reasoning.request_fields(*request) == {"reasoning_effort": "high"}

        # 删除配置文件后应自动反注册
        cfg.unlink()
        loaded3 = sync_provider_directory(tmp_path)
        assert loaded3 == []
        assert not any(p["id"] == "demo_vendor" for p in list_provider_presets())
        with pytest.raises(model_reasoning.ReasoningError):
            model_reasoning.request_fields(*request)
        assert model_pricing.resolve_pricing("demo-r1-preview").source == "unpriced"
    finally:
        clear_custom_providers()
        model_reasoning.clear_custom_reasoning_rules()
        model_pricing.clear_custom_pricing_rules()


def test_skills_multiline_frontmatter_presets_references_and_extra_dir_hot_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 1 能力验证：多行 description、结构化 presets、未知嵌套字段忽略、references 读取与 MICA_EXTRA_SKILLS_DIR 热加载。"""
    extra_dir = tmp_path / "extra_skills"
    ppt_dir = extra_dir / "ppt" / "pro_deck"
    (ppt_dir / "references").mkdir(parents=True, exist_ok=True)
    (ppt_dir / "references" / "layout_rules.md").write_text("# 版式规范\n每页不超过 3 个要点。\n", encoding="utf-8")

    skill_md = ppt_dir / "SKILL.md"
    skill_md.write_text(
        """---
name: pro_deck
title: 专业架构汇报 PPT
description: |
  面向芯片与系统架构评审的高密度演示文稿模板。
  支持按 references/layout_rules.md 约束版式。
version: 2.0
metadata:
  author: sourceastra
  license: MIT
presets:
  - label: 高管一页总结
    prompt: 先给 1 页结论再展开架构取舍
  - label: 技术深潜版
    prompt: 重点保留时序图与量化对比表
---
请生成结构化演讲大纲，并遵循同目录版式规范。
""",
        encoding="utf-8",
    )

    monkeypatch.setenv("MICA_EXTRA_SKILLS_DIR", str(extra_dir))
    registry = SkillRegistry(tmp_path / "ws_data")

    spec = registry.resolve("ppt", "pro_deck")
    assert spec.source == "extra"
    assert "高密度演示文稿模板" in spec.description
    assert "layout_rules.md" in spec.description
    assert len(spec.presets) == 2
    assert spec.presets[0]["label"] == "高管一页总结"
    assert spec.root_dir == ppt_dir
    assert "每页不超过 3 个要点" in spec.read_reference("references/layout_rules.md")

    # 路径穿越必须被拦截
    with pytest.raises(WorkspaceError) as exc_info:
        spec.read_reference("../secret.txt")
    assert exc_info.value.status == 400

    # 修改 SKILL.md 并推进 mtime_ns 后自动热加载生效
    skill_md.write_text(
        skill_md.read_text(encoding="utf-8").replace("结构化演讲大纲", "高密度架构评审大纲"),
        encoding="utf-8",
    )
    st = skill_md.stat()
    os.utime(skill_md, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000))
    reloaded = registry.resolve("ppt", "pro_deck")
    assert "高密度架构评审大纲" in reloaded.body
