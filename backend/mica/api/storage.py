"""存储占用、配额、GC Dry-Run/独占清理与工作区备份接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.knowledge.workspace import WorkspaceError


async def storage_usage(request: Request) -> JSONResponse:
    return JSONResponse(await run_in_threadpool(request.app.state.storage.usage))


async def storage_quota(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.storage.update_quota,
        soft_limit_mb=body.get("soft_limit_mb"),
        hard_limit_mb=body.get("hard_limit_mb"),
    )
    return JSONResponse(res)


async def gc_preview(request: Request) -> JSONResponse:
    return JSONResponse(await run_in_threadpool(request.app.state.storage.gc_preview))


async def gc_approve(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.storage.gc_execute,
        request.path_params["plan_id"],
        confirm=body.get("confirm") is True,
    )
    return JSONResponse(res)


async def backups(request: Request) -> JSONResponse:
    store = request.app.state.storage
    if request.method == "GET":
        return JSONResponse({"backups": await run_in_threadpool(store.list_backups)})
    return JSONResponse({"backup": await run_in_threadpool(store.create_backup)})


async def verify_backup(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.storage.verify_backup, _field(body, "filename")
    )
    return JSONResponse({"verified": res})


# ===== 清理中心 =====
def _window_days(value: object, default: int) -> int:
    """窗口天数：None → 默认；非法/负数 → 422（负窗会误删新鲜数据，绝不宽容）。"""
    if value is None:
        return default
    try:
        if isinstance(value, (bool, float)):
            raise ValueError
        n = int(value)
    except (TypeError, ValueError):
        raise WorkspaceError("保留窗口须为整数天数", 422)
    if n < 0 or n > 3650:
        raise WorkspaceError("保留窗口须在 0–3650 天之间", 422)
    return n


async def cleanup_preview(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.storage.cleanup_preview,
        filtered_days=_window_days(body.get("filtered_days"), 14),
        stale_days=_window_days(body.get("stale_days"), 30),
    )
    return JSONResponse(res)


async def cleanup_execute(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_cats = body.get("categories")
    cats = [str(c) for c in raw_cats if str(c).strip()] if isinstance(raw_cats, list) else []
    snapshots = body.get("snapshots")
    if not isinstance(snapshots, dict) or any(not snapshots.get(c) for c in cats):
        raise WorkspaceError("请重新预览清理范围", 409)
    keys = body.get("keys", {})
    if not isinstance(keys, dict) or not all(
        isinstance(v, list) and all(isinstance(k, str) for k in v) for v in keys.values()
    ):
        raise WorkspaceError("清理明细格式无效", 422)
    # 备份类别必须显式逐项给出 key，不允许整类清空
    if "backups" in cats and not (keys and keys.get("backups")):
        raise WorkspaceError("备份清理必须逐项指定要删除的文件", 422)
    res = await run_in_threadpool(
        request.app.state.storage.cleanup_execute,
        categories=cats,
        keys=keys,
        snapshots=snapshots,
        filtered_days=_window_days(body.get("filtered_days"), 14),
        stale_days=_window_days(body.get("stale_days"), 30),
        confirm=body.get("confirm") is True,
    )
    return JSONResponse(res)


async def cleanup_journal(request: Request) -> JSONResponse:
    res = await run_in_threadpool(request.app.state.storage.cleanup_journal, 30)
    return JSONResponse({"journal": res})


def storage_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/storage/usage", storage_usage, methods=["GET"]),
        Route(f"{WORKSPACE_API}/storage/quota", storage_quota, methods=["PUT"]),
        Route(f"{WORKSPACE_API}/storage/gc/preview", gc_preview, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/gc/{{plan_id}}/approve", gc_approve, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/backups", backups, methods=["GET", "POST"]),
        Route(f"{WORKSPACE_API}/storage/backups/verify", verify_backup, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/cleanup/preview", cleanup_preview, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/cleanup/execute", cleanup_execute, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/cleanup/journal", cleanup_journal, methods=["GET"]),
    ]
