"""创作台审计/定稿门禁：人工审计只记结论、AI 审计未完成不判通过、仅结构快检不解锁 AI 撰稿定稿。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.knowledge.gate import VerificationGate
from mica.knowledge.settings import SettingsStore
from mica.knowledge.studio import StudioStore
from mica.knowledge.usage import UsageStore
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore

BODY = "## 结论\n\nScale-Up 域内 NVLink 与 UALink 的分层并非互斥，选型取决于拓扑规模与生态约束。\n"
TASK_PROFILE: dict[str, Any] = {
    "revision_id": "profile-rev-1",
    "profile": {
        "task_title": "技术写作",
        "goal": "成稿",
        "occupation": "工程师",
        "domains": ["芯片"],
        "depth": "practical",
        "languages": ["zh"],
        "task_question": "如何选型",
        "private_constraints": "",
    },
}


def _studio(tmp_path: Path) -> tuple[SettingsStore, StudioStore]:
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
    return settings, studio


def _ai_draft(ws: WorkspaceStore) -> dict[str, Any]:
    doc = ws.create_output(
        kind="research_memo",
        title="AI 撰稿",
        source_id=None,
        request_id="req-ai-1",
        task_profile=TASK_PROFILE,
        generated_body=BODY,
        author_mode="ai",
    )
    return ws.get_output(doc["output"]["id"])["output"]


def test_human_audit_records_verdict_and_unlocks_ai_finalize(tmp_path: Path) -> None:
    _settings, studio = _studio(tmp_path)
    ws = studio.workspace
    output = _ai_draft(ws)
    oid, rev = output["id"], output["revision_id"]

    # AI 撰稿首次定稿：跳过审计不行，仅结构快检（即便结论 pass）也不行
    with pytest.raises(WorkspaceError):
        studio.finalize(oid, revision_id=rev, audit_id="", confirm=True, skip_audit=True)
    structural = studio.audit(oid, revision_id=rev, mode="structural")
    assert structural["status"] == "pass" and structural["scope"] == "local_structural"
    with pytest.raises(WorkspaceError):
        studio.finalize(oid, revision_id=rev, audit_id=structural["id"], confirm=True)

    with pytest.raises(WorkspaceError):
        studio.audit(oid, revision_id=rev, mode="human", verdict="block")

    human = studio.audit(oid, revision_id=rev, mode="human", verdict="pass", note="  人工看过，事实无误 ")
    assert human["scope"] == "human_review"
    assert human["status"] == "pass"
    assert human["summary"] == "人工看过，事实无误"
    assert human["issues"] == [] and human["findings"] == []
    assert studio.get_audit(oid)["id"] == human["id"]

    release = studio.finalize(oid, revision_id=rev, audit_id=human["id"], confirm=True)
    assert release["audit_id"] == human["id"]

    # 已定稿的修订再次给出结论：追加新审计记录，不改写定稿绑定的历史审计快照
    revised = studio.audit(oid, revision_id=rev, mode="human", verdict="revise")
    assert revised["status"] == "revise"
    assert revised["id"] != human["id"]
    assert [r["audit_id"] for r in studio.list_releases(oid)] == [human["id"]]
    bound = studio.get_audit_by_id(human["id"])
    assert bound is not None and bound["status"] == "pass"
    latest = studio.get_audit(oid)
    assert latest is not None and latest["id"] == revised["id"] and latest["status"] == "revise"


def test_human_audit_surfaces_objective_blocks(tmp_path: Path) -> None:
    _settings, studio = _studio(tmp_path)
    ws = studio.workspace
    doc = ws.create_output(
        kind="research_memo",
        title="带占位符",
        source_id=None,
        request_id="req-block-1",
        task_profile=TASK_PROFILE,
        generated_body="正文。\n\n[配图占位]\n",
    )
    output = ws.get_output(doc["output"]["id"])["output"]
    audit = studio.audit(output["id"], revision_id=output["revision_id"], mode="human", verdict="pass")
    assert audit["status"] == "pass"
    assert any(f["severity"] == "block" for f in audit["findings"])


def test_ai_audit_without_usable_model_is_not_pass(tmp_path: Path) -> None:
    _settings, studio = _studio(tmp_path)
    output = _ai_draft(studio.workspace)
    audit = studio.audit(output["id"], revision_id=output["revision_id"], mode="ai")
    assert audit["scope"] == "local_structural"
    assert audit["mode"] == "ai"
    assert audit["status"] == "revise"
    assert audit["ai_error"]


def test_ai_audit_model_failure_is_recorded_not_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, studio = _studio(tmp_path)
    monkeypatch.setattr(
        settings,
        "get_model_pool",
        lambda: {"models": [{"uid": "m1", "enabled": True, "api_key_configured": True}], "active_model_uid": "m1"},
    )

    def _boom(**_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("rate limited")

    monkeypatch.setattr(settings, "invoke_pool_model", _boom)
    output = _ai_draft(studio.workspace)
    audit = studio.audit(output["id"], revision_id=output["revision_id"], mode="ai")
    assert audit["status"] != "pass"
    assert "rate limited" in audit["ai_error"]
