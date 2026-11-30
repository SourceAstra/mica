"""外部只读连接器（Markdown/Obsidian/AstraWiki）与单向导出接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _field, _object_body


async def connectors(request: Request) -> JSONResponse:
    store = request.app.state.connectors
    if request.method == "GET":
        return JSONResponse({"connectors": await run_in_threadpool(store.list_connectors)})
    body = await _object_body(request)
    conn = await run_in_threadpool(
        store.register,
        name=_field(body, "name"),
        adapter=_field(body, "adapter"),
        scope_ref=_field(body, "scope_ref"),
    )
    return JSONResponse({"connector": conn})


async def probe_connector(request: Request) -> JSONResponse:
    conn = await run_in_threadpool(
        request.app.state.connectors.probe, request.path_params["connector_id"]
    )
    return JSONResponse({"connector": conn})


async def scan_connector(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.connectors.scan, request.path_params["connector_id"]
    )
    return JSONResponse(res)


async def revoke_connector(request: Request) -> JSONResponse:
    conn = await run_in_threadpool(
        request.app.state.connectors.revoke, request.path_params["connector_id"]
    )
    return JSONResponse({"connector": conn})


async def connector_documents(request: Request) -> JSONResponse:
    docs = await run_in_threadpool(
        request.app.state.connectors.list_documents, request.path_params["connector_id"]
    )
    return JSONResponse({"documents": docs})


async def import_dry_run(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.connectors.import_dry_run,
        connector_id=_field(body, "connector_id"),
        domain=_field(body, "domain"),
    )
    return JSONResponse(res)


async def import_approve(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.connectors.approve_import,
        request.path_params["run_id"],
        inventory_hash=_field(body, "inventory_hash"),
    )
    return JSONResponse(res)


async def export_bundle(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.connectors.export_bundle,
        domain=_field(body, "domain"),
        target_dir=_field(body, "target_dir"),
    )
    return JSONResponse(res)


def connector_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/connectors", connectors, methods=["GET", "POST"]),
        Route(
            f"{WORKSPACE_API}/connectors/{{connector_id}}/probe",
            probe_connector,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/connectors/{{connector_id}}/scan",
            scan_connector,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/connectors/{{connector_id}}/revoke",
            revoke_connector,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/connectors/{{connector_id}}/documents",
            connector_documents,
            methods=["GET"],
        ),
        Route(f"{WORKSPACE_API}/imports", import_dry_run, methods=["POST"]),
        Route(
            f"{WORKSPACE_API}/imports/{{run_id}}/approve",
            import_approve,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/exports", export_bundle, methods=["POST"]),
    ]
