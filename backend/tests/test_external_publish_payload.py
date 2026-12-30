"""多平台草稿同步（publish-payload 与 external-drafts）单元测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from mica.api.studio import studio_routes
from mica.knowledge.gate import VerificationGate
from mica.knowledge.settings import SettingsStore
from mica.knowledge.studio import StudioStore
from mica.knowledge.usage import UsageStore
from mica.knowledge.wechat_mp import WeChatMPClient, WeChatRequestRejected
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from tests.test_studio_v017_bugfixes import PNG_1X1, TASK_PROFILE


def _make_app(tmp_path: Path) -> tuple[TestClient, WorkspaceStore, StudioStore]:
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
    app = Starlette(routes=studio_routes())
    app.state.workspace = ws
    app.state.studio = studio
    app.state.usage = usage
    app.state.settings = settings
    app.state.knowledge = SimpleNamespace(get=lambda _id: (_ for _ in ()).throw(WorkspaceError("not found", 404)))
    app.state.taste = SimpleNamespace(apply_usage_event=lambda *_a, **_kw: None)
    app.add_exception_handler(WorkspaceError, lambda _r, e: JSONResponse({"error": str(e)}, status_code=e.status))
    return TestClient(app), ws, studio


def test_publish_payload_requires_confirm_and_enforces_p01(tmp_path: Path) -> None:
    client, ws, _studio = _make_app(tmp_path)
    body = "# 标题\n\n公开正文\n\n## 内部约束 `local_only`\n\n机密内容\n"
    out = ws.create_output(
        kind="research_memo", title="测试文章", source_id=None, request_id="r1",
        task_profile=TASK_PROFILE, generated_body=body, author_mode="manual",
    )["output"]
    url = f"/api/v1/outputs/{out['id']}/publish-payload"

    assert client.post(url, json={"strip_private": True}).status_code == 422
    assert client.post(url, json={"confirm_public": False}).status_code == 422
    assert client.post(url, json={"confirm_public": True, "strip_private": False}).status_code == 403

    res = client.post(url, json={"confirm_public": True, "strip_private": True})
    assert res.status_code == 200
    data = res.json()
    assert "html" not in data
    assert "公开正文" in data["markdown"]
    assert "机密内容" not in data["markdown"]


def test_publish_payload_cover_and_external_drafts_merge(tmp_path: Path) -> None:
    client, ws, studio = _make_app(tmp_path)
    out = ws.create_output(
        kind="research_memo", title="带图文章", source_id=None, request_id="r2",
        task_profile=TASK_PROFILE, generated_body="正文", author_mode="manual",
    )["output"]
    ws.save_figure(out["id"], filename="cover.png", data=PNG_1X1)
    payload_url = f"/api/v1/outputs/{out['id']}/publish-payload"
    drafts_url = f"/api/v1/outputs/{out['id']}/external-drafts"

    with_cover = client.post(payload_url, json={"confirm_public": True, "use_first_figure": True}).json()
    no_cover = client.post(payload_url, json={"confirm_public": True, "use_first_figure": False}).json()
    assert with_cover["cover_url"] == f"/api/v1/outputs/{out['id']}/figures/cover.png"
    assert no_cover["cover_url"] is None

    bad = client.post(drafts_url, json={"receipts": [{"platform": "zhihu", "draft_url": "javascript:alert(1)"}]})
    assert bad.status_code == 422

    r1 = client.post(drafts_url, json={"receipts": [{"platform": "zhihu", "display_name": "知乎", "draft_url": "https://zhuanlan.zhihu.com/p/1/edit"}]})
    r2 = client.post(drafts_url, json={"receipts": [{"platform": "csdn", "display_name": "CSDN", "draft_url": "https://editor.csdn.net/md?articleId=2"}]})
    assert r1.status_code == 200 and r2.status_code == 200
    studio.update_brief(out["id"], {"audience": "开发者"})
    brief = studio.get_brief(out["id"])
    assert set(brief["external_drafts"]) == {"zhihu", "csdn"}
    assert brief["audience"] == "开发者"
    listed = ws.list_outputs(offset=0)["outputs"]
    assert listed[0]["published_count"] == 2


def test_wechat_draft_delete_clears_remote_and_dedup_cache(tmp_path: Path, monkeypatch) -> None:
    client, ws, studio = _make_app(tmp_path)
    out = ws.create_output(
        kind="research_memo", title="微信删稿测试", source_id=None, request_id="r3",
        task_profile=TASK_PROFILE, generated_body="正文", author_mode="manual",
    )["output"]
    creds = {"app_id": "wx-a", "app_secret": "sec-a"}
    monkeypatch.setattr(client.app.state.settings, "resolve_wechat_credentials", lambda: (creds["app_id"], creds["app_secret"], {}))
    pushed_count = {"n": 0}

    def fake_push(**kw):
        pushed_count["n"] += 1
        kw["before_submit"]()
        return {"media_id": f"m-{pushed_count['n']}", "title": kw["title"], "pushed_at": "2026-12-29T00:00:00Z"}

    monkeypatch.setattr(WeChatMPClient, "push_draft", staticmethod(fake_push))
    monkeypatch.setattr(WeChatMPClient, "get_access_token", classmethod(lambda cls, *_a: "tok"))
    url = f"/api/v1/outputs/{out['id']}/wechat-draft"
    assert client.post(url, json={"confirm_public": True}).json()["media_id"] == "m-1"

    # 切换公众号 -> 409 且不删本地记录。
    creds["app_id"] = "wx-b"
    assert client.delete(url).status_code == 409
    assert studio.get_brief(out["id"])["wechat_draft"]["media_id"] == "m-1"

    # 微信非 40007 错误（40164）-> 502 且不删本地记录。
    creds["app_id"] = "wx-a"
    monkeypatch.setattr(WeChatMPClient, "_request_json", classmethod(lambda cls, *_a, **_kw: (_ for _ in ()).throw(WeChatRequestRejected("ip", 502, errcode=40164))))
    assert client.delete(url).status_code == 502
    assert studio.get_brief(out["id"])["wechat_draft"]["media_id"] == "m-1"

    # 40007 远端已删 -> 幂等清理本地记录与去重缓存，再推同文不复用旧 media_id。
    monkeypatch.setattr(WeChatMPClient, "_request_json", classmethod(lambda cls, *_a, **_kw: (_ for _ in ()).throw(WeChatRequestRejected("gone", 502, errcode=40007))))
    deleted = client.delete(url)
    assert deleted.status_code == 200 and deleted.json()["already_missing"] is True
    assert studio.get_brief(out["id"])["wechat_draft"] is None
    assert ws.list_outputs(offset=0)["outputs"][0]["published_count"] == 0
    re_pushed = client.post(url, json={"confirm_public": True}).json()
    assert re_pushed["media_id"] == "m-2" and not re_pushed.get("reused")

    # 正常远端删除。
    monkeypatch.setattr(WeChatMPClient, "_request_json", classmethod(lambda cls, *_a, **_kw: {"errcode": 0}))
    ok = client.delete(url)
    assert ok.status_code == 200 and ok.json()["already_missing"] is False
    assert studio.get_brief(out["id"])["wechat_draft"] is None
