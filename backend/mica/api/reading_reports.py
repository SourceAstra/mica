"""发现和智库共用的技术精读、工作台准备、SSE 流式伴读与外部伴读结果导入入口。"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Callable, Iterator

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse

from mica.api.workspace import _field, _object_body, _source_text
from mica.knowledge.discovery_papers import DiscoveryPapers, arxiv_id
from mica.knowledge.reading_reports import ReadingSource, all_passages
from mica.knowledge.reading_sources import ReadingCandidate
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.source_excerpt import candidate_article_text
from mica.knowledge.sources import _https_get
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore


def _web_text(candidate: ReadingCandidate) -> str:
    body, final_url = _https_get(candidate.url, "text/html, application/xhtml+xml", deadline_seconds=20, check_dns=True)
    if body.startswith(b"%PDF-") or b"\x00" in body[:2048]:
        return ""
    return candidate_article_text(body.decode("utf-8", errors="replace"), candidate.title, candidate.url, final_url)


async def _prepare_candidate(request: Request, candidate_id: str) -> ReadingSource:
    state = request.app.state
    async with state.upload_slot:
        existing = await run_in_threadpool(state.reading_sources.captured_candidate, candidate_id)
        if existing:
            return existing
        candidate = await run_in_threadpool(state.reading_sources.candidate, candidate_id)
        text = original_hash = ""
        try:
            if arxiv_id(candidate.url):
                papers = DiscoveryPapers(state.workspace)
                await run_in_threadpool(papers.download, candidate_id)
                paper = await run_in_threadpool(papers.read_download, candidate_id)
                original_hash = paper.source_hash
                text = await run_in_threadpool(state.reading_sources.extracted_pdf_text, original_hash)
                if text is None:
                    text = await _source_text(paper.data, ".pdf")
            else:
                text = await run_in_threadpool(_web_text, candidate)
        except (WorkspaceError, ValueError) as exc:
            if not candidate.excerpt:
                raise WorkspaceError(f"未取得可精读的原文：{exc}", 422) from exc
        return await run_in_threadpool(state.reading_sources.capture, candidate, text, original_hash=original_hash)


async def reading_report(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    if request.method == "GET":
        if target_type == "candidate":
            source = await run_in_threadpool(state.reading_sources.captured_candidate, target_id)
            if source is None:
                settings = await run_in_threadpool(state.settings.get_output_language)
                return JSONResponse({"status": "not_generated", "source": None,
                                     "language": settings["value"]["language"], "report": None})
        else:
            source = await run_in_threadpool(state.reading_sources.item_source, target_type, target_id)
        return JSONResponse(await run_in_threadpool(state.reading_reports.get, source))

    body = await _object_body(request)
    model_uid = _field(body, "model_uid")
    candidate_revision = None
    if target_type == "candidate":
        candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
        candidate_revision = candidate.material_revision
        source = await _prepare_candidate(request, target_id)
    else:
        source = await run_in_threadpool(state.reading_sources.item_source, target_type, target_id, register=True)
    result = await run_in_threadpool(state.reading_reports.generate, source, model_uid=model_uid)
    if candidate_revision is not None and result.get("status") == "ready" and result.get("markdown"):
        await run_in_threadpool(state.usage.record_candidate_reading, target_id, material_revision=candidate_revision)
    return JSONResponse(result)


def _build_workspace_payload(state: Any, target_type: str, target_id: str) -> dict[str, Any]:
    """只读组装伴读工作台状态（0 Token），含附件检测、原文段落与已有缓存报告。"""
    settings = state.settings.get_output_language()
    default_lang = settings["value"]["language"]
    if target_type == "candidate":
        cand = state.reading_sources.candidate(target_id)
        with state.workspace.connection() as db:
            row = db.execute(
                """SELECT s.domain, p.source_hash, p.item_id
                   FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   LEFT JOIN paper_downloads p ON p.candidate_id=c.id
                   WHERE c.id=?""",
                (target_id,),
            ).fetchone()
        domain = row["domain"] if row else ""
        source_hash = row["source_hash"] if row else None
        item_id = row["item_id"] if row else None
        is_arxiv = bool(arxiv_id(cand.url))
        downloaded = bool(source_hash)
        pdf_url = ""
        download_url = ""
        if is_arxiv and downloaded:
            if item_id:
                pdf_url = f"/api/v1/library/{item_id}/original?inline=1"
                download_url = f"/api/v1/library/{item_id}/original"
            else:
                pdf_url = f"/api/v1/discovery/papers/{target_id}/pdf?inline=1"
                download_url = f"/api/v1/discovery/papers/{target_id}/pdf"
        captured = state.reading_sources.captured_candidate(target_id)
        if captured is not None:
            raw_text = state.workspace.read_object(captured.text_hash).decode("utf-8", errors="replace")
            passages = all_passages(raw_text)
            report_view = state.reading_reports.get(captured)
            source_info = report_view["source"]
            prepared = True
        else:
            passages = all_passages(cand.excerpt) if cand.excerpt else []
            report_view = {
                "status": "not_generated",
                "source": None,
                "language": default_lang,
                "report": None,
                "markdown": "",
            }
            source_info = {
                "id": "",
                "title": cand.title,
                "url": cand.url,
                "coverage": "excerpt" if cand.excerpt else "none",
            }
            prepared = False
        return {
            "target_type": target_type,
            "target_id": target_id,
            "material_revision": cand.material_revision,
            "title": cand.title,
            "domain": domain,
            "url": cand.url,
            "visibility": "public_source",
            "prepared": prepared,
            "attachment": {
                "has_attachment": is_arxiv,
                "kind": "pdf" if is_arxiv else None,
                "downloaded": downloaded,
                "pdf_url": pdf_url,
                "download_url": download_url,
                "item_id": item_id,
            },
            "source": source_info,
            "passages": passages,
            "report": report_view,
            **state.reading_sources.external_report(target_type, target_id),
        }

    source = state.reading_sources.item_source(target_type, target_id)
    with state.workspace.connection() as db:
        if target_type == "knowledge_page":
            entry = KnowledgeStore._entry(KnowledgeStore._current(db, target_id))
            item_id = entry.get("source_item_id") or ""
            domain = entry.get("domain") or ""
        else:
            item_id = target_id
            domain = ""
        item_row = WorkspaceStore._item(db, item_id)
        item_meta = json.loads(item_row["metadata"])
        if not domain:
            domain = item_meta.get("domain") or ""
    media_type = str(item_meta.get("media_type") or "")
    filename = str(item_meta.get("filename") or "")
    is_pdf = media_type == "application/pdf" or filename.lower().endswith(".pdf")
    raw_text = state.workspace.read_object(source.text_hash).decode("utf-8", errors="replace")
    passages = all_passages(raw_text)
    report_view = state.reading_reports.get(source)
    return {
        "target_type": target_type,
        "target_id": target_id,
        "title": source.title,
        "domain": domain,
        "url": source.url,
        "visibility": source.visibility,
        "prepared": True,
        "attachment": {
            "has_attachment": is_pdf,
            "kind": "pdf" if is_pdf else None,
            "downloaded": is_pdf,
            "pdf_url": f"/api/v1/library/{item_id}/original?inline=1" if is_pdf else "",
            "download_url": f"/api/v1/library/{item_id}/original" if is_pdf else "",
            "item_id": item_id,
        },
        "source": report_view["source"],
        "passages": passages,
        "report": report_view,
        **state.reading_sources.external_report(target_type, target_id),
    }


def _sse_format(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def _sse_stream(
    sync_iter_factory: Callable[[], Iterator[dict[str, Any]]],
    *, on_read: Callable[[], Any] | None = None,
) -> StreamingResponse:
    async def event_gen():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        stop_event = threading.Event()

        def worker() -> None:
            gen = None
            try:
                gen = sync_iter_factory()
                for item in gen:
                    if stop_event.is_set():
                        break
                    ev_type = str(item.get("type") or "delta")
                    loop.call_soon_threadsafe(queue.put_nowait, (ev_type, item))
            except WorkspaceError as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", {"error": str(exc), "status": exc.status}))
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, ("error", {"error": f"流式伴读失败：{exc}", "status": 500}))
            finally:
                if gen is not None and hasattr(gen, "close"):
                    try:
                        gen.close()
                    except Exception:
                        pass
                loop.call_soon_threadsafe(queue.put_nowait, ("eof", None))

        threading.Thread(target=worker, daemon=True).start()
        try:
            while True:
                ev_type, payload = await queue.get()
                if ev_type == "eof":
                    break
                if on_read is not None and ev_type in {"cached", "done"} and payload.get("markdown"):
                    await run_in_threadpool(on_read)
                yield _sse_format(ev_type, payload)
        finally:
            stop_event.set()

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def reading_workspace(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    payload = await run_in_threadpool(_build_workspace_payload, state, target_type, target_id)
    report = payload.get("report") or {}
    if (target_type == "candidate" and request.query_params.get("opened") == "1"
            and report.get("status") == "ready" and report.get("markdown")):
        await run_in_threadpool(state.usage.record_candidate_reading, target_id,
                                material_revision=payload["material_revision"])
    return JSONResponse(payload)


async def reading_external_report(request: Request) -> JSONResponse:
    """导入或删除用户在外部（如 Chrome Gemini）完成、再贴回 Mica 的伴读结果。"""
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    markdown = None if request.method == "DELETE" else _field(body, "markdown")
    result = await run_in_threadpool(
        state.reading_sources.save_external_report, target_type, target_id,
        revision=_field(body, "revision"), markdown=markdown,
    )
    if target_type == "candidate" and markdown is not None:
        # 导入即实际发生过伴读，与打开内置伴读同记为有价值；删除不撤销已发生的行为。
        candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
        await run_in_threadpool(state.usage.record_candidate_reading, target_id,
                                material_revision=candidate.material_revision)
    return JSONResponse(result)


async def reading_prepare(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    mode = _field(body, "mode") or "full"
    if target_type == "candidate":
        if mode == "excerpt_only":
            async with state.upload_slot:
                existing = await run_in_threadpool(state.reading_sources.captured_candidate, target_id)
                if existing is None:
                    candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
                    await run_in_threadpool(state.reading_sources.capture, candidate, "")
        else:
            await _prepare_candidate(request, target_id)
    payload = await run_in_threadpool(_build_workspace_payload, state, target_type, target_id)
    return JSONResponse(payload)


async def reading_stream(request: Request) -> StreamingResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    model_uid = _field(body, "model_uid")
    force = body.get("force") is True
    on_read = None
    if target_type == "candidate":
        candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
        source = await _prepare_candidate(request, target_id)
        on_read = lambda: state.usage.record_candidate_reading(target_id, material_revision=candidate.material_revision)
    else:
        source = await run_in_threadpool(state.reading_sources.item_source, target_type, target_id, register=True)
    return _sse_stream(
        lambda: state.reading_reports.stream_markdown(source, model_uid=model_uid, force=force),
        on_read=on_read,
    )


async def reader_chat_stream(request: Request) -> StreamingResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    msg = _field(body, "message")
    preset = _field(body, "preset")
    model_uid = _field(body, "model_uid")
    active_profile = getattr(request.state, "active_profile", None)
    return _sse_stream(
        lambda: state.reader.stream_ask(
            target_type,
            target_id,
            message=msg,
            preset=preset,
            model_uid=model_uid,
            active_profile=active_profile,
        )
    )
