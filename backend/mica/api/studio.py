"""Mica Studio：审计、定稿、灵感池、活文档提醒、证据附录、分享卡、多渠道发布与创作台 HTTP 边界。"""

import hashlib
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote, unquote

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
from mica.knowledge import runlog
from mica.knowledge.cancellation import is_cancelled
from mica.knowledge.domain_policy import policy_for, single_policy_domain
from mica.knowledge.notebooklm_cli import require_notebooklm_version, run_notebooklm
from mica.knowledge.source_recommendations import parse_model_object
from mica.knowledge.studio import StudioStore
from mica.knowledge.studio_ppt import can_preview, find_slide_decks, is_slide_deck, preview_slide_deck
from mica.knowledge.wechat_mp import WECHAT_IMAGE_SUFFIXES, WeChatMPClient, markdown_to_share_html, wechat_inline_image_digests
from mica.knowledge.workspace import (
    KINDS,
    MAX_OUTPUT_BYTES,
    MAX_SOURCE_BYTES,
    WorkspaceError,
    WorkspaceStore,
    _json,
    _now,
)
from mica.platform_compat import file_lock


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
            model_uid=_field(body, "model_uid"),
            verdict=_field(body, "verdict"),
            note=_field(body, "note"),
            allow_local=body.get("allow_local") is True,
        )
    return JSONResponse({"audit": audit})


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
    model_uid = _field(body, "model_uid").strip()

    def _run() -> dict:
        ws = _ws(request)
        settings = request.app.state.settings
        doc = ws.get_output(output_id)
        output = doc["output"]
        text = (doc.get("text") or doc.get("body") or "").strip()
        if not text:
            raise WorkspaceError("文稿正文为空，无法诊断配图节点", 422)
        pool = settings.get_model_pool()
        enabled = {
            m["uid"]: m for m in pool.get("models", []) if m.get("enabled") and m.get("api_key_configured")
        }
        if not enabled:
            raise WorkspaceError("请先在设置中配置并启用至少一个对话模型后再使用 AI 视觉结构诊断", 409)

        has_local_only = output.get("visibility") == "local_only" or ("local_only" in text.lower())
        dp_val = policy_for(settings.get_domain_prompts(), doc.get("policy_domain"))
        vis_rubric = str((dp_val.get("prompts") or {}).get("visual_director") or "").strip()
        reply = settings.invoke_pool_model(
            app="writing",
            usage_app="visual",
            model_uid=model_uid if model_uid in enabled else "",
            strict_model=False,
            validate_reply=lambda raw: parse_model_object(raw, suggestions=list),
            has_local_only=has_local_only,
            allow_local=body.get("allow_local") is True,
            system=(
                "你是 Mica 创作台的独立视觉结构导演（适用于医学、科研、工程、金融等专业文稿）。\n"
                "从读者认知卡点出发，通读下文并诊断 2 至 4 个最需要可视化降维解释的章节节点（如机理通路、诊疗/决策流、系统架构、时序交互或方案对比）。\n"
                + (f"领域视觉指引：{vis_rubric}\n" if vis_rubric else "")
                + "严格约束：\n"
                "1. 只使用支持的 Mermaid 图表类型：flowchart TD / flowchart LR / sequenceDiagram / stateDiagram-v2 / classDiagram / erDiagram；\n"
                "2. 为避免语法错误，节点标签中包含括号、空格或特殊符号时务必用双引号包裹，如 A[\"核心输入 (条件边界)\"]，严禁使用 HTML 标签（<br/>等）；\n"
                "3. 严禁输出任何 [配图占位] 文本，不编造文中不存在的量化数值。\n"
                "必须只输出严格 JSON 对象：{\"suggestions\": [{\"title\": \"图题\", \"target_section\": \"建议插入位置或章节标题\", "
                "\"rationale\": \"读者卡点与配图价值(1句)\", \"diagram_type\": \"flowchart\", \"mermaid_code\": \"flowchart TD\\n...\"}]}"
            ),
            messages=[
                {
                    "role": "user",
                    "content": f"文稿标题：{output['title']}\n\n正文内容：\n{text[:18000]}",
                }
            ],
        )
        parsed = reply.get("validated") or parse_model_object(reply["reply"], suggestions=list)
        raw_list = parsed.get("suggestions") if isinstance(parsed, dict) else []
        suggestions = []
        for item in (raw_list if isinstance(raw_list, list) else [])[:4]:
            if not isinstance(item, dict):
                continue
            code = str(item.get("mermaid_code") or "").strip()
            code = re.sub(r"^```(?:mermaid)?\s*|\s*```$", "", code, flags=re.I | re.S).strip()
            code = re.sub(r"<br\s*/?>", " ", code, flags=re.I)
            if not code:
                continue
            suggestions.append(
                {
                    "title": str(item.get("title") or "系统结构图")[:120],
                    "target_section": str(item.get("target_section") or "核心章节")[:120],
                    "rationale": str(item.get("rationale") or "将抽象架构或流程转化为直观拓扑")[:240],
                    "diagram_type": str(item.get("diagram_type") or "flowchart")[:40],
                    "mermaid_code": code[:4000],
                }
            )
        return {
            "output_id": output_id,
            "model_uid": reply.get("model_uid", ""),
            "suggestions": suggestions,
        }

    return JSONResponse(await run_in_threadpool(_run))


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
            )
        )
    body = await _object_body(request)
    idea = await run_in_threadpool(
        _store(request).create_idea,
        title=_field(body, "title"),
        angle=_field(body, "angle"),
        domain=_field(body, "domain"),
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
    count = int(raw_count) if isinstance(raw_count, (int, float)) else 3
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
    idea = await run_in_threadpool(
        _store(request).update_idea,
        request.path_params["idea_id"],
        saved=saved_flag,
        dismissed=dismissed_flag,
        angle=body.get("angle") if isinstance(body.get("angle"), str) else None,
    )
    if saved_flag is True:
        await run_in_threadpool(_record_idea_action, request, idea, action="idea_adopted")
    elif dismissed_flag is True:
        await run_in_threadpool(_record_idea_action, request, idea, action="idea_dismissed")
    return JSONResponse({"idea": idea})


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




async def research_idea(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        _store(request).research_idea,
        request.path_params["idea_id"],
        question_store=request.app.state.questions,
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


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    return cleaned


_REVISE_CARD_MARKER = "<!--mica-revise:"


def _looks_like_echoed_full_doc(body_norm: str, anchor: str, candidate: str) -> bool:
    if len(body_norm) <= max(400, len(anchor) * 2):
        return False
    idx = body_norm.find(anchor)
    before = body_norm[:idx].strip()
    after = body_norm[idx + len(anchor):].strip()
    probes = [p[:80].strip() for p in (before, after) if len(p.strip()) >= 40]
    return any(probe in candidate for probe in probes)


def _run_studio_chat(
    request: Request,
    *,
    output_id: str,
    message: str,
    model_uid: str,
    mode: str,
    selected_excerpt: str,
    strip_private: bool,
    pinned_refs: list[dict] | None = None,
    allow_local: bool = False,
) -> dict:
    ws = _ws(request)
    studio = _store(request)
    settings = request.app.state.settings
    knowledge = request.app.state.knowledge
    usage = request.app.state.usage
    taste = request.app.state.taste
    doc = ws.get_output(output_id)
    out = doc["output"]
    body = doc["body"]
    source_id = out.get("source_id")
    source_is_local = False
    if source_id:
        try:
            src = ws.get_item(source_id)["item"]
            source_is_local = src.get("visibility") == "local_only"
        except WorkspaceError:
            source_is_local = False

    # 加载用户在创作台钉选的核心智库参考文档（支持 knowledge_page 与 item 混合钉选）
    pinned_blocks: list[str] = []
    pinned_is_local = False
    policy_domains = [ref.get("domain") for ref in doc.get("bound_references", [])]
    for ref in (pinned_refs or [])[:6]:
        if not isinstance(ref, dict):
            continue
        r_type = str(ref.get("target_type") or "").strip()
        r_id = str(ref.get("id") or "").strip()
        if not r_id:
            continue
        try:
            if r_type == "knowledge_page":
                detail = knowledge.get(r_id)
                entry = detail["entry"]
                policy_domains.append(entry.get("domain"))
                if entry.get("visibility") != "public_source":
                    pinned_is_local = True
                raw_extra = ""
                if entry.get("source_item_id"):
                    try:
                        raw_extra = (ws.get_item(entry["source_item_id"]).get("text") or "")[:2000]
                    except WorkspaceError:
                        pass
                pinned_blocks.append(
                    f"#### [智库认知页] {entry['title']}（{entry['domain']}）\n"
                    f"适用条件：{entry.get('conditions', '')}\n"
                    f"{detail.get('markdown', '')[:2200]}\n"
                    + (f"绑定原文节选：\n{raw_extra}" if raw_extra else "")
                )
                vis = entry.get("visibility", "local_only")
                usage.record_event(
                    target_type="knowledge_page",
                    target_id=entry["id"],
                    release_id=entry["revision_id"],
                    action="cited_in_output",
                    context_ref=output_id,
                    visibility=vis,
                    on_learning_event=taste.apply_usage_event,
                )
            elif r_type == "item":
                idoc = ws.get_item(r_id)
                it = idoc["item"]
                policy_domains.append(it.get("domain"))
                if it.get("visibility") != "public_source":
                    pinned_is_local = True
                txt = (idoc.get("text") or it.get("summary") or it.get("excerpt") or "").strip()
                pinned_blocks.append(
                    f"#### [智库参考文档] {it['title']}（{it.get('domain', '')}）\n{txt[:3200]}"
                )
        except WorkspaceError:
            continue

    active_profile = getattr(request.state, "active_profile", None) or {}
    profile_data = active_profile.get("profile") or {}
    priv_constraints = (profile_data.get("private_constraints") or "").strip()
    has_local_only = source_is_local or pinned_is_local or (bool(priv_constraints) and not strip_private)

    creator = studio.get_creator_profile()
    figures = ws.list_figures(output_id)
    kind_label = KINDS.get(out.get("kind", ""), ("创作台",))[0]
    domain_prompts = policy_for(settings.get_domain_prompts(), single_policy_domain(policy_domains))
    coauthor_prompt = (domain_prompts.get("prompts") or {}).get("studio_coauthor", "").strip()
    audit_rubric = (domain_prompts.get("prompts") or {}).get("audit_rubric", "").strip()

    sys_parts = [
        coauthor_prompt
        or "你是 Mica 创作台的深度共创编辑助手，兼顾逻辑严谨性、结构节奏与可读性。",
        f"当前产物：{out.get('title', '')}（类型：{kind_label}）",
    ]
    if audit_rubric:
        sys_parts.append(f"本领域核查与证据准绳：{audit_rubric}")
    if creator.get("default_audience") or creator.get("default_tone"):
        sys_parts.append(
            f"创作者偏好：目标受众={creator.get('default_audience') or '未指定'}，基调={creator.get('default_tone') or '未指定'}。"
        )
    if not strip_private and priv_constraints:
        sys_parts.append(f"任务私有约束：{priv_constraints}")
    if figures:
        fig_refs = ", ".join(f"![{f['name']}]({f['path']})" for f in figures[:20])
        sys_parts.append(f"本篇已上传配图清单：{fig_refs}")
    body_norm = body.replace("\r\n", "\n")
    anchor = selected_excerpt.strip()
    can_local_revise = bool(mode == "revise" and anchor and body_norm.count(anchor) == 1)

    if mode == "revise":
        if can_local_revise:
            sys_parts.append(
                "【工作模式：AI 局部锚定改稿】用户已锚定正文中的指定段落。请严格依据修改意见，仅输出修订后的这一段 Markdown 内容"
                "（不要重复输出文章其余章节，不要输出解释性前后缀或代码块包裹），保留该段原有事实锚点与已插入配图语法。"
            )
        else:
            sys_parts.append(
                "【工作模式：AI 全文改稿】请根据用户修改意见，直接输出修订后的完整 Markdown 正文（不要输出解释性前后缀或代码块包裹），保留既有事实锚点与已插入配图语法。"
            )
    else:
        sys_parts.append(
            "【工作模式：实时讨论】请针对当前草稿与用户关注点给出具体、可执行的修改建议或段落示例。"
        )
    if pinned_blocks:
        joined_pinned = "\n\n".join(pinned_blocks)[:16000]
        sys_parts.append(
            "=== 本篇钉选的核心智库参考资料（请严格依据这些资料细节进行论述、对比与改稿，禁止编造未提及数字） ===\n"
            + joined_pinned
        )
    sys_parts.append(f"--- 当前正文草稿 ---\n{body[:12000]}")

    history = ws.list_output_chat(output_id)[-12:]
    prompt_msgs: list[dict[str, str]] = []
    for m in history:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = str(m.get("content") or "")
        if _REVISE_CARD_MARKER in content:
            content = content.split(_REVISE_CARD_MARKER, 1)[0].strip() or "已完成该次改稿并同步至最新正文草稿。"
        if not prompt_msgs and role == "assistant":
            continue
        if prompt_msgs and prompt_msgs[-1]["role"] == role:
            prompt_msgs[-1]["content"] += "\n" + content
        else:
            prompt_msgs.append({"role": role, "content": content})
    if can_local_revise:
        prompt_user_content = (
            f"（局部改稿：仅修订以下锚定段落，不要输出文章其余部分）\n"
            f"--- 锚定原段 ---\n{anchor}\n--- 修改要求 ---\n{message}"
        )
        saved_user_content = f"（局部改稿 · 锚定段落：{anchor[:72]}{'…' if len(anchor) > 72 else ''}）\n{message}"
    elif anchor:
        prompt_user_content = f"（针对段落：{anchor}）\n{message}"
        saved_user_content = f"（针对段落：{anchor[:120]}{'…' if len(anchor) > 120 else ''}）\n{message}"
    else:
        prompt_user_content = message
        saved_user_content = message
    prompt_msgs.append({"role": "user", "content": prompt_user_content})

    res = settings.invoke_pool_model(
        app="writing",
        usage_app="studio_chat",
        model_uid=model_uid,
        system="\n\n".join(sys_parts),
        messages=prompt_msgs,
        has_local_only=has_local_only,
        allow_local=allow_local,
    )

    updated = None
    revise_meta: dict | None = None
    assistant_content = res["reply"]
    if mode == "revise":
        reply_clean = _strip_code_fence(res["reply"]).strip()
        if reply_clean:
            if can_local_revise and not _looks_like_echoed_full_doc(body_norm, anchor, reply_clean):
                revised = body_norm.replace(anchor, reply_clean, 1)
                actual_scope = "local"
            else:
                revised = reply_clean
                actual_scope = "full"
            if revised.strip() == body_norm.strip():
                assistant_content = "本次改稿结果与当前正文一致，未生成重复版本。"
            else:
                updated = ws.update_output(
                    output_id,
                    revision_id=out["revision_id"],
                    title=out["title"],
                    body=revised,
                )
                prev_rev = out["revision_id"]
                new_rev = updated["output"]["revision_id"]
                structured = ws.diff_output_revisions_structured(
                    output_id, from_revision_id=prev_rev, to_revision_id=new_rev
                )
                diff_rows = structured.get("rows") or []
                diff_info = structured.get("diff") or {}
                added = sum(1 for r in diff_rows if r.get("op") != "equal" and r.get("ln_b") is not None)
                removed = sum(1 for r in diff_rows if r.get("op") != "equal" and r.get("ln_a") is not None)
                ver_a = (diff_info.get("a") or {}).get("version") or ""
                ver_b = (diff_info.get("b") or {}).get("version") or ""
                revise_meta = {
                    "from_rev": prev_rev,
                    "to_rev": new_rev,
                    "from_ver": ver_a,
                    "to_ver": ver_b,
                    "added": added,
                    "removed": removed,
                    "scope": actual_scope,
                }
                scope_label = "局部锚定改稿" if actual_scope == "local" else "全文改稿"
                assistant_content = (
                    f"已完成 **{scope_label}**：`{ver_a}` → `{ver_b}`（+{added} / -{removed} 行）\n"
                    f"{_REVISE_CARD_MARKER}{_json(revise_meta)}-->"
                )

    user_msg = ws.append_output_chat(output_id, role="user", content=saved_user_content)
    assistant_msg = ws.append_output_chat(
        output_id,
        role="assistant",
        content=assistant_content,
        model=res["model_uid"],
        duration_ms=res["duration_ms"],
    )
    return {
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "updated": updated,
        "revise_meta": revise_meta,
        "model_uid": res["model_uid"],
        "duration_ms": res["duration_ms"],
    }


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
            data = await upload.read(MAX_SOURCE_BYTES + 1)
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
            data = await upload.read(MAX_SOURCE_BYTES + 1)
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
        _run_studio_chat,
        request,
        output_id=output_id,
        message=msg,
        model_uid=_field(body, "model_uid"),
        mode=mode,
        selected_excerpt=_field(body, "selected_excerpt"),
        strip_private=body.get("strip_private") is True,
        pinned_refs=pinned_refs,
        allow_local=body.get("allow_local") is True,
    )
    return JSONResponse(res)


_TARGET_LENGTH_RANGES: dict[str, tuple[int, int]] = {
    "short": (800, 1500),      # 短评 / 快讯
    "medium": (2500, 4000),    # 公众号长文
    "long": (5000, 8000),      # 技术分享 / 深度综述
    "xlong": (10000, 16000),   # 系列专题 / 白皮书
}
# 篇幅封顶不应超过 writing 池的输出上限，否则只是徒增等待
_MAX_WRITING_TOKENS = 20000

_DOC_TYPE_SPECS = {
    "tech_doc": (
        "research_memo",
        "专业综述 / 报告",
        "请基于所选多篇资料与笔记，融合撰写出结构严谨的专业分享/综述文档："
        "包含「1. 问题背景与核心矛盾」「2. 核心机制与细节拆解」「3. 关键指标/样本实证」「4. 边界条件与适用局限」「5. 参考来源」。",
    ),
    "architecture_rfc": (
        "research_memo",
        "深度方案 / 路径规范",
        "请基于所选多篇资料，撰写出严谨的深度方案或路径决策文档："
        "包含「背景与目标」「备选路径对比」「关键指标、禁忌/风险边界」「推荐决策与前置条件」「引用出处」。",
    ),
    "paper_review": (
        "research_memo",
        "文献 / 论文精读",
        "请基于所选一手文献与精读笔记，用本领域专业语言直观拆解核心原理、研究设计/实验方法、关键实证数据与局限边界，避免翻译腔。",
    ),
    "comparison": (
        "comparison",
        "多方案 / 路线对比",
        "请把所选多篇文档放到同一评价口径中进行横向对比："
        "输出至少一张清晰的 Markdown 对比矩阵表，逐一分析机理差异、量化收益、隐含代价/风险及适用拐点。",
    ),
    "wechat_article": (
        "creation_studio",
        "深度长文 / 公众科普",
        "请基于所选多篇权威资料与笔记，撰写一篇兼顾专业深度与可读性的深度长文："
        "开头直击真实痛点与核心判断；正文用清晰层次讲透机理与实证依据；结尾给出可执行启发，严禁空洞口号。",
    ),
}


def _prepare_synthesis_context(
    request: Request,
    *,
    page_ids: list[str],
    item_ids: list[str],
    note_ids: list[str],
    doc_type: str,
    custom_title: str,
    audience: str,
    instructions: str,
    source_id: str | None = None,
    use_primary_as_draft: bool = False,
    primary_ref_id: str = "",
    target_length: str = "",
) -> dict:
    ws = _ws(request)
    knowledge = request.app.state.knowledge
    settings = request.app.state.settings

    primary_blocks: list[str] = []
    other_blocks: list[str] = []
    titles: list[str] = []
    primary_title: str = ""
    primary_source_id: str | None = source_id
    has_local_only = False
    cited_pages: list[dict] = []
    policy_domains: list[str | None] = []

    def _is_primary(rid: str) -> bool:
        if primary_ref_id:
            return rid == primary_ref_id
        return not primary_blocks and not other_blocks

    for pid in page_ids:
        try:
            detail = knowledge.get(pid)
        except WorkspaceError:
            continue
        entry = detail["entry"]
        policy_domains.append(entry.get("domain"))
        is_prim = use_primary_as_draft and _is_primary(pid)
        if is_prim:
            primary_title = entry["title"]
            titles.insert(0, entry["title"])
        else:
            titles.append(entry["title"])
        cited_pages.append(entry)
        if entry.get("visibility") != "public_source":
            has_local_only = True
        if primary_source_id is None and entry.get("source_item_id"):
            primary_source_id = entry["source_item_id"]
        md_limit = 10000 if is_prim else 4500
        raw_limit = 6000 if is_prim else 4000
        tag = "[主文底稿 · 智库资产]" if is_prim else "[智库资产]"
        block = [
            f"### {tag} {entry['title']}（领域：{entry['domain']}）",
            f"- 适用边界：{entry.get('conditions') or '未标注'}",
            detail.get("markdown", "")[:md_limit],
        ]
        if entry.get("source_item_id"):
            try:
                raw_src = ws.get_item(entry["source_item_id"])
                raw_txt = (raw_src.get("text") or "").strip()
                if raw_txt:
                    block.append(f"#### 原始文本技术细节节选\n{raw_txt[:raw_limit]}")
            except WorkspaceError:
                pass
        (primary_blocks if is_prim else other_blocks).append("\n".join(block))

    seen_items = set(item_ids)
    all_item_ids = list(item_ids)
    if source_id and source_id not in seen_items:
        all_item_ids.append(source_id)

    for iid in all_item_ids:
        try:
            doc = ws.get_item(iid)
        except WorkspaceError:
            continue
        item = doc["item"]
        policy_domains.append(item.get("domain"))
        is_prim = use_primary_as_draft and _is_primary(iid)
        if is_prim:
            primary_title = item["title"]
            titles.insert(0, item["title"])
        else:
            titles.append(item["title"])
        if item.get("visibility") != "public_source":
            has_local_only = True
        if primary_source_id is None:
            primary_source_id = item["id"]
        text_part = (doc.get("text") or item.get("summary") or item.get("excerpt") or "").strip()
        char_limit = 12000 if is_prim else 5500
        tag = "[主文底稿 · 原始资料]" if is_prim else "[原始资料]"
        (primary_blocks if is_prim else other_blocks).append(
            f"### {tag} {item['title']}（领域：{item.get('domain', '')}）\n{text_part[:char_limit]}"
        )

    if note_ids:
        with ws.connection() as db:
            for nid in note_ids:
                row = db.execute("SELECT * FROM user_notes WHERE id=?", (nid,)).fetchone()
                if row:
                    policy_domains.append(row["domain"])
                    is_prim = use_primary_as_draft and _is_primary(nid)
                    if is_prim:
                        primary_title = row["title"]
                        titles.insert(0, row["title"])
                    else:
                        titles.append(row["title"])
                    note_limit = 10000 if is_prim else 3000
                    tag = "[主文底稿 · 精读笔记]" if is_prim else "[精读笔记]"
                    (primary_blocks if is_prim else other_blocks).append(
                        f"### {tag} {row['title']}\n{str(row['body'])[:note_limit]}"
                    )

    dp_val = policy_for(settings.get_domain_prompts(), single_policy_domain(policy_domains))
    policy_docs = {item["id"]: item for item in (dp_val.get("policy") or {}).get("doc_types", [])}
    kind, type_label, type_prompt = _DOC_TYPE_SPECS.get(
        doc_type,
        ("research_memo", doc_type, "请基于所选资料严谨融合撰写完整专业文档，所有关键数据须可溯源。"),
    )
    spec = policy_docs.get(doc_type) or {}
    type_label = spec.get("label") or type_label
    if spec.get("rubric"):
        type_prompt = f"{type_prompt}\n附加评审侧重点：{spec['rubric']}"

    corpus_blocks = [*primary_blocks, *other_blocks]
    joined_corpus = "\n\n---\n\n".join(corpus_blocks)[:28000]
    if custom_title:
        draft_title = custom_title
    elif len(titles) == 1:
        draft_title = f"{titles[0][:40]} · {type_label}"
    elif len(titles) > 1:
        draft_title = f"{titles[0][:24]} 等 {len(titles)} 篇融合{type_label}"
    else:
        draft_title = type_label

    coauthor_rubric = str((dp_val.get("prompts") or {}).get("studio_coauthor") or "").strip()
    base_draft_instr = (
        f"【写作策略：以主文《{primary_title or (titles[0] if titles else draft_title)}》为底稿】"
        "请以标有「主文底稿」的文章结构、核心主线与关键内容为底稿基础进行改写、打磨与扩写，保留其有价值的实证与细节，"
        "并将其余「参考材料」中的补充论据、参数对比与边界条件自然融入正文。\n"
        if use_primary_as_draft and primary_blocks
        else ""
    )
    # 目标篇幅：写进系统提示让模型在构思阶段就把字数纳入考量，同时返回 token 上限用于硬封顶。
    length_range = _TARGET_LENGTH_RANGES.get(target_length)
    length_instr = (
        f"【篇幅要求】正文（含标题与小标题，不含代码块）请控制在约 {length_range[0]}–{length_range[1]} 字，"
        "按此预算规划章节深度与论据数量，不要为凑字数注水，也不要明显超出上限。\n"
        if length_range
        else ""
    )
    sys_prompt = (
        f"你是跨学科资深专业主编与领域专家。\n"
        f"任务类型：{type_label}\n"
        f"目标受众：{audience}\n"
        f"{type_prompt}\n"
        + base_draft_instr
        + length_instr
        + (f"工作区写作风格口径：{coauthor_rubric}\n" if coauthor_rubric else "")
        + (f"用户补充写作要求：{instructions}\n" if instructions else "")
        + "约束：\n"
        "1. 严格以所给资料为事实依据（若未附参考资料则聚焦主题框架与工程原理推演），严禁编造文献、样本/实验指标或不存在的结论；\n"
        "2. 直接输出完整的 Markdown 正文（首行为 `# 标题`），无需额外客套前后缀；\n"
        "3. 关键专业术语保留原词并用准确中文讲清机制与边界。"
    )
    user_content = (
        f"拟定主题：{draft_title}\n\n以下是精选的参考资料与笔记：\n\n{joined_corpus}"
        if joined_corpus
        else f"拟定主题：{draft_title}\n\n当前为空白选题开写，请围绕主题与写作说明输出逻辑严谨、结构完整的专业初稿。"
    )
    return {
        "kind": kind,
        "type_label": type_label,
        "draft_title": draft_title,
        "joined_corpus": joined_corpus,
        "sys_prompt": sys_prompt,
        "user_content": user_content,
        "primary_source_id": primary_source_id,
        "has_local_only": has_local_only,
        "cited_pages": cited_pages,
        "max_output_tokens": (
            # 中英文混排约 1 字 ≈ 0.75 token，上限再留 25% 余量给 Markdown 标记
            min(_MAX_WRITING_TOKENS, int(length_range[1] * 0.75 * 1.25) + 256)
            if length_range
            else 0
        ),
    }


def _record_cited_pages_usage(request: Request, cited_pages: list[dict], output_id: str) -> None:
    usage = request.app.state.usage
    taste = request.app.state.taste
    for entry in cited_pages:
        vis = entry.get("visibility", "local_only")
        usage.record_event(
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            action="cited_in_output",
            context_ref=output_id,
            visibility=vis,
            on_learning_event=taste.apply_usage_event,
        )


def _record_output_refs_usage(request: Request, output_id: str, *, action: str) -> None:
    ws = _ws(request)
    knowledge = request.app.state.knowledge
    usage = request.app.state.usage
    taste = request.app.state.taste
    try:
        doc = ws.get_output(output_id)
    except WorkspaceError:
        return
    for ref in doc.get("bound_references") or []:
        if not isinstance(ref, dict) or ref.get("type") != "knowledge_page" or not ref.get("id"):
            continue
        if ref.get("visibility") != "public_source":
            continue
        try:
            entry = knowledge.get(ref["id"])["entry"]
        except WorkspaceError:
            continue
        if entry.get("visibility") != "public_source":
            continue
        usage.record_event(
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            action=action,
            context_ref=output_id,
            visibility="public_source",
            on_learning_event=taste.apply_usage_event,
        )


async def stream_output_draft(request: Request) -> StreamingResponse:
    output_id = request.path_params["output_id"]
    body = await _object_body(request)
    model_uid_req = _field(body, "model_uid").strip()
    instructions_req = _field(body, "instructions").strip()
    allow_local = body.get("allow_local") is True

    def _prepare() -> dict:
        ws = _ws(request)
        studio = _store(request)
        doc = ws.get_output(output_id)
        out = doc["output"]
        brief = studio.get_brief(output_id)
        refs = doc.get("bound_references") or out.get("references") or []
        page_ids = [r["id"] for r in refs if r.get("type") == "knowledge_page" and r.get("id")]
        item_ids = [r["id"] for r in refs if r.get("type") == "item" and r.get("id")]
        note_ids = [r["id"] for r in refs if r.get("type") == "note" and r.get("id")]
        instructions = instructions_req or brief.get("instructions") or brief.get("question") or ""
        audience = brief.get("audience") or "研发工程师 / 技术专家"
        doc_type = brief.get("doc_type") or "tech_doc"
        custom_title = str(out.get("title") or "").strip()
        if custom_title in KINDS.values():
            custom_title = ""
        # 篇幅：优先取本次请求显式传入，否则用 brief 里保存的目标篇幅
        target_length = (_field(body, "target_length") or str(brief.get("target_length") or "")).strip()
        ctx = _prepare_synthesis_context(
            request,
            page_ids=page_ids,
            item_ids=item_ids,
            note_ids=note_ids,
            doc_type=doc_type,
            custom_title=custom_title,
            audience=audience,
            instructions=instructions,
            source_id=out.get("source_id"),
            use_primary_as_draft=bool(brief.get("use_primary_as_draft")),
            primary_ref_id=str(brief.get("primary_ref_id") or ""),
            target_length=target_length,
        )
        chosen_model = model_uid_req or brief.get("model_uid") or ""
        return {
            "out": out,
            "ctx": ctx,
            "model_uid": chosen_model,
            "custom_title": custom_title,
            "target_length": target_length,
        }

    target_length = (_field(body, "target_length") or "").strip()
    if target_length and target_length not in _TARGET_LENGTH_RANGES:
        raise WorkspaceError("目标篇幅参数无效", 422)
    prep = await run_in_threadpool(_prepare)

    def _stream():
        ws = _ws(request)
        settings = request.app.state.settings
        ctx = prep["ctx"]
        out = prep["out"]
        for ev in settings.stream_pool_model(
            app="writing",
            model_uid=prep["model_uid"],
            system=ctx["sys_prompt"],
            messages=[{"role": "user", "content": ctx["user_content"]}],
            has_local_only=ctx["has_local_only"],
            allow_local=allow_local,
            max_tokens_cap=int(ctx.get("max_output_tokens") or 0),
        ):
            if ev.get("type") == "done":
                final_body = _strip_code_fence(ev.get("reply") or "")
                if not final_body:
                    raise WorkspaceError("模型返回正文为空，请重试", 502)
                final_title = out["title"]
                first_line = final_body.splitlines()[0].strip() if final_body else ""
                if not prep["custom_title"] and first_line.startswith("# "):
                    final_title = first_line[2:].strip()[:300] or final_title
                updated = ws.update_output(
                    output_id,
                    revision_id=out["revision_id"],
                    title=final_title,
                    body=final_body,
                    ai_draft_state="done",
                )
                _record_cited_pages_usage(request, ctx["cited_pages"], output_id)
                yield {
                    "type": "done",
                    "output": updated["output"],
                    "body": updated["body"],
                    "model_uid": ev.get("model_uid") or "",
                    "duration_ms": ev.get("duration_ms") or 0,
                }
            else:
                yield ev

    return _sse_stream(_stream, task="STUDIO")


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

    doc_type = (_field(body, "doc_type") or "tech_doc").strip()
    custom_title = _field(body, "title").strip()
    audience = _field(body, "audience").strip() or "领域专业读者 / 同行专家"
    instructions = _field(body, "instructions").strip()
    model_uid = _field(body, "model_uid").strip()
    request_id = _field(body, "request_id").strip()
    allow_local = body.get("allow_local") is True

    def _run() -> dict:
        ws = _ws(request)
        settings = request.app.state.settings
        active = request.state.active_profile
        ctx = _prepare_synthesis_context(
            request,
            page_ids=page_ids,
            item_ids=item_ids,
            note_ids=note_ids,
            doc_type=doc_type,
            custom_title=custom_title,
            audience=audience,
            instructions=instructions,
        )
        draft_title = ctx["draft_title"]
        pool = settings.get_model_pool()
        enabled_models = [m for m in pool.get("models", []) if m.get("enabled") and m.get("api_key_configured")]
        used_model = ""
        generated_body = ""
        if enabled_models:
            res = settings.invoke_pool_model(
                app="writing",
                model_uid=model_uid,
                system=ctx["sys_prompt"],
                messages=[{"role": "user", "content": ctx["user_content"]}],
                has_local_only=ctx["has_local_only"],
                allow_local=allow_local,
            )
            generated_body = (res.get("reply") or "").strip()
            used_model = res.get("model_uid") or ""

        if not generated_body:
            generated_body = (
                f"# {draft_title}\n\n"
                f"> 注：当前工作区未启用可用的生成模型（或仅在本地合成框架），以下已为你汇总全部所选智库文档骨架，可打开右上角 AI 共创或检查模型设置后继续精修。\n\n"
                + ctx["joined_corpus"]
            )

        first_line = generated_body.splitlines()[0].strip() if generated_body else ""
        if not custom_title and first_line.startswith("# "):
            draft_title = first_line[2:].strip()[:300] or draft_title

        refs = [{"type": "knowledge_page", "id": pid} for pid in page_ids] + [
            {"type": "item", "id": iid} for iid in item_ids
        ] + [{"type": "note", "id": nid} for nid in note_ids]
        out = ws.create_output(
            kind=ctx["kind"],
            title=draft_title,
            source_id=ctx["primary_source_id"],
            request_id=request_id or f"synth:{'-'.join(page_ids + item_ids)[:24]}:{_now()}",
            task_profile=active,
            generated_body=generated_body,
            generated_title=draft_title,
            references=refs or None,
        )
        out_id = out["output"]["id"]
        _store(request).update_brief(
            out_id,
            {
                "doc_type": doc_type,
                "question": instructions[:300] if instructions else draft_title,
                "audience": audience,
                "instructions": instructions,
                "falsifier_and_gaps": "",
            },
        )
        _record_cited_pages_usage(request, ctx["cited_pages"], out_id)
        return {**out, "model_uid": used_model}

    return JSONResponse(await run_in_threadpool(_run))


async def share_output_html(request: Request) -> Response:
    output_id = request.path_params["output_id"]
    download = request.query_params.get("download") == "1"

    def _run() -> dict:
        doc = _ws(request).get_output(output_id)
        out = doc["output"]
        title = out.get("title") or "Mica 技术文档"
        kind_label = KINDS.get(out.get("kind", ""), ("技术文档",))[0]
        html_doc = markdown_to_share_html(
            doc.get("body") or "",
            title=title,
            subtitle=f"{kind_label} · 更新于 {out.get('updated_at', '')[:10]}",
        )
        safe_name = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "_", title).strip("_")[:48] or "mica-doc"
        return {"title": title, "html": html_doc, "filename": f"{safe_name}.html"}

    data = await run_in_threadpool(_run)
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


