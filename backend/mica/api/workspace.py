"""本地工作区的 HTTP 边界。"""

from __future__ import annotations

import io
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import AsyncIterator
from dataclasses import asdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse

from mica.api import Route
from mica.knowledge.workspace_service import (
    activate_and_configure_sources,
    compare_discovery_queries,
    create_output_service,
    interpret_with_optional_llm,
    preview_discovery_profile_service,
    suggest_sources_with_llm,
    with_source_plan,
)
from mica.packs.catalog import MAX_SOURCE_CANDIDATES, match_workspace_catalog
from mica.knowledge.discovery_lineage import query_version, record_batch, search_route, version_of
from mica.knowledge.intelligence import preprocess_batch
from mica.knowledge.usage import UsageStore, canonical_article_key
from mica.knowledge.discovery_preferences import (
    academic_direction_sources, assess_candidate, is_profile_query_source, profile_query_sources, query_sources, reference_sample,
)
from mica.knowledge.profile import ProfileStore, _normalize_sources, _profile
from mica.knowledge.source_excerpt import page_text, source_text
from mica.knowledge.source_probe import discover_sources_from_feedback, probe_candidates_batch
from mica.knowledge.sources import _https_get, public_url
from mica.knowledge.source_recommendations import parse_json_block, recommend_sources_for_profile
from mica.knowledge.workspace import (
    KINDS,
    MAX_OUTPUT_BYTES,
    MAX_TEXT_BYTES,
    WorkspaceStore,
    WorkspaceError,
    _id, _now,
    max_source_bytes,
    source_too_large,
)

from mica.ingest.doc_extract import (
    MEDIA_TYPES,
    extract_docx_text as _docx_text,
    extract_pdf_structured,
)

WORKSPACE_API = "/api/v1"
MAX_JSON_BYTES = 256 * 1024


class BodyTooLarge(MultiPartException):
    pass


async def _chunks(request: Request, limit: int) -> AsyncIterator[bytes]:
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise BodyTooLarge("请求内容超过大小限制")
        yield chunk


def _reject_json_constant(value: str) -> None:
    raise ValueError(value)


async def _object_body(request: Request, limit: int = MAX_JSON_BYTES) -> dict[str, Any]:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise WorkspaceError("请求格式应为 JSON", 415)
    body = bytearray()
    try:
        async for chunk in _chunks(request, limit):
            body.extend(chunk)
        value = json.loads(body, parse_constant=_reject_json_constant)
    except BodyTooLarge as exc:
        raise WorkspaceError("请求内容超过大小限制", 413) from exc
    except (ValueError, RecursionError) as exc:
        raise WorkspaceError("请求内容不是有效 JSON", 400) from exc
    if not isinstance(value, dict):
        raise WorkspaceError("请求内容应为对象", 400)
    return value


def _optional_topics(body: dict[str, Any]) -> list[str] | None:
    if "topics" not in body:
        return None
    return _clean_topics_value(body["topics"])


def _clean_topics_value(value: object) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(topic, str) for topic in value):
        raise WorkspaceError("topics 应为字符串数组", 422)
    return WorkspaceStore.clean_topics([_field({"topic": topic}, "topic") for topic in value])


def _form_topics(form: FormData) -> list[str] | None:
    raw = form.get("topics")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        raise WorkspaceError("topics 应为 JSON 字符串数组", 422)
    try:
        return _clean_topics_value(json.loads(raw))
    except ValueError as exc:
        raise WorkspaceError("topics 应为 JSON 字符串数组", 422) from exc


from mica.knowledge.workspace_service import _field


def _offset(value: object) -> int:
    if type(value) is not int or value < 0 or value > 2**31 - 1:
        raise WorkspaceError("分页位置无效", 400)
    return value


