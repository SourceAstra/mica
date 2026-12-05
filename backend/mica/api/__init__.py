"""Mica HTTP/SSE API package."""

from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route as StarletteRoute, get_name


class Route(StarletteRoute):
    """Register an async Mica handler with Starlette's Request/Response contract."""

    def __init__(
        self,
        path: str,
        endpoint: Callable[[Request], Awaitable[Response]],
        **options: Any,
    ) -> None:
        # This package initializer ships as Python source in Cython builds.
        # Starlette recognizes the wrapper as a Python function.
        async def handle_request(request: Request) -> Response:
            return await endpoint(request)

        handle_request.__name__ = get_name(endpoint)
        super().__init__(path, handle_request, **options)
        self.endpoint = endpoint
