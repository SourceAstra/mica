"""Check startup HTTP endpoints with the packaged Python and backend."""

import asyncio
import os
from tempfile import TemporaryDirectory

import httpx


async def verify_bootstrap() -> None:
    from mica import __version__
    from mica.main import app

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8961",
    ) as client:
        response = await client.get("/api/v1/health")
        response.raise_for_status()
        health = response.json()
        if (
            not isinstance(health, dict)
            or health.get("ok") is not True
            or health.get("app") != "mica"
            or health.get("version") != __version__
        ):
            raise RuntimeError("Packaged Mica did not report ready with the installed version")

        for path in ("/onboarding", "/models/pool", "/settings/prompts", "/catalog/domains"):
            response = await client.get("/api/v1" + path)
            response.raise_for_status()

    print("Packaged startup HTTP endpoints are ready:", __version__)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="mica-api-") as data_dir:
        os.environ["MICA_DATA_DIR"] = data_dir
        asyncio.run(verify_bootstrap())
