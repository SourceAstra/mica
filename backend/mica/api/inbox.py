"""统一待办收件箱（派生视图）接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API, _object_body


async def inbox_list(request: Request) -> JSONResponse:
    show_all = request.query_params.get("all") == "1"
    data = await run_in_threadpool(
        request.app.state.inbox.list_items, limit=5, show_all=show_all
    )
    return JSONResponse(data)


async def inbox_snooze(request: Request) -> JSONResponse:
    body = await _object_body(request)
    hours = body.get("hours", 24)
    res = await run_in_threadpool(
        request.app.state.inbox.snooze,
        request.path_params["item_ref"],
        hours=hours if type(hours) is int else 24,
    )
    return JSONResponse(res)


def inbox_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/inbox", inbox_list, methods=["GET"]),
        Route(f"{WORKSPACE_API}/inbox/{{item_ref:path}}/snooze", inbox_snooze, methods=["POST"]),
    ]
