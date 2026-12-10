"""统一待办收件箱（派生视图）与手机待整理条目动作接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from mica.api import Route
from mica.api.workspace import WORKSPACE_API, _object_body
from mica.channels.ingest import _upsert_feed_candidate, ingest_mobile_url, normalize_url
from mica.knowledge.usage import ARTICLE_VERDICTS, canonical_verdict
from mica.knowledge import web_capture
from mica.knowledge.workspace import WorkspaceError


def _require_mobile_item(request: Request, clip_id: str) -> dict:
    item = request.app.state.channel_hub.store.get_mobile_inbox_item(clip_id)
    if item is None:
        raise WorkspaceError("该手机待办条目已不存在", 404)
    return item


async def inbox_list(request: Request) -> JSONResponse:
    show_all = request.query_params.get("all") == "1"
    data = await run_in_threadpool(
        request.app.state.inbox.list_items, limit=5, show_all=show_all
    )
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


async def mobile_clip_open(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]

    def _run() -> dict:
        item = _require_mobile_item(request, clip_id)
        url = str(item.get("raw_url") or item.get("url") or "").strip()
        if item.get("kind") != "link" or not url:
            raise WorkspaceError("该条目不是可打开的网页链接", 422)
        web_capture.open_visible(url)
        return {"ok": True, "clip_id": clip_id, "url": url}

    return JSONResponse(await run_in_threadpool(_run))


async def mobile_clip_capture(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]

    def _run() -> dict:
        item = _require_mobile_item(request, clip_id)
        if item.get("kind") != "link":
            raise WorkspaceError("该条目不是可取回正文的网页链接", 422)
        page, original_hash = request.app.state.reading_sources.capture_visible_page()
        text = (page.text or "").strip()
        if len(text) < 40:
            raise WorkspaceError("未提取到有效正文，请确认浏览器已完成验证加载页面后重试", 422)
        updated = request.app.state.channel_hub.store.save_mobile_inbox_capture(
            clip_id, title=(page.title or "").strip(), content=text,
            resolved_url=(page.url or "").strip(), original_hash=original_hash,
        )
        content = str((updated or {}).get("content") or "")
        return {"ok": True, "clip_id": clip_id, "status": "captured", "title": str((updated or {}).get("title_hint") or ""), "preview": content[:260], "char_count": len(content)}

    return JSONResponse(await run_in_threadpool(_run))


async def mobile_clip_evaluate(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]
    body = await _object_body(request)
    reason = str(body.get("reason") or "").strip()
    verdict = canonical_verdict(str(body.get("verdict") or "").strip(), reason)
    if verdict not in ARTICLE_VERDICTS:
        raise WorkspaceError("评价类型无效", 422)

    def _run() -> dict:
        item = _require_mobile_item(request, clip_id)
        if item.get("kind") != "link":
            raise WorkspaceError("仅网页链接条目支持直接评价入精选", 422)
        store = request.app.state.channel_hub.store
        if verdict == "irrelevant":
            store.update_mobile_inbox_status(clip_id, "dismissed")
            return {"ok": True, "clip_id": clip_id, "verdict": verdict, "promoted": False, "status": "dismissed"}
        captured = str(item.get("content") or "").strip()
        if item.get("status") != "captured" or len(captured) < 40:
            raise WorkspaceError("请先点击「取回正文」提取原文后再评价", 422)
        norm_url = normalize_url(str(item.get("url") or item.get("raw_url") or "").strip())
        cand_id, _ = _upsert_feed_candidate(
            request.app.state.workspace, url=norm_url, title=str(item.get("title_hint") or norm_url).strip(), excerpt=captured,
        )
        rs = getattr(request.app.state, "reading_sources", None)
        if rs is not None:
            rs.capture(rs.candidate(cand_id), captured, original_hash=str(item.get("original_hash") or ""), force=True)
        cluster_id = request.app.state.briefing.promote_candidate_to_signal(cand_id, reason="手机待办取回并直接评价，跳过筛选纳入精选信号")
        if not cluster_id:
            raise WorkspaceError("写入发现精选信号失败", 500)
        feedback = request.app.state.briefing.submit_feedback(cluster_id, verdict=verdict, reason=reason)
        store.update_mobile_inbox_status(clip_id, "imported")
        return {"ok": True, "clip_id": clip_id, "verdict": verdict, "promoted": True, "candidate_id": cand_id, "cluster_id": cluster_id, "status": "imported", "feedback": feedback}

    return JSONResponse(await run_in_threadpool(_run))


async def mobile_clip_retry(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]

    def _run() -> dict:
        item = _require_mobile_item(request, clip_id)
        url = str(item.get("raw_url") or item.get("url") or "").strip()
        if item.get("kind") != "link" or not url:
            raise WorkspaceError("该条目不是可重试抓取的链接", 422)
        res = ingest_mobile_url(
            request.app.state,
            request.app.state.channel_hub.store,
            raw_url=url,
            title_hint=str(item.get("title_hint") or ""),
            note=str(item.get("content") or ""),
            channel_id=str(item.get("channel_id") or "feishu"),
        )
        if res.get("track") in ("feed", "pdf"):
            request.app.state.channel_hub.store.update_mobile_inbox_status(clip_id, "sent_to_feed")
        return {"ok": res.get("track") in ("feed", "pdf"), "clip_id": clip_id, **res}

    return JSONResponse(await run_in_threadpool(_run))


async def mobile_clip_to_note(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]

    def _run() -> dict:
        item = _require_mobile_item(request, clip_id)
        body = str(item.get("content") or "").strip()
        if not body:
            raise WorkspaceError("该条目没有可转存的正文内容", 422)
        note = request.app.state.workspace.create_note(
            title=str(item.get("title_hint") or "").strip(),
            body=body,
            domain="未分类",
        )
        request.app.state.channel_hub.store.update_mobile_inbox_status(clip_id, "imported")
        return {"ok": True, "clip_id": clip_id, "note": note}

    return JSONResponse(await run_in_threadpool(_run))


async def mobile_clip_dismiss(request: Request) -> JSONResponse:
    clip_id = request.path_params["clip_id"]

    def _run() -> dict:
        _require_mobile_item(request, clip_id)
        request.app.state.channel_hub.store.update_mobile_inbox_status(clip_id, "dismissed")
        return {"ok": True, "clip_id": clip_id, "status": "dismissed"}

    return JSONResponse(await run_in_threadpool(_run))


def inbox_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/inbox", inbox_list, methods=["GET"]),
        Route(f"{WORKSPACE_API}/inbox/{{item_ref:path}}/snooze", inbox_snooze, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/open", mobile_clip_open, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/capture", mobile_clip_capture, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/evaluate", mobile_clip_evaluate, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/retry", mobile_clip_retry, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/to-note", mobile_clip_to_note, methods=["POST"]),
        Route(f"{WORKSPACE_API}/inbox/mobile/{{clip_id}}/dismiss", mobile_clip_dismiss, methods=["POST"]),
    ]
