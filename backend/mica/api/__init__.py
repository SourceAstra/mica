"""Mica HTTP/SSE API package."""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route as StarletteRoute, get_name

from mica.knowledge.cancellation import OPERATIONS, OperationCancelled, bind_token

# 操作 id 由前端生成（每次 AI 调用一个新值），只做长度约束，避免被当成任意键堆积。
_OPERATION_ID_MAX = 80


async def cancel_operation(request: Request) -> Response:
    """前端点「停止」时调用：标记该操作已取消，服务端在下个检查点中止。"""
    operation = str(request.path_params["operation_id"]).strip()
    return JSONResponse({"ok": True, "stopped": OPERATIONS.cancel(operation[:_OPERATION_ID_MAX])})


async def _release_when_done(stream: AsyncIterator[Any], release: Callable[[], None]) -> AsyncIterator[Any]:
    """流式响应的收尾：响应体发完、被关闭或被取消时才注销操作。"""
    try:
        async for chunk in stream:
            yield chunk
    finally:
        release()


class Route(StarletteRoute):
    """Register an async Mica handler with Starlette's Request/Response contract.

    请求带 X-Mica-Operation 请求头时，为这次请求登记一个取消令牌并绑进上下文：
    run_in_threadpool 会把上下文带进工作线程，模型网关据此在调用前后检查是否已被用户停止。
    """

    def __init__(
        self,
        path: str,
        endpoint: Callable[[Request], Awaitable[Response]],
        **options: Any,
    ) -> None:
        # This package initializer ships as Python source in Cython builds.
        # Starlette recognizes the wrapper as a Python function.
        async def handle_request(request: Request) -> Response:
            operation = request.headers.get("x-mica-operation", "").strip()[:_OPERATION_ID_MAX]
            if not operation:
                return await endpoint(request)
            token = OPERATIONS.begin(operation)
            release = lambda: OPERATIONS.finish(operation)
            try:
                with bind_token(token):
                    response = await endpoint(request)
            except OperationCancelled:
                # 客户端通常已经中止了这次请求，这里的响应只是兜底。
                release()
                return JSONResponse(
                    {"ok": False, "error": "操作已停止", "cancelled": True}, status_code=499
                )
            except BaseException:
                release()
                raise
            # SSE 这类流式接口的活在响应阶段才干：等响应体结束再注销，否则停止指令找不到令牌。
            if isinstance(response, StreamingResponse):
                response.body_iterator = _release_when_done(response.body_iterator, release)
            else:
                release()
            return response

        handle_request.__name__ = get_name(endpoint)
        super().__init__(path, handle_request, **options)
        self.endpoint = endpoint
