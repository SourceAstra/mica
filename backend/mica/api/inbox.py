"""统一待办收件箱（派生视图）与手机待整理条目极简收口接口（送入发现精选 / 仅入本机智库 / 丢弃）。"""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.api.workspace import WORKSPACE_API, _docx_text, _object_body, _pdf_text
from mica.channels.ingest import _upsert_feed_candidate, normalize_url
from mica.knowledge.workspace import WorkspaceError

_CHANNEL_SOURCES = {"feishu": "来自飞书投喂", "weixin": "来自微信投喂"}
_MEDIA_EXT = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "text/html": ".html",
    "text/markdown": ".md",
    "text/plain": ".txt",
}


def _require_mobile_item(request: Request, clip_id: str) -> dict:
    item = request.app.state.channel_hub.store.get_mobile_inbox_item(clip_id)
    if item is None:
        raise WorkspaceError("该手机待办条目已不存在", 404)
    return item


def _source_origin(channel_id: str) -> str:
    return _CHANNEL_SOURCES.get((channel_id or "").strip(), "来自其他来源")


async def inbox_list(request: Request) -> JSONResponse:
    show_all = request.query_params.get("all") == "1"
    data = await run_in_threadpool(request.app.state.inbox.list_items, limit=5, show_all=show_all)
    return JSONResponse(data)


async def inbox_snooze(request: Request) -> JSONResponse:
    body = await _object_body(request)
    hours = body.get("hours", 24)
    res = await run_in_threadpool(
        request.app.state.inbox.snooze,
        request.path_params["item_ref"],
        hours=hours if type(hours) is int else 24,
    )
    return JSONResponse(res)


async def _extract_full_text_from_original(raw_bytes: bytes, media_type: str, fallback: str) -> str:
    """正式入库时直接从完整原件重提正文，避免收件箱预览截断（12,000 字符）带入智库与伴读。"""
    if not raw_bytes:
        return fallback
    try:
        if media_type == "application/pdf":
            extracted = (await _pdf_text(raw_bytes)).strip()
            return extracted or fallback
        if media_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            extracted = (await run_in_threadpool(_docx_text, raw_bytes)).strip()
            return extracted or fallback
        if media_type == "text/html":
            from mica.knowledge.source_excerpt import _ArticleText

            def _html_full() -> str:
                parser = _ArticleText()
                parser.feed(raw_bytes.decode("utf-8", errors="ignore"))
                parser.close()
                parts = max(parser.content, key=lambda v: len("".join(v)), default=[]) or parser.article or parser.main or parser.body
                lines = [ln for seg in "".join(parts).splitlines() if (ln := " ".join(seg.split()))]
                return "\n\n".join(lines).strip()

            extracted = await run_in_threadpool(_html_full)
            return extracted if len(extracted) > len(fallback) else (extracted or fallback)
        if media_type in ("text/markdown", "text/plain", "text/x-rst", "text/asciidoc"):
            extracted = raw_bytes.decode("utf-8", errors="ignore").strip()
            return extracted or fallback
    except Exception:
        pass
    return fallback


