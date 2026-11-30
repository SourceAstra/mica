"""存储占用、配额、GC Dry-Run/独占清理与工作区备份接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _field, _object_body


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


def storage_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/storage/usage", storage_usage, methods=["GET"]),
        Route(f"{WORKSPACE_API}/storage/quota", storage_quota, methods=["PUT"]),
        Route(f"{WORKSPACE_API}/storage/gc/preview", gc_preview, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/gc/{{plan_id}}/approve", gc_approve, methods=["POST"]),
        Route(f"{WORKSPACE_API}/storage/backups", backups, methods=["GET", "POST"]),
        Route(f"{WORKSPACE_API}/storage/backups/verify", verify_backup, methods=["POST"]),
    ]
