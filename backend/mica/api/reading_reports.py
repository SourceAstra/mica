"""发现和智库共用的技术精读、工作台准备、SSE 流式伴读与外部伴读结果导入入口。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from contextlib import suppress
from typing import Any, Callable, Iterator

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from mica.api.workspace import _field, _object_body, _source_text
from mica.knowledge.discovery_papers import DiscoveryPapers, arxiv_id
from mica.knowledge.reading_reports import ReadingSource, all_passages
from mica.knowledge.reading_sources import ReadingCandidate
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.source_excerpt import build_article_snapshot_html, candidate_article_text
from mica.knowledge.sources import _https_get
from mica.knowledge.workspace import MAX_SOURCE_BYTES, MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore


def _reading_fetch_error(exc: Exception) -> str:
    msg = str(exc)
    if any(token in msg for token in ("人机验证", "反爬保护", "HTTP 403")):
        return (
            "目标网站启用了人机验证或访问限制（HTTP 403），无法自动下载原文。"
            "可点击「在内置浏览器中打开」完成验证并一键导入正文，或直接使用「Chrome Gemini 伴读」。"
        )
    return f"未能拉取网页原文：{msg}"


async def _browser_capture_candidate(state: Any, candidate: ReadingCandidate) -> tuple[str, str]:
    if not candidate.url.lower().startswith(("http://", "https://")):
        raise WorkspaceError("仅支持在内置浏览器打开 http/https 网页", 422)
    profile_dir = str(state.workspace.root / ".webview-profile")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "mica.web_capture",
        candidate.url,
        candidate.title[:120],
        profile_dir,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    )
    try:
        async with asyncio.timeout(300):
            stdout_b, stderr_b = await process.communicate()
    except BaseException:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
        raise
    if process.returncode == 2:
        raise WorkspaceError("已关闭内置浏览器窗口，未导入正文", 409)
    if process.returncode != 0:
        err_msg = stderr_b.decode("utf-8", errors="replace").strip()
        raise WorkspaceError(err_msg or "无法打开内置浏览器窗口，请使用 Chrome Gemini 伴读", 422)

    try:
        payload = json.loads(stdout_b.decode("utf-8"))
    except ValueError as exc:
        raise WorkspaceError("未能解析内置浏览器返回的页面内容", 422) from exc

    final_url = str(payload.get("url") or candidate.url)
    html = str(payload.get("html") or "")
    rendered_text = str(payload.get("text") or "")
    text = ""
    snapshot_html = ""
    if html:
        try:
            text = candidate_article_text(html, candidate.title, candidate.url, final_url)
        except ValueError:
            text = ""
        snapshot_html = build_article_snapshot_html(html, final_url, candidate.title)
    clean = (text or rendered_text).replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(clean.encode("utf-8")) > MAX_TEXT_BYTES:
        clean = clean.encode("utf-8")[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore").strip()
    if len(clean) < 40:
        raise WorkspaceError("页面正文过短（不足 40 字），请等待页面完全加载后再点击导入", 422)
    return clean, snapshot_html


def _fetch_web_article(candidate: ReadingCandidate) -> tuple[str, str]:
    body, final_url = _https_get(candidate.url, "text/html, application/xhtml+xml", deadline_seconds=20, check_dns=True)
    if body.startswith(b"%PDF-") or b"\x00" in body[:2048]:
        return "", ""
    html = body.decode("utf-8", errors="replace")
    text = candidate_article_text(html, candidate.title, candidate.url, final_url)
    snapshot_html = build_article_snapshot_html(html, final_url, candidate.title)
    return text, snapshot_html


def _default_web_text(candidate: ReadingCandidate) -> str:
    return _fetch_web_article(candidate)[0]


_web_text = _default_web_text


async def _prepare_candidate(
    request: Request, candidate_id: str, *, upgrade_excerpt: bool = False, strict: bool = False, force: bool = False
) -> ReadingSource:
    state = request.app.state
    async with state.upload_slot:
        existing = await run_in_threadpool(state.reading_sources.captured_candidate, candidate_id)
        if existing and not force and (existing.coverage == "full_text" or not upgrade_excerpt):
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
            elif candidate.url.lower().split("?", 1)[0].endswith(".pdf"):
                data, _ = await run_in_threadpool(
                    _https_get,
                    candidate.url,
                    "application/pdf",
                    deadline_seconds=30,
                    check_dns=True,
                    max_bytes=MAX_SOURCE_BYTES,
                )
                if not data.startswith(b"%PDF-"):
                    raise WorkspaceError("目标链接未返回有效的 PDF 原件", 422)
                original_hash = await run_in_threadpool(state.workspace.write_object, data)
                text = await _source_text(data, ".pdf")
            elif _web_text is _default_web_text:
                text, snapshot_html = await run_in_threadpool(_fetch_web_article, candidate)
                if snapshot_html:
                    snap_bytes = snapshot_html.encode("utf-8")
                    if len(snap_bytes) <= MAX_SOURCE_BYTES:
                        original_hash = await run_in_threadpool(state.workspace.write_object, snap_bytes)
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
            state.reading_sources.capture, candidate, text, original_hash=original_hash, force=force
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


def _build_workspace_payload(state: Any, target_type: str, target_id: str) -> dict[str, Any]:
    """只读组装伴读工作台状态（0 Token），含附件检测、原文段落与已有缓存报告。"""
    settings = state.settings.get_output_language()
    default_lang = settings["value"]["language"]
    evaluation = state.usage.get_reading_evaluation(target_type, target_id)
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
        snapshot_url = ""
        if captured is not None:
            raw_text = state.workspace.read_object(captured.text_hash).decode("utf-8", errors="replace")
            passages = all_passages(raw_text)
            report_view = state.reading_reports.get(captured)
            source_info = report_view["source"]
            prepared = True
            if not is_arxiv and state.reading_sources.has_html_snapshot(captured):
                snapshot_url = f"/api/v1/reader/{target_type}/{target_id}/snapshot?v={captured.id[:12]}"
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
            "snapshot_url": snapshot_url,
            "evaluation": evaluation,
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
    snapshot_url = (
        f"/api/v1/reader/{target_type}/{target_id}/snapshot?v={source.id[:12]}"
        if not is_pdf and state.reading_sources.has_html_snapshot(source)
        else ""
    )
    return {
        "target_type": target_type,
        "target_id": target_id,
        "title": source.title,
        "domain": domain,
        "url": source.url,
        "visibility": source.visibility,
        "prepared": True,
        "snapshot_url": snapshot_url,
        "evaluation": evaluation,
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


async def evaluate_reading(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    rating = _field(body, "rating")
    reason = _field(body, "reason")

    def _run() -> dict[str, Any]:
        cached_concepts = _cached_report_concepts(state, target_type, target_id)
        saved = state.usage.save_reading_evaluation(
            target_type=target_type,
            target_id=target_id,
            rating=rating,
            reason=reason,
            concepts=cached_concepts,
        )
        ident = saved["identity"]
        dismissed = False
        if target_type in ("candidate", "signal_cluster") and rating == "no_value":
            with state.workspace.connection(write=True) as db:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "signal_clusters" in tables:
                    cids = list(ident.get("cluster_ids") or [])
                    if target_type == "signal_cluster" and target_id not in cids:
                        cids.append(target_id)
                    if cids:
                        ph = ",".join("?" for _ in cids)
                        dismissed = bool(db.execute(
                            f"UPDATE signal_clusters SET dismissed=1, updated_at=? WHERE id IN ({ph})",
                            (saved["evaluation"]["updated_at"], *cids),
                        ).rowcount)
        visibility = ident["visibility"]
        if visibility != "public_source":
            return {
                "evaluation": saved["evaluation"],
                "taste_revision": None,
                "effect": "仅用于本机智库分级，不外发概念",
                "dismissed": False,
            }
        replace_verdict = saved.get("previous_verdict") or saved["previous_rating"] or ("kept_to_vault" if saved["had_unrated_keep"] else None)
        replace_reason = saved["previous_reason"]
        taste_res = state.taste.apply_signal_feedback(
            domain=ident["domain"],
            topic=ident["domain"],
            topic_branch=ident["topic_branch"],
            title=ident["title"],
            summary=ident["summary"],
            signal_type=ident["signal_type"],
            concepts=saved["evaluation"]["concepts"] or ident["concepts"],
            verdict=rating,
            reason=reason,
            visibility="public_source",
            replace_verdict=replace_verdict,
            replace_reason=replace_reason,
        )
        state.usage.mark_evaluation_taste_applied(saved["evaluation"]["article_key"])
        evaluation = {**saved["evaluation"], "taste_applied": True}
        return {
            "evaluation": evaluation,
            "taste_revision": taste_res["revision"],
            "effect": taste_res.get("last_effect", ""),
            "dismissed": dismissed,
        }

    return JSONResponse(await run_in_threadpool(_run))


async def reading_prepare(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    body = await _object_body(request)
    mode = _field(body, "mode") or "full"
    strict = body.get("strict") is True
    force = body.get("force") is True
    if target_type == "candidate":
        if mode == "browser":
            candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
            captured_text, snapshot_html = await _browser_capture_candidate(state, candidate)
            original_hash = ""
            if snapshot_html:
                snap_bytes = snapshot_html.encode("utf-8")
                if len(snap_bytes) <= MAX_SOURCE_BYTES:
                    original_hash = await run_in_threadpool(state.workspace.write_object, snap_bytes)
            async with state.upload_slot:
                await run_in_threadpool(
                    state.reading_sources.capture,
                    candidate,
                    captured_text,
                    original_hash=original_hash,
                    force=True,
                )
        elif mode == "excerpt_only":
            async with state.upload_slot:
                existing = await run_in_threadpool(state.reading_sources.captured_candidate, target_id)
                if existing is None:
                    candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
                    await run_in_threadpool(state.reading_sources.capture, candidate, "")
        else:
            await _prepare_candidate(request, target_id, upgrade_excerpt=True, strict=strict, force=force)
    payload = await run_in_threadpool(_build_workspace_payload, state, target_type, target_id)
    return JSONResponse(payload)


async def reading_snapshot(request: Request) -> Response:
    """同源返回安全清洗后的网页原件快照（禁止脚本执行，仅限本应用 iframe 渲染）。"""
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    data = await run_in_threadpool(state.reading_sources.read_html_snapshot, target_type, target_id)
    if data is None:
        raise WorkspaceError("该条目暂无网页原件快照", 404)
    return Response(
        content=data,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": (
                "default-src 'none'; img-src https: http: data:; media-src https: http:; "
                "style-src 'unsafe-inline'; font-src https: http: data:; frame-ancestors 'self';"
            ),
            "Cache-Control": "no-store",
        },
    )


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
    if msg.strip():
        def _record_followup() -> None:
            try:
                ident = state.usage.resolve_article_identity(target_type, target_id)
                if ident["visibility"] == "public_source":
                    state.usage.record_event(
                        target_type=target_type,
                        target_id=target_id,
                        release_id=target_id,
                        action="reader_followup",
                        actor="user",
                        visibility="public_source",
                        meta={"query": msg.strip()[:200]},
                    )
            except Exception:
                pass

        await run_in_threadpool(_record_followup)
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
