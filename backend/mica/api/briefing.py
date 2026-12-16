"""每日智库简报、发现信号聚簇、信号反馈与个人认知画像 API。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.api.reading_reports import attach_card_claims
from mica.api.workspace import _field, _object_body, _optional_topics
from mica.knowledge.workspace import WorkspaceError


async def today_briefing(request: Request) -> JSONResponse:
    domain = request.query_params.get("domain", "")
    day = request.query_params.get("day") or None
    data = await run_in_threadpool(
        request.app.state.briefing.today_briefing, domain=domain, day=day,
        unrated_only=request.query_params.get("unrated_only") == "1",
    )
    await run_in_threadpool(attach_card_claims, request.app.state,
                            (card for key in ("signals", "today_signals", "recent_signals") for card in data[key]))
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
        unrated_only=q.get("unrated_only") == "1",
    )
    await run_in_threadpool(attach_card_claims, request.app.state, data["clusters"])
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
        topics=_optional_topics(body),
        domain_hint=str(body.get("domain") or ""),
    )
    candidate_id = res.pop("reading_candidate_id", None)
    material_revision = res.pop("reading_material_revision", None)
    if not res.get("already_kept") or candidate_id:
        await run_in_threadpool(
            request.app.state.reading_sources.link_kept_item, "signal_cluster", cluster_id, res["item"],
            reading_candidate_id=candidate_id, material_revision=material_revision,
        )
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
    return JSONResponse({"taste": data, "unseen_sleep_update": data.get("unseen_sleep_update")})


async def taste_public_context(request: Request) -> JSONResponse:
    return JSONResponse({"context": await run_in_threadpool(request.app.state.taste.public_prompt_context)})


async def acknowledge_taste_sleep(request: Request) -> JSONResponse:
    if request.headers.get("content-type"):
        await _object_body(request)
    elif await request.body():
        raise WorkspaceError("请求格式应为 JSON", 415)
    data = await run_in_threadpool(request.app.state.taste.acknowledge_sleep_update)
    return JSONResponse({"taste": data})


async def taste_sleep_log(request: Request) -> JSONResponse:
    raw_limit = request.query_params.get("limit", "7")
    try:
        limit = max(1, min(30, int(raw_limit)))
    except ValueError as exc:
        raise WorkspaceError("limit 参数必须为整数", 400) from exc
    logs = await run_in_threadpool(request.app.state.taste.sleep_logs, limit=limit)
    return JSONResponse({"logs": logs})


async def update_taste_preferences(request: Request) -> JSONResponse:
    body = await _object_body(request)
    rev = body.get("revision")
    if type(rev) is not int:
        raise WorkspaceError("画像版本号必须为整数", 422)
    add_concepts = body.get("add_concepts")
    if add_concepts is None and isinstance(body.get("add_concept"), dict):
        add_concepts = [body["add_concept"]]
    undo_sleep_item = body.get("undo_sleep_item")
    if undo_sleep_item is not None and not isinstance(undo_sleep_item, dict):
        raise WorkspaceError("撤销项格式无效", 422)
    data = await run_in_threadpool(
        request.app.state.taste.update_preferences,
        revision=rev,
        topic_updates=body.get("topic_updates"),
        exploration_quota=body.get("exploration_quota"),
        add_concepts=add_concepts,
        flip_concept=_field(body, "flip_concept") or None,
        forget_signal_type=_field(body, "forget_signal_type") or None,
        undo_sleep_item=undo_sleep_item,
    )
    return JSONResponse({"taste": data})


async def taste_history(request: Request) -> JSONResponse:
    raw_limit = request.query_params.get("limit", "10")
    try:
        limit = max(1, min(30, int(raw_limit)))
    except ValueError as exc:
        raise WorkspaceError("limit 参数必须为整数", 400) from exc
    items = await run_in_threadpool(request.app.state.taste.history, limit=limit)
    return JSONResponse({"history": items})


async def rollback_taste(request: Request) -> JSONResponse:
    body = await _object_body(request)
    target_rev = body.get("target_revision")
    if type(target_rev) is not int:
        raise WorkspaceError("目标版本号必须为整数", 422)
    rev = body.get("revision")
    if rev is not None and type(rev) is not int:
        raise WorkspaceError("当前版本号必须为整数", 422)
    data = await run_in_threadpool(
        request.app.state.taste.rollback, target_revision=target_rev, revision=rev
    )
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
    data = await run_in_threadpool(request.app.state.taste.recompute_local)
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


async def update_sleep_action(request: Request) -> JSONResponse:
    body = await _object_body(request)
    review = request.app.state.discovery.sleep_review
    if review is None:
        raise WorkspaceError("每日睡梦尚未启用", 409)
    data = await run_in_threadpool(review.set_action, request.path_params["action_id"], body.get("decision"))
    return JSONResponse(data)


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
        Route("/api/v1/taste-model/public-context", taste_public_context, methods=["GET"]),
        Route("/api/v1/taste-model/acknowledge", acknowledge_taste_sleep, methods=["POST"]),
        Route("/api/v1/taste-model/sleep-log", taste_sleep_log, methods=["GET"]),
        Route("/api/v1/taste-model/sleep-actions/{action_id}", update_sleep_action, methods=["POST"]),
        Route("/api/v1/taste-model/preferences", update_taste_preferences, methods=["PATCH"]),
        Route("/api/v1/taste-model/history", taste_history, methods=["GET"]),
        Route("/api/v1/taste-model/rollback", rollback_taste, methods=["POST"]),
        Route("/api/v1/taste-model/rules", update_taste_rules, methods=["PUT"]),
        Route("/api/v1/taste-model/concepts/forget", forget_taste_concept, methods=["POST"]),
        Route("/api/v1/taste-model/evolve", evolve_taste, methods=["POST"]),
    ]
