"""本地知识发布、历史、Diff、有据问答、基线与独立 Markdown 下载边界。"""

import logging

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from mica.api import Route
from mica.api.reading_reports import (
    _sse_stream,
    evaluate_reading,
    reader_chat_stream,
    reading_external_report,
    reading_original_html,
    reading_pdf_original,
    reading_prepare,
    reading_report,
    reading_stream,
    reading_workspace,
    restore_reading,
)
from mica.api.workspace import _field, _object_body, _offset
from mica.knowledge.output_language import instruction as language_instruction
from mica.knowledge.relations import related_documents, topic_clusters, unified_library
from mica.knowledge.workspace import WorkspaceError


def _cursor(request: Request, key: str) -> int:
    try:
        return _offset(int(request.query_params.get(key, "0")))
    except ValueError as exc:
        raise WorkspaceError("分页位置无效", 400) from exc


async def entries(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.knowledge.list_entries,
        topic=request.query_params.get("topic", ""),
        query=request.query_params.get("query", ""),
        offset=_cursor(request, "offset"),
        include_disputed=request.query_params.get("include_disputed") == "1",
        phase=request.query_params.get("phase", ""),
    )
    page_ids = [e["id"] for e in res.get("entries", []) if isinstance(e, dict) and e.get("id")]
    usage_map = await run_in_threadpool(request.app.state.usage.page_usage_map, page_ids)
    for e in res.get("entries", []):
        if isinstance(e, dict) and e.get("id") in usage_map:
            e["usage"] = usage_map[e["id"]]
    return JSONResponse(res)


async def verify_l3(request: Request) -> JSONResponse:
    body = await _object_body(request)
    entry = await run_in_threadpool(
        request.app.state.knowledge.verify_to_l3,
        request.path_params["page_id"],
        revision_id=_field(body, "revision_id"),
    )
    vis = entry.get("visibility", "local_only")
    event = await run_in_threadpool(
        request.app.state.usage.record_event,
        target_type="knowledge_page",
        target_id=entry["id"],
        release_id=entry["revision_id"],
        action="verify_l3",
        actor="user",
        visibility=vis,
    )
    await run_in_threadpool(request.app.state.taste.apply_usage_event, event)
    return JSONResponse({"entry": entry})


async def update_page_topics(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_topics = body.get("topics")
    if not isinstance(raw_topics, list):
        raise WorkspaceError("topics 应为字符串数组", 422)
    entry = await run_in_threadpool(
        request.app.state.knowledge.update_page_topics,
        request.path_params["page_id"],
        topics=[str(t) for t in raw_topics],
        domain=str(body.get("domain") or ""),
    )
    return JSONResponse({"entry": entry})


async def changes(request: Request) -> JSONResponse:
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.knowledge.changes, after=_cursor(request, "after")
        )
    )


async def detail(request: Request) -> JSONResponse:
    page_id = request.path_params["page_id"]
    if request.method == "DELETE":
        delete_source = request.query_params.get("delete_source") in ("1", "true")
        res = await run_in_threadpool(
            request.app.state.knowledge.delete_page,
            page_id,
            delete_source_item=delete_source,
        )
        return JSONResponse(res)
    data = await run_in_threadpool(request.app.state.knowledge.get, page_id)
    entry = data["entry"]
    if entry.get("status") != "retracted":
        await run_in_threadpool(
            request.app.state.usage.record_event,
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            action="opened",
            actor="user",
            visibility=entry.get("visibility", "local_only"),
        )
    usage_summary = await run_in_threadpool(
        request.app.state.usage.target_summary, page_id
    )
    data["usage"] = usage_summary
    data["evaluation"] = await run_in_threadpool(
        request.app.state.usage.get_reading_evaluation, "knowledge_page", page_id
    )
    return JSONResponse(data)