async def _upload_form(request: Request) -> FormData:
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "multipart/form-data"
    ):
        raise WorkspaceError("请选择 PDF 或本地文本资料", 415)

    async def stream() -> AsyncIterator[bytes]:
        try:
            async for chunk in _chunks(request, max_source_bytes() + 64 * 1024):
                yield chunk
        except ClientDisconnect as exc:
            raise MultiPartException("上传已中断") from exc

    parser = MultiPartParser(
        request.headers, stream(), max_files=1, max_fields=4, max_part_size=4096
    )
    try:
        return await parser.parse()
    except BodyTooLarge as exc:
        raise WorkspaceError("单份资料最多 20 MiB", 413) from exc
    except (MultiPartException, MultipartParseError) as exc:
        raise WorkspaceError("无法读取上传表单", 400) from exc


async def _source_document(source: bytes, suffix: str) -> tuple[str, dict | None]:
    if suffix == ".pdf":
        if not source.startswith(b"%PDF-"):
            raise WorkspaceError("文件内容不是有效的 PDF", 422)
        result = await run_in_threadpool(extract_pdf_structured, source)
        return result.text, result.metadata
    if suffix == ".docx":
        text = await run_in_threadpool(_docx_text, source)
    elif suffix in (".html", ".htm"):
        from mica.knowledge.source_excerpt import extract_article_markdown
        html = source.decode("utf-8-sig", errors="replace")
        text = extract_article_markdown(html) or page_text(html)[0]
    else:
        if len(source) > MAX_TEXT_BYTES:
            raise WorkspaceError("UTF-8 文本资料最多 2 MiB", 413)
        try:
            text = source.decode("utf-8-sig")
        except UnicodeError as exc:
            raise WorkspaceError("文本资料需使用 UTF-8 编码", 422) from exc
        if "\x00" in text:
            raise WorkspaceError("文本资料含二进制内容", 422)
    return text.replace("\r\n", "\n").replace("\r", "\n"), None


def _store(request: Request) -> WorkspaceStore:
    return request.app.state.workspace


def _profiles(request: Request) -> ProfileStore:
    return request.app.state.profiles


async def _validate_import_domain(request: Request, domain: str) -> None:
    if await run_in_threadpool(_profiles(request).current) is not None:
        return
    snapshot = await run_in_threadpool(_profiles(request).snapshot)
    draft = snapshot["draft"]
    if draft is None or draft["stage"] not in ("materials", "review"):
        raise WorkspaceError("请先确认资料所属的任务领域", 409)
    if domain not in draft["profile"]["domains"]:
        raise WorkspaceError("请选择人物画像中的领域", 422)


def _revision(body: dict[str, Any]) -> str | None:
    return _field(body, "revision_id") if body.get("revision_id") is not None else None


def _with_source_plan(request: Request, profile_state: dict[str, Any] | None) -> dict[str, Any] | None:
    return with_source_plan(request.app.state, profile_state)


def _compare_discovery_queries(
    request: Request,
    current: dict[str, Any],
    draft: dict[str, Any],
    direction: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    return compare_discovery_queries(request.app.state, current, draft, direction)


async def preview_discovery_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(preview_discovery_profile_service, request.app.state, body))


def _interpret_with_optional_llm(
    request: Request,
    *,
    description: str,
    revision_id: str | None,
    editing_profile: dict[str, Any] | None,
    calibration: dict[str, str],
    use_model: bool,
    merge_suggested_domains: bool = False,
) -> dict[str, Any]:
    return interpret_with_optional_llm(
        request.app.state,
        description=description,
        revision_id=revision_id,
        editing_profile=editing_profile,
        calibration=calibration,
        use_model=use_model,
        merge_suggested_domains=merge_suggested_domains,
    )


