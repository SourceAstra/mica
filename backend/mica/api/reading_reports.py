"""发现和智库共用的技术精读、工作台准备、SSE 流式伴读与外部伴读结果导入入口。"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from mica.api.workspace import SNAPSHOT_HEADERS, _field, _object_body
from mica.knowledge.cancellation import OperationCancelled, adopt_token, current_token
from mica.knowledge import runlog, web_capture
from mica.knowledge.discovery_papers import has_pdf_attachment
from mica.knowledge.output_language import instruction as language_instruction
from mica.knowledge.reader_prompts import render_markdown_prompt
from mica.knowledge.reading_reports import ReadingSource, all_passages
from mica.knowledge.reading_sources import ExternalReadingBound, ReadingSources, reading_doc_kind
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.workspace import MAX_TEXT_BYTES, WorkspaceError, WorkspaceStore


def attach_card_claims(state: Any, cards: Iterable[dict[str, Any]]) -> None:
    cached = {}
    with state.workspace.connection() as db:
        db.execute("BEGIN")
        for card in cards:
            members = card.get("members")
            candidate_id = card["id"] if members is None else (
                next((member["candidate_id"] for member in members if member["is_primary"]), members[0]["candidate_id"])
                if members else None
            )
            if candidate_id and candidate_id not in cached:
                try:
                    cached[candidate_id] = state.reading_sources.card_claim(db, candidate_id)
                except WorkspaceError as exc:
                    if exc.status != 404:
                        raise
                    cached[candidate_id] = None
            claim = cached.get(candidate_id)
            card["reading_claim"] = claim
            rep_title = (claim or {}).get("title") or ""
            if rep_title:
                card["title"] = ReadingSources._upgrade_title(str(card.get("title") or ""), rep_title)
                if isinstance(card.get("brief"), dict):
                    card["brief"]["title"] = ReadingSources._upgrade_title(str(card["brief"].get("title") or ""), rep_title)


async def _prepare(request: Request, target_type: str, target_id: str, **options: Any) -> ReadingSource:
    # 串行闸门留在请求层；取什么、怎么登记只在 ReadingSources.prepare 一处决定。
    async with request.app.state.upload_slot:
        return await run_in_threadpool(request.app.state.reading_sources.prepare, target_type, target_id, **options)


async def reading_report(request: Request) -> JSONResponse:
    state = request.app.state
    target_type = request.path_params["target_type"]
    target_id = request.path_params["target_id"]
    if request.method == "PATCH":
        body = await _object_body(request, limit=2 * MAX_TEXT_BYTES)
        await run_in_threadpool(
            state.reading_sources.edit_report, target_type, target_id,
            kind=_field(body, "kind"), revision=_field(body, "revision"),
            version=_field(body, "version"), markdown=_field(body, "markdown"),
        )
        return JSONResponse(await run_in_threadpool(_build_workspace_payload, state, target_type, target_id))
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
    source = await _prepare(request, target_type, target_id)
    result = await run_in_threadpool(state.reading_reports.generate, source, model_uid=model_uid)
    if result.get("status") == "ready" and result.get("markdown"):
        if target_type == "candidate":
            await run_in_threadpool(state.reading_sources.backfill_candidate_title, target_id, result["markdown"])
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


def _html_original_url(target_type: str, target_id: str, revision: str) -> str:
    return f"/api/v1/reader/{target_type}/{target_id}/original.html?{urlencode({'revision': revision})}"


def _reading_claim(state: Any, db: Any, target_type: str, target_id: str, *, observed_id: str = "") -> dict[str, Any] | None:
    identity = state.usage.resolve_article_identity(target_type, target_id, connection=db)
    candidate_id = identity["candidate_id"]
    if identity["visibility"] != "public_source" or not candidate_id:
        return None
    if target_type in ("item", "knowledge_page"):
        return state.reading_sources.item_card_claim(db, target_type, target_id, candidate_id, observed_id=observed_id)
    return state.reading_sources.card_claim(db, candidate_id, observed_id=observed_id)


def _workspace_state(state: Any, target_type: str, target_id: str) -> tuple[dict[str, Any], str]:
    """只读组装伴读工作台状态（0 Token），含附件检测、原文段落与已有缓存报告。"""
    settings = state.settings.get_output_language()
    default_lang = settings["value"]["language"]
    evaluation = state.usage.get_reading_evaluation(target_type, target_id)
    snapshot_revision, snapshot_hash = state.reading_sources.html_original(target_type, target_id)
    html_url = _html_original_url(target_type, target_id, snapshot_revision) if snapshot_hash else ""
    if target_type == "candidate":
        cand = state.reading_sources.candidate(target_id)
        with state.workspace.connection() as db:
            reading_claim = state.reading_sources.card_claim(db, target_id)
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
                    """SELECT sc.id AS cluster_id, sc.summary AS cluster_summary
                       FROM signal_cluster_members m
                       JOIN signal_clusters sc ON sc.id=m.cluster_id
                       WHERE m.candidate_id=?
                       ORDER BY sc.dismissed ASC, m.is_primary DESC, sc.day DESC
                       LIMIT 1""",
                    (target_id,),
                ).fetchone()
            anchored_id = WorkspaceStore.anchored_items_by_url(db, [cand.url]).get(cand.url)
        frow = None
        if row is None:
            with state.workspace.connection() as db:
                frow = db.execute(
                    """SELECT f.domain, f.kept_item_id, p.source_hash, p.item_id AS download_item_id
                       FROM deep_intel_findings f
                       LEFT JOIN paper_downloads p ON p.candidate_id=f.id
                       WHERE f.id=?""",
                    (target_id,),
                ).fetchone()
        domain = row["domain"] if row else (str(frow["domain"] or "") if frow else "")
        source_id = row["source_id"] if row else ""
        source_hash = row["source_hash"] if row else (frow["source_hash"] if frow else None)
        item_id = row["item_id"] if row else (
            (frow["download_item_id"] or str(frow["kept_item_id"] or "") or None) if frow else None
        )
        cluster_id = cluster_row["cluster_id"] if cluster_row else None
        cluster_summary = str(cluster_row["cluster_summary"] or "").strip() if cluster_row else ""
        kept_item_id = item_id or anchored_id
        doc_kind = reading_doc_kind(candidate_url=cand.url, external_revision=f"original:{source_hash}" if source_hash else "")
        is_pdf = doc_kind == "paper"
        downloaded = bool(source_hash)
        external = state.reading_sources.external_report(target_type, target_id)
        pdf_url = ""
        download_url = ""
        if is_pdf and downloaded:
            pdf_url = _pdf_original_url(target_type, target_id, f"original:{source_hash}")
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
                "title": ReadingSources._upgrade_title(cand.title, (reading_claim or {}).get("title") or ""),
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
            "summary": cluster_summary or cand.excerpt,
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
                "html_url": html_url,
                "item_id": item_id,
            },
            "source": source_info,
            "passages": passages,
            "report": report_view,
            "reading_claim": reading_claim,
            **external,
        }, doc_kind

    source = state.reading_sources.item_source(target_type, target_id)
    with state.workspace.connection() as db:
        if target_type == "knowledge_page":
            entry = KnowledgeStore._entry(KnowledgeStore._current(db, target_id))
            item_id = entry.get("source_item_id") or ""
            domain = WorkspaceStore._topic_bound_domain(db, entry.get("primary_topic"))
        else:
            item_id = target_id
            domain = ""
        item_row = WorkspaceStore._item(db, item_id)
        item_meta = json.loads(item_row["metadata"])
        if not domain:
            domain = WorkspaceStore._topic_bound_domain(db, item_meta.get("primary_topic"))
        reading_claim = _reading_claim(state, db, target_type, target_id) if source.visibility == "public_source" else None
    external = state.reading_sources.external_report(target_type, target_id)
    revision = external["external_revision"]
    downloaded = revision.startswith("original:")
    # 摘要快照挂着 PDF 链接：按论文对待，原件未取回时不给 pdf_url；已有原件的维持原判定
    is_pdf = downloaded or (not source.has_original and has_pdf_attachment(source.url))
    doc_kind = "paper" if is_pdf else "web"
    pdf_url = _pdf_original_url(target_type, target_id, revision) if downloaded else ""
    raw_text = state.workspace.read_object(source.text_hash).decode("utf-8", errors="replace")
    passages = all_passages(raw_text)
    report_view = state.reading_reports.get(source, saved_fallback=True)
    return {
        "target_type": target_type,
        "target_id": target_id,
        "title": source.title,
        "summary": str(item_meta.get("summary") or ""),
        "domain": domain,
        "url": source.url,
        "visibility": source.visibility,
        "prepared": True,
        "evaluation": evaluation,
        "attachment": {
            "has_attachment": is_pdf,
            "kind": "pdf" if is_pdf else None,
            "downloaded": downloaded,
            "pdf_url": pdf_url,
            "download_url": f"{pdf_url}&download=1" if pdf_url else "",
            "html_url": html_url,
            "item_id": item_id,
        },
        "source": report_view["source"],
        "passages": passages,
        "report": report_view,
        "reading_claim": reading_claim,
        **external,
    }, doc_kind


def _build_workspace_payload(
    state: Any, target_type: str, target_id: str, *, skill_name: str = ""
) -> dict[str, Any]:
    payload, doc_kind = _workspace_state(state, target_type, target_id)
    prompt = render_markdown_prompt(
        state.workspace, doc_kind=doc_kind,
        source_reference="当前共享的 PDF 标签页或本轮添加的 PDF 文件" if doc_kind == "paper" else "当前标签页的原文",
        coverage_hint="按实际可见的内容如实标注，无法读取全文时注明缺失",
        skill_name=skill_name,
    )
    url = payload["url"]
    if doc_kind == "web" and payload["visibility"] == "public_source" and url.lower().startswith(("http://", "https://")):
        prompt += f"\n\n原文地址 {url}"
    payload["handoff_prompt"] = f'{prompt}\n\n{language_instruction(payload["report"]["language"])}'
    return payload


def _sse_format(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")


def _sse_stream(
    sync_iter_factory: Callable[[], Iterator[dict[str, Any]]],
    *,
    on_read: Callable[[str], Any] | None = None,
    task: str = "READ",
    error_label: str = "流式伴读",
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
                loop.call_soon_threadsafe(queue.put_nowait, ("error", {"error": f"{error_label}失败：{exc}", "status": 500}))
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
                    await run_in_threadpool(on_read, payload["markdown"])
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
    payload = await run_in_threadpool(_build_workspace_payload, state, target_type, target_id, skill_name=str(request.query_params.get("skill_name") or ""))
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
    # 防覆盖只约束导入：删除已导入的结果必须放行，否则这条 DELETE 只能在无物可删时空转
    if request.method != "DELETE" and await run_in_threadpool(state.reading_sources.has_saved_reading, target_type, target_id):
        raise WorkspaceError("已保存伴读结果，不可再次伴读", 409)
    result = await run_in_threadpool(
        state.reading_sources.save_external_report, target_type, target_id,
        revision=_field(body, "revision"), markdown=markdown,
    )
    if markdown is not None:
        if target_type == "candidate":
            await run_in_threadpool(
                state.usage.record_reading_completed,
                "candidate",
                target_id,
                visibility="public_source",
                release_id=str(result["material_revision"]),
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
    if target_type == "candidate":
        def card_state():
            with state.workspace.connection() as db:
                return state.reading_sources.card_claim(db, target_id), state.reading_sources._candidate(db, target_id).title
        result["reading_claim"], result["title"] = await run_in_threadpool(card_state)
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


async def reading_original_html(request: Request) -> Response:
    """网页原件：渲染后的页面快照，供沙箱 iframe 原样显示。"""
    data = await run_in_threadpool(
        request.app.state.reading_sources.read_html_original,
        request.path_params["target_type"], request.path_params["target_id"],
        revision=request.query_params.get("revision", ""),
    )
    return Response(data, media_type="text/html; charset=utf-8", headers=SNAPSHOT_HEADERS)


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
    # 评价只影响选材，核验由绑定修订的独立入口完成。
    if target_type == "candidate" and result.get("verdict") in _POSITIVE_SIGNAL_VERDICTS:
        briefing = getattr(state, "briefing", None)
        if briefing is not None and (pid := briefing.promote_candidate_to_signal(target_id)):
            result["promoted_cluster_id"] = pid
    return result


async def evaluate_reading(request: Request) -> JSONResponse:
    state = request.app.state
    target_type, target_id = request.path_params["target_type"], request.path_params["target_id"]
    body = await _object_body(request)

    def _rate() -> dict[str, Any]:
        observed_id = _field(body, "reading_claim_id")
        concepts = _cached_report_concepts(state, target_type, target_id) if "reading_claim_id" not in body else None
        with state.workspace.connection(write=True) as db:
            observed = None
            if observed_id:
                observed = _reading_claim(state, db, target_type, target_id, observed_id=observed_id)
                if not observed or observed["id"] != observed_id:
                    raise WorkspaceError("快读论点已更新，请刷新后重新评价", 409)
            result = state.taste.rate_article(
                target_type, target_id, verdict=_field(body, "verdict") or _field(body, "rating"),
                reason_code=_field(body, "reason_code") if "reason_code" in body else None,
                reason=_field(body, "reason"), concepts=concepts, observed_reading=observed, connection=db,
            )
        return _maybe_promote(state, target_type, target_id, result)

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
    if mode not in ("full", "paste", "excerpt_only", "visible_open", "visible_save"):
        raise WorkspaceError("原文准备方式无效", 422)
    if mode == "visible_open":
        async with state.upload_slot:
            await run_in_threadpool(state.reading_sources.open_visible, target_type, target_id)
    elif target_type == "candidate":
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
                await _prepare(
                    request, target_type, target_id, upgrade_excerpt=True, strict=strict,
                    preserve_external=body.get("preserve_external") is True, visible=mode == "visible_save",
                    refresh=body.get("refresh") is True,
                )
            except ExternalReadingBound:
                pass  # 已导入的结果保持绑定到原文版本，仍返回当前工作台状态。
    elif mode == "paste":
        raise WorkspaceError("请从发现条目的原文区导入网页正文", 422)
    else:
        await _prepare(request, target_type, target_id, strict=strict, visible=mode == "visible_save",
                       refresh=body.get("refresh") is True)
    payload = await run_in_threadpool(_build_workspace_payload, state, target_type, target_id, skill_name=_field(body, "skill_name"))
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
    force = body.get("force") is True
    doc_kind = await run_in_threadpool(state.reading_sources.doc_kind, target_type, target_id)
    on_read = None
    if target_type == "candidate":
        candidate = await run_in_threadpool(state.reading_sources.candidate, target_id)
        source = await _prepare(request, target_type, target_id)
        def _on_candidate_read(md: str) -> None:
            state.reading_sources.backfill_candidate_title(target_id, md)
            state.usage.record_reading_completed(
                "candidate", target_id, visibility="public_source", release_id=str(candidate.material_revision)
            )
        on_read = _on_candidate_read
    else:
        source = await _prepare(request, target_type, target_id)
        on_read = lambda _md: state.usage.record_reading_completed(
            target_type, target_id, visibility=source.visibility, release_id=str(source.id)
        )
    return _sse_stream(
        lambda: state.reading_reports.stream_markdown(source, model_uid=model_uid, force=force, doc_kind=doc_kind, skill_name=_field(body, "skill_name")),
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