async def diff(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        request.app.state.knowledge.diff,
        request.path_params["page_id"],
        from_revision_id=request.query_params.get("from") or None,
        to_revision_id=request.query_params.get("to") or None,
    )
    return JSONResponse({"diff": result})


async def export(request: Request) -> Response:
    markdown, filename = await run_in_threadpool(
        request.app.state.knowledge.export,
        request.path_params["page_id"],
        request.query_params.get("revision_id"),
    )
    return Response(
        markdown,
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


async def publish(request: Request) -> JSONResponse:
    body = await _object_body(request)
    entry = await run_in_threadpool(
        request.app.state.knowledge.publish,
        item_id=_field(body, "item_id"),
        item_revision_id=_field(body, "item_revision_id"),
        conditions=_field(body, "conditions"),
        title=_field(body, "title"),
        page_id=_field(body, "page_id") or None,
        base_revision_id=_field(body, "base_revision_id") or None,
        request_id=_field(body, "request_id"),
        confirm=body.get("confirm") is True,
        sections=body.get("sections") if isinstance(body.get("sections"), dict) else None,
        change_kind=_field(body, "change_kind"),
        phase=_field(body, "phase") or "steady",
        source_family_id=_field(body, "source_family_id"),
        target_page_section_id=_field(body, "target_page_section_id"),
        target_claim_id=_field(body, "target_claim_id") or None,
        claims=body.get("claims") if isinstance(body.get("claims"), list) else None,
        allow_disputed=body.get("allow_disputed") is True,
        branch=_field(body, "branch"),
        version_tag=_field(body, "version_tag"),
    )
    return JSONResponse({"entry": entry})


async def baseline(request: Request) -> JSONResponse:
    body = await _object_body(request)
    domain = _field(body, "domain")
    branch = _field(body, "branch")
    res = await run_in_threadpool(
        request.app.state.knowledge.publish_baseline,
        domain=domain,
        branch=branch,
        item_id=_field(body, "item_id"),
        item_revision_id=_field(body, "item_revision_id"),
        conditions=_field(body, "conditions"),
        request_id=_field(body, "request_id"),
        has_explicit_version=body.get("has_explicit_version") is True,
        version_tag=_field(body, "version_tag"),
        newer_item_id=_field(body, "newer_item_id"),
        newer_item_revision_id=_field(body, "newer_item_revision_id"),
        newer_conditions=_field(body, "newer_conditions"),
        newer_version_tag=_field(body, "newer_version_tag"),
    )
    await run_in_threadpool(
        request.app.state.branches.attach_baseline,
        domain,
        branch,
        res["baseline_entry"]["id"],
    )
    return JSONResponse(res)


async def qa(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.knowledge.qa,
        query=_field(body, "query"),
        domain=_field(body, "domain"),
        session_id=_field(body, "session_id") or "default",
        usage=request.app.state.usage,
    )
    return JSONResponse(res)


async def retract(request: Request) -> JSONResponse:
    body = await _object_body(request)
    entry = await run_in_threadpool(
        request.app.state.knowledge.retract,
        request.path_params["page_id"],
        revision_id=_field(body, "revision_id"),
        reason=_field(body, "reason"),
        request_id=_field(body, "request_id"),
        confirm=body.get("confirm") is True,
    )
    vis = entry.get("visibility", "local_only")
    event = await run_in_threadpool(
        request.app.state.usage.record_event,
        target_type="knowledge_page",
        target_id=entry["id"],
        release_id=entry["revision_id"],
        action="retract",
        actor="user",
        visibility=vis,
    )
    await run_in_threadpool(request.app.state.taste.apply_usage_event, event)
    return JSONResponse({"entry": entry})


async def verification_detail(request: Request) -> JSONResponse:
    record = await run_in_threadpool(
        request.app.state.gate.get, request.path_params["verification_id"]
    )
    return JSONResponse({"verification": record})


async def reader_chat(request: Request) -> JSONResponse:
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    reader = request.app.state.reader
    if request.method == "GET":
        if preset := request.query_params.get("copy_preset"):
            _, prompt = await run_in_threadpool(reader.preset_prompt, preset)
            settings = await run_in_threadpool(request.app.state.settings.get_output_language)
            return JSONResponse({"prompt": f'{prompt}\n\n{language_instruction(settings["value"]["language"])}'})
        msgs, presets = await run_in_threadpool(
            lambda: (reader.list_chat(target_type, target_id), reader.list_presets())
        )
        return JSONResponse({"messages": msgs, "presets": presets})
    if request.method == "DELETE":
        res = await run_in_threadpool(reader.clear_chat, target_type, target_id)
        return JSONResponse(res)
    body = await _object_body(request)
    msg = _field(body, "message")
    res = await run_in_threadpool(
        reader.ask,
        target_type,
        target_id,
        message=msg,
        preset=_field(body, "preset"),
        model_uid=_field(body, "model_uid"),
        active_profile=getattr(request.state, "active_profile", None),
    )
    await run_in_threadpool(request.app.state.usage.record_reader_followup, target_type, target_id, msg)
    return JSONResponse(res)


async def chat_sessions(request: Request) -> JSONResponse:
    chat = request.app.state.chat
    if request.method == "GET":
        sessions = await run_in_threadpool(chat.list_sessions)
        return JSONResponse({"sessions": sessions})
    body = await _object_body(request)
    sess = await run_in_threadpool(
        chat.create_session,
        title=_field(body, "title"),
        scope_domain=_field(body, "scope_domain"),
    )
    return JSONResponse({"session": sess})


async def chat_session_detail(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.chat.delete_session,
        request.path_params["session_id"],
    )
    return JSONResponse(res)


async def chat_session_messages(request: Request) -> JSONResponse:
    chat = request.app.state.chat
    sid = request.path_params["session_id"]
    if request.method == "GET":
        msgs = await run_in_threadpool(chat.list_messages, sid)
        return JSONResponse({"messages": msgs})
    body = await _object_body(request)
    raw_limit = body.get("limit")
    extra = {}
    if raw_limit is not None and not isinstance(raw_limit, bool):
        try:
            if int(raw_limit) > 0:
                extra["limit"] = int(raw_limit)
        except (TypeError, ValueError):
            pass
    res = await run_in_threadpool(
        chat.send_message,
        sid,
        text=_field(body, "text"),
        scope_domain=_field(body, "scope_domain"),
        model_uid=_field(body, "model_uid"),
        active_profile=getattr(request.state, "active_profile", None),
        local_only=bool(body.get("local_only")),
        **extra,
    )
    return JSONResponse(res)


async def item_groups_endpoint(request: Request) -> JSONResponse:
    store = request.app.state.workspace
    if request.method == "GET":
        topic = request.query_params.get("topic", "").strip()
        return JSONResponse({"groups": await run_in_threadpool(store.list_item_groups, topic)})
    body = await _object_body(request)
    return JSONResponse(
        await run_in_threadpool(store.create_item_group, _field(body, "name"), _field(body, "topic"))
    )


async def item_group_item_endpoint(request: Request) -> JSONResponse:
    store = request.app.state.workspace
    gid = request.path_params["group_id"]
    if request.method == "PATCH":
        body = await _object_body(request)
        return JSONResponse(
            await run_in_threadpool(store.rename_item_group, gid, _field(body, "name"))
        )
    return JSONResponse(await run_in_threadpool(store.delete_item_group, gid))


async def set_item_group_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.workspace.set_item_group,
            request.path_params["item_id"],
            _field(body, "group_id"),
        )
    )