def _suggest_sources_with_llm(
    request: Request,
    *,
    revision_id: str | None,
    source_choices: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return suggest_sources_with_llm(
        request.app.state,
        revision_id=revision_id,
        source_choices=source_choices,
    )


def _activate_and_configure_sources(
    request: Request,
    *args: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    return activate_and_configure_sources(request.app.state, *args, **kwargs)


async def onboarding(request: Request) -> JSONResponse:
    def _load() -> dict[str, Any]:
        snap = _profiles(request).snapshot()
        snap["existing_sources"] = request.app.state.sources.list()
        snap["collection_schedule"] = request.app.state.discovery.collection_schedule()
        return _with_source_plan(request, snap)

    return JSONResponse(await run_in_threadpool(_load))


async def interpret_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    use_model = body.get("use_model", True)
    merge_suggested_domains = body.get("merge_suggested_domains", False)
    if type(use_model) is not bool or type(merge_suggested_domains) is not bool:
        raise WorkspaceError("画像解读方式无效", 422)
    editing_profile = _profile(body["profile"], complete=False) if "profile" in body else None
    inputs = _profile(body, complete=False)
    result = await run_in_threadpool(
        _interpret_with_optional_llm,
        request,
        description=inputs["description"],
        revision_id=_revision(body),
        editing_profile=editing_profile,
        calibration={key: inputs[key] for key in ("calibration_context", "calibration_question", "calibration_answer")},
        use_model=use_model,
        merge_suggested_domains=merge_suggested_domains,
    )
    return JSONResponse(result)


async def save_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    profile = body.get("profile")
    if not isinstance(profile, dict):
        raise WorkspaceError("人物画像应为对象", 400)
    def save() -> dict[str, Any]:
        snapshot = _profiles(request).save(profile=profile, revision_id=_revision(body))
        return _with_source_plan(request, snapshot)

    result = await run_in_threadpool(save)
    return JSONResponse(result)


async def suggest_onboarding_sources(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _suggest_sources_with_llm,
        request,
        revision_id=_revision(body),
        source_choices=body.get("sources"),
    )
    return JSONResponse(result)


async def save_onboarding_sources(request: Request) -> JSONResponse:
    body = await _object_body(request)
    sources = body.get("sources")
    if not isinstance(sources, list):
        raise WorkspaceError("候选知识源应为列表", 422)
    result = await run_in_threadpool(
        _profiles(request).save_sources,
        sources=sources,
        revision_id=_revision(body),
        strict=True,
    )
    return JSONResponse(result)


async def review_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_sources = body.get("sources")
    sources = raw_sources if isinstance(raw_sources, list) else None
    def review() -> dict[str, Any]:
        snapshot = _profiles(request).review(revision_id=_field(body, "revision_id"), sources=sources)
        return _with_source_plan(request, snapshot)

    result = await run_in_threadpool(review)
    return JSONResponse(result)


async def activate_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _activate_and_configure_sources,
        request,
        revision_id=_field(body, "revision_id"),
        removed_domains=body.get("removed_domains"),
        local_collection_time=body.get("local_collection_time"),
        start_sources=body.get("start_sources"),
        high_keywords=body.get("high_keywords") if "high_keywords" in body else None,
        exclude_keywords=body.get("exclude_keywords") if "exclude_keywords" in body else None,
    )
    return JSONResponse(result)


async def onboarding_source_startups(request: Request) -> JSONResponse:
    active = await run_in_threadpool(_profiles(request).current)
    if active is None or active["revision_id"] != request.query_params.get("revision_id"):
        raise WorkspaceError("当前画像已变更，请重新打开工作区", 409)
    startups = await run_in_threadpool(request.app.state.sources.startup_progress, active["revision_id"])
    return JSONResponse({"source_startups": startups})


async def workspace(request: Request) -> JSONResponse:
    result = await run_in_threadpool(_store(request).overview)
    configured = request.state.active_profile["profile"]["domains"]
    result["domains"] = list(dict.fromkeys([*configured, *result["domains"]]))
    return JSONResponse(result)


async def search_library(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _store(request).list_items,
        query=_field(body, "query"),
        topic=_field(body, "topic"),
        offset=_offset(body.get("offset", 0)),
        scope=request.query_params.get("scope", _field(body, "scope") or "active"),
    )
    return JSONResponse(result)


async def material_processing(request: Request) -> JSONResponse:
    materials = request.app.state.materials
    if request.method == "GET":
        return JSONResponse({"counts": await run_in_threadpool(materials.counts)})
    body = await _object_body(request)
    result = await run_in_threadpool(
        materials.process_pending, retry_failed=body.get("retry_failed") is True
    )
    return JSONResponse(result)


async def localize_library_item(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(request.app.state.materials.localize,
        request.path_params["item_id"], revision_id=_field(body, "revision_id"), settings=request.app.state.settings)
    return JSONResponse(result)


async def update_item_visibility(request: Request) -> JSONResponse:
    body = await _object_body(request)
    visibility = _field(body, "visibility").strip()
    if visibility not in ("local_only", "public_source"):
        raise WorkspaceError("资料可见性取值无效", 422)
    item = await run_in_threadpool(
        _store(request).update_item_visibility, request.path_params["item_id"], visibility=visibility,
    )
    if (tr := getattr(request.app.state, "topic_research", None)) is not None:
        domains = {str(item.get("domain") or ""), str(item.get("primary_topic") or ""), *(str(t) for t in (item.get("topics") or []))}
        for dom in (d for d in domains if d):
            await run_in_threadpool(tr.invalidate_cache, domain=dom)
    return JSONResponse({"item": item})


async def _import_document(
    request: Request, filename: str, title: str, domain: str, source: bytes, suffix: str, *,
    origin_url: str = "", topics: list[str] | None = None, visibility: str = "local_only",
) -> dict:
    await _validate_import_domain(request, domain)
    text, extraction = await _source_document(source, suffix)
    # URL 导入固定 public_source；本地文件按用户声明的可见性入库
    origin = dict(origin="external_readonly", origin_url=origin_url, visibility="public_source") if origin_url else dict(visibility=visibility)
    return await run_in_threadpool(
        _store(request).import_item, filename=filename, title=title, domain=domain, media_type=MEDIA_TYPES[suffix],
        data=source, text=text, extraction=extraction, reject_withdrawn=True, topics=topics, **origin,
    )


async def import_library(request: Request) -> JSONResponse:
    async with request.app.state.upload_slot:
        form = await _upload_form(request)
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile) or not upload.filename:
                raise WorkspaceError("请选择资料文件", 400)
            filename = Path(upload.filename.replace("\\", "/")).name
            suffix = Path(filename).suffix.lower()
            if suffix not in MEDIA_TYPES:
                raise WorkspaceError("仅支持网页、Markdown、TXT、RST、AsciiDoc、PDF 和 Word .docx", 415)
            source = await upload.read(max_source_bytes() + 1)
            if len(source) > max_source_bytes():
                raise source_too_large(len(source))
            if not source:
                raise WorkspaceError("资料文件为空", 422)
            title = _field(form, "title").strip() or Path(filename).stem
            domain = _field(form, "domain").strip() or "未分类"
            visibility = _field(form, "visibility").strip() or "local_only"
            if visibility not in ("local_only", "public_source"):
                raise WorkspaceError("资料可见性取值无效", 422)
            topics = _form_topics(form)
        finally:
            await form.close()

        item = await _import_document(request, filename, title, domain, source, suffix, topics=topics, visibility=visibility)
    return JSONResponse({"item": item})


async def import_library_url(request: Request) -> JSONResponse:
    async with request.app.state.upload_slot:
        body = await _object_body(request)
        url = public_url(_field(body, "url"))
        source, canonical, response_type = await run_in_threadpool(
            _https_get,
            url,
            "text/html, application/xhtml+xml, text/markdown, text/plain, application/pdf, application/vnd.openxmlformats-officedocument.wordprocessingml.document, application/octet-stream",
            max_bytes=max_source_bytes(),
            too_large=source_too_large,
            check_dns=True,
            with_media_type=True,
        )
        response_type = response_type.split(";", 1)[0].strip().lower()
        url_suffix = Path(urlsplit(canonical).path).suffix.lower()
        if response_type in ("text/html", "application/xhtml+xml"):
            suffix = ".html"
        elif response_type == "application/pdf" or source.startswith(b"%PDF-"):
            suffix = ".pdf"
        elif response_type == MEDIA_TYPES[".docx"] or url_suffix == ".docx":
            suffix = ".docx"
        elif response_type == "text/markdown" or url_suffix == ".md":
            suffix = ".md"
        elif url_suffix in MEDIA_TYPES:
            suffix = url_suffix
        else:
            raise WorkspaceError("网页地址仅支持网页、Markdown、PDF 和 Word .docx 文件", 415)
        filename_stem = Path(urlsplit(canonical).path).stem or (urlsplit(canonical).hostname or "外部资料")
        filename = f"{filename_stem[:180]}{suffix}"
        title = _field(body, "title").strip()
        if not title and suffix in (".html", ".htm"):
            match = re.search(rb"<title\b[^>]*>(.*?)</title\s*>", source, re.I | re.S)
            if match:
                title = source_text(match.group(1).decode("utf-8", errors="replace"), 500)
        title = title or Path(filename).stem
        domain = _field(body, "domain").strip() or "未分类"
        item = await _import_document(
            request, filename, title, domain, source, suffix,
            origin_url=canonical, topics=_optional_topics(body),
        )
    return JSONResponse({"item": item})


async def library_item(request: Request) -> JSONResponse:
    item_id = request.path_params["item_id"]
    if request.method == "DELETE":
        result = await run_in_threadpool(
            _store(request).delete_item, item_id
        )
        return JSONResponse(result)
    result = await run_in_threadpool(
        _store(request).get_item, item_id
    )
    result["evaluation"] = await run_in_threadpool(
        request.app.state.usage.get_reading_evaluation, "item", item_id
    )
    return JSONResponse(result)


async def update_library_item_topics(request: Request) -> JSONResponse:
    body = await _object_body(request)
    raw_topics = body.get("topics")
    if not isinstance(raw_topics, list):
        raise WorkspaceError("topics 应为字符串数组", 422)
    item = await run_in_threadpool(
        _store(request).update_item_topics,
        request.path_params["item_id"],
        topics=[str(t) for t in raw_topics],
        domain=str(body.get("domain") or ""),
    )
    return JSONResponse({"item": item})


# 网页快照只在沙箱 iframe 里原样显示：不执行脚本、不把快照当接口响应缓存。
SNAPSHOT_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'none'; style-src * 'unsafe-inline'; img-src * data: blob:;"
                              " font-src * data:; media-src *; frame-src *; base-uri *",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


async def library_original(request: Request) -> FileResponse:
    path, filename, media_type = await run_in_threadpool(
        _store(request).get_original, request.path_params["item_id"]
    )
    if request.query_params.get("inline") == "1" and media_type == "application/pdf":
        return FileResponse(
            path,
            media_type="application/pdf",
            headers={"Content-Disposition": "inline"},
        )
    if request.query_params.get("inline") == "1" and media_type == "text/html":
        return FileResponse(path, media_type="text/html", headers=SNAPSHOT_HEADERS)
    return FileResponse(path, filename=filename, media_type="application/octet-stream")


async def review_library_item(request: Request) -> JSONResponse:
    body = await _object_body(request)
    item = await run_in_threadpool(
        _store(request).review_item,
        request.path_params["item_id"],
        revision_id=_field(body, "revision_id"),
        excerpt=_field(body, "excerpt"),
    )
    return JSONResponse({"item": item})


async def withdraw_library_item(request: Request) -> JSONResponse:
    body = await _object_body(request)
    item = await run_in_threadpool(
        _store(request).withdraw_item,
        request.path_params["item_id"],
        revision_id=_field(body, "revision_id"),
        reason=_field(body, "reason"),
    )
    return JSONResponse({"item": item})


async def notes_collection(request: Request) -> JSONResponse:
    if request.method == "GET":
        try:
            offset = int(request.query_params.get("offset", "0"))
        except ValueError as exc:
            raise WorkspaceError("分页位置无效", 400) from exc
        result = await run_in_threadpool(
            _store(request).list_notes,
            query=request.query_params.get("query", ""),
            topic=request.query_params.get("topic", ""),
            bookmarked_only=request.query_params.get("bookmarked_only") == "1",
            offset=_offset(offset),
        )
        return JSONResponse(result)
    body = await _object_body(request)
    raw_citations = body.get("citations") if isinstance(body.get("citations"), list) else []
    if any(not isinstance(citation, dict) for citation in raw_citations):
        raise WorkspaceError("citations 应为对象数组", 422)
    # 伴读笔记把来源目标身份随 citations 持久化（免改表），供智库笔记卡回链原文与重开双栏伴读。
    target_type = body.get("reading_target_type")
    target_id = body.get("reading_target_id")
    if target_type in ("candidate", "item", "knowledge_page") and isinstance(target_id, str) and target_id:
        raw_citations = [
            {**c, "reading_target_type": target_type, "reading_target_id": target_id}
            if isinstance(c, dict) else c
            for c in raw_citations
        ] or [{"reading_target_type": target_type, "reading_target_id": target_id, "title": _field(body, "title")}]
    note = await run_in_threadpool(
        _store(request).create_note,
        title=_field(body, "title"),
        body=_field(body, "body"),
        topic=_field(body, "topic"),
        citations=raw_citations,
        bookmarked=body.get("bookmarked") is True,
    )
    candidate_id = body.get("reading_candidate_id")
    source_id = body.get("reading_source_id")
    material_revision = body.get("reading_material_revision")
    external_revision = body.get("reading_external_revision")
    if isinstance(candidate_id, str) and candidate_id and (
        isinstance(source_id, str) and source_id
        or isinstance(external_revision, str) and external_revision
    ):
        def record_reading_note():
            state = request.app.state
            if isinstance(external_revision, str) and external_revision:
                # 外部（Gemini）伴读没有内置报告与捕获原文，以当前原文版本上的导入结果为绑定依据。
                external = state.reading_sources.external_report("candidate", candidate_id)
                if not external["external_report"] or external["external_revision"] != external_revision:
                    return
            else:
                captured = state.reading_sources.captured_candidate(candidate_id)
                if captured is None or captured.id != source_id:
                    return
                if not any(isinstance(citation, dict) and citation.get("url") == captured.url
                           for citation in note["citations"]):
                    return
            with state.workspace.connection() as db:
                candidate = db.execute(
                    "SELECT material_revision FROM feed_candidates WHERE id=?", (candidate_id,),
                ).fetchone()
            if candidate is not None and (type(material_revision) is not int or candidate["material_revision"] == material_revision):
                state.usage.record_candidate_kept(candidate_id, material_revision=candidate["material_revision"])
        try:
            await run_in_threadpool(record_reading_note)
        except Exception:
            logging.getLogger(__name__).exception("伴读笔记已保存，记录候选采纳行为失败")
    return JSONResponse({"note": note})


async def note_item(request: Request) -> JSONResponse:
    note_id = request.path_params["note_id"]
    if request.method == "DELETE":
        return JSONResponse(await run_in_threadpool(_store(request).delete_note, note_id))
    body = await _object_body(request)
    note = await run_in_threadpool(
        _store(request).update_note,
        note_id,
        title=body.get("title") if isinstance(body.get("title"), str) else None,
        body=body.get("body") if isinstance(body.get("body"), str) else None,
        topic=body.get("topic") if isinstance(body.get("topic"), str) else None,
        bookmarked=body.get("bookmarked") if isinstance(body.get("bookmarked"), bool) else None,
    )
    return JSONResponse({"note": note})


async def promote_note(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _store(request).promote_note_to_output,
        request.path_params["note_id"],
        request_id=_field(body, "request_id"),
        task_profile=request.state.active_profile,
    )
    return JSONResponse(result)


async def compare_outputs(request: Request) -> JSONResponse:
    body = await _object_body(request)
    page_ids = body.get("page_ids")
    if not isinstance(page_ids, list) or not page_ids:
        raise WorkspaceError("请至少选择一条知识页用于对比", 422)
    entries = []
    for pid in page_ids[:10]:
        detail = await run_in_threadpool(request.app.state.knowledge.get, str(pid))
        entries.append(detail["entry"])
    result = await run_in_threadpool(
        _store(request).create_comparison_output,
        title=_field(body, "title"),
        knowledge_entries=entries,
        request_id=_field(body, "request_id"),
        task_profile=request.state.active_profile,
    )
    return JSONResponse(result)


async def list_outputs(request: Request) -> JSONResponse:
    try:
        offset = int(request.query_params.get("offset", "0"))
    except ValueError as exc:
        raise WorkspaceError("分页位置无效", 400) from exc
    return JSONResponse(
        await run_in_threadpool(_store(request).list_outputs, offset=_offset(offset))
    )


async def create_output(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        create_output_service,
        request.app.state,
        body,
        request.state.active_profile,
    )
    return JSONResponse(result)


async def read_output(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        _store(request).get_output, request.path_params["output_id"]
    )
    return JSONResponse(result)


async def save_output(request: Request) -> JSONResponse:
    body = await _object_body(request, 6 * MAX_OUTPUT_BYTES + 16 * 1024)
    result = await run_in_threadpool(
        _store(request).update_output,
        request.path_params["output_id"],
        revision_id=_field(body, "revision_id"),
        title=_field(body, "title"),
        body=_field(body, "body"),
    )
    return JSONResponse(result)


async def save_output_references(request: Request) -> JSONResponse:
    body = await _object_body(request)
    refs = body.get("references")
    if not isinstance(refs, list):
        raise WorkspaceError("references 须为列表", 422)
    result = await run_in_threadpool(
        _store(request).update_output_references,
        request.path_params["output_id"],
        refs,
    )
    return JSONResponse(result)


async def delete_output(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        _store(request).delete_output, request.path_params["output_id"]
    )
    return JSONResponse(result)


def workspace_routes() -> list[Route]:
    prefix = WORKSPACE_API
    return [
        Route(f"{prefix}/onboarding", onboarding, methods=["GET"]),
        Route(f"{prefix}/onboarding/source-startups", onboarding_source_startups, methods=["GET"]),
        Route(f"{prefix}/onboarding/interpret", interpret_profile, methods=["POST"]),
        Route(f"{prefix}/onboarding/discovery-preview", preview_discovery_profile, methods=["POST"]),
        Route(f"{prefix}/onboarding/draft", save_profile, methods=["PUT"]),
        Route(f"{prefix}/onboarding/suggest-sources", suggest_onboarding_sources, methods=["POST"]),
        Route(f"{prefix}/onboarding/sources", save_onboarding_sources, methods=["PUT"]),
        Route(f"{prefix}/onboarding/review", review_profile, methods=["POST"]),
        Route(f"{prefix}/onboarding/activate", activate_profile, methods=["POST"]),
        Route(f"{prefix}/workspace", workspace, methods=["GET"]),
        Route(f"{prefix}/library/search", search_library, methods=["POST"]),
        Route(f"{prefix}/library/import", import_library, methods=["POST"]),
        Route(f"{prefix}/library/import-url", import_library_url, methods=["POST"]),
        Route(f"{prefix}/library/{{item_id}}/language", localize_library_item, methods=["POST"]),
        Route(f"{prefix}/library/{{item_id}}/visibility", update_item_visibility, methods=["POST"]),
        Route(f"{prefix}/library/processing", material_processing, methods=["GET", "POST"]),
        Route(f"{prefix}/library/{{item_id}}", library_item, methods=["GET", "DELETE"]),
        Route(
            f"{prefix}/library/{{item_id}}/topics",
            update_library_item_topics,
            methods=["PUT"],
        ),
        Route(
            f"{prefix}/library/{{item_id}}/original", library_original, methods=["GET"]
        ),
        Route(
            f"{prefix}/library/{{item_id}}/review",
            review_library_item,
            methods=["POST"],
        ),
        Route(
            f"{prefix}/library/{{item_id}}/withdraw",
            withdraw_library_item,
            methods=["POST"],
        ),
        Route(f"{prefix}/notes", notes_collection, methods=["GET", "POST"]),
        Route(f"{prefix}/notes/{{note_id}}", note_item, methods=["PATCH", "DELETE"]),
        Route(f"{prefix}/notes/{{note_id}}/promote", promote_note, methods=["POST"]),
        Route(f"{prefix}/outputs", list_outputs, methods=["GET"]),
        Route(f"{prefix}/outputs", create_output, methods=["POST"]),
        Route(f"{prefix}/outputs/compare", compare_outputs, methods=["POST"]),
        Route(f"{prefix}/outputs/{{output_id}}", read_output, methods=["GET"]),
        Route(f"{prefix}/outputs/{{output_id}}", save_output, methods=["PUT"]),
        Route(f"{prefix}/outputs/{{output_id}}/references", save_output_references, methods=["PUT"]),
        Route(f"{prefix}/outputs/{{output_id}}", delete_output, methods=["DELETE"]),
    ]
