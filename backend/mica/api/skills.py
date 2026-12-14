"""声明式技能只读查询 HTTP 路由（/api/v1/skills*，不向前端开放写磁盘配置）。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import WORKSPACE_API
from mica.core.primitives import WorkspaceError
from mica.skills.registry import SkillRegistry


def _registry(request: Request) -> SkillRegistry:
    reg = getattr(request.app.state, "skills", None)
    if reg is None:
        reg = SkillRegistry(request.app.state.workspace.root)
        request.app.state.skills = reg
    return reg


async def list_skills(request: Request) -> JSONResponse:
    slot = str(request.query_params.get("slot") or "").strip()
    reg = _registry(request)
    data = await run_in_threadpool(reg.list_skills, slot)
    return JSONResponse(data)


async def get_skill(request: Request) -> JSONResponse:
    slot = request.path_params["slot"]
    name = request.path_params["name"]
    reg = _registry(request)
    spec = await run_in_threadpool(reg.get_skill, slot, name)
    if spec is None:
        raise WorkspaceError(f"未找到技能：{slot}/{name}", 404)
    return JSONResponse(
        {
            "slot": spec.slot,
            "name": spec.name,
            "source": spec.source,
            "raw_markdown": spec.raw_markdown,
            "meta": spec.to_meta_dict(),
        }
    )


def skill_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/skills", list_skills, methods=["GET"]),
        Route(f"{WORKSPACE_API}/skills/{{slot}}/{{name}}", get_skill, methods=["GET"]),
    ]
