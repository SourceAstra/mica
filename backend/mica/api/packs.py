"""脱敏知识配置包（Knowledge Pack）导入导出接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.knowledge.workspace import WorkspaceError


async def export_pack(request: Request) -> JSONResponse:
    body = await _object_body(request)
    domains = body.get("domains")
    if not isinstance(domains, list) or not domains:
        raise WorkspaceError("请至少选择一个领域导出配置包", 422)
    res = await run_in_threadpool(
        request.app.state.packs.export_pack,
        name=_field(body, "name") or "mica-pack",
        domains=[str(d) for d in domains],
    )
    return JSONResponse(res)


async def preview_import(request: Request) -> JSONResponse:
    body = await _object_body(request)
    pack = body.get("pack")
    if not isinstance(pack, dict):
        raise WorkspaceError("配置包内容应为 JSON 对象", 422)
    return JSONResponse(
        await run_in_threadpool(request.app.state.packs.preview_import, pack)
    )


async def apply_import(request: Request) -> JSONResponse:
    body = await _object_body(request)
    pack = body.get("pack")
    if not isinstance(pack, dict):
        raise WorkspaceError("配置包内容应为 JSON 对象", 422)
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.packs.apply_import,
            pack,
            confirm=body.get("confirm") is True,
        )
    )


def pack_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/packs/export", export_pack, methods=["POST"]),
        Route(f"{WORKSPACE_API}/packs/import/preview", preview_import, methods=["POST"]),
        Route(f"{WORKSPACE_API}/packs/import/apply", apply_import, methods=["POST"]),
    ]
