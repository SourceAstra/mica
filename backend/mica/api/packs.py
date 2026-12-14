"""脱敏知识配置包（Knowledge Pack）分享导出、单一入口安装与生命周期管理接口。"""

from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.knowledge.workspace import WorkspaceError
from mica.packs.codec import MAX_PACK_BYTES, parse_pack_text

_BODY_LIMIT = MAX_PACK_BYTES * 3  # pack 与 raw_toml 可能同时随请求体回传


def _resolve_pack_input(packs_store: Any, body: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    raw_toml = body.get("raw_toml")
    if isinstance(raw_toml, str) and raw_toml.strip():
        return parse_pack_text(raw_toml, filename="pack.toml")  # 以原文为准，忽略可能被篡改的分离 pack
    pack = body.get("pack")
    if isinstance(pack, dict):
        return pack, None
    raw_text = body.get("raw_text")
    if isinstance(raw_text, str) and raw_text.strip():
        return parse_pack_text(
            raw_text,
            filename=_field(body, "filename"),
            default_domain=_field(body, "default_domain") or "未分类",
        )
    remote_url = _field(body, "url")
    if remote_url:
        parsed_pack, raw_toml, _ = packs_store.fetch_remote_pack(remote_url)
        return parsed_pack, raw_toml
    raise WorkspaceError("请上传文件、粘贴知识包内容（TOML / JSON / OPML），或输入公开 HTTPS 链接", 422)


async def export_pack(request: Request) -> JSONResponse:
    body = await _object_body(request)
    domains = body.get("domains")
    if not isinstance(domains, list) or not domains:
        raise WorkspaceError("请至少选择一个领域导出知识包", 422)
    roles = body.get("roles")
    res = await run_in_threadpool(
        request.app.state.packs.export_pack,
        name=_field(body, "name") or "mica-pack",
        domains=[str(d) for d in domains],
        fmt=_field(body, "format") or "toml",
        description=_field(body, "description"),
        roles=roles if isinstance(roles, list) else None,
    )
    return JSONResponse(res)


async def preview_import(request: Request) -> JSONResponse:
    body = await _object_body(request, _BODY_LIMIT)

    def _run() -> dict[str, Any]:
        pack, raw_toml = _resolve_pack_input(request.app.state.packs, body)
        preview = request.app.state.packs.preview_import(pack, raw_toml=raw_toml)
        if raw_toml is not None:
            preview["resolved_raw_toml"] = raw_toml
        preview["resolved_pack"] = pack
        return preview

    return JSONResponse(await run_in_threadpool(_run))


async def apply_import(request: Request) -> JSONResponse:
    body = await _object_body(request, _BODY_LIMIT)

    def _run() -> dict[str, Any]:
        pack, raw_toml = _resolve_pack_input(request.app.state.packs, body)
        return request.app.state.packs.apply_import(
            pack,
            confirm=body.get("confirm") is True,
            install_catalog=body.get("install_catalog", True) is not False,
            sync_sources=body.get("sync_sources", True) is not False,
            raw_toml=raw_toml,
        )

    return JSONResponse(await run_in_threadpool(_run))


async def installed_packs(request: Request) -> JSONResponse:
    return JSONResponse(await run_in_threadpool(request.app.state.packs.list_installed_packs))


async def pack_content(request: Request) -> JSONResponse:
    source = request.path_params["source"]
    filename = request.path_params["filename"]
    return JSONResponse(await run_in_threadpool(request.app.state.packs.read_pack_text, source, filename))


async def uninstall_pack(request: Request) -> JSONResponse:
    filename = request.path_params["filename"]
    return JSONResponse(await run_in_threadpool(request.app.state.packs.uninstall_pack, filename))


def pack_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/packs/export", export_pack, methods=["POST"]),
        Route(f"{WORKSPACE_API}/packs/import/preview", preview_import, methods=["POST"]),
        Route(f"{WORKSPACE_API}/packs/import/apply", apply_import, methods=["POST"]),
        Route(f"{WORKSPACE_API}/packs/installed", installed_packs, methods=["GET"]),
        Route(f"{WORKSPACE_API}/packs/installed/{{filename:str}}", uninstall_pack, methods=["DELETE"]),
        Route(f"{WORKSPACE_API}/packs/content/{{source:str}}/{{filename:str}}", pack_content, methods=["GET"]),
    ]