async def rename_item_title_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.workspace.rename_item_title,
            request.path_params["item_id"],
            _field(body, "title"),
        )
    )


async def rename_knowledge_title_endpoint(request: Request) -> JSONResponse:
    body = await _object_body(request)
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.knowledge.rename_title,
            request.path_params["page_id"],
            _field(body, "title"),
        )
    )


async def unified_library_endpoint(request: Request) -> JSONResponse:
    q = request.query_params
    data = await run_in_threadpool(
        unified_library,
        request.app.state.workspace,
        request.app.state.knowledge,
        request.app.state.usage,
        topic=q.get("topic", ""),
        query=q.get("query", ""),
        tier=q.get("tier", "all"),
        scope=q.get("scope", "active"),
        offset=_cursor(request, "offset"),
        limit=min(200, max(1, int(q.get("limit", "40") or "40"))) if q.get("limit", "40").isdecimal() else 40,
    )
    return JSONResponse(data)


async def related_documents_endpoint(request: Request) -> JSONResponse:
    q = request.query_params
    lim = min(10, max(1, int(q.get("limit", "8")))) if q.get("limit", "8").isdecimal() else 8
    docs = await run_in_threadpool(
        related_documents,
        request.app.state.workspace,
        request.app.state.knowledge,
        target_type=q.get("target_type", ""),
        target_id=q.get("target_id", ""),
        query=q.get("q", ""),
        topic=q.get("topic", ""),
        limit=lim,
    )
    return JSONResponse({"related": docs})