def _make_wechat_image_resolver(ws: WorkspaceStore):
    """解析文稿内本地图床路径为已校验图片 Path，供草稿推送自动转传微信图床。"""

    def _resolve(src: str) -> Path | None:
        raw = unquote(src.split("?", 1)[0].split("#", 1)[0])
        try:
            if m := re.match(r"^/api/v1/outputs/([^/]+)/figures/([^/]+)$", raw):
                return ws.get_figure_path(m.group(1), m.group(2))
            if m := re.match(r"^/api/v1/figures/shared/([^/]+)/([^/]+)$", raw):
                return ws.get_shared_figure_path(m.group(1), m.group(2))
        except WorkspaceError:
            return None
        return None

    return _resolve


def _assert_external_privacy(
    ws: WorkspaceStore,
    doc: dict[str, Any],
    content_md: str,
    *,
    allow_local: bool,
    forbid_local: bool = False,
    target_label: str,
    check_text: bool = False,
) -> None:
    """统一校验绑定资料（主 source_id 与 bound_references）及正文中的 local_only 隐私边界。"""
    out = doc["output"]
    has_local = any(isinstance(ref, dict) and ref.get("visibility") == "local_only" for ref in (doc.get("bound_references") or []))
    if not has_local and out.get("source_id"):
        try:
            has_local = ws.get_item(out["source_id"])["item"].get("visibility") == "local_only"
        except WorkspaceError as exc:
            if exc.status == 403:
                raise
    has_text = bool(check_text and re.search(r"(?:^|\n)## (?:任务背景[^\n]*|[^\n]*local_only[^\n]*)|local_only|本机约束|私有约束", content_md or "", re.IGNORECASE))
    if not has_local and not has_text:
        return
    if forbid_local:
        raise WorkspaceError(f"P01 绝对禁止：系统已开启「绝对禁止外发本地私有资料」，禁止发送至{target_label}。", 403)
    if not allow_local:
        detail = "绑定了 local_only 本地私有资料" if has_local else "正文含有 local_only / 本机私有约束"
        hint = "（可单次确认外发，或开启全局绝对禁止）" if target_label == "NotebookLM" else ""
        raise WorkspaceError(f"P01 隐私拦截：文稿{detail}，默认禁止发送至{target_label}{hint}。", 403)


