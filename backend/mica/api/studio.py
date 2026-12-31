"""Mica Studio：审计、定稿、灵感池、活文档提醒、证据附录、分享卡、多渠道发布与创作台 HTTP 边界。"""

from pathlib import Path
from typing import Any
from urllib.parse import quote

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse

from mica.api import Route
from mica.api.reading_reports import _sse_stream
from mica.api.workspace import (
    WORKSPACE_API,
    _field,
    _object_body,
    _offset,
    _upload_form,
)
from mica.knowledge.studio import StudioStore
from mica.knowledge.studio_evidence import assess
from mica.knowledge.studio_pipeline import report as pipeline_report
from mica.knowledge.studio_worker import preview_events
from mica.knowledge.studio_service import (
    _effective_ppt_engine,
    _effective_ppt_skill_name,
    _illustrated_ppt,
    _matching_ppt_deck,
    _ppt_file_info,
    _ppt_fingerprint,
    _read_ppt_manifest,
    diagnose_output_visuals,
    delete_output_wechat_draft_doc,
    generate_ppt_for_output,
    prepare_external_publish_payload,
    prepare_output_stream_draft,
    push_output_wechat_draft_doc,
    push_variant_wechat_draft_doc,
    record_cited_pages_usage,
    record_external_draft_receipts,
    record_output_refs_usage,
    render_output_share_html,
    run_studio_chat,
    stream_output_draft_events,
    synthesize_output_document,
)
from mica.knowledge.studio_ppt import can_preview, find_slide_decks, preview_slide_deck
from mica.knowledge.workspace import (
    MAX_OUTPUT_BYTES,
    WorkspaceError,
    max_source_bytes,
    WorkspaceStore,
)


def _store(request: Request) -> StudioStore:
    return request.app.state.studio


