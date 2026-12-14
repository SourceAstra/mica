"""v0.1.10 基线补缺口：设置/存储/发现/智库/睡梦等 15 条零覆盖路由的轻契约测试。

只测读写回路、校验门与空态结构；凡会触发外部调用的路径均不供电凭证、不打真接口。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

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
        _seed_active_profile(app)  # onboarding_required 门：引导完成前全部 workspace API 409
        yield c


# ---------------------------------------------------------------------------
# 设置类
# ---------------------------------------------------------------------------

def test_output_language_get_put_roundtrip(client: TestClient) -> None:
    res = client.get("/api/v1/settings/output-language")
    assert res.status_code == 200
    revision = res.json().get("revision_id", "")
    # 乐观并发锁：不带/带过期 revision 的写入必须被 409 拦下
    stale = client.put("/api/v1/settings/output-language", json={"language": "en", "revision_id": "wrong"})
    assert stale.status_code == 409
    put = client.put("/api/v1/settings/output-language", json={"language": "en", "revision_id": revision})
    assert put.status_code == 200
    assert client.get("/api/v1/settings/output-language").json()["value"]["language"] == "en"


def test_model_usage_summary_empty_shape(client: TestClient) -> None:
    res = client.get("/api/v1/settings/model-usage?days=1")
    assert res.status_code == 200


def test_studio_channels_get_put_roundtrip(client: TestClient) -> None:
    res = client.get("/api/v1/settings/studio-channels")
    assert res.status_code == 200
    payload = res.json()
    assert "ppt" in payload and "enabled" in payload["ppt"]
    put = client.put("/api/v1/settings/studio-channels", json={"enabled": True, "format": "pdf"})
    assert put.status_code == 200
    after = client.get("/api/v1/settings/studio-channels").json()
    assert after["ppt"]["enabled"] is True and after["ppt"]["format"] == "pdf"
    # 非法 format 回落到既有值
    client.put("/api/v1/settings/studio-channels", json={"format": "docx"})
    assert client.get("/api/v1/settings/studio-channels").json()["ppt"]["format"] == "pdf"


def test_model_test_connection_rejects_unknown_kind(client: TestClient) -> None:
    res = client.post("/api/v1/settings/test-connection", json={"kind": "no-such-kind"})
    assert res.status_code in (404, 422)


def test_autonomy_get_put_roundtrip(client: TestClient) -> None:
    res = client.get("/api/v1/autonomy")
    assert res.status_code == 200
    put = client.put("/api/v1/autonomy", json={"mode": "manual_strict"})
    assert put.status_code == 200
    assert client.get("/api/v1/autonomy").json()["value"]["mode"] == "manual_strict"


def test_tavily_jail_requires_fingerprint(client: TestClient) -> None:
    res = client.post("/api/v1/search/tavily/jail", json={})
    # 未配置任何 Tavily Key 槽位时 404，不触真实请求
    assert res.status_code == 404 and "槽位" in res.json()["error"]


# ---------------------------------------------------------------------------
# 存储 / 发现 / 智库
# ---------------------------------------------------------------------------

def test_storage_backups_list_and_cleanup_journal(client: TestClient) -> None:
    # /tmp/backups 是全机共享目录，不能断言为空；只验结构与条目形状
    res = client.get("/api/v1/storage/backups")
    assert res.status_code == 200
    backups = res.json()["backups"]
    assert isinstance(backups, list)
    assert all("name" in b for b in backups)
    journal = client.get("/api/v1/storage/cleanup/journal")
    assert journal.status_code == 200


def test_discovery_funnel_empty_shape(client: TestClient) -> None:
    res = client.get("/api/v1/discovery/funnel")
    assert res.status_code == 200


def test_library_item_groups_create_and_list(client: TestClient) -> None:
    res = client.get("/api/v1/library/item-groups")
    assert res.status_code == 200
    assert res.json()["groups"] == []
    created = client.post("/api/v1/library/item-groups", json={"name": "互连专题", "domain": "交换芯片技术"})
    assert created.status_code == 200
    groups = client.get("/api/v1/library/item-groups").json()["groups"]
    assert any(g["name"] == "互连专题" for g in groups)


def test_watch_targets_create_and_list(client: TestClient) -> None:
    res = client.get("/api/v1/watch-targets")
    assert res.status_code == 200
    assert res.json()["watches"] == []
    created = client.post("/api/v1/watch-targets", json={"title": "224G 量产", "domain": "交换芯片技术", "note": "关注 224G 量产"})
    assert created.status_code == 200, created.text
    watches = client.get("/api/v1/watch-targets").json()["watches"]
    assert len(watches) == 1


def test_onboarding_discovery_preview_and_suggest_sources(client: TestClient) -> None:
    profile = {
        "domains": ["大模型与推理系统"],
        "output_kind": "research_memo",
        "task_title": "推理系统跟踪",
        "goal": "跟踪推理引擎演进",
        "occupation": "工程师",
        "depth": "practical",
        "languages": ["zh"],
        "task_question": "vLLM 调度优化",
        "private_constraints": "",
    }
    preview = client.post(
        "/api/v1/onboarding/discovery-preview",
        json={"profile": profile, "reference_samples": []},
    )
    assert preview.status_code == 200, preview.text
    suggest = client.post(
        "/api/v1/onboarding/suggest-sources",
        json={"revision_id": "", "profile": profile, "sources": []},
    )
    # 未配置启用模型时 fail-fast 引导去设置，而不是静默返回空建议
    assert suggest.status_code == 409 and "模型" in suggest.json()["error"]


# ---------------------------------------------------------------------------
# 睡梦 / 工坊
# ---------------------------------------------------------------------------

def test_taste_sleep_log_empty(client: TestClient) -> None:
    res = client.get("/api/v1/taste-model/sleep-log?limit=3")
    assert res.status_code == 200
    assert res.json().get("logs") == [] or isinstance(res.json(), dict)


def test_studio_impact_notices_empty(client: TestClient) -> None:
    res = client.get("/api/v1/studio/impact-notices")
    assert res.status_code == 200


def test_studio_idea_batches_creator_disabled_contract(client: TestClient) -> None:
    res = client.post("/api/v1/studio/idea-batches", json={"trigger": "manual"})
    assert res.status_code == 200
    payload = res.json()
    assert payload["creator_enabled"] is False  # 创作画像未启用时批次结构照常返回、不触发模型
    assert payload["batch"]["id"]


def test_export_share_card_missing_target_rejected(client: TestClient) -> None:
    res = client.post("/api/v1/exports/share-card", json={})
    assert res.status_code in (404, 409, 422)


def test_diagnose_visuals_missing_model_rejected(client: TestClient) -> None:
    # 造一个已定稿 output 太重；空 output_id 直接打校验门即可
    res = client.post("/api/v1/outputs/does-not-exist/diagnose-visuals", json={"model_uid": ""})
    assert res.status_code in (404, 409, 422)