def _push_wechat_draft_common(
    request: Request,
    ws: WorkspaceStore,
    *,
    fig_output_id: str,
    snapshot_id: str,
    credentials: tuple[str, str, dict[str, Any]],
    title: str,
    content_md: str,
    body: dict,
    variant_id: str = "",
    use_first_figure: bool = True,
) -> dict:
    app_id, app_secret, cfg = credentials
    chosen_thumb = _field(body, "thumb_media_id").strip() or str(cfg.get("default_thumb_media_id") or "").strip()
    cover_path = None
    if not chosen_thumb and use_first_figure:
        for fig in ws.list_figures(fig_output_id):
            cand = ws.get_figure_path(fig_output_id, fig["name"])
            if cand.suffix.lower() in WECHAT_IMAGE_SUFFIXES:
                cover_path = cand
                break
    options = {
        "title": title, "content_md": content_md,
        "author": _field(body, "author").strip() or str(cfg.get("author") or ""),
        "digest": _field(body, "digest").strip(),
        "thumb_media_id": chosen_thumb,
        "allow_inline_cover": use_first_figure,
        "need_open_comment": int(cfg.get("need_open_comment", 1)),
        "only_fans_can_comment": int(cfg.get("only_fans_can_comment", 0)),
    }
    cover = None
    if cover_path is not None:
        cover_stat = cover_path.stat()
        cover = (cover_path.name, cover_stat.st_size, cover_stat.st_mtime_ns)
    resolve_image = _make_wechat_image_resolver(ws)
    payload = [fig_output_id, variant_id, snapshot_id, app_id, cover, options]
    if "![" in content_md and (images := wechat_inline_image_digests(content_md, resolve_image)):
        payload.append(images)
    fingerprint = hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()
    return _store(request).send_wechat_draft(
        fig_output_id, variant_id, app_id, fingerprint, _field(body, "retry_token"),
        lambda reserve: WeChatMPClient.push_draft(
            app_id=app_id, app_secret=app_secret, cover_image_path=cover_path,
            image_resolver=resolve_image, before_submit=reserve, **options,
        ),
    )