async def audit_output(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    if request.method == "GET":
        audit = await run_in_threadpool(_store(request).get_audit, output_id)
    else:
        body = await _object_body(request)
        audit = await run_in_threadpool(
            _store(request).audit,
            output_id,
            revision_id=_field(body, "revision_id"),
            outlet=_field(body, "outlet") or "internal",
            mode=_field(body, "mode") or "ai",
            pinned_context=_field(body, "pinned_context"),
            pinned_local=body.get("pinned_local") is True,
            model_uid=_field(body, "model_uid"),
            verdict=_field(body, "verdict"),
            note=_field(body, "note"),
            allow_local=body.get("allow_local") is True,
        )
    return JSONResponse({"audit": audit})


async def assess_evidence(request: Request) -> JSONResponse:
    body = await _object_body(request)
    review = await run_in_threadpool(
        assess, request.app.state, request.path_params["output_id"], _field(body, "audit_id"),
        _field(body, "model_uid"), body.get("allow_local") is True,
    )
    return JSONResponse({"review": review})


async def output_brief(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    if request.method == "GET":
        brief = await run_in_threadpool(_store(request).get_brief, output_id)
    else:
        body = await _object_body(request)
        brief = await run_in_threadpool(_store(request).update_brief, output_id, body)
    return JSONResponse({"brief": brief})


async def diagnose_visuals(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    body = await _object_body(request)
    data = await run_in_threadpool(
        diagnose_output_visuals,
        request.app.state,
        output_id,
        model_uid=_field(body, "model_uid").strip(),
        allow_local=body.get("allow_local") is True,
    )
    return JSONResponse(data)


async def finalize_output(request: Request) -> JSONResponse:
    body = await _object_body(request)
    output_id = request.path_params["output_id"]
    release = await run_in_threadpool(
        _store(request).finalize,
        output_id,
        revision_id=_field(body, "revision_id"),
        audit_id=_field(body, "audit_id"),
        confirm=body.get("confirm"),
        outlet=_field(body, "outlet") or "internal",
        saved_time_band=_field(body, "saved_time_band"),
        key_claims=body.get("key_claims") if isinstance(body.get("key_claims"), list) else None,
        skip_audit=body.get("skip_audit") is True,
    )
    await run_in_threadpool(
        _record_output_refs_usage, request, output_id, action="cited_in_output"
    )
    return JSONResponse({"release": release})


async def releases(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        _store(request).list_releases, request.path_params["output_id"]
    )
    return JSONResponse({"releases": result})


async def all_releases(request: Request) -> JSONResponse:
    return JSONResponse({"releases": await run_in_threadpool(_store(request).list_all_releases)})


async def revisions(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        _store(request).list_revisions, request.path_params["output_id"]
    )
    return JSONResponse({"revisions": result})


async def read_revision(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        _store(request).get_revision,
        request.path_params["output_id"],
        request.path_params["revision_id"],
    )
    return JSONResponse(result)


async def export_release(request: Request) -> Response:
    content, media_type, filename = await run_in_threadpool(
        _store(request).export,
        request.path_params["output_id"],
        request.path_params["release_id"],
        format=request.query_params.get("format", "markdown"),
    )
    return Response(
        content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
            "Cache-Control": "no-store",
        },
    )


async def creator_profile(request: Request) -> JSONResponse:
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(_store(request).get_creator_profile))
    body = await _object_body(request)
    return JSONResponse(
        await run_in_threadpool(_store(request).update_creator_profile, body)
    )


async def studio_pipeline(request: Request) -> Response:
    body = await _object_body(request) if request.method == "POST" else {}
    action = body.get("action", "view")
    if action in ("preview", "candidate", "retry", "cancel", "resolve_wechat"):
        run_id, version = _field(body, "run"), _field(body, "updated_at")
        if not run_id or not version:
            raise WorkspaceError("需要任务编号与版本", 422)
        if action == "preview":
            profile = request.state.active_profile["revision_id"]
            return _sse_stream(
                lambda: preview_events(request.app.state, run_id, version, profile),
                task="STUDIO", error_label="实时预览",
            )
    if action not in ("view", "save", "skip", "generate", "promote", "queue", "prepare", "write", "merge",
                      "runs", "candidate", "retry", "cancel", "resolve_wechat"):
        raise WorkspaceError("未知报告操作", 422)
    if action in ("skip", "promote", "queue") and not (_field(body, "appearance") and _field(body, "batch")):
        raise WorkspaceError("需要选题记录编号", 422)
    return JSONResponse(await run_in_threadpool(
        pipeline_report, _store(request), request.state.active_profile["profile"], action, body,
        request.state.active_profile, topics=request.app.state.topic_research
    ))


async def today_ideas(request: Request) -> JSONResponse:
    return JSONResponse(
        await run_in_threadpool(
            _store(request).get_today_ideas,
            request.query_params.get("date") or None,
        )
    )


async def ideas_collection(request: Request) -> JSONResponse:
    if request.method == "GET":
        try:
            offset = int(request.query_params.get("offset", "0"))
        except ValueError as exc:
            raise WorkspaceError("分页位置无效", 400) from exc
        return JSONResponse(
            await run_in_threadpool(
                _store(request).list_ideas,
                domain=request.query_params.get("domain", ""),
                saved_only=request.query_params.get("saved") == "1",
                include_dismissed=request.query_params.get("include_dismissed") == "1",
                offset=_offset(offset),
                pool=request.query_params.get("pool", ""),
            )
        )
    body = await _object_body(request)
    idea = await run_in_threadpool(
        _store(request).create_idea,
        title=_field(body, "title"),
        angle=_field(body, "angle"),
        domain=_field(body, "domain"),
        refs=body.get("refs") if isinstance(body.get("refs"), list) else None,
    )
    return JSONResponse({"idea": idea})


async def generate_ideas(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        _store(request).generate_idea_batch,
        trigger=_field(body, "trigger") or "manual",
        request_id=_field(body, "request_id"),
        local_date=_field(body, "local_date") or None,
    )
    return JSONResponse(res)


async def generate_column_ideas(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_count = body.get("count", 3)
    if type(raw_count) is not int:
        raise WorkspaceError("count 必须为整数", 422)
    count = raw_count
    res = await run_in_threadpool(
        _store(request).generate_column_ideas,
        domain=_field(body, "domain"),
        count=count,
    )
    return JSONResponse(res)




def _idea_visibility(request: Request, idea: dict) -> str:
    ws = _ws(request)
    knowledge = request.app.state.knowledge
    for ref in idea.get("knowledge_refs") or []:
        if not isinstance(ref, dict):
            continue
        if ref.get("visibility") == "local_only":
            return "local_only"
        page_id = ref.get("page_id") or (ref.get("id") if ref.get("type") == "knowledge_page" else None)
        if page_id:
            try:
                entry = knowledge.get(str(page_id))["entry"]
                if entry.get("visibility") != "public_source":
                    return "local_only"
            except WorkspaceError:
                if ref.get("visibility") != "public_source":
                    return "local_only"
            continue
        item_id = ref.get("item_id") or (ref.get("id") if ref.get("type") == "item" else None)
        if item_id:
            try:
                item = ws.get_item(str(item_id))["item"]
                if item.get("visibility") != "public_source":
                    return "local_only"
            except WorkspaceError:
                if ref.get("visibility") != "public_source":
                    return "local_only"
    return "public_source"


def _record_idea_action(
    request: Request, idea: dict, *, action: str, release_id: str = ""
) -> None:
    vis = _idea_visibility(request, idea)
    meta = (
        {"domain": idea.get("domain", ""), "title": str(idea.get("title") or "")[:120]}
        if vis == "public_source"
        else None
    )
    evt = request.app.state.usage.record_event(
        target_type="idea",
        target_id=idea["id"],
        release_id=release_id or idea["id"],
        action=action,
        actor="user",
        visibility=vis,
        meta=meta,
    )
    if vis == "public_source" and not (isinstance(evt, dict) and evt.get("deduplicated")):
        request.app.state.taste.apply_signal_feedback(
            domain=idea.get("domain") or "",
            topic=idea.get("domain") or "",
            title=idea.get("title") or "",
            summary=str(idea.get("angle") or "")[:160],
            verdict=action,
            visibility="public_source",
        )


async def update_idea(request: Request) -> JSONResponse:
    body = await _object_body(request)
    saved_flag = body.get("saved") if isinstance(body.get("saved"), bool) else None
    dismissed_flag = body.get("dismissed") if isinstance(body.get("dismissed"), bool) else None
    pool_flag = body.get("pool") if isinstance(body.get("pool"), str) else None
    idea = await run_in_threadpool(
        _store(request).update_idea,
        request.path_params["idea_id"],
        saved=saved_flag,
        dismissed=dismissed_flag,
        angle=body.get("angle") if isinstance(body.get("angle"), str) else None,
        pool=pool_flag,
    )
    if saved_flag is True:
        await run_in_threadpool(_record_idea_action, request, idea, action="idea_adopted")
    elif dismissed_flag is True:
        await run_in_threadpool(_record_idea_action, request, idea, action="idea_dismissed")
    return JSONResponse({"idea": idea})


async def delete_idea(request: Request) -> JSONResponse:
    idea = await run_in_threadpool(_store(request).delete_idea, request.path_params["idea_id"])
    # 删除是最强的「不要」信号，沿用 idea_dismissed 反馈进品味画像
    await run_in_threadpool(_record_idea_action, request, idea, action="idea_dismissed")
    return JSONResponse({"deleted": True})


async def promote_idea(request: Request) -> JSONResponse:
    body = await _object_body(request)
    idea_id = request.path_params["idea_id"]
    res = await run_in_threadpool(
        _store(request).promote_idea,
        idea_id,
        request_id=_field(body, "request_id"),
        kind=_field(body, "kind") or "research_memo",
        task_profile=request.state.active_profile,
    )

    def _record() -> None:
        with _ws(request).connection() as db:
            row = db.execute("SELECT * FROM studio_ideas WHERE id=?", (idea_id,)).fetchone()
        if row is not None:
            idea = _store(request)._idea_view(row)
            release_id = str((res.get("output") or {}).get("id") or idea_id)
            _record_idea_action(request, idea, action="idea_adopted", release_id=release_id)

    await run_in_threadpool(_record)
    return JSONResponse(res)


async def dismiss_subtopic(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        _store(request).dismiss_subtopic,
        _field(body, "domain"),
        _field(body, "title"),
    )
    return JSONResponse(res)


async def impact_notices(request: Request) -> JSONResponse:
    notices = await run_in_threadpool(
        _store(request).list_impact_notices,
        request.query_params.get("status", ""),
    )
    return JSONResponse({"notices": notices})


async def impact_valid(request: Request) -> JSONResponse:
    body = await _object_body(request)
    notice = await run_in_threadpool(
        _store(request).mark_impact_valid,
        request.path_params["notice_id"],
        reason=_field(body, "reason"),
    )
    return JSONResponse({"notice": notice})


async def impact_dismiss(request: Request) -> JSONResponse:
    notice = await run_in_threadpool(
        _store(request).dismiss_impact, request.path_params["notice_id"]
    )
    return JSONResponse({"notice": notice})


async def impact_revise(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        _store(request).create_revision_from_impact,
        request.path_params["notice_id"],
        request_id=_field(body, "request_id"),
        task_profile=request.state.active_profile,
    )
    return JSONResponse(res)




async def variants_list(request: Request) -> JSONResponse:
    return JSONResponse({"variants": await run_in_threadpool(_store(request).list_variants)})


async def create_variant(request: Request) -> JSONResponse:
    body = await _object_body(request)
    variant = await run_in_threadpool(
        _store(request).create_variant,
        output_id=request.path_params["output_id"],
        release_id=request.path_params["release_id"],
        channel=_field(body, "channel"),
    )
    return JSONResponse({"variant": variant})


async def preflight_variant(request: Request) -> JSONResponse:
    variant = await run_in_threadpool(
        _store(request).preflight_variant, request.path_params["variant_id"]
    )
    return JSONResponse({"variant": variant})


async def render_variant(request: Request) -> JSONResponse:
    rendered = await run_in_threadpool(
        _store(request).render_variant_html, request.path_params["variant_id"]
    )
    return JSONResponse(rendered)


async def approve_variant(request: Request) -> JSONResponse:
    body = await _object_body(request)
    variant = await run_in_threadpool(
        _store(request).approve_variant,
        request.path_params["variant_id"],
        account_label=_field(body, "account_label"),
        confirm=body.get("confirm") is True,
    )
    return JSONResponse({"variant": variant})


async def mark_variant_published(request: Request) -> JSONResponse:
    body = await _object_body(request)
    variant = await run_in_threadpool(
        _store(request).mark_published_manually,
        request.path_params["variant_id"],
        note=_field(body, "note"),
    )
    return JSONResponse({"variant": variant})


async def export_appendix(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        _store(request).generate_evidence_appendix,
        output_id=_field(body, "output_id"),
        release_id=_field(body, "release_id"),
        format=_field(body, "format") or "markdown",
    )
    return JSONResponse(res)




async def export_share_card(request: Request) -> JSONResponse:
    body = await _object_body(request)
    res = await run_in_threadpool(
        _store(request).generate_share_card,
        kind=_field(body, "kind"),
        target_id=_field(body, "target_id"),
        confirm_public=body.get("confirm_public") is True,
    )
    return JSONResponse(res)




def _ws(request: Request) -> WorkspaceStore:
    return request.app.state.workspace


async def diff_revisions(request: Request) -> JSONResponse:
    from_id = (request.query_params.get("from") or "").strip()
    to_id = (request.query_params.get("to") or "").strip()
    if not from_id or not to_id:
        raise WorkspaceError("请指定两个对比版本 ID", 400)
    res = await run_in_threadpool(
        _ws(request).diff_output_revisions_structured,
        request.path_params["output_id"],
        from_revision_id=from_id,
        to_revision_id=to_id,
    )
    return JSONResponse(res)


async def delete_revisions(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_ids = body.get("revision_ids")
    if not isinstance(raw_ids, list) or not all(isinstance(x, str) and x.strip() for x in raw_ids):
        raise WorkspaceError("请提供有效的版本 ID 列表", 422)
    res = await run_in_threadpool(
        _ws(request).delete_output_revisions,
        request.path_params["output_id"],
        revision_ids=[x.strip() for x in raw_ids],
    )
    return JSONResponse(res)




async def import_draft(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    async with request.app.state.upload_slot:
        form = await _upload_form(request)
        try:
            upload = form.get("file")
            raw_rev = form.get("revision_id")
            expected_rev = (
                raw_rev.strip()
                if isinstance(raw_rev, str)
                else (request.query_params.get("revision_id") or "").strip()
            )
            if not expected_rev:
                raise WorkspaceError("导入草稿须携带当前编辑版本 revision_id", 422)
            if not isinstance(upload, UploadFile) or not upload.filename:
                raise WorkspaceError("请选择 Markdown 或文本草稿文件", 400)
            suffix = Path(upload.filename.replace("\\", "/")).suffix.lower()
            if suffix not in (".md", ".markdown", ".txt", ".rst", ".adoc"):
                raise WorkspaceError("仅支持 .md / .txt / .rst / .adoc 草稿导入", 415)
            raw = await upload.read(MAX_OUTPUT_BYTES + 1)
            if len(raw) > MAX_OUTPUT_BYTES:
                raise WorkspaceError("导入文稿超过最大长度限制", 413)
            try:
                text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            except UnicodeError as exc:
                raise WorkspaceError("文稿需为 UTF-8 编码", 422) from exc
            if "\x00" in text:
                raise WorkspaceError("文稿包含二进制内容", 422)
        finally:
            await form.close()

    def _apply() -> dict:
        doc = _ws(request).get_output(output_id)
        out = doc["output"]
        return _ws(request).update_output(
            output_id,
            revision_id=expected_rev,
            title=out["title"],
            body=text,
        )

    return JSONResponse(await run_in_threadpool(_apply))


async def list_output_figures(request: Request) -> JSONResponse:
    figs = await run_in_threadpool(_ws(request).list_figures, request.path_params["output_id"])
    return JSONResponse({"figures": figs})


async def upload_output_figure(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    async with request.app.state.upload_slot:
        form = await _upload_form(request)
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                raise WorkspaceError("请选择要上传的配图", 400)
            filename = upload.filename or "paste.png"
            data = await upload.read(max_source_bytes() + 1)
        finally:
            await form.close()
    fig = await run_in_threadpool(
        _ws(request).save_figure, output_id, filename=filename, data=data
    )
    return JSONResponse({"figure": fig})


async def output_figure_item(request: Request) -> Response:
    output_id = request.path_params["output_id"]
    name = request.path_params["name"]
    if request.method == "DELETE":
        res = await run_in_threadpool(_ws(request).delete_figure, output_id, name)
        return JSONResponse(res)


    path = await run_in_threadpool(_ws(request).get_figure_path, output_id, name)
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    if path.suffix.lower() == ".svg":
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
        return FileResponse(path, media_type="image/svg+xml", headers=headers)
    return FileResponse(path, headers=headers)


# ===== 公共图库（分组管理的共享配图） =====
def _serve_image(path: Path) -> Response:
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    if path.suffix.lower() == ".svg":
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
        return FileResponse(path, media_type="image/svg+xml", headers=headers)
    return FileResponse(path, headers=headers)


async def list_figure_groups(request: Request) -> JSONResponse:
    groups = await run_in_threadpool(_ws(request).list_figure_groups)
    return JSONResponse({"groups": groups})


async def create_figure_group(request: Request) -> JSONResponse:
    body = await _object_body(request)
    name = _field(body, "name").strip()
    group = await run_in_threadpool(_ws(request).create_figure_group, name)
    return JSONResponse({"group": group}, status_code=201)


async def figure_group_item(request: Request) -> JSONResponse:
    ws = _ws(request)
    group_id = request.path_params["group_id"]
    if request.method == "DELETE":
        res = await run_in_threadpool(ws.delete_figure_group, group_id, delete_files=True)
        return JSONResponse(res)
    body = await _object_body(request)
    name = _field(body, "name").strip()
    return JSONResponse({"group": await run_in_threadpool(ws.rename_figure_group, group_id, name)})


async def list_shared_figures(request: Request) -> JSONResponse:
    group_id = request.path_params.get("group_id") or request.query_params.get("group_id") or None
    figs = await run_in_threadpool(_ws(request).list_shared_figures, group_id)
    return JSONResponse({"figures": figs})


async def upload_shared_figure(request: Request) -> JSONResponse:
    group_id = request.path_params["group_id"]
    async with request.app.state.upload_slot:
        form = await _upload_form(request)
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                raise WorkspaceError("请选择要上传的配图", 400)
            filename = upload.filename or "paste.png"
            data = await upload.read(max_source_bytes() + 1)
        finally:
            await form.close()
    fig = await run_in_threadpool(
        _ws(request).save_shared_figure, group_id, filename=filename, data=data
    )
    return JSONResponse({"figure": fig}, status_code=201)


async def shared_figure_item(request: Request) -> Response | JSONResponse:
    ws = _ws(request)
    group_id = request.path_params["group_id"]
    name = request.path_params["name"]
    if request.method == "DELETE":
        res = await run_in_threadpool(ws.delete_shared_figures, group_id, [name])
        return JSONResponse(res)
    path = await run_in_threadpool(ws.get_shared_figure_path, group_id, name)
    return _serve_image(path)


async def delete_shared_figures_batch(request: Request) -> JSONResponse:
    body = await _object_body(request)
    group_id = _field(body, "group_id").strip()
    raw = body.get("names")
    names = [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []
    if not names:
        raise WorkspaceError("请选择要删除的配图", 422)
    res = await run_in_threadpool(_ws(request).delete_shared_figures, group_id, names)
    return JSONResponse(res)


async def output_chat(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    if request.method == "GET":
        msgs = await run_in_threadpool(_ws(request).list_output_chat, output_id)
        return JSONResponse({"messages": msgs})
    if request.method == "DELETE":
        res = await run_in_threadpool(_ws(request).clear_output_chat, output_id)
        return JSONResponse(res)


    body = await _object_body(request)
    msg = _field(body, "message").strip()
    if not msg:
        raise WorkspaceError("请输入讨论或修改要求", 422)
    mode = (_field(body, "mode") or "discuss").strip()
    if mode not in ("discuss", "revise"):
        mode = "discuss"
    pinned_refs = body.get("pinned_refs") if isinstance(body.get("pinned_refs"), list) else []
    res = await run_in_threadpool(
        run_studio_chat,
        request.app.state,
        active_profile=getattr(request.state, "active_profile", None),
        output_id=output_id,
        message=msg,
        revision_id=_field(body, "revision_id"),
        evidence_review=body.get("evidence_review"),
        audit_fix=body.get("audit_fix") is True,
        model_uid=_field(body, "model_uid"),
        mode=mode,
        selected_excerpt=_field(body, "selected_excerpt"),
        strip_private=body.get("strip_private") is True,
        pinned_refs=pinned_refs,
        allow_local=body.get("allow_local") is True,
    )
    return JSONResponse(res)


def _record_cited_pages_usage(request: Request, cited_pages: list[dict], output_id: str) -> None:
    record_cited_pages_usage(request.app.state, cited_pages, output_id)


def _record_output_refs_usage(request: Request, output_id: str, *, action: str) -> None:
    record_output_refs_usage(request.app.state, output_id, action=action)


async def stream_output_draft(request: Request) -> StreamingResponse:
    output_id = request.path_params["output_id"]
    body = await _object_body(request)
    allow_local = body.get("allow_local") is True
    prep = await run_in_threadpool(
        prepare_output_stream_draft,
        request.app.state,
        output_id,
        model_uid=_field(body, "model_uid").strip(),
        instructions=_field(body, "instructions").strip(),
        target_length=_field(body, "target_length").strip(),
        skill_name=_field(body, "skill_name").strip(),
    )
    return _sse_stream(
        lambda: stream_output_draft_events(request.app.state, output_id, prep, allow_local=allow_local),
        task="STUDIO",
    )


async def synthesize_output(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_pages = body.get("page_ids") or []
    raw_items = body.get("item_ids") or []
    raw_notes = body.get("note_ids") or []
    if not isinstance(raw_pages, list) or not isinstance(raw_items, list) or not isinstance(raw_notes, list):
        raise WorkspaceError("文档 ID 列表格式无效", 422)
    page_ids = [str(x).strip() for x in raw_pages if str(x).strip()][:8]
    item_ids = [str(x).strip() for x in raw_items if str(x).strip()][:8]
    note_ids = [str(x).strip() for x in raw_notes if str(x).strip()][:5]
    if not (page_ids or item_ids or note_ids):
        raise WorkspaceError("请至少选择一篇智库文档、原始资料或精读笔记", 422)

    data = await run_in_threadpool(
        synthesize_output_document,
        request.app.state,
        page_ids=page_ids,
        item_ids=item_ids,
        note_ids=note_ids,
        doc_type=(_field(body, "doc_type") or "tech_doc").strip(),
        custom_title=_field(body, "title").strip(),
        audience=_field(body, "audience").strip() or "领域专业读者 / 同行专家",
        instructions=_field(body, "instructions").strip(),
        model_uid=_field(body, "model_uid").strip(),
        request_id=_field(body, "request_id").strip(),
        active_profile=request.state.active_profile,
        allow_local=body.get("allow_local") is True,
        skill_name=_field(body, "skill_name").strip(),
    )
    return JSONResponse(data)


async def share_output_html(request: Request) -> Response:
    output_id = request.path_params["output_id"]
    download = request.query_params.get("download") == "1"
    data = await run_in_threadpool(render_output_share_html, request.app.state, output_id)
    if download:
        return Response(
            data["html"].encode("utf-8"),
            media_type="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="mica-share-{output_id[:8]}.html"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )
    return JSONResponse(data)


async def push_output_wechat_draft(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    if request.method == "DELETE":
        return JSONResponse(await run_in_threadpool(delete_output_wechat_draft_doc, request.app.state, output_id))
    body = await _object_body(request)
    if body.get("confirm_public") is not True:
        raise WorkspaceError("推送到微信公众号草稿箱前，必须先确认本文可公开发布（P01 守恒）", 422)
    return JSONResponse(await run_in_threadpool(push_output_wechat_draft_doc, request.app.state, output_id, body))


async def prepare_output_publish_payload(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    body = await _object_body(request)
    if body.get("confirm_public") is not True:
        raise WorkspaceError("同步到外部平台草稿箱前，必须先确认本文可公开发布（P01 守恒）", 422)
    return JSONResponse(await run_in_threadpool(prepare_external_publish_payload, request.app.state, output_id, body))


async def record_output_external_drafts(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(record_external_draft_receipts, request.app.state, output_id, body))


async def push_variant_wechat_draft(request: Request) -> JSONResponse:
    variant_id = request.path_params["variant_id"]
    body = await _object_body(request)
    if body.get("confirm_public") is not True:
        raise WorkspaceError("推送到微信公众号草稿箱前，必须确认可公开发布", 422)
    return JSONResponse(await run_in_threadpool(push_variant_wechat_draft_doc, request.app.state, variant_id, body))

async def output_ppt_status(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    state = request.app.state

    def _read() -> dict:
        decks = find_slide_decks(state.workspace, output_id)
        cfg = state.settings.get_studio_channels()
        ppt_cfg = cfg["ppt"]
        default_engine = _effective_ppt_engine(ppt_cfg)
        default_skill = _effective_ppt_skill_name(ppt_cfg)
        manifest = _read_ppt_manifest(decks)
        custom_engine = ""
        if manifest and manifest.get("custom_engine") and str(manifest.get("engine") or "").strip() in ("notebooklm", "native"):
            custom_engine = str(manifest["engine"]).strip()
        active_engine = custom_engine or default_engine
        custom_skill = ""
        if manifest and manifest.get("custom_skill") and str(manifest.get("skill_name") or "").strip():
            custom_skill = str(manifest["skill_name"]).strip()
        active_skill = custom_skill or default_skill
        custom_prompt = str(manifest.get("custom_prompt") or "") if manifest else ""
        matching = None
        if decks:
            doc = state.workspace.get_output(output_id)
            try:
                fp, _ = _ppt_fingerprint(
                    state,
                    doc,
                    ppt_cfg,
                    skill_name=custom_skill,
                    engine=custom_engine,
                    custom_prompt=custom_prompt,
                )
            except WorkspaceError:
                fp = ""
                active_skill = default_skill
                active_engine = default_engine
            matching = _matching_ppt_deck(decks, fp) if fp else None
            if fp and not matching:
                matching = _illustrated_ppt(state, doc, decks, cfg, skill_name=custom_skill,
                                            engine=custom_engine, custom_prompt=custom_prompt)
            if matching is not None:
                decks = [matching, *[deck for deck in decks if deck != matching]]
        return {
            "decks": [_ppt_file_info(output_id, deck) for deck in decks],
            "generation_enabled": bool(ppt_cfg["enabled"]),
            "stale": bool(decks) and matching is None,
            "skill_name": active_skill,
            "default_skill_name": default_skill,
            "engine": active_engine,
            "default_engine": default_engine,
        }

    return JSONResponse(await run_in_threadpool(_read))


async def output_ppt_preview(request: Request) -> FileResponse:
    output_id = request.path_params["output_id"]
    name = request.query_params.get("name", "")

    def _preview() -> tuple[Path, str]:
        deck = next((p for p in find_slide_decks(_ws(request), output_id) if p.name == name), None)
        if deck is None:
            raise WorkspaceError("演示文稿不存在", 404)
        try:
            return preview_slide_deck(deck), f"{deck.stem}.pdf"
        except FileNotFoundError as exc:
            raise WorkspaceError("演示文稿不存在", 404) from exc

    path, filename = await run_in_threadpool(_preview)
    return FileResponse(
        path, media_type="application/pdf", filename=filename, content_disposition_type="inline",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


async def generate_output_ppt(request: Request) -> JSONResponse:
    """按需经 NotebookLM（notebooklm-py CLI）把定稿正文生成演讲 PPT；不改写正文。"""
    req_body = await _object_body(request)
    result = await run_in_threadpool(
        generate_ppt_for_output,
        request.app.state,
        request.path_params["output_id"],
        force=req_body.get("force") is True,
        allow_local=req_body.get("allow_local") is True,
        revision_id=_field(req_body, "revision_id").strip(),
        skill_name=_field(req_body, "skill_name").strip(),
        engine=_field(req_body, "engine").strip(),
        prompt=_field(req_body, "prompt").strip(),
    )
    return JSONResponse(result)


def studio_routes() -> list[Route]:
    prefix = f"{WORKSPACE_API}/outputs/{{output_id}}"
    return [
        Route(f"{prefix}/evidence-review", assess_evidence, methods=["POST"]),
        Route(f"{prefix}/audit", audit_output, methods=["GET", "POST"]),
        Route(f"{prefix}/brief", output_brief, methods=["GET", "PATCH"]),
        Route(f"{prefix}/draft/stream", stream_output_draft, methods=["POST"]),
        Route(f"{prefix}/diagnose-visuals", diagnose_visuals, methods=["POST"]),
        Route(f"{prefix}/finalize", finalize_output, methods=["POST"]),
        Route(f"{prefix}/ppt", output_ppt_status, methods=["GET"]),
        Route(f"{prefix}/ppt", generate_output_ppt, methods=["POST"]),
        Route(f"{prefix}/ppt/preview", output_ppt_preview, methods=["GET"]),
        Route(f"{prefix}/releases", releases, methods=["GET"]),
        Route(f"{prefix}/revisions", revisions, methods=["GET"]),
        Route(f"{prefix}/revisions/delete", delete_revisions, methods=["POST"]),
        Route(f"{prefix}/revisions/{{revision_id}}", read_revision, methods=["GET"]),
        Route(f"{prefix}/diff", diff_revisions, methods=["GET"]),
        Route(f"{prefix}/import-draft", import_draft, methods=["POST"]),
        Route(f"{prefix}/figures", list_output_figures, methods=["GET"]),
        Route(f"{prefix}/figures/upload", upload_output_figure, methods=["POST"]),
        Route(f"{prefix}/figures/{{name}}", output_figure_item, methods=["GET", "DELETE"]),
        # 公共图库：分组管理的共享配图（与文章专属配图物理隔离）
        Route(f"{WORKSPACE_API}/figures/groups", list_figure_groups, methods=["GET"]),
        Route(f"{WORKSPACE_API}/figures/groups", create_figure_group, methods=["POST"]),
        Route(
            f"{WORKSPACE_API}/figures/groups/{{group_id}}",
            figure_group_item,
            methods=["PATCH", "DELETE"],
        ),
        Route(f"{WORKSPACE_API}/figures/shared", list_shared_figures, methods=["GET"]),
        Route(
            f"{WORKSPACE_API}/figures/shared/delete",
            delete_shared_figures_batch,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/figures/shared/{{group_id}}/upload",
            upload_shared_figure,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/figures/shared/{{group_id}}/{{name}}",
            shared_figure_item,
            methods=["GET", "DELETE"],
        ),
        Route(f"{prefix}/chat", output_chat, methods=["GET", "POST", "DELETE"]),
        Route(f"{prefix}/share-html", share_output_html, methods=["GET"]),
        Route(f"{prefix}/wechat-draft", push_output_wechat_draft, methods=["POST", "DELETE"]),
        Route(f"{prefix}/publish-payload", prepare_output_publish_payload, methods=["POST"]),
        Route(f"{prefix}/external-drafts", record_output_external_drafts, methods=["POST"]),
        Route(
            f"{prefix}/releases/{{release_id}}/export", export_release, methods=["GET"]
        ),
        Route(f"{WORKSPACE_API}/creator/profile", creator_profile, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/studio/synthesize", synthesize_output, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/pipeline", studio_pipeline, methods=["GET", "POST"]),
        Route(f"{WORKSPACE_API}/studio/ideas/today", today_ideas, methods=["GET"]),
        Route(f"{WORKSPACE_API}/studio/ideas", ideas_collection, methods=["GET", "POST"]),
        Route(f"{WORKSPACE_API}/studio/ideas/dismiss-subtopic", dismiss_subtopic, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/idea-batches", generate_ideas, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/column-ideas", generate_column_ideas, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/ideas/{{idea_id}}", update_idea, methods=["PATCH"]),
        Route(f"{WORKSPACE_API}/studio/ideas/{{idea_id}}", delete_idea, methods=["DELETE"]),
        Route(
            f"{WORKSPACE_API}/studio/ideas/{{idea_id}}/promote",
            promote_idea,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/studio/releases", all_releases, methods=["GET"]),
        Route(f"{WORKSPACE_API}/studio/impact-notices", impact_notices, methods=["GET"]),
        Route(
            f"{WORKSPACE_API}/studio/impact-notices/{{notice_id}}/valid",
            impact_valid,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/impact-notices/{{notice_id}}/dismiss",
            impact_dismiss,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/impact-notices/{{notice_id}}/revise",
            impact_revise,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/studio/variants", variants_list, methods=["GET"]),
        Route(
            f"{WORKSPACE_API}/studio/masters/{{output_id}}/{{release_id}}/variants",
            create_variant,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/variants/{{variant_id}}/preflight",
            preflight_variant,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/variants/{{variant_id}}/render",
            render_variant,
            methods=["GET"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/variants/{{variant_id}}/approve",
            approve_variant,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/variants/{{variant_id}}/published-manually",
            mark_variant_published,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/variants/{{variant_id}}/push-wechat-draft",
            push_variant_wechat_draft,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/exports/evidence-appendix",
            export_appendix,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/exports/share-card", export_share_card, methods=["POST"]),
    ]
