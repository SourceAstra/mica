"""睡梦调优 HTTP 接口（只读获取、手动刷新、实时预演、应用、差量撤销）。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.api.workspace import _object_body
from mica.knowledge.workspace import WorkspaceError


async def get_sleep_tuning(request: Request) -> JSONResponse:
    raw_days = request.query_params.get("window_days")
    window_days = int(raw_days) if raw_days and raw_days.isdecimal() else None
    data = await run_in_threadpool(request.app.state.sleep_tuning.get_plan, window_days=window_days)
    return JSONResponse(data)


async def refresh_sleep_tuning(request: Request) -> JSONResponse:
    body = await _object_body(request)
    use_model = bool(body.get("use_model", True))
    force = bool(body.get("force", True))
    raw_days = body.get("window_days")
    window_days = int(raw_days) if isinstance(raw_days, int) else None
    disc = getattr(request.app.state, "discovery", None)
    budget_day = disc.sleep_day() if disc is not None and hasattr(disc, "sleep_day") else None
    data = await run_in_threadpool(
        request.app.state.sleep_tuning.refresh,
        use_model=use_model,
        force=force,
        window_days=window_days,
        budget_day=budget_day,
    )
    return JSONResponse(data)


async def preview_sleep_tuning(request: Request) -> JSONResponse:
    body = await _object_body(request)
    data = await run_in_threadpool(request.app.state.sleep_tuning.preview, body)
    return JSONResponse(data)


async def apply_sleep_tuning(request: Request) -> JSONResponse:
    body = await _object_body(request)
    data = await run_in_threadpool(request.app.state.sleep_tuning.apply, body)
    return JSONResponse(data)


async def revert_sleep_tuning(request: Request) -> JSONResponse:
    body = await _object_body(request)
    batch_id = request.path_params["batch_id"]
    item_key = str(body.get("item_key") or "").strip()
    if not batch_id:
        raise WorkspaceError("缺少 batch_id", 422)
    data = await run_in_threadpool(
        request.app.state.sleep_tuning.revert,
        batch_id,
        item_key=item_key,
    )
    return JSONResponse(data)


async def trial_sleep_tuning_query(request: Request) -> JSONResponse:
    body = await _object_body(request)
    source_id = str(body.get("source_id") or "").strip()
    new_query = str(body.get("new_query") or "").strip()
    if not source_id or not new_query:
        raise WorkspaceError("缺少 source_id 或 new_query", 422)
    data = await run_in_threadpool(request.app.state.sleep_tuning.trial_query, source_id, new_query)
    return JSONResponse(data)


def sleep_tuning_routes() -> list[Route]:
    return [
        Route("/api/v1/sleep/tuning", get_sleep_tuning, methods=["GET"]),
        Route("/api/v1/sleep/tuning/refresh", refresh_sleep_tuning, methods=["POST"]),
        Route("/api/v1/sleep/tuning/preview", preview_sleep_tuning, methods=["POST"]),
        Route("/api/v1/sleep/tuning/trial", trial_sleep_tuning_query, methods=["POST"]),
        Route("/api/v1/sleep/tuning/apply", apply_sleep_tuning, methods=["POST"]),
        Route("/api/v1/sleep/tuning/revert/{batch_id}", revert_sleep_tuning, methods=["POST"]),
    ]