async def push_output_wechat_draft(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    body = await _object_body(request)
    if body.get("confirm_public") is not True:
        raise WorkspaceError("推送到微信公众号草稿箱前，必须先确认本文可公开发布（P01 守恒）", 422)

    title_override = _field(body, "title").strip()
    use_first_figure = body.get("use_first_figure", True) is True
    strip_private = body.get("strip_private", True) is True

    def _run() -> dict:
        ws = _ws(request)
        studio = _store(request)
        doc = ws.get_output(output_id)
        out = doc["output"]
        content_md = studio.finalized_content(output_id, doc)
        _assert_external_privacy(ws, doc, content_md, allow_local=False, target_label="微信公众号草稿箱")
        if strip_private:
            content_md = re.sub(
                r"\n## (?:任务背景[^\n]*|[^\n]*`local_only`[^\n]*)\n[\s\S]*?(?=\n## |\Z)",
                "",
                content_md,
            ).strip()

        final_title = title_override or out.get("title") or "技术深度解析"
        pushed = _push_wechat_draft_common(
            request,
            ws,
            fig_output_id=output_id,
            snapshot_id=out["revision_id"],
            credentials=request.app.state.settings.resolve_wechat_credentials(),
            title=final_title,
            content_md=content_md,
            body=body,
            use_first_figure=use_first_figure,
        )
        if not pushed.get("reused"):
            _record_output_refs_usage(request, output_id, action="wechat_pushed")
        return {**pushed, "wechat_draft": studio.get_brief(output_id).get("wechat_draft")}

    return JSONResponse(await run_in_threadpool(_run))


async def push_variant_wechat_draft(request: Request) -> JSONResponse:
    variant_id = request.path_params["variant_id"]
    body = await _object_body(request)
    if body.get("confirm_public") is not True:
        raise WorkspaceError("推送到微信公众号草稿箱前，必须确认可公开发布", 422)
    use_first_figure = body.get("use_first_figure", True) is True

    def _run() -> dict:
        ws = _ws(request)
        studio = _store(request)
        credentials = request.app.state.settings.resolve_wechat_credentials()
        v = studio.require_variant_wechat_ready(variant_id, credentials[0])
        parent_doc = ws.get_output(v["output_id"])
        _assert_external_privacy(ws, parent_doc, v["body"], allow_local=False, target_label="微信公众号草稿箱")

        pushed = _push_wechat_draft_common(
            request,
            ws,
            fig_output_id=v["output_id"],
            snapshot_id=v["release_id"],
            credentials=credentials,
            variant_id=variant_id,
            title=v["title"],
            content_md=v["body"],
            body=body,
            use_first_figure=use_first_figure,
        )
        if not pushed.get("reused"):
            _record_output_refs_usage(request, v["output_id"], action="wechat_pushed")
        return {"variant": studio.get_variant(variant_id), "draft": pushed}

    return JSONResponse(await run_in_threadpool(_run))


def _ppt_deck_version(deck: Path) -> str:
    stat = deck.stat()
    return f"{stat.st_size}-{stat.st_mtime_ns}"


def _ppt_file_info(output_id: str, deck: Path) -> dict:
    base = f"{WORKSPACE_API}/outputs/{output_id}"
    name = quote(deck.name, safe="")
    version = _ppt_deck_version(deck)
    return {
        "name": deck.name,
        "format": deck.suffix[1:].lower(),
        "download_url": f"{base}/figures/{name}?v={version}",
        "preview_url": f"{base}/ppt/preview?name={name}&v={version}" if can_preview(deck) else None,
    }


def _ppt_fingerprint(state: Any, doc: dict[str, Any], ppt_cfg: dict[str, Any], content: str | None = None) -> tuple[str, str]:
    from mica.knowledge.output_language import read_value as read_output_language

    with state.workspace.connection() as db:
        lang = read_output_language(db)["language"]
    nb_lang = {"zh-CN": "zh_Hans", "zh-TW": "zh_Hant", "en": "en", "ja": "ja", "ko": "ko", "fr": "fr", "de": "de", "es": "es"}.get(lang, "")
    body_text = (doc.get("body") or "") if content is None else content
    payload = _json({
        "rev": doc["output"].get("revision_id", ""),
        "body": hashlib.sha256(body_text.strip().encode("utf-8")).hexdigest(),
        "format": ppt_cfg.get("format", "pptx"),
        "style": ppt_cfg.get("style", "detailed"),
        "prompt": str(ppt_cfg.get("prompt") or "").strip(),
        "lang": nb_lang,
    })
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16], nb_lang


