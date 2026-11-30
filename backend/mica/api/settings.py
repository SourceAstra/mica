"""模型、搜索、二元自治模式与自动处理日志接口。"""

import asyncio

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.knowledge import worker_settings
from mica.knowledge.wechat_mp import WeChatMPClient


async def model_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_setting, "model"))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_model, body))


async def output_language_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_output_language))
    return JSONResponse(await run_in_threadpool(store.update_output_language, await _object_body(request)))


async def search_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_setting, "search"))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_search, body))


async def budgets_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_budgets))
    return JSONResponse(await run_in_threadpool(store.update_budgets, await _object_body(request)))


async def workers_setting(request: Request) -> JSONResponse:
    state = request.app.state
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(worker_settings.get_settings, state.workspace))
    result = await run_in_threadpool(worker_settings.update_settings, state.workspace, await _object_body(request))
    waiting = state.worker_schedule_changed
    state.worker_schedule_changed = asyncio.Event()
    waiting.set()
    return JSONResponse(result)


async def discovery_setting(request: Request) -> JSONResponse:
    discovery = request.app.state.discovery
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(discovery.overview))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(discovery.configure, body))


async def test_connection(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.test_connection, _field(body, "kind")
    )
    return JSONResponse(res)


async def autonomy_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_autonomy))
    body = await _object_body(request)
    res = await run_in_threadpool(
        store.set_autonomy,
        mode=_field(body, "mode"),
        revision_id=body.get("revision_id") if isinstance(body.get("revision_id"), str) else None,
    )
    return JSONResponse(res)


async def autonomy_logs(request: Request) -> JSONResponse:
    logs = await run_in_threadpool(request.app.state.settings.list_autonomy_logs)
    return JSONResponse({"logs": logs})


async def undo_autonomy_log(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.settings.undo_autonomy_log, request.path_params["log_id"]
    )
    return JSONResponse(res)


async def model_pool(request: Request) -> JSONResponse:
    """读取或保存多模型池及激活模型配置。"""
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_model_pool))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.save_model_pool, body))


async def discover_models_endpoint(request: Request) -> JSONResponse:
    """根据 Base URL 与 API Key / $环境变量名实时探测可用模型列表。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.discover_models,
        base_url=_field(body, "base_url"),
        protocol=_field(body, "protocol"),
        api_key=_field(body, "api_key"),
        api_key_env=_field(body, "api_key_env"),
        existing_uid=_field(body, "existing_uid"),
    )
    return JSONResponse(res)


async def test_model_endpoint(request: Request) -> JSONResponse:
    """对模型池中的模型配置执行最小对话探活。"""
    body = await _object_body(request)
    res = await run_in_threadpool(request.app.state.settings.test_model_entry, body)
    return JSONResponse(res)


async def tavily_pool_status(request: Request) -> JSONResponse:
    """查看 Tavily 多 Key 资源池与本月小黑屋状态。"""
    res = await run_in_threadpool(request.app.state.settings.get_tavily_pool_status)
    return JSONResponse(res)


async def test_tavily_pool_endpoint(request: Request) -> JSONResponse:
    """探测 Tavily 资源池可用性（支持单槽位或全池自动切换探测）。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.test_tavily_pool,
        fingerprint=_field(body, "fingerprint"),
        query=_field(body, "query") or "open source knowledge base",
    )
    return JSONResponse(res)


async def jail_tavily_key_endpoint(request: Request) -> JSONResponse:
    """手动将指定 Tavily Key 关入本月小黑屋。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.jail_tavily_key,
        _field(body, "fingerprint"),
        reason=_field(body, "reason") or "手动移入本月小黑屋",
    )
    return JSONResponse(res)


async def release_tavily_keys_endpoint(request: Request) -> JSONResponse:
    """将指定或全部 Tavily Key 移出本月小黑屋。"""
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.settings.release_tavily_keys,
        fingerprint=_field(body, "fingerprint"),
        release_all=body.get("all") is True,
    )
    return JSONResponse(res)


async def query_search_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(request.app.state.settings.search_query,
        _field(body, "query"), max_results=body.get("max_results"),
        days=body.get("days"),
        topic=_field(body, "topic") or "general", search_depth=_field(body, "search_depth") or "basic")
    return JSONResponse(result)


async def query_tavily_endpoint(request: Request) -> JSONResponse:
    """执行公开关键词检索（支持自动切换顺延并将耗尽 Key 关入本月小黑屋）。"""
    body = await _object_body(request)
    raw_max, days = body.get("max_results"), body.get("days")
    res = await run_in_threadpool(
        request.app.state.settings.tavily_search,
        _field(body, "query"),
        max_results=raw_max if type(raw_max) is int else None,
        days=days if type(days) is int else None,
        topic=_field(body, "topic") or "general",
        search_depth=_field(body, "search_depth") or "basic",
    )
    return JSONResponse(res)


async def domain_prompts_setting(request: Request) -> JSONResponse:
    """读取或保存领域提示词与核心/排除关键词配置。"""
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_domain_prompts))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_domain_prompts, body))


async def generate_domain_prompts_endpoint(request: Request) -> JSONResponse:
    """根据人物画像（P01 剥离私有约束）自动生成跨领域提示词与关键词策略。"""
    body = await _object_body(request)

    def _run() -> dict:
        prof = body.get("profile")
        if not isinstance(prof, dict) or not prof.get("domains"):
            snap = request.app.state.profiles.snapshot()
            active_or_draft = snap.get("draft") or snap.get("active")
            prof = (active_or_draft or {}).get("profile") or {}
        return request.app.state.settings.generate_domain_prompts(prof)

    return JSONResponse(await run_in_threadpool(_run))


async def wechat_setting(request: Request) -> JSONResponse:
    store = request.app.state.settings
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_wechat_mp))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_wechat_mp, body))


async def test_wechat_setting(request: Request) -> JSONResponse:
    await _object_body(request)

    def _run() -> dict:
        app_id, app_secret, _cfg = request.app.state.settings.resolve_wechat_credentials()
        token = WeChatMPClient.get_access_token(app_id, app_secret)
        return {
            "ok": True,
            "message": f"微信公众号凭证校验成功（access_token 已获取，前缀 {token[:6]}...）",
        }

    return JSONResponse(await run_in_threadpool(_run))


def settings_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/settings/output-language", output_language_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/model", model_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/search", search_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/budgets", budgets_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/workers", workers_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/discovery", discovery_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/prompts", domain_prompts_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/wechat", wechat_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/settings/wechat/test", test_wechat_setting, methods=["POST"]),
        Route(
            f"{WORKSPACE_API}/settings/prompts/generate",
            generate_domain_prompts_endpoint,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/settings/test-connection", test_connection, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/pool", tavily_pool_status, methods=["GET"]),
        Route(f"{WORKSPACE_API}/search/tavily/test", test_tavily_pool_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/jail", jail_tavily_key_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/release", release_tavily_keys_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/query", query_search_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/search/tavily/query", query_tavily_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/models/pool", model_pool, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/models/discover", discover_models_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/models/test", test_model_endpoint, methods=["POST"]),
        Route(f"{WORKSPACE_API}/autonomy", autonomy_setting, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/autonomy/logs", autonomy_logs, methods=["GET"]),
        Route(
            f"{WORKSPACE_API}/autonomy/logs/{{log_id}}/undo",
            undo_autonomy_log,
            methods=["POST"],
        ),
    ]
