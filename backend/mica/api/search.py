"""检索引擎插件管理 HTTP API（查看 5 槽位能力、预检热切换、一键重建索引）。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.search.manager import PluginConfigError, get_plugin_manager


async def get_search_plugins(request: Request) -> JSONResponse:
    mgr = get_plugin_manager(request.app.state.workspace)
    data = await run_in_threadpool(mgr.status)
    return JSONResponse(data)


async def update_search_plugins(request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"detail": "请求体必须为有效 JSON"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"detail": "插件配置必须为 JSON 对象"}, status_code=422)
    mgr = get_plugin_manager(request.app.state.workspace)
    try:
        res = await run_in_threadpool(
            mgr.apply_config, payload, app_state=request.app.state
        )
    except PluginConfigError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=422)
    return JSONResponse(res)


async def reindex_search(request: Request) -> JSONResponse:
    full_rebuild = False
    try:
        body = await request.json()
        if isinstance(body, dict):
            full_rebuild = bool(body.get("full_rebuild", False))
    except Exception:
        pass
    mgr = get_plugin_manager(request.app.state.workspace)
    res = await run_in_threadpool(mgr.reindex, full_rebuild=full_rebuild)
    return JSONResponse(res)


def search_routes() -> list[Route]:
    return [
        Route("/api/v1/search/plugins", get_search_plugins, methods=["GET"]),
        Route("/api/v1/search/plugins", update_search_plugins, methods=["PUT"]),
        Route("/api/v1/search/plugins/reindex", reindex_search, methods=["POST"]),
    ]