def _matching_ppt_deck(decks: list[Path], fingerprint: str) -> Path | None:
    if not decks:
        return None
    try:
        manifest = json.loads((decks[0].parent / ".ppt-manifest.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("fingerprint") != fingerprint:
            return None
        return next(
            (deck for deck in decks if deck.name == manifest.get("deck") and _ppt_deck_version(deck) == manifest.get("version")),
            None,
        )
    except (OSError, ValueError):
        return None


async def output_ppt_status(request: Request) -> JSONResponse:
    output_id = request.path_params["output_id"]
    state = request.app.state

    def _read() -> dict:
        decks = find_slide_decks(state.workspace, output_id)
        ppt_cfg = state.settings.get_studio_channels()["ppt"]
        matching = None
        if decks:
            fp, _ = _ppt_fingerprint(state, state.workspace.get_output(output_id), ppt_cfg)
            matching = _matching_ppt_deck(decks, fp)
            if matching is not None:
                decks = [matching, *[deck for deck in decks if deck != matching]]
        return {
            "decks": [_ppt_file_info(output_id, deck) for deck in decks],
            "generation_enabled": bool(ppt_cfg["enabled"]),
            "stale": bool(decks) and matching is None,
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
    force = req_body.get("force") is True
    allow_local = req_body.get("allow_local") is True
    revision_id = _field(req_body, "revision_id").strip()
    if allow_local and not revision_id:
        raise WorkspaceError("确认发送本地私有资料时必须指定文稿修订", 422)
    output_id = request.path_params["output_id"]
    state = request.app.state

    def _generate(cfg: dict, doc: dict) -> Path:
        import subprocess
        import tempfile

        ppt_cfg = cfg["ppt"]
        if not ppt_cfg["enabled"]:
            raise WorkspaceError("演讲 PPT 未启用：请在设置 → 创作台开启", 409)
        if cfg.get("ppt_cli_error"):
            raise WorkspaceError(cfg["ppt_cli_error"], 422)
        cli = cfg.get("ppt_cli_path") or ""
        if not cli:
            raise WorkspaceError(
                "NotebookLM 尚未接入。请到「设置 → 创作台 → 演讲 PPT」按三步向导完成安装与 Google 登录。", 422
            )
        title = doc["output"].get("title") or "未命名文稿"
        body = _store(request).finalized_content(output_id, doc).strip()
        if not body:
            raise WorkspaceError("文稿正文为空，无法生成演讲 PPT", 409)
        require_notebooklm_version(cli)
        forbid_local = state.settings.is_local_external_forbidden()
        _assert_external_privacy(
            state.workspace,
            doc,
            body,
            allow_local=allow_local,
            forbid_local=forbid_local,
            target_label="NotebookLM",
            check_text=True,
        )

        fmt = ppt_cfg.get("format", "pptx")
        style = ppt_cfg.get("style", "detailed")
        fp, nb_lang = _ppt_fingerprint(state, doc, ppt_cfg, content=body)

        def run_cli(args: list[str], timeout: int) -> str:
            try:
                proc = run_notebooklm(cli, args, timeout=timeout, cancelled=is_cancelled)
            except subprocess.TimeoutExpired as exc:
                raise WorkspaceError("NotebookLM 命令执行超时，请稍后重试", 504) from exc
            except OSError as exc:
                raise WorkspaceError("NotebookLM 命令无法启动，请检查 CLI 路径", 502) from exc
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()[:300]
                raise WorkspaceError(f"NotebookLM 命令失败：{detail or proc.returncode}", 502)
            return proc.stdout

        out_dir = state.workspace._figure_dir(output_id)
        with tempfile.TemporaryDirectory(prefix=".ppt-", dir=out_dir) as tmp:
            src = Path(tmp) / "draft.md"
            src.write_text(f"# {title}\n\n{body}", encoding="utf-8")
            nb_out = run_cli(["create", title[:80], "--json"], 120)
            try:
                nb_payload = json.loads(nb_out)
                notebook_id = (
                    (nb_payload.get("notebook") or {}).get("id")
                    or nb_payload.get("id")
                    or nb_payload.get("notebook_id")
                    or ""
                )
            except ValueError:
                notebook_id = ""
            if not notebook_id:
                for token in re.findall(r"[a-f0-9-]{16,}", nb_out or ""):
                    notebook_id = token
                    break
            if not notebook_id:
                raise WorkspaceError("无法解析 NotebookLM 返回的笔记本 ID", 502)
            try:
                src_out = run_cli(
                    ["source", "add", str(src), "-n", notebook_id, "--type", "file", "--title", title[:80], "--json"],
                    180,
                )
                try:
                    src_payload = json.loads(src_out)
                    source_id = (
                        (src_payload.get("source") or {}).get("id")
                        or src_payload.get("source_id")
                        or src_payload.get("id")
                        or ""
                    )
                except ValueError:
                    source_id = ""
                if source_id:
                    run_cli(["source", "wait", source_id, "-n", notebook_id, "--timeout", "120"], 150)

                ppt_prompt = str(ppt_cfg.get("prompt") or "").strip()
                gen_args = ["generate", "slide-deck"]
                if ppt_prompt:
                    prompt_file = Path(tmp) / "slide_prompt.txt"
                    prompt_file.write_text(ppt_prompt, encoding="utf-8")
                    gen_args += ["--prompt-file", str(prompt_file)]
                gen_args += ["--format", style, "--wait", "--timeout", "600", "-n", notebook_id]
                if nb_lang:
                    gen_args += ["--language", nb_lang]
                run_cli(gen_args, 900)
                safe_title = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", title)[:40].strip("_") or "slides"
                if re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9¹²³]", safe_title, re.IGNORECASE):
                    safe_title = f"deck_{safe_title}"
                out_path = out_dir / f"{safe_title}.{fmt}"
                pending = Path(tmp) / out_path.name
                run_cli(
                    ["download", "slide-deck", str(pending), "--format", fmt, "-n", notebook_id],
                    300,
                )
                if not is_slide_deck(pending):
                    raise WorkspaceError("NotebookLM 未返回有效的演示文稿", 502)
                manifest = Path(tmp) / ".ppt-manifest.json"
                manifest.write_text(
                    _json({"fingerprint": fp, "deck": out_path.name, "version": _ppt_deck_version(pending)}),
                    encoding="utf-8",
                )
                with state.workspace.connection(write=True) as db:
                    state.workspace._output(db, output_id)
                    pending.replace(out_path)
                    manifest.replace(out_dir / manifest.name)
                runlog.log("STUDIO", "PPT", "ok", title=title[:40], fmt=fmt, notebook=notebook_id[:12])
                return out_path
            finally:
                if ppt_cfg.get("auto_delete_notebook"):
                    try:
                        proc = run_notebooklm(cli, ["delete", "-n", notebook_id, "--yes"], timeout=45, cancelled=None)
                        if proc.returncode != 0:
                            runlog.log("STUDIO", "PPT", "cleanup_fail", notebook=notebook_id[:12], code=proc.returncode)
                    except (OSError, subprocess.SubprocessError):
                        runlog.log("STUDIO", "PPT", "cleanup_fail", notebook=notebook_id[:12])

    def _result(decks: list[Path], *, reused: bool, stale: bool = False) -> dict:
        files = [_ppt_file_info(output_id, deck) for deck in decks]
        message = "已打开已有演示文稿" if reused else f"演讲 PPT 已生成：{decks[0].name}"
        return {
            "ok": True,
            "path": str(decks[0]),
            "format": files[0]["format"],
            "download_url": files[0]["download_url"],
            "decks": files,
            "reused": reused,
            "stale": stale,
            "message": f"{message}。当前正文或配置已更新。" if stale else message,
        }

    def _run() -> dict:
        state.workspace._figure_dir(output_id, create=False)
        try:
            with file_lock(state.workspace.root / ".ppt-locks" / f"{output_id}.lock", blocking=False):
                cfg = state.settings.get_studio_channels()
                doc = state.workspace.get_output(output_id)
                if revision_id and doc["output"]["revision_id"] != revision_id:
                    raise WorkspaceError("文稿修订已更新，请刷新后重新确认生成", 409)
                existing = find_slide_decks(state.workspace, output_id)
                cur_fp, _ = _ppt_fingerprint(state, doc, cfg["ppt"])
                matching = _matching_ppt_deck(existing, cur_fp)
                if not force and matching is not None:
                    return _result([matching, *[deck for deck in existing if deck != matching]], reused=True)
                generated = _generate(cfg, doc)
                latest_cfg = state.settings.get_studio_channels()["ppt"]
                latest_doc = state.workspace.get_output(output_id)
                latest_fp, _ = _ppt_fingerprint(state, latest_doc, latest_cfg)
                decks = find_slide_decks(state.workspace, output_id)
                if generated not in decks:
                    raise WorkspaceError("新生成的演示文稿已无法读取，请重新生成", 409)
                return _result(
                    [generated, *[deck for deck in decks if deck != generated]],
                    reused=False, stale=_matching_ppt_deck(decks, latest_fp) != generated,
                )
        except BlockingIOError as exc:
            existing = find_slide_decks(state.workspace, output_id)
            if existing and not force:
                ppt_cfg = state.settings.get_studio_channels()["ppt"]
                fp, _ = _ppt_fingerprint(state, state.workspace.get_output(output_id), ppt_cfg)
                matching = _matching_ppt_deck(existing, fp)
                if matching is not None:
                    return _result([matching, *[deck for deck in existing if deck != matching]], reused=True)
                return _result(existing, reused=True, stale=True)
            raise WorkspaceError("此文稿的演讲 PPT 正在生成，请稍后查看", 409) from exc

    return JSONResponse(await run_in_threadpool(_run))


def studio_routes() -> list[Route]:
    prefix = f"{WORKSPACE_API}/outputs/{{output_id}}"
    return [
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
        Route(f"{prefix}/wechat-draft", push_output_wechat_draft, methods=["POST"]),
        Route(
            f"{prefix}/releases/{{release_id}}/export", export_release, methods=["GET"]
        ),
        Route(f"{WORKSPACE_API}/creator/profile", creator_profile, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/studio/synthesize", synthesize_output, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/ideas/today", today_ideas, methods=["GET"]),
        Route(f"{WORKSPACE_API}/studio/ideas", ideas_collection, methods=["GET", "POST"]),
        Route(f"{WORKSPACE_API}/studio/idea-batches", generate_ideas, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/column-ideas", generate_column_ideas, methods=["POST"]),
        Route(f"{WORKSPACE_API}/studio/ideas/{{idea_id}}", update_idea, methods=["PATCH"]),
        Route(
            f"{WORKSPACE_API}/studio/ideas/{{idea_id}}/promote",
            promote_idea,
            methods=["POST"],
        ),
        Route(
            f"{WORKSPACE_API}/studio/ideas/{{idea_id}}/research",
            research_idea,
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
