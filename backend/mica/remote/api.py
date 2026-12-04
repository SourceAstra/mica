"""A2 EasyTier 私有组网远程访问 HTTP 接口。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _object_body
from mica.remote.config import get_remote_access_config, update_remote_access_config


async def remote_access_setting(request: Request) -> JSONResponse:
    state = request.app.state
    if request.method == "GET":
        cfg = await run_in_threadpool(get_remote_access_config, state.workspace)
        return JSONResponse({"config": cfg, "status": state.remote_bridge.status()})

    body = await _object_body(request)
    cfg = await run_in_threadpool(update_remote_access_config, state.workspace, body)
    action = "start" if cfg["enabled"] else "stop"
    status = await state.remote_bridge.reconfigure(service_action=action)
    return JSONResponse({"config": cfg, "status": status})


async def remote_access_restart(request: Request) -> JSONResponse:
    state = request.app.state
    cfg = await run_in_threadpool(get_remote_access_config, state.workspace)
    status = await state.remote_bridge.reconfigure(service_action="restart")
    return JSONResponse({"config": cfg, "status": status})


async def remote_access_status(request: Request) -> JSONResponse:
    return JSONResponse(request.app.state.remote_bridge.status())


def remote_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/remote-access", remote_access_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/remote-access/restart", remote_access_restart, methods=["POST"]),
        Route(f"{WORKSPACE_API}/remote-access/status", remote_access_status, methods=["GET"]),
    ]
