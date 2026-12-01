"""每日智库简报、发现信号聚簇、信号反馈与个人认知画像 API。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mica.api.workspace import _field, _object_body
from mica.knowledge.workspace import WorkspaceError


async def today_briefing(request: Request) -> JSONResponse:
    domain = request.query_params.get("domain", "")
    day = request.query_params.get("day") or None
    data = await run_in_threadpool(
        request.app.state.briefing.today_briefing, domain=domain, day=day
    )
    return JSONResponse(data)


async def refresh_briefing(request: Request) -> JSONResponse:
    await _object_body(request)
    res = await run_in_threadpool(request.app.state.briefing.build_due, force=True)
    return JSONResponse(res)


async def radar_clusters(request: Request) -> JSONResponse:
    q = request.query_params
    data = await run_in_threadpool(
        request.app.state.briefing.radar_clusters,
        domain=q.get("domain", ""),
        tier=q.get("tier", ""),
        query=q.get("q", ""),
        include_exploration=q.get("include_exploration", "1") != "0",
        scope=q.get("scope", "discover"),
        date_range=q.get("range", ""),
        day=q.get("day", ""),
        source_id=q.get("source_id", ""),
    )
    return JSONResponse(data)


async def signal_feedback(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.briefing.submit_feedback,
        request.path_params["cluster_id"],
        verdict=_field(body, "verdict"),
        reason=_field(body, "reason"),
    )
    return JSONResponse(res)


async def signal_keep(request: Request) -> JSONResponse:
    body = await _object_body(request)
    cluster_id = request.path_params["cluster_id"]
    res = await run_in_threadpool(
        request.app.state.briefing.keep_signal,
        cluster_id,
        request_id=_field(body, "request_id"),
    )
    await run_in_threadpool(
        request.app.state.reading_sources.link_kept_item, "signal_cluster", cluster_id, res["item"]
    )
    candidate_id = res.pop("reading_candidate_id", None)
    material_revision = res.pop("reading_material_revision", None)
    if not res.get("already_kept") and candidate_id:
        await run_in_threadpool(request.app.state.usage.record_candidate_kept, candidate_id,
                                material_revision=material_revision)
    return JSONResponse(res)


async def signal_restore(request: Request) -> JSONResponse:
    await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.briefing.restore_signal,
        request.path_params["cluster_id"],
    )
    return JSONResponse(res)


async def signal_draft(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.briefing.draft_from_signal,
        request.path_params["cluster_id"],
        kind=_field(body, "kind") or "research_memo",
        title=_field(body, "title"),
        request_id=_field(body, "request_id"),
        task_profile=request.state.active_profile,
    )
    return JSONResponse(res)


async def usage_cite(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.briefing.record_citation,
        target_type=_field(body, "target_type"),
        target_id=_field(body, "target_id"),
        output_id=_field(body, "output_id"),
    )
    return JSONResponse(res)


async def taste_model(request: Request) -> JSONResponse:
    data = await run_in_threadpool(request.app.state.taste.current)
    return JSONResponse({"taste": data})


async def update_taste_rules(request: Request) -> JSONResponse:
    body = await _object_body(request)
    rev = body.get("revision")
    if type(rev) is not int:
        raise WorkspaceError("画像版本号必须为整数", 422)
    rules = body.get("rules")
    if not isinstance(rules, list):
        raise WorkspaceError("条款列表格式无效", 422)
    data = await run_in_threadpool(
        request.app.state.taste.update_rules, revision=rev, rules=rules
    )
    return JSONResponse({"taste": data})


async def evolve_taste(request: Request) -> JSONResponse:
    await _object_body(request)
    data = await run_in_threadpool(request.app.state.taste.evolve_if_due, force=True)
    return JSONResponse({"taste": data})


async def forget_taste_concept(request: Request) -> JSONResponse:
    body = await _object_body(request)
    rev = body.get("revision")
    if type(rev) is not int:
        raise WorkspaceError("画像版本号必须为整数", 422)
    concept = _field(body, "concept")
    if not concept:
        raise WorkspaceError("概念名称不能为空", 422)
    data = await run_in_threadpool(
        request.app.state.taste.forget_concept, revision=rev, concept=concept
    )
    return JSONResponse({"taste": data})


def briefing_routes() -> list[Route]:
    return [
        Route("/api/v1/briefing/today", today_briefing, methods=["GET"]),
        Route("/api/v1/briefing/refresh", refresh_briefing, methods=["POST"]),
        Route("/api/v1/radar/clusters", radar_clusters, methods=["GET"]),
        Route("/api/v1/signals/{cluster_id}/feedback", signal_feedback, methods=["POST"]),
        Route("/api/v1/signals/{cluster_id}/keep", signal_keep, methods=["POST"]),
        Route("/api/v1/signals/{cluster_id}/restore", signal_restore, methods=["POST"]),
        Route("/api/v1/signals/{cluster_id}/draft", signal_draft, methods=["POST"]),
        Route("/api/v1/usage/cite", usage_cite, methods=["POST"]),
        Route("/api/v1/taste-model", taste_model, methods=["GET"]),
        Route("/api/v1/taste-model/rules", update_taste_rules, methods=["PUT"]),
        Route("/api/v1/taste-model/concepts/forget", forget_taste_concept, methods=["POST"]),
        Route("/api/v1/taste-model/evolve", evolve_taste, methods=["POST"]),
    ]
