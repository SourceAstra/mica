"""本地工作区的 HTTP 边界。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from shutil import which
from typing import Any

from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route

from mica.knowledge.profile import ProfileStore, _normalize_sources
from mica.knowledge.source_recommendations import parse_json_block, recommend_sources_for_profile
from mica.knowledge.workspace import (
    KINDS,
    MAX_OUTPUT_BYTES,
    MAX_SOURCE_BYTES,
    MAX_TEXT_BYTES,
    WorkspaceStore,
    WorkspaceError,
)

WORKSPACE_API = "/api/v1"
MAX_JSON_BYTES = 256 * 1024
MEDIA_TYPES = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".rst": "text/plain",
    ".adoc": "text/plain",
    ".pdf": "application/pdf",
}


class BodyTooLarge(MultiPartException):
    pass


async def _chunks(request: Request, limit: int) -> AsyncIterator[bytes]:
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise BodyTooLarge("请求内容超过大小限制")
        yield chunk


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
        value = json.loads(body)
    except BodyTooLarge as exc:
        raise WorkspaceError("请求内容超过大小限制", 413) from exc
    except (ValueError, RecursionError) as exc:
        raise WorkspaceError("请求内容不是有效 JSON", 400) from exc
    if not isinstance(value, dict):
        raise WorkspaceError("请求内容应为对象", 400)
    return value


def _field(values: dict[str, Any] | FormData, name: str, default: str = "") -> str:
    value = values.get(name, default)
    if value is None:
        return default
    if not isinstance(value, str):
        raise WorkspaceError(f"{name} 应为文本", 400)
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise WorkspaceError(f"{name} 包含无效字符", 422) from exc
    return value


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
            async for chunk in _chunks(request, MAX_SOURCE_BYTES + 64 * 1024):
                yield chunk
        except ClientDisconnect as exc:
            raise MultiPartException("上传已中断") from exc

    parser = MultiPartParser(
        request.headers, stream(), max_files=1, max_fields=2, max_part_size=4096
    )
    try:
        return await parser.parse()
    except BodyTooLarge as exc:
        raise WorkspaceError("单份资料最多 20 MiB", 413) from exc
    except (MultiPartException, MultipartParseError) as exc:
        raise WorkspaceError("无法读取上传表单", 400) from exc


async def _pdf_text(source: bytes) -> str:
    if not source.startswith(b"%PDF-"):
        raise WorkspaceError("文件内容不是有效的 PDF", 422)
    pdftotext = which("pdftotext")
    if pdftotext is None:
        return ""

    with tempfile.TemporaryFile() as original:
        await run_in_threadpool(original.write, source)
        await run_in_threadpool(original.seek, 0)
        try:
            process = await asyncio.create_subprocess_exec(
                pdftotext,
                "-enc",
                "UTF-8",
                "-",
                "-",
                stdin=original,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return ""

        assert process.stdout is not None
        text = bytearray()
        try:
            async with asyncio.timeout(20):
                while chunk := await process.stdout.read(65536):
                    text.extend(chunk)
                    if len(text) > MAX_TEXT_BYTES:
                        return ""
                if await process.wait() == 0:
                    return text.decode("utf-8")
        except (TimeoutError, UnicodeError):
            return ""
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()
    return ""


async def _source_text(source: bytes, suffix: str) -> str:
    if suffix == ".pdf":
        text = await _pdf_text(source)
    else:
        if len(source) > MAX_TEXT_BYTES:
            raise WorkspaceError("UTF-8 文本资料最多 2 MiB", 413)
        try:
            text = source.decode("utf-8-sig")
        except UnicodeError as exc:
            raise WorkspaceError("文本资料需使用 UTF-8 编码", 422) from exc
        if "\x00" in text:
            raise WorkspaceError("文本资料含二进制内容", 422)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _store(request: Request) -> WorkspaceStore:
    return request.app.state.workspace


def _profiles(request: Request) -> ProfileStore:
    return request.app.state.profiles


def _revision(body: dict[str, Any]) -> str | None:
    return _field(body, "revision_id") if body.get("revision_id") is not None else None


def _interpret_with_optional_llm(
    request: Request, *, description: str, revision_id: str | None
) -> dict[str, Any]:
    settings = request.app.state.settings
    pool = settings.get_model_pool()
    enabled = [m for m in pool["models"] if m.get("enabled")]
    parsed_profile: dict[str, Any] | None = None
    meta: dict[str, Any] = {"mode": "local_fallback"}

    if enabled:
        system = (
            "你是个人知识智库的人物画像解析助手。"
            "请从用户的自述中提取结构化人物画像，严格只输出一个合法 JSON 对象，不要包含额外解释或代码块以外文字。\n"
            "字段要求：\n"
            '- "occupation": 职业/身份角色字符串（不超过100字）\n'
            '- "goal": 核心学习/研究/产出目标\n'
            '- "domains": 字符串数组，1至5个核心知识领域（例如 ["光互连", "AI算力集群"]）\n'
            '- "depth": "overview" | "practical" | "expert" 三选一\n'
            '- "languages": ["zh"] 或 ["en"] 或 ["zh","en"]\n'
            '- "task_title": 当前要解决的核心任务标题\n'
            '- "task_question": 关键待解问题\n'
            f'- "output_kind": {" | ".join(sorted(KINDS))} 中选一个最匹配的默认产物形式（推荐 creation_studio）'
        )
        try:
            res = settings.invoke_pool_model(
                app="writing",
                model_uid="",
                system=system,
                messages=[{"role": "user", "content": description}],
                has_local_only=False,
            )
            obj = parse_json_block(res["reply"])
            if isinstance(obj, dict):
                langs = [
                    x for x in (obj.get("languages") or ["zh"]) if x in ("zh", "en")
                ] or ["zh"]
                doms = [
                    str(x).strip()[:500]
                    for x in (obj.get("domains") or [])
                    if str(x).strip()
                ][:30]
                depth = str(obj.get("depth") or "practical")
                if depth not in ("overview", "practical", "expert"):
                    depth = "practical"
                okind = str(obj.get("output_kind") or "creation_studio")
                if okind not in KINDS:
                    okind = "creation_studio"
                parsed_profile = {
                    "occupation": str(obj.get("occupation") or "")[:500],
                    "goal": str(obj.get("goal") or "")[:4000],
                    "domains": doms,
                    "depth": depth,
                    "languages": langs,
                    "task_title": str(obj.get("task_title") or "")[:500],
                    "task_question": str(obj.get("task_question") or "")[:4000],
                    "output_kind": okind,
                }
                meta = {"mode": "llm", "model_uid": res["model_uid"]}
        except Exception as exc:
            meta = {"mode": "local_fallback", "reason": str(exc)[:180]}
    else:
        meta = {"mode": "local_fallback", "reason": "尚未配置启用大模型，已用本地规则提取"}

    snap = _profiles(request).interpret(
        description=description, revision_id=revision_id, parsed_profile=parsed_profile
    )
    meta["output_language"] = settings.get_output_language()["value"]["language"]
    meta["language_mode"] = "model" if meta.get("mode") == "llm" else "source"
    snap["interpret_meta"] = meta
    return snap


def _suggest_sources_with_llm(
    request: Request, *, revision_id: str | None
) -> dict[str, Any]:
    profiles = _profiles(request)
    snap = profiles.snapshot()
    draft = snap["draft"]
    active = snap["active"]
    prof = (draft or active or {}).get("profile")
    if not isinstance(prof, dict) or not prof.get("domains"):
        raise WorkspaceError("请先确认人物画像及关注领域，再推荐主动发现知识源", 409)

    existing_urls = {
        str(s.get("url") or "")
        for s in request.app.state.sources.list()
        if isinstance(s, dict)
    }
    rec = recommend_sources_for_profile(
        request.app.state.settings, prof, existing_urls=existing_urls
    )
    existing_manual = [
        s
        for s in snap.get("recommended_sources", [])
        if isinstance(s, dict) and s.get("origin") == "manual"
    ]
    merged = _normalize_sources(
        [*existing_manual, *rec["sources"]], prof.get("domains", []), strict=False
    )
    rev = revision_id if revision_id is not None else (draft["revision_id"] if draft else None)
    updated_snap = profiles.save_sources(sources=merged, revision_id=rev, strict=False)
    updated_snap["existing_sources"] = request.app.state.sources.list()
    updated_snap["suggest_meta"] = {
        "model_uid": rec["model_uid"],
        "raw_count": rec["raw_count"],
        "accepted_count": rec["accepted_count"],
    }
    return updated_snap


def _activate_and_configure_sources(
    request: Request,
    *,
    revision_id: str,
    high_keywords: Any = None,
    exclude_keywords: Any = None,
) -> dict[str, Any]:
    snap = _profiles(request).activate(revision_id=revision_id)
    approved = snap.get("approved_sources") or []
    sources_store = request.app.state.sources
    configured: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for src in approved:
        if not isinstance(src, dict):
            continue
        try:
            added = sources_store.add(
                title=str(src.get("title") or ""),
                domain=str(src.get("domain") or ""),
                url=str(src.get("url") or ""),
                interval_hours=int(src.get("interval_hours") or 24),
                adapter=str(src.get("adapter") or "rss"),
                keywords=src.get("keywords"),
            )
            configured.append(added)
        except Exception as exc:
            skipped.append({"url": str(src.get("url") or ""), "reason": str(exc)})
    if high_keywords is not None or exclude_keywords is not None:
        update_body: dict[str, Any] = {}
        if high_keywords is not None:
            update_body["high_keywords"] = high_keywords
        if exclude_keywords is not None:
            update_body["exclude_keywords"] = exclude_keywords
        request.app.state.settings.update_domain_prompts(update_body)
    request.app.state.taste.sync_static_profile()
    snap["configured_sources"] = configured
    snap["skipped_sources"] = skipped
    snap["existing_sources"] = sources_store.list()
    return snap


async def onboarding(request: Request) -> JSONResponse:
    def _load() -> dict[str, Any]:
        snap = _profiles(request).snapshot()
        snap["existing_sources"] = request.app.state.sources.list()
        return snap

    return JSONResponse(await run_in_threadpool(_load))


async def interpret_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _interpret_with_optional_llm,
        request,
        description=_field(body, "description"),
        revision_id=_revision(body),
    )
    return JSONResponse(result)


async def save_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    profile = body.get("profile")
    if not isinstance(profile, dict):
        raise WorkspaceError("人物画像应为对象", 400)
    result = await run_in_threadpool(
        _profiles(request).save, profile=profile, revision_id=_revision(body)
    )
    return JSONResponse(result)


async def suggest_onboarding_sources(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _suggest_sources_with_llm,
        request,
        revision_id=_revision(body),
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
    result = await run_in_threadpool(
        _profiles(request).review,
        revision_id=_field(body, "revision_id"),
        sources=sources,
    )
    return JSONResponse(result)


async def activate_profile(request: Request) -> JSONResponse:
    body = await _object_body(request)
    result = await run_in_threadpool(
        _activate_and_configure_sources,
        request,
        revision_id=_field(body, "revision_id"),
        high_keywords=body.get("high_keywords") if "high_keywords" in body else None,
        exclude_keywords=body.get("exclude_keywords") if "exclude_keywords" in body else None,
    )
    return JSONResponse(result)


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
        domain=_field(body, "domain"),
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
                raise WorkspaceError("仅支持 PDF、Markdown、TXT、RST 和 AsciiDoc", 415)
            source = await upload.read(MAX_SOURCE_BYTES + 1)
            if len(source) > MAX_SOURCE_BYTES:
                raise WorkspaceError("单份资料最多 20 MiB", 413)
            if not source:
                raise WorkspaceError("资料文件为空", 422)
            title = _field(form, "title").strip() or Path(filename).stem
            domain = _field(form, "domain").strip() or "未分类"
        finally:
            await form.close()

        if await run_in_threadpool(_profiles(request).current) is None:
            snapshot = await run_in_threadpool(_profiles(request).snapshot)
            draft = snapshot["draft"]
            if draft is None or draft["stage"] not in ("materials", "review"):
                raise WorkspaceError("请先确认资料所属的任务领域", 409)
            if domain not in draft["profile"]["domains"]:
                raise WorkspaceError("请选择人物画像中的领域", 422)

        item = await run_in_threadpool(
            _store(request).import_item,
            filename=filename,
            title=title,
            domain=domain,
            media_type=MEDIA_TYPES[suffix],
            data=source,
            text=await _source_text(source, suffix),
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
    )
    return JSONResponse({"item": item})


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
            domain=request.query_params.get("domain", ""),
            bookmarked_only=request.query_params.get("bookmarked_only") == "1",
            offset=_offset(offset),
        )
        return JSONResponse(result)
    body = await _object_body(request)
    note = await run_in_threadpool(
        _store(request).create_note,
        title=_field(body, "title"),
        body=_field(body, "body"),
        domain=_field(body, "domain"),
        citations=body.get("citations") if isinstance(body.get("citations"), list) else [],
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
        domain=body.get("domain") if isinstance(body.get("domain"), str) else None,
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
    active = request.state.active_profile
    source_id = _field(body, "source_id") if body.get("source_id") is not None else None
    author_mode = (_field(body, "author_mode") or "manual").strip()
    if author_mode not in ("manual", "ai"):
        raise WorkspaceError("撰稿模式只能为 manual 或 ai", 422)
    # 入参校验必须在 create_output 之前：否则 422 返回时草稿已落库，留下孤儿 ai 草稿
    target_length = _field(body, "target_length").strip()
    if target_length and target_length not in ("short", "medium", "long", "xlong"):
        raise WorkspaceError("目标篇幅参数无效", 422)
    references: list[dict] = []
    for field, ref_type in (
        ("reference_pages", "knowledge_page"),
        ("reference_items", "item"),
        ("reference_notes", "note"),
    ):
        raw = body.get(field)
        if isinstance(raw, list):
            references.extend(
                {"type": ref_type, "id": str(x)}
                for x in raw[:24] if str(x).strip()
            )
    generated_body: str | None = None
    generated_title: str | None = None
    if author_mode == "ai":
        generated_body = ""
        if _field(body, "title").strip():
            generated_title = _field(body, "title").strip()
    elif body.get("prefill_source") is True:
        prefill_id = _field(body, "prefill_id").strip()
        # 以主文为底稿：把源资料/首篇引用的正文直接铺进草稿，进编辑器即可修改。
        def _prefill() -> tuple[str | None, str | None]:
            store = _store(request)
            def _read_note(nid: str) -> tuple[str | None, str | None]:
                with store.connection() as db:
                    row = db.execute("SELECT title, body FROM user_notes WHERE id=?", (nid,)).fetchone()
                if row is None:
                    return None, None
                return (str(row["body"] or "").strip() or None), (str(row["title"] or "") or None)

            if prefill_id:
                try:
                    detail = request.app.state.knowledge.get(prefill_id)
                    return (detail.get("markdown") or "").strip() or None, detail["entry"].get("title")
                except WorkspaceError:
                    pass
                try:
                    doc = store.get_item(prefill_id)
                    return (doc.get("text") or "").strip() or None, doc["item"].get("title")
                except WorkspaceError:
                    return _read_note(prefill_id)
            if source_id:
                doc = store.get_item(source_id)
                text = (doc.get("text") or "").strip()
                return (text or None), (doc["item"].get("title") or None)
            first = references[0] if references else None
            if first and first["type"] == "knowledge_page":
                detail = request.app.state.knowledge.get(first["id"])
                return (detail.get("markdown") or "").strip() or None, detail["entry"].get("title")
            if first and first["type"] == "note":
                return _read_note(first["id"])
            if first:
                doc = store.get_item(first["id"])
                return (doc.get("text") or "").strip() or None, doc["item"].get("title")
            return None, None
        generated_body, generated_title = await run_in_threadpool(_prefill)
        if generated_body and len(references) > 1:
            used_primary_id = prefill_id or (references[0]["id"] if references else "")
            extra = [ref for ref in references if ref["id"] != used_primary_id]
            resolved_titles: list[str] = []
            def _titles() -> list[str]:
                out: list[str] = []
                store = _store(request)
                for ref in extra:
                    try:
                        if ref["type"] == "knowledge_page":
                            out.append(request.app.state.knowledge.get(ref["id"])["entry"].get("title") or "知识页")
                        elif ref["type"] == "note":
                            with store.connection() as db:
                                row = db.execute("SELECT title FROM user_notes WHERE id=?", (ref["id"],)).fetchone()
                            if row:
                                out.append(str(row["title"] or "笔记"))
                        else:
                            out.append(store.get_item(ref["id"])["item"].get("title") or "资料")
                    except WorkspaceError:
                        continue
                return out
            resolved_titles = await run_in_threadpool(_titles)
            if resolved_titles:
                generated_body += "\n\n---\n\n## 附：其它参考材料\n\n" + "\n".join(f"- {t}" for t in resolved_titles)
    result = await run_in_threadpool(
        _store(request).create_output,
        kind=_field(body, "kind").strip() or active["profile"]["output_kind"],
        title=_field(body, "title"),
        source_id=source_id,
        request_id=_field(body, "request_id"),
        task_profile=active,
        references=references or None,
        generated_body=generated_body,
        generated_title=generated_title,
        author_mode=author_mode,
        ai_draft_state="pending" if author_mode == "ai" else None,
    )
    studio = getattr(request.app.state, "studio", None)
    if studio is not None and (
        author_mode == "ai"
        or body.get("prefill_source") is True
        or body.get("prefill_id")
        or any(body.get(k) is not None for k in ("doc_type", "audience", "instructions", "model_uid"))
    ):
        primary_ref_id = _field(body, "prefill_id").strip()
        if not primary_ref_id and references:
            primary_ref_id = references[0]["id"]
        elif not primary_ref_id and source_id:
            primary_ref_id = source_id
        brief_payload: dict[str, Any] = {
            "doc_type": _field(body, "doc_type") or "tech_doc",
            "question": (_field(body, "instructions") or result["output"].get("title") or "")[:500],
            "audience": _field(body, "audience") or "",
            "instructions": _field(body, "instructions") or "",
            "model_uid": _field(body, "model_uid") or "",
            "use_primary_as_draft": body.get("prefill_source") is True,
            "primary_ref_id": primary_ref_id,
            "target_length": target_length,
            "falsifier_and_gaps": "",
        }
        await run_in_threadpool(studio.update_brief, result["output"]["id"], brief_payload)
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


async def delete_output(request: Request) -> JSONResponse:
    result = await run_in_threadpool(
        _store(request).delete_output, request.path_params["output_id"]
    )
    return JSONResponse(result)


def workspace_routes() -> list[Route]:
    prefix = WORKSPACE_API
    return [
        Route(f"{prefix}/onboarding", onboarding, methods=["GET"]),
        Route(f"{prefix}/onboarding/interpret", interpret_profile, methods=["POST"]),
        Route(f"{prefix}/onboarding/draft", save_profile, methods=["PUT"]),
        Route(f"{prefix}/onboarding/suggest-sources", suggest_onboarding_sources, methods=["POST"]),
        Route(f"{prefix}/onboarding/sources", save_onboarding_sources, methods=["PUT"]),
        Route(f"{prefix}/onboarding/review", review_profile, methods=["POST"]),
        Route(f"{prefix}/onboarding/activate", activate_profile, methods=["POST"]),
        Route(f"{prefix}/workspace", workspace, methods=["GET"]),
        Route(f"{prefix}/library/search", search_library, methods=["POST"]),
        Route(f"{prefix}/library/import", import_library, methods=["POST"]),
        Route(f"{prefix}/library/{{item_id}}/language", localize_library_item, methods=["POST"]),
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
        Route(f"{prefix}/outputs/{{output_id}}", delete_output, methods=["DELETE"]),
    ]