async def mobile_clip_accept(request: Request) -> JSONResponse:
    """收件箱极简收口：勾选私密→仅入本机智库（local_only）；未勾选→送入发现精选（0 Token）。"""
    clip_id = request.path_params["clip_id"]
    body = await _object_body(request) if (request.headers.get("content-type") or "").startswith("application/json") else {}

    store = request.app.state.channel_hub.store
    peek = await run_in_threadpool(_require_mobile_item, request, clip_id)
    is_private = bool(body["is_private"]) if "is_private" in body else bool(peek.get("is_private"))
    destination = "library" if is_private else "discovery"
    prev_status, claimed = await run_in_threadpool(store.claim_mobile_inbox_accept, clip_id, destination=destination)
    if prev_status == "replay":
        return JSONResponse(claimed)

    item = claimed
    ws = request.app.state.workspace
    orig_hash = str(item.get("original_hash") or "").strip()
    media_type = str(item.get("media_type") or "").strip()
    preview_content = str(item.get("content") or "").strip()
    try:
        raw_bytes = await run_in_threadpool(ws.read_object, orig_hash) if orig_hash else b""
        full_text = (
            await _extract_full_text_from_original(raw_bytes, media_type, preview_content)
            if orig_hash
            else preview_content
        )

        def _run() -> dict:
            title = str(item.get("title_hint") or item.get("file_name") or item.get("url") or "手机投喂").strip()
            note = str(item.get("note") or "").strip()
            origin = _source_origin(str(item.get("channel_id") or ""))
            url_str = str(item.get("raw_url") or item.get("url") or "").strip()

            if is_private:
                if orig_hash:
                    fname = str(item.get("file_name") or "").strip() or f"{title[:40]}{_MEDIA_EXT.get(media_type, '.txt')}"
                    mtype = media_type or "text/plain"
                    data_bytes = raw_bytes
                    text = full_text or note
                    item_origin = "user_provided"
                else:
                    pending_hint = f"{origin}（待打开伴读取回原文）" if url_str else ("" if note else f"{origin}（待打开伴读取回原文）")
                    md = "\n\n".join(p for p in (f"# {title}", url_str, note, pending_hint) if p)
                    data_bytes, fname, mtype, text = md.encode("utf-8"), f"{title[:40]}.md", "text/markdown", md
                    item_origin = "signal_snapshot" if url_str else "user_provided"
                imported = ws.import_item(
                    filename=fname, title=title, domain="未分类",
                    media_type=mtype, data=data_bytes, text=text,
                    origin=item_origin, origin_url=url_str or None, visibility="local_only",
                )
                result = {"ok": True, "clip_id": clip_id, "destination": "library", "item_id": imported["id"], "status": "imported"}
                store.update_mobile_inbox_status(clip_id, "imported", result=result)
                return result

            # 公开条目：0-Token 送入发现精选（有正文用首段摘录，无正文则用附言或直接标明来源）
            is_pdf = media_type == "application/pdf" or raw_bytes.startswith(b"%PDF-")
            url = normalize_url(str(item.get("url") or item.get("raw_url") or "").strip())
            if not url:
                ext = ".pdf" if is_pdf else _MEDIA_EXT.get(media_type, "")
                url = f"https://mica.local/mobile-file/{orig_hash or clip_id}{ext}"
            excerpt = preview_content or full_text[:1200] or note or f"{origin}（待打开伴读取回原文）"
            cand_id, _ = _upsert_feed_candidate(ws, url=url, title=title, excerpt=excerpt, note=note if (preview_content or full_text) else "")
            if is_pdf and orig_hash:
                with ws.connection(write=True) as db:
                    db.execute(
                        """INSERT INTO paper_downloads(candidate_id, source_hash) VALUES(?,?)
                           ON CONFLICT(candidate_id) DO UPDATE SET source_hash=excluded.source_hash""",
                        (cand_id, orig_hash),
                    )
            rs = getattr(request.app.state, "reading_sources", None)
            if rs is not None and (full_text or orig_hash):
                rs.capture(rs.candidate(cand_id), full_text, original_hash=orig_hash, force=True)
            if raw_bytes:
                from mica.knowledge.cover_extract import save_candidate_cover
                if is_pdf:
                    save_candidate_cover(ws, cand_id, pdf_bytes=raw_bytes)
                elif media_type == "text/html" or b"<html" in raw_bytes[:2048].lower():
                    save_candidate_cover(ws, cand_id, html=raw_bytes.decode("utf-8", errors="ignore"), page_url=url)
            reason = origin + (f"：{note[:45]}" if note else "")
            cluster_id = request.app.state.briefing.promote_candidate_to_signal(cand_id, reason=reason)
            if not cluster_id:
                raise WorkspaceError("写入发现精选信号失败", 500)
            result = {
                "ok": True, "clip_id": clip_id, "destination": "discovery",
                "candidate_id": cand_id, "cluster_id": cluster_id, "status": "imported",
            }
            store.update_mobile_inbox_status(clip_id, "imported", result=result)
            return result

        return JSONResponse(await run_in_threadpool(_run))
    except Exception:
        await run_in_threadpool(store.update_mobile_inbox_status, clip_id, prev_status)
        raise


async def mobile_clip_dismiss(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]

    def _run() -> dict:
        request.app.state.channel_hub.store.dismiss_mobile_inbox_item(clip_id)
        return {"ok": True, "clip_id": clip_id, "status": "dismissed"}

    return JSONResponse(await run_in_threadpool(_run))


def inbox_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/inbox", inbox_list, methods=["GET"]),
        Route(f"{WORKSPACE_API}/inbox/{{item_ref:path}}/snooze", inbox_snooze, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/accept", mobile_clip_accept, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/dismiss", mobile_clip_dismiss, methods=["POST"]),
    ]