async def library_clusters_endpoint(request: Request) -> JSONResponse:
    q = request.query_params
    lim = int(q.get("limit", "24")) if q.get("limit", "24").isdecimal() else 24
    include_archive = q.get("include_archive", "1").lower() not in ("0", "false", "no")
    clusters = await run_in_threadpool(
        topic_clusters,
        request.app.state.workspace,
        limit=max(1, min(30, lim)),
        include_archive=include_archive,
        column_name=q.get("column_name", "").strip(),
    )
    return JSONResponse({"clusters": clusters})


async def library_topics(request: Request) -> JSONResponse:
    load = (request.app.state.topic_research.columns.columns if request.query_params.get("include_counts") == "1"
            else request.app.state.workspace.list_library_topics)
    topics = await run_in_threadpool(load)
    return JSONResponse({"topics": topics})


async def library_topic_rename(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        request.app.state.workspace.rename_library_topic,
        str(body.get("topic") or ""),
        new_topic=str(body.get("new_topic") or ""),
    )
    return JSONResponse(result)




async def research_topic_detail(request: Request) -> JSONResponse:
    topic = await run_in_threadpool(
        request.app.state.topic_research.get_topic,
        request.path_params["topic_id"],
    )
    return JSONResponse({"topic": topic})


async def research_topic_suggest_from_column(request: Request) -> Response:
    body = await _object_body(request)
    columns = request.app.state.topic_research.columns
    params = dict(
        column_name=_field(body, "column_name"),
        count=body.get("count", 4),
        refresh=body.get("refresh", False),
        privacy_mode=body.get("privacy_mode", "default"),
        research_use=body.get("research_use", "engineering"),
        public_goal=_field(body, "public_goal"),
    )
    if "text/event-stream" in request.headers.get("accept", ""):
        return _sse_stream(lambda: columns.suggest_events(**params), task="TOPIC", error_label="专题提炼")
    return JSONResponse(await run_in_threadpool(columns.suggest_from_column, **params))


async def research_topic_create_from_column(request: Request) -> JSONResponse:
    from mica.api.sources import _branch_view

    body = await _object_body(request)
    branches = await run_in_threadpool(
        request.app.state.topic_research.columns.create_from_column,
        column_name=_field(body, "column_name"), result_id=_field(body, "result_id"), candidate_ids=body.get("candidate_ids"),
    )
    result = {"branches": [_branch_view(b) for b in branches]}
    try:
        await run_in_threadpool(request.app.state.taste.sync_static_profile)
    except Exception:
        logging.getLogger(__name__).warning("专题已立项，画像同步失败", exc_info=True)
        result["profile_sync_failed"] = True
    return JSONResponse(result)


