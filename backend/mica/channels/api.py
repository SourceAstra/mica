"""平台无关 IM 通道 HTTP 接口（含 `/api/v1/feishu/bot*` 薄兼容别名）。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _object_body


def _cid(request: Request) -> str:
    return str(request.path_params.get("channel_id") or "")


async def list_channels(request: Request) -> JSONResponse:
    items = await run_in_threadpool(request.app.state.channel_hub.list_channels)
    return JSONResponse({"channels": items})


async def channel_setting(request: Request) -> JSONResponse:
    hub = request.app.state.channel_hub
    cid = _cid(request)
    if request.method == "GET":
        detail = await run_in_threadpool(hub.get_channel_detail, cid)
        return JSONResponse(detail)
    body = await _object_body(request)
    detail = await run_in_threadpool(hub.update_channel, cid, body)
    return JSONResponse(detail)


async def channel_status(request: Request) -> JSONResponse:
    hub = request.app.state.channel_hub
    st = await run_in_threadpool(hub.channel_status, _cid(request))
    return JSONResponse(st)


async def channel_allow_peer(request: Request) -> JSONResponse:
    body = await _object_body(request)
    peer_id = str(body.get("peer_id") or "").strip()
    detail = await run_in_threadpool(request.app.state.channel_hub.allow_peer, _cid(request), peer_id)
    return JSONResponse(detail)


async def channel_test(request: Request) -> JSONResponse:
    body = await _object_body(request)
    peer_id = body.get("peer_id") if isinstance(body.get("peer_id"), str) else None
    res = await run_in_threadpool(request.app.state.channel_hub.send_test, _cid(request), peer_id)
    return JSONResponse(res)


async def channel_push_today(request: Request) -> JSONResponse:
    body = await _object_body(request)
    peer_id = body.get("peer_id") if isinstance(body.get("peer_id"), str) else None
    res = await run_in_threadpool(request.app.state.channel_hub.push_today, _cid(request), peer_id)
    return JSONResponse(res)


async def channel_auth_qr(request: Request) -> JSONResponse:
    res = await run_in_threadpool(request.app.state.channel_hub.start_qr_login, _cid(request))
    return JSONResponse(res)


async def channel_auth_qr_status(request: Request) -> JSONResponse:
    qr_id = str(request.query_params.get("qr_id") or "").strip()
    res = await run_in_threadpool(request.app.state.channel_hub.poll_qr_login, _cid(request), qr_id)
    return JSONResponse(res)


async def channel_push_policy(request: Request) -> JSONResponse:
    hub = request.app.state.channel_hub
    if request.method == "GET":
        policy = await run_in_threadpool(hub.get_push_policy)
        return JSONResponse({"policy": policy})
    body = await _object_body(request)
    policy = await run_in_threadpool(hub.update_push_policy, body)
    return JSONResponse({"policy": policy})


async def channel_push_tick(request: Request) -> JSONResponse:
    body = await _object_body(request)
    force = bool(body.get("force", True))
    res = await run_in_threadpool(lambda: request.app.state.channel_hub.run_push_tick(force=force))
    return JSONResponse(res)


async def channel_push_log(request: Request) -> JSONResponse:
    logs = await run_in_threadpool(request.app.state.channel_hub.list_push_log)
    return JSONResponse({"items": logs})


async def channel_ops_policy(request: Request) -> JSONResponse:
    hub = request.app.state.channel_hub
    if request.method == "GET":
        policy = await run_in_threadpool(hub.get_ops_policy)
        return JSONResponse({"policy": policy})
    body = await _object_body(request)
    policy = await run_in_threadpool(hub.update_ops_policy, body)
    return JSONResponse({"policy": policy})


async def channel_ops_services(request: Request) -> JSONResponse:
    items = await run_in_threadpool(request.app.state.channel_hub.list_discovered_services)
    return JSONResponse({"items": items})


# ---------- 薄兼容别名（`/api/v1/feishu/bot*` -> `channel_hub('feishu')`） ----------


async def _feishu_setting_compat(request: Request) -> JSONResponse:
    hub = request.app.state.channel_hub
    if request.method == "GET":
        detail = await run_in_threadpool(hub.get_channel_detail, "feishu")
        return JSONResponse({"config": detail["config"], "status": detail["status"]})
    body = await _object_body(request)
    if "allowed_open_ids" in body and "allowed_peers" not in body:
        body = {**body, "allowed_peers": body["allowed_open_ids"]}
    detail = await run_in_threadpool(hub.update_channel, "feishu", body)
    return JSONResponse({"config": detail["config"], "status": detail["status"]})


async def _feishu_status_compat(request: Request) -> JSONResponse:
    st = await run_in_threadpool(request.app.state.channel_hub.channel_status, "feishu")
    return JSONResponse(st)


async def _feishu_test_compat(request: Request) -> JSONResponse:
    body = await _object_body(request)
    peer = body.get("peer_id") or body.get("open_id")
    peer_id = peer if isinstance(peer, str) else None
    res = await run_in_threadpool(request.app.state.channel_hub.send_test, "feishu", peer_id)
    return JSONResponse(res)


async def _feishu_push_today_compat(request: Request) -> JSONResponse:
    body = await _object_body(request)
    peer = body.get("peer_id") or body.get("open_id")
    peer_id = peer if isinstance(peer, str) else None
    res = await run_in_threadpool(request.app.state.channel_hub.push_today, "feishu", peer_id)
    return JSONResponse(res)


def channel_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/channels", list_channels, methods=["GET"]),
        Route(f"{WORKSPACE_API}/channels/push-policy", channel_push_policy, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/channels/push-tick", channel_push_tick, methods=["POST"]),
        Route(f"{WORKSPACE_API}/channels/push-log", channel_push_log, methods=["GET"]),
        Route(f"{WORKSPACE_API}/channels/ops-policy", channel_ops_policy, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/channels/ops-services", channel_ops_services, methods=["GET"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}", channel_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}/status", channel_status, methods=["GET"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}/allow-peer", channel_allow_peer, methods=["POST"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}/test", channel_test, methods=["POST"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}/push-today", channel_push_today, methods=["POST"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}/auth/qr", channel_auth_qr, methods=["POST"]),
        Route(f"{WORKSPACE_API}/channels/{{channel_id}}/auth/qr/status", channel_auth_qr_status, methods=["GET"]),
        # 兼容别名
        Route(f"{WORKSPACE_API}/feishu/bot", _feishu_setting_compat, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/feishu/bot/status", _feishu_status_compat, methods=["GET"]),
        Route(f"{WORKSPACE_API}/feishu/bot/test", _feishu_test_compat, methods=["POST"]),
        Route(f"{WORKSPACE_API}/feishu/bot/push-today", _feishu_push_today_compat, methods=["POST"]),
    ]
