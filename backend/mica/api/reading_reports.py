"""发现和智库共用的技术精读、工作台准备、SSE 流式伴读与外部伴读结果导入入口。"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Callable, Iterator
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from mica.api.workspace import _field, _object_body, _source_text
from mica.knowledge.cancellation import OperationCancelled, adopt_token, current_token
from mica.knowledge import runlog
from mica.knowledge.discovery_papers import DiscoveryPapers, has_pdf_attachment
from mica.knowledge.reading_reports import ReadingSource, all_passages
from mica.knowledge.reading_sources import ExternalReadingBound, ReadingCandidate
from mica.knowledge.reader_prompts import prompts_for
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.source_excerpt import candidate_article_text
from mica.knowledge.sources import _https_get
from mica.knowledge.workspace import MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore


def _reading_fetch_error(exc: Exception) -> str:
    msg = str(exc)
    if any(token in msg for token in ("人机验证", "反爬保护", "HTTP 403", "HTTP 429", "没有足够的对应文章正文", "页面标题与候选文章不匹配")):
        return "网站限制自动提取或需浏览器渲染，可改用「Chrome Gemini 伴读」直接阅读原网页，或复制正文后粘贴。"
    return f"未能拉取网页原文：{msg}"


def _fetch_web_text(candidate: ReadingCandidate) -> str:
    body, final_url = _https_get(candidate.url, "text/html, application/xhtml+xml", deadline_seconds=20, check_dns=True)
    if body.startswith(b"%PDF-") or b"\x00" in body[:2048]:
        return ""
    html = body.decode("utf-8", errors="replace")
    return candidate_article_text(html, candidate.title, candidate.url, final_url)


_web_text = _fetch_web_text


async def _prepare_candidate(
    request: Request, candidate_id: str, *, upgrade_excerpt: bool = False, strict: bool = False, force: bool = False,
    preserve_external: bool = False,
) -> ReadingSource:
    state = request.app.state
    async with state.upload_slot:
        existing = await run_in_threadpool(state.reading_sources.captured_candidate, candidate_id)
        if existing and not force and (existing.coverage == "full_text" or not upgrade_excerpt):
            return existing
        candidate = await run_in_threadpool(state.reading_sources.candidate, candidate_id)
        text = original_hash = ""
        try:
            if has_pdf_attachment(candidate.url):
                if preserve_external:
                    raise WorkspaceError("请先手动下载 PDF 原件", 409)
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
            if strict:
                raise WorkspaceError(_reading_fetch_error(exc), 422) from exc
            if not candidate.excerpt:
                raise WorkspaceError(f"未取得可精读的原文：{exc}", 422) from exc
        if strict and not text.strip():
            raise WorkspaceError("未能从目标网页提取到足够的正文内容", 422)
        return await run_in_threadpool(
            state.reading_sources.capture, candidate, text, original_hash=original_hash, force=force,
            preserve_external=preserve_external,
        )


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
    has_external = bool(await run_in_threadpool(
        lambda: state.reading_sources.external_report(target_type, target_id)["external_report"]
    ))
    if has_external:
        raise WorkspaceError("已保存伴读结果，不可再次伴读", 409)
    candidate_revision = None
    if target_type == "candidate":
        candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
        candidate_revision = candidate.material_revision
        source = await _prepare_candidate(request, target_id)
    else:
        source = await run_in_threadpool(state.reading_sources.item_source, target_type, target_id, register=True)
    result = await run_in_threadpool(state.reading_reports.generate, source, model_uid=model_uid)
    if result.get("status") == "ready" and result.get("markdown"):
        if target_type == "candidate" and candidate_revision is not None:
            await run_in_threadpool(
                state.usage.record_reading_completed,
                "candidate",
                target_id,
                visibility="public_source",
                release_id=str(candidate_revision),
            )
        else:
            await run_in_threadpool(
                state.usage.record_reading_completed,
                target_type,
                target_id,
                visibility=source.visibility,
                release_id=str(source.id),
            )
    return JSONResponse(result)


def _pdf_original_url(target_type: str, target_id: str, revision: str) -> str:
    return f"/api/v1/reader/{target_type}/{target_id}/original.pdf?{urlencode({'revision': revision})}"


def _build_workspace_payload(state: Any, target_type: str, target_id: str) -> dict[str, Any]:
    """只读组装伴读工作台状态（0 Token），含附件检测、原文段落与已有缓存报告。"""
    settings = state.settings.get_output_language()
    default_lang = settings["value"]["language"]
    evaluation = state.usage.get_reading_evaluation(target_type, target_id)
    gemini_prompt = prompts_for(state.workspace)["gemini"]
    if target_type == "candidate":
        cand = state.reading_sources.candidate(target_id)
        with state.workspace.connection() as db:
            row = db.execute(
                """SELECT c.source_id, s.domain, p.source_hash, p.item_id
                   FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   LEFT JOIN paper_downloads p ON p.candidate_id=c.id
                   WHERE c.id=?""",
                (target_id,),
            ).fetchone()
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            cluster_row = None
            if {"signal_cluster_members", "signal_clusters"} <= tables:
                cluster_row = db.execute(
                    """SELECT sc.id AS cluster_id
                       FROM signal_cluster_members m
                       JOIN signal_clusters sc ON sc.id=m.cluster_id
                       WHERE m.candidate_id=?
                       ORDER BY sc.dismissed ASC, m.is_primary DESC, sc.day DESC
                       LIMIT 1""",
                    (target_id,),
                ).fetchone()
            anchored_id = WorkspaceStore.anchored_items_by_url(db, [cand.url]).get(cand.url)
        domain = row["domain"] if row else ""
        source_id = row["source_id"] if row else ""
        source_hash = row["source_hash"] if row else None
        item_id = row["item_id"] if row else None
        cluster_id = cluster_row["cluster_id"] if cluster_row else None
        kept_item_id = item_id or anchored_id
        is_pdf = has_pdf_attachment(cand.url)
        downloaded = bool(source_hash)
        external = state.reading_sources.external_report(target_type, target_id)
        pdf_url = ""
        download_url = ""
        if is_pdf and downloaded:
            pdf_url = _pdf_original_url(target_type, target_id, external["external_revision"])
            download_url = f"/api/v1/discovery/papers/{target_id}/pdf"
        captured = state.reading_sources.captured_candidate(target_id)
        if captured is not None:
            raw_text = state.workspace.read_object(captured.text_hash).decode("utf-8", errors="replace")
            passages = all_passages(raw_text)
            report_view = state.reading_reports.get(captured, saved_fallback=True)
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
            "source_id": source_id,
            "cluster_id": cluster_id,
            "kept_item_id": kept_item_id,
            "title": cand.title,
            "domain": domain,
            "url": cand.url,
            "visibility": "public_source",
            "prepared": prepared,
            "evaluation": evaluation,
            "attachment": {
                "has_attachment": is_pdf,
                "kind": "pdf" if is_pdf else None,
                "downloaded": downloaded,
                "pdf_url": pdf_url,
                "download_url": download_url,
                "item_id": item_id,
            },
            "source": source_info,
            "passages": passages,
            "report": report_view,
            "gemini_prompt": gemini_prompt,
            **external,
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
    external = state.reading_sources.external_report(target_type, target_id)
    revision = external["external_revision"]
    is_pdf = revision.startswith("original:")
    pdf_url = _pdf_original_url(target_type, target_id, revision) if is_pdf else ""
    raw_text = state.workspace.read_object(source.text_hash).decode("utf-8", errors="replace")
    passages = all_passages(raw_text)
    report_view = state.reading_reports.get(source, saved_fallback=True)
    return {
        "target_type": target_type,
        "target_id": target_id,
        "title": source.title,
        "domain": domain,
        "url": source.url,
        "visibility": source.visibility,
        "prepared": True,
        "evaluation": evaluation,
        "attachment": {
            "has_attachment": is_pdf,
            "kind": "pdf" if is_pdf else None,
            "downloaded": is_pdf,
            "pdf_url": pdf_url,
            "download_url": f"{pdf_url}&download=1" if pdf_url else "",
            "item_id": item_id,
        },
        "source": report_view["source"],
        "passages": passages,
        "report": report_view,
        "gemini_prompt": gemini_prompt,
        **external,
    }


def _sse_format(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def _sse_stream(
    sync_iter_factory: Callable[[], Iterator[dict[str, Any]]],
    *,
    on_read: Callable[[], Any] | None = None,
    task: str = "READ",
) -> StreamingResponse:
    # 取消令牌要在这里同步取出并显式带进工作线程：线程不继承上下文，流式阶段也已不在请求的上下文里。
    token = current_token()

    async def event_gen():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        stop_event = threading.Event()

        def worker() -> None:
            gen = None
            adopt_token(token)
            try:
                gen = sync_iter_factory()
                for item in gen:
                    if stop_event.is_set():
                        break
                    ev_type = str(item.get("type") or "delta")
                    loop.call_soon_threadsafe(queue.put_nowait, (ev_type, item))
            except OperationCancelled:
                # 用户已停止：上游连接随生成器一起关掉，不再向已断开的客户端推送。
                runlog.log(task, "STREAM", "stopped")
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
    if request.query_params.get("opened") == "1" and report.get("status") == "ready" and report.get("markdown"):
        mat_rev = payload.get("material_revision")
        release_id = str(mat_rev) if mat_rev is not None else target_id
        await run_in_threadpool(
            state.usage.record_reading_completed,
            target_type,
            target_id,
            visibility=payload.get("visibility", "public_source"),
            release_id=release_id,
        )
    return JSONResponse(payload)


async def reading_external_report(request: Request) -> JSONResponse:
    """导入或删除用户在外部（如 Chrome Gemini）完成、再贴回 Mica 的伴读结果。"""
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    markdown = None if request.method == "DELETE" else _field(body, "markdown")
    if await run_in_threadpool(state.reading_sources.has_saved_reading, target_type, target_id):
        raise WorkspaceError("已保存伴读结果，不可再次伴读或删除", 409)
    result = await run_in_threadpool(
        state.reading_sources.save_external_report, target_type, target_id,
        revision=_field(body, "revision"), markdown=markdown,
    )
    if markdown is not None:
        if target_type == "candidate":
            candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
            await run_in_threadpool(
                state.usage.record_reading_completed,
                "candidate",
                target_id,
                visibility="public_source",
                release_id=str(candidate.material_revision),
                meta={"external_report": True},
            )
        else:
            ident = await run_in_threadpool(state.usage.resolve_article_identity, target_type, target_id)
            await run_in_threadpool(
                state.usage.record_reading_completed,
                target_type,
                target_id,
                visibility=ident["visibility"],
                release_id=target_id,
                meta={"external_report": True},
            )
    return JSONResponse(result)


async def reading_pdf_original(request: Request) -> Response:
    data = await run_in_threadpool(
        request.app.state.reading_sources.read_pdf_original,
        request.path_params["target_type"], request.path_params["target_id"],
        revision=request.query_params.get("revision", ""),
    )
    disposition = "attachment" if request.query_params.get("download") == "1" else "inline"
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'{disposition}; filename="original.pdf"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


def _cached_report_concepts(state: Any, target_type: str, target_id: str) -> list[str] | None:
    source = None
    try:
        if target_type == "candidate":
            source = state.reading_sources.captured_candidate(target_id)
        elif target_type in ("item", "knowledge_page"):
            source = state.reading_sources.item_source(target_type, target_id)
    except WorkspaceError:
        source = None
    if source is not None:
        rv = state.reading_reports.get(source)
        report = rv.get("report")
        if isinstance(report, dict) and isinstance(report.get("concepts"), list):
            clean = [str(c).strip() for c in report["concepts"] if str(c).strip()]
            if clean:
                return clean
    return None


_POSITIVE_SIGNAL_VERDICTS = frozenset({
    "high_value", "useful", "verify_l3", "cited_in_output", "kept_to_vault", "deep_intel_keep", "wechat_pushed",
})


def _maybe_promote(state: Any, target_type: str, target_id: str, result: dict[str, Any]) -> dict[str, Any]:
    briefing = getattr(state, "briefing", None)
    if briefing is not None and target_type == "candidate" and result.get("verdict") in _POSITIVE_SIGNAL_VERDICTS:
        if pid := briefing.promote_candidate_to_signal(target_id):
            result["promoted_cluster_id"] = pid
    return result


async def evaluate_reading(request: Request) -> JSONResponse:
    state = request.app.state
    target_type, target_id = request.path_params["target_type"], request.path_params["target_id"]
    body = await _object_body(request)

    def _rate() -> dict[str, Any]:
        return _maybe_promote(state, target_type, target_id, state.taste.rate_article(
            target_type, target_id, verdict=_field(body, "verdict") or _field(body, "rating"),
            reason=_field(body, "reason"), concepts=_cached_report_concepts(state, target_type, target_id),
        ))

    return JSONResponse(await run_in_threadpool(_rate))


async def restore_reading(request: Request) -> JSONResponse:
    state = request.app.state
    target_type, target_id = request.path_params["target_type"], request.path_params["target_id"]
    await _object_body(request)
    return JSONResponse(await run_in_threadpool(
        lambda: _maybe_promote(state, target_type, target_id, state.taste.restore_article(target_type, target_id)),
    ))


async def reading_prepare(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request, limit=2 * MAX_TEXT_BYTES)
    mode = _field(body, "mode") or "full"
    strict = body.get("strict") is True
    force = body.get("force") is True
    if mode not in ("full", "paste", "excerpt_only"):
        raise WorkspaceError("原文准备方式无效", 422)
    if target_type == "candidate":
        if mode == "paste":
            text = _field(body, "text").replace("\r\n", "\n").replace("\r", "\n").strip()
            if not text or "\x00" in text:
                raise WorkspaceError("请粘贴有效的正文文本", 422)
            async with state.upload_slot:
                candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
                revision = body.get("material_revision")
                if type(revision) is not int:
                    raise WorkspaceError("请提供当前原文版本", 422)
                if has_pdf_attachment(candidate.url):
                    raise WorkspaceError("请先下载 PDF 原件", 409)
                await run_in_threadpool(
                    state.reading_sources.capture,
                    candidate,
                    text,
                    force=True,
                    material_revision=revision,
                )
        elif mode == "excerpt_only":
            async with state.upload_slot:
                existing = await run_in_threadpool(state.reading_sources.captured_candidate, target_id)
                if existing is None:
                    candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
                    await run_in_threadpool(state.reading_sources.capture, candidate, "")
        else:
            try:
                await _prepare_candidate(
                    request, target_id, upgrade_excerpt=True, strict=strict, force=force,
                    preserve_external=body.get("preserve_external") is True,
                )
            except ExternalReadingBound:
                pass  # 已导入的结果保持绑定到原文版本，仍返回当前工作台状态。
    elif mode == "paste":
        raise WorkspaceError("请从发现条目的原文区导入网页正文", 422)
    payload = await run_in_threadpool(_build_workspace_payload, state, target_type, target_id)
    return JSONResponse(payload)


async def reading_stream(request: Request) -> StreamingResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    model_uid = _field(body, "model_uid")
    if await run_in_threadpool(
        lambda: state.reading_sources.external_report(target_type, target_id)["external_report"] is not None
    ):
        raise WorkspaceError("已保存伴读结果，不可再次伴读", 409)
    force = False
    on_read = None
    if target_type == "candidate":
        candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
        source = await _prepare_candidate(request, target_id)
        on_read = lambda: state.usage.record_reading_completed(
            "candidate", target_id, visibility="public_source", release_id=str(candidate.material_revision)
        )
    else:
        source = await run_in_threadpool(state.reading_sources.item_source, target_type, target_id, register=True)
        on_read = lambda: state.usage.record_reading_completed(
            target_type, target_id, visibility=source.visibility, release_id=str(source.id)
        )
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
    await run_in_threadpool(state.usage.record_reader_followup, target_type, target_id, msg)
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
