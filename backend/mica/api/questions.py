"""显式问题追踪与月度关注回顾 HTTP 边界。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.knowledge.workspace import WorkspaceError
from mica.api.workspace import _field, _object_body


async def questions(request: Request) -> JSONResponse:
    return JSONResponse(
        await run_in_threadpool(request.app.state.questions.list_questions)
    )


async def create(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.create,
        text=_field(body, "text"),
        keyword=_field(body, "keyword"),
        domain=_field(body, "domain"),
        origin=_field(body, "origin") or "user",
    )
    return JSONResponse({"question": question})


async def suggest(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.suggest,
        text=_field(body, "text"),
        public_query=_field(body, "public_query"),
        domain=_field(body, "domain"),
        origin=_field(body, "origin") or "qa_miss",
        session_id=_field(body, "session_id") or "default",
    )
    return JSONResponse({"question": question})


async def accept(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.accept,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
        public_query=_field(body, "public_query"),
        confirm=body.get("confirm") is True,
    )
    return JSONResponse({"question": question})


async def dismiss(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.dismiss,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
        reason=_field(body, "reason"),
    )
    kw = str(question.get("public_query") or "") if question.get("public_query_confirmed") else ""
    domain = str(question.get("domain") or "")
    await run_in_threadpool(
        request.app.state.usage.record_event,
        target_type="question",
        target_id=question["id"],
        release_id=question.get("revision_id", ""),
        action="question_dismiss",
        actor="user",
        visibility="public_source" if kw else "local_only",
        meta={"domain": domain, "title": kw[:120]} if kw else None,
    )
    return JSONResponse({"question": question})


async def insufficient(request: Request) -> JSONResponse:
    body = await _object_body(request)
    reason = _field(body, "reason")
    if type(body.get("cooldown_days", 14)) is not int:
        raise WorkspaceError("cooldown_days 必须为整数", 422)
    question = await run_in_threadpool(
        request.app.state.questions.mark_insufficient,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
        reason=reason,
        cooldown_days=body.get("cooldown_days", 14),
    )
    kw = str(question.get("public_query") or "") if question.get("public_query_confirmed") else ""
    domain = str(question.get("domain") or "")
    event = await run_in_threadpool(
        request.app.state.usage.record_event,
        target_type="question",
        target_id=question["id"],
        release_id=question.get("revision_id", ""),
        action="question_insufficient",
        actor="user",
        visibility="public_source" if kw else "local_only",
        meta={"domain": domain, "title": kw[:120]} if kw else None,
    )
    await run_in_threadpool(
        request.app.state.usage.record_feedback,
        target_type="question",
        target_id=question["id"],
        verdict="insufficient",
        reason=reason,
        actor="user",
        visibility="local_only",
    )
    await run_in_threadpool(request.app.state.taste.apply_usage_event, event)
    return JSONResponse({"question": question})


async def check(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.check,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
    )
    return JSONResponse({"question": question})


async def answer(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.answer,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
        knowledge_id=_field(body, "knowledge_id"),
        knowledge_revision_id=_field(body, "knowledge_revision_id"),
        confirm=body.get("confirm") is True,
    )
    await run_in_threadpool(
        request.app.state.usage.record_event,
        target_type="question",
        target_id=question["id"],
        release_id=question.get("revision_id", ""),
        action="question_closed",
        actor="user",
        visibility="public_source",
    )
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse({"question": question})


async def reopen(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.reopen,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
    )
    return JSONResponse({"question": question})


async def archive(request: Request) -> JSONResponse:
    body = await _object_body(request)
    question = await run_in_threadpool(
        request.app.state.questions.archive,
        request.path_params["question_id"],
        revision_id=_field(body, "revision_id"),
    )
    await run_in_threadpool(
        request.app.state.usage.record_event,
        target_type="question",
        target_id=question["id"],
        release_id=question.get("revision_id", ""),
        action="question_closed",
        actor="user",
        visibility="public_source",
    )
    await run_in_threadpool(request.app.state.taste.sync_static_profile)
    return JSONResponse({"question": question})


async def focus_review(request: Request) -> JSONResponse:
    review = await run_in_threadpool(
        request.app.state.questions.monthly_focus_review,
        request.app.state.usage,
        request.app.state.branches,
    )
    return JSONResponse({"review": review})


def question_routes() -> list[Route]:
    prefix = "/api/v1/questions"
    return [
        Route(prefix, questions, methods=["GET"]),
        Route(prefix, create, methods=["POST"]),
        Route(prefix + "/suggest", suggest, methods=["POST"]),
        Route(prefix + "/{question_id}/accept", accept, methods=["POST"]),
        Route(prefix + "/{question_id}/dismiss", dismiss, methods=["POST"]),
        Route(prefix + "/{question_id}/insufficient", insufficient, methods=["POST"]),
        Route(prefix + "/{question_id}/check", check, methods=["POST"]),
        Route(prefix + "/{question_id}/answer", answer, methods=["POST"]),
        Route(prefix + "/{question_id}/archive", archive, methods=["POST"]),
        Route(prefix + "/{question_id}/reopen", reopen, methods=["POST"]),
        Route("/api/v1/focus-reviews/latest", focus_review, methods=["GET"]),
    ]
