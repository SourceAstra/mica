"""只读 MCP JSON-RPC 2.0 与工具元信息接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _object_body
from mica.mcp_server import TOOLS


async def mcp_tools(_request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "tools": TOOLS,
            "stdio_command": "python3 -m mica.mcp_server",
            "readonly": True,
        }
    )


async def mcp_rpc(request: Request) -> JSONResponse:
    body = await _object_body(request)
    resp = await run_in_threadpool(request.app.state.mcp.handle_jsonrpc, body)
    return JSONResponse(resp)


def mcp_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/mcp/tools", mcp_tools, methods=["GET"]),
        Route(f"{WORKSPACE_API}/mcp", mcp_rpc, methods=["POST"]),
    ]