async def research_topic_synthesize(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_vault = body.get("vault_ids")
    raw_findings = body.get("finding_ids")
    vault_ids = [str(x).strip() for x in raw_vault if str(x).strip()] if isinstance(raw_vault, list) else None
    finding_ids = [str(x).strip() for x in raw_findings if str(x).strip()] if isinstance(raw_findings, list) else None
    res = await run_in_threadpool(
        request.app.state.topic_research.synthesize_topic,
        request.path_params["topic_id"],
        force=body.get("force") is True,
        model_uid=_field(body, "model_uid"),
        vault_ids=vault_ids,
        finding_ids=finding_ids,
        allow_local=body.get("allow_local") is True,
    )
    return JSONResponse(res)


async def research_topic_brief(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        request.app.state.topic_research.generate_brief,
        request.path_params["topic_id"],
        fmt=_field(body, "format") or "one_pager",
    )
    return JSONResponse(res)


async def research_topic_brief_push_mobile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    topic_id = request.path_params["topic_id"]
    allow_local = body.get("allow_local") is True
    tr = request.app.state.topic_research
    topic = await run_in_threadpool(tr.get_topic, topic_id)
    scope = topic.get("research_scope") or {}
    if scope.get("private") or scope.get("stale"):
        raise WorkspaceError("专题范围仅限库内使用，无法推送", 403)
    if tr.topic_has_local(topic):
        if await run_in_threadpool(request.app.state.settings.is_local_external_forbidden):
            raise WorkspaceError("P01 绝对禁止：系统已开启「绝对禁止外发本地私有资料」，禁止发送至手机通道。", 403)
        if not allow_local:
            raise WorkspaceError("P01 隐私拦截：当前专题包含 local_only 本地私有资料，默认禁止发送至手机通道。", 403)
    fmt = _field(body, "format") or "one_pager"
    markdown = str(body.get("markdown") or "").strip()
    if not markdown:
        brief = await run_in_threadpool(tr.generate_brief, topic_id, fmt=fmt, _topic=topic)
        markdown = str(brief.get("markdown") or "").strip()
    hub = getattr(request.app.state, "channel_hub", None)
    if hub is None:
        raise WorkspaceError("当前服务未启用手机联动通道", 400)
    channel_id = _field(body, "channel_id")
    peer_id = _field(body, "peer_id") or None
    if not channel_id:
        ready = await run_in_threadpool(hub.ready_channel_ids)
        if not ready:
            raise WorkspaceError("尚未连接可用的手机推送通道（飞书 / 微信 / 企业微信 / 钉钉），请先在「设置 → 手机联动」完成配对。", 400)
        channel_id = ready[0]
    brief_tags = {"one_pager": "一页结论简报", "comparison_matrix": "对比分析表", "presentation_outline": "汇报大纲"}
    subtitle = (
        f"{topic.get('column_name') or ''} · 库内 {len(topic.get('vault_evidence') or [])} 篇 · 外网 {len(topic.get('web_findings') or [])} 条"
    ).strip(" ·")
    res = await run_in_threadpool(
        hub.push_markdown,
        channel_id,
        markdown,
        peer_id=peer_id,
        kind="topic_brief",
        ref_id=topic_id,
        title=str(topic.get("title") or ""),
        subtitle=subtitle,
        tag=brief_tags.get(fmt, "专题简报"),
    )
    return JSONResponse(res)


def knowledge_routes() -> list[Route]:
    prefix = "/api/v1/knowledge"
    return [
        Route(prefix, entries, methods=["GET"]),
        Route(prefix + "/changes", changes, methods=["GET"]),
        Route(prefix + "/publish", publish, methods=["POST"]),
        Route(prefix + "/baseline", baseline, methods=["POST"]),
        Route(prefix + "/qa", qa, methods=["POST"]),
        Route(prefix + "/{page_id}/diff", diff, methods=["GET"]),
        Route(prefix + "/{page_id}/export", export, methods=["GET"]),
        Route(prefix + "/{page_id}/retract", retract, methods=["POST"]),
        Route(prefix + "/{page_id}/verify", verify_l3, methods=["POST"]),
        Route(prefix + "/{page_id}/topics", update_page_topics, methods=["PUT"]),
        Route(prefix + "/{page_id}", detail, methods=["GET", "DELETE"]),
        Route("/api/v1/library/unified", unified_library_endpoint, methods=["GET"]),
        Route("/api/v1/library/item-groups", item_groups_endpoint, methods=["GET", "POST"]),
        Route(
            "/api/v1/library/item-groups/{group_id}",
            item_group_item_endpoint,
            methods=["PATCH", "DELETE"],
        ),
        Route(
            "/api/v1/library/items/{item_id}/group",
            set_item_group_endpoint,
            methods=["PUT"],
        ),
        Route(
            "/api/v1/library/items/{item_id}/title",
            rename_item_title_endpoint,
            methods=["PUT"],
        ),
        Route(
            "/api/v1/knowledge/{page_id}/title",
            rename_knowledge_title_endpoint,
            methods=["PUT"],
        ),
        Route("/api/v1/library/related", related_documents_endpoint, methods=["GET"]),
        Route("/api/v1/library/clusters", library_clusters_endpoint, methods=["GET"]),
        Route("/api/v1/library/topics", library_topics, methods=["GET"]),
        Route("/api/v1/library/topics/rename", library_topic_rename, methods=["POST"]),
        Route("/api/v1/topics/suggest-from-column", research_topic_suggest_from_column, methods=["POST"]),
        Route("/api/v1/topics/create-from-column", research_topic_create_from_column, methods=["POST"]),
        Route("/api/v1/topics/{topic_id:path}/synthesize", research_topic_synthesize, methods=["POST"]),
        Route("/api/v1/topics/{topic_id:path}/brief/push-mobile", research_topic_brief_push_mobile, methods=["POST"]),
        Route("/api/v1/topics/{topic_id:path}/brief", research_topic_brief, methods=["POST"]),
        Route("/api/v1/topics/{topic_id:path}", research_topic_detail, methods=["GET"]),
        Route("/api/v1/reader/{target_type}/{target_id}/workspace", reading_workspace, methods=["GET"]),
        Route("/api/v1/reader/{target_type}/{target_id}/original.pdf", reading_pdf_original, methods=["GET"]),
        Route("/api/v1/reader/{target_type}/{target_id}/original.html", reading_original_html, methods=["GET"]),
        Route("/api/v1/reader/{target_type}/{target_id}/prepare", reading_prepare, methods=["POST"]),
        Route("/api/v1/reader/{target_type}/{target_id}/stream", reading_stream, methods=["POST"]),
        Route("/api/v1/reader/{target_type}/{target_id}/chat", reader_chat, methods=["GET", "POST", "DELETE"]),
        Route("/api/v1/reader/{target_type}/{target_id}/chat/stream", reader_chat_stream, methods=["POST"]),
        Route("/api/v1/reader/{target_type}/{target_id}/report", reading_report, methods=["GET", "POST", "PATCH"]),
        Route("/api/v1/reader/{target_type}/{target_id}/external-report", reading_external_report, methods=["PUT", "DELETE"]),
        Route("/api/v1/reader/{target_type}/{target_id}/evaluate", evaluate_reading, methods=["POST"]),
        Route("/api/v1/reader/{target_type}/{target_id}/restore", restore_reading, methods=["POST"]),
        Route("/api/v1/chat/sessions", chat_sessions, methods=["GET", "POST"]),
        Route("/api/v1/chat/sessions/{session_id}", chat_session_detail, methods=["DELETE"]),
        Route("/api/v1/chat/sessions/{session_id}/messages", chat_session_messages, methods=["GET", "POST"]),
        Route("/api/v1/verification/{verification_id}", verification_detail, methods=["GET"]),
    ]
