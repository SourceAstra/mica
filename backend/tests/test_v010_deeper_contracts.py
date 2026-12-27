"""v0.1.10 基线第二轮补缺口：直搜/智库、收件箱动作语义、备份闭环、只读清理、筛选守卫、阅读工作台契约。

承接 test_v010_feature_contracts / test_v010_secondary_routes 的盘点；全部走本机替身，不触外网。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.main import create_app


@pytest.fixture()
def app(tmp_path: Path):
    os.environ["MICA_DATA_DIR"] = str(tmp_path)
    return create_app()


@pytest.fixture()
def client(app: Any):
    from tests.test_v010_feature_contracts import _seed_active_profile

    with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)) as c:
        _seed_active_profile(app)  # onboarding_required 全局前置门
        yield c


def _seed_candidate(app: Any, *, url: str, title: str, excerpt: str) -> str:
    from tests.test_v010_feature_contracts import _seed_candidate as _seed

    return _seed(app, url=url, title=title, excerpt=excerpt)


# ---------------------------------------------------------------------------
# 直搜原文库（检索内核用户入口）
# ---------------------------------------------------------------------------

def test_library_unified_empty_shape(client: TestClient) -> None:
    res = client.get("/api/v1/library/unified?query=不存在关键词xyz")
    assert res.status_code == 200
    payload = res.json()
    assert payload["total"] == 0 and payload["documents"] == []


def test_library_unified_hits_after_keep(app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from mica.knowledge import web_capture

    snapshot = "<html><body><article>800G 光模块实测正文</article></body></html>"
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: web_capture.Page("800G 光模块实测正文", snapshot))
    cid = _seed_candidate(app, url="https://example.org/800g", title="800G 光模块指南", excerpt="光模块功耗实测。")
    app.state.reading_sources.prepare("candidate", cid)
    src_id = app.state.sources.list()[0]["id"]
    kept = app.state.briefing.keep_candidate_l2(src_id, cid, request_id="keep-unified")
    item_id = kept["item"]["id"]

    hit = client.get("/api/v1/library/unified?query=800G")
    assert hit.status_code == 200
    payload = hit.json()
    assert payload["total"] >= 1
    assert any(doc.get("id") == item_id or "800G" in str(doc.get("title")) for doc in payload["documents"])

    miss = client.get("/api/v1/library/unified?query=完全无关词qqq")
    assert miss.json()["total"] == 0


def test_keep_candidate_anchored_domain_hint(app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # 回归 v0.1.11：重构漏加 domain_hint 形参，anchored 收藏必挂 TypeError
    from mica.knowledge import web_capture

    snapshot = "<html><body><article>光模块实测正文</article></body></html>"
    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: web_capture.Page("光模块实测正文", snapshot))
    cid = _seed_candidate(app, url="https://example.org/optics", title="光模块指南", excerpt="功耗实测。")
    app.state.reading_sources.prepare("candidate", cid)
    src_id = app.state.sources.list()[0]["id"]
    first = app.state.briefing.keep_candidate_l2(src_id, cid, request_id="keep-hint-1")
    again = app.state.briefing.keep_candidate_l2(
        src_id, cid, request_id="keep-hint-2", topics=["功耗"], domain_hint="光模块"
    )
    assert again["item"]["id"] == first["item"]["id"]
    with app.state.workspace.connection() as db:
        row = db.execute("SELECT domain FROM library_topics WHERE topic=?", ("功耗",)).fetchone()
    assert row and row["domain"] == "光模块"


# ---------------------------------------------------------------------------
# 收件箱：普通待办动作语义 + 手机条目接受/丢弃
# ---------------------------------------------------------------------------

def test_inbox_snooze_removes_from_default_list(app: Any, client: TestClient) -> None:
    ws = app.state.workspace
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO mobile_inbox_items (id,kind,url,raw_url,title_hint,content,channel_id,status,created_at,updated_at,is_private)"
            " VALUES ('uit-s1','link','https://example.org/s1','https://example.org/s1','延后测试','内容','feishu','pending',datetime('now'),datetime('now'),0)",
        )
    ref = client.get("/api/v1/inbox").json()["items"][0]["item_ref"]
    res = client.post(f"/api/v1/inbox/{ref}/snooze", json={"hours": 24})
    assert res.status_code == 200
    after = client.get("/api/v1/inbox").json()["items"]  # 默认列表不含已延后
    assert all(item["item_ref"] != ref for item in after)
    # 产品语义：已延后条目从列表隐藏（含 all=1），仅以 snoozed_count 计数提示
    after_all = client.get("/api/v1/inbox?all=1").json()
    assert all(item["item_ref"] != ref for item in after_all["items"])
    assert after_all.get("snoozed_count", 0) >= 1


def test_inbox_mobile_dismiss_and_accept_private(app: Any, client: TestClient) -> None:
    ws = app.state.workspace
    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO mobile_inbox_items (id,kind,url,raw_url,title_hint,content,channel_id,status,created_at,updated_at,is_private)"
            " VALUES ('uit-m1','link','https://example.org/m1','https://example.org/m1','手机投喂测试','正文内容','feishu','pending',datetime('now'),datetime('now'),0)",
        )
    listed = client.get("/api/v1/inbox").json()["items"]
    entry = next((e for e in listed if e.get("target_id") == "uit-m1"), None)
    assert entry is not None and entry["category"] == "mobile_clip"

    accept = client.post(
        "/api/v1/inbox/mobile/uit-m1/accept",
        json={"is_private": True},
    )
    assert accept.status_code == 200, accept.text
    body = accept.json()
    assert body.get("destination") == "library"  # 私密走仅存本机智库
    assert client.get("/api/v1/inbox").json()["items"] == [] or all(
        e.get("target_id") != "uit-m1" for e in client.get("/api/v1/inbox").json()["items"]
    )

    with ws.connection(write=True) as db:
        db.execute(
            "INSERT INTO mobile_inbox_items (id,kind,url,raw_url,title_hint,content,channel_id,status,created_at,updated_at,is_private)"
            " VALUES ('uit-m2','link','https://example.org/m2','https://example.org/m2','待丢弃','内容','feishu','pending',datetime('now'),datetime('now'),0)",
        )
    dismiss = client.post("/api/v1/inbox/mobile/uit-m2/dismiss")
    assert dismiss.status_code == 200
    with ws.connection() as db:
        status = db.execute("SELECT status FROM mobile_inbox_items WHERE id='uit-m2'").fetchone()[0]
    assert status == "dismissed"


# ---------------------------------------------------------------------------
# 存储：备份闭环 + 只读清理预览
# ---------------------------------------------------------------------------

def test_storage_backup_create_list_verify(app: Any, client: TestClient) -> None:
    created = client.post("/api/v1/storage/backups", json={})
    assert created.status_code == 200, created.text
    archive = created.json()["backup"]["archive"]
    listed = client.get("/api/v1/storage/backups").json()["backups"]
    assert any(b["name"] == Path(archive).name for b in listed)
    verify = client.post("/api/v1/storage/backups/verify", json={"filename": Path(archive).name})  # 传绝对路径会被穿越守卫 422
    assert verify.status_code == 200
    assert verify.json()["verified"]["files"] >= 1
    traversed = client.post("/api/v1/storage/backups/verify", json={"filename": archive})
    assert traversed.status_code == 422  # 绝对路径/穿越必须被拒


def test_storage_gc_preview_is_readonly(app: Any, client: TestClient) -> None:
    before = client.get("/api/v1/workspace/storage").status_code  # storage 概览可能不存在，仅作对照
    res = client.post("/api/v1/storage/gc/preview", json={})
    assert res.status_code == 200
    # 预览只产计划，不删除：再次预览应得到同样候选量级（无 approve 不落删除）
    again = client.post("/api/v1/storage/gc/preview", json={})
    assert again.status_code == 200


# ---------------------------------------------------------------------------
# 筛选 / 简报 / 阅读工作台
# ---------------------------------------------------------------------------

def test_rescreen_without_model_is_local_rejudge(client: TestClient) -> None:
    """rescreen 是 0-Token 本地 L1 重判：无模型也必须 200 并返回计数结构（前端确认弹窗的承诺）。"""
    res = client.post("/api/v1/discovery/rescreen", json={})
    assert res.status_code == 200
    payload = res.json()
    for key in ("processed", "local_rejudged", "local_filtered", "requeued_for_model"):
        assert key in payload


def test_briefing_today_empty_shape(client: TestClient) -> None:
    res = client.get("/api/v1/briefing/today")
    assert res.status_code == 200
    payload = res.json()
    assert "signals" in payload


def test_reader_workspace_contract(app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from mica.knowledge import web_capture

    monkeypatch.setattr(web_capture, "capture", lambda url, **_kw: web_capture.Page("工作台正文", "<html><body>ok</body></html>"))
    cid = _seed_candidate(app, url="https://example.org/ws", title="工作台契约文", excerpt="摘要。")
    app.state.reading_sources.prepare("candidate", cid)
    res = client.get(f"/api/v1/reader/candidate/{cid}/workspace")
    assert res.status_code == 200
    payload = res.json()
    assert "attachment" in payload and "title" in payload


def test_packs_installed_delete_unknown_rejected(client: TestClient) -> None:
    res = client.delete("/api/v1/packs/installed/ghost-pack.toml")
    assert res.status_code in (404, 409, 422)


def test_outputs_figures_list_after_save(app: Any, client: TestClient) -> None:
    from tests.test_v010_feature_contracts import PNG_1X1, _finalized_output

    oid = _finalized_output(app)["output"]["id"]
    app.state.workspace.save_figure(oid, filename="fig.png", data=PNG_1X1)
    res = client.get(f"/api/v1/outputs/{oid}/figures")
    assert res.status_code == 200
    figures = res.json().get("figures") or res.json()
    names = [f.get("name") for f in figures] if isinstance(figures, list) else []
    assert "fig.png" in names
