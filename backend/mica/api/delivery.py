"""分级送达渠道、规则、预览、私有 RSS、一次性反馈与使用谱系接口。"""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from mica.api import Route
from mica.api.workspace import WORKSPACE_API, _field, _object_body
from mica.knowledge.worker_settings import get_settings as get_worker_settings


async def channels(request: Request) -> JSONResponse:
    store = request.app.state.delivery
    if request.method == "GET":
        return JSONResponse({"channels": await run_in_threadpool(store.list_channels)})
    body = await _object_body(request)
    ch = await run_in_threadpool(
        store.create_channel,
        name=_field(body, "name"),
        adapter=_field(body, "adapter"),
        template=_field(body, "template") or "generic",
        config=body.get("config") if isinstance(body.get("config"), dict) else {},
        privacy=_field(body, "privacy") or "summary",
        enabled=body.get("enabled", True) is True,
    )
    return JSONResponse({"channel": ch})


async def delete_channel(request: Request) -> JSONResponse:
    return JSONResponse(
        await run_in_threadpool(
            request.app.state.delivery.delete_channel, request.path_params["channel_id"]
        )
    )


async def test_channel(request: Request) -> JSONResponse:
    res = await run_in_threadpool(
        request.app.state.delivery.test_channel, request.path_params["channel_id"]
    )
    return JSONResponse(res)


async def rules(request: Request) -> JSONResponse:
    store = request.app.state.delivery
    if request.method == "GET":
        return JSONResponse(await run_in_threadpool(store.get_rules))
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(store.update_rules, body))


async def decide_proposal(request: Request) -> JSONResponse:
    body = await _object_body(request)
    return JSONResponse(await run_in_threadpool(
        request.app.state.delivery.decide_proposal, request.path_params["proposal_id"], body.get("downgrade")
    ))


async def preview(request: Request) -> JSONResponse:
    store = request.app.state.delivery
    tier = request.query_params.get("tier", "T1").upper()
    if tier == "T2":
        return JSONResponse(await run_in_threadpool(store.build_t2_weekly_digest))
    return JSONResponse(await run_in_threadpool(store.build_t1_preview))


async def history(request: Request) -> JSONResponse:
    return JSONResponse(
        {"items": await run_in_threadpool(request.app.state.delivery.history)}
    )


async def process_outbox(request: Request) -> JSONResponse:
    config = await run_in_threadpool(get_worker_settings, request.app.state.workspace)
    count = await run_in_threadpool(request.app.state.delivery.process_outbox, config["value"]["delivery_manual_batch_size"])
    return JSONResponse({"processed": count})


async def private_rss(request: Request) -> Response:
    xml_body = await run_in_threadpool(
        request.app.state.delivery.render_private_rss, request.path_params["token"]
    )
    return Response(xml_body, media_type="application/atom+xml; charset=utf-8")


async def consume_feedback_link(request: Request) -> HTMLResponse:
    res = await run_in_threadpool(
        request.app.state.delivery.consume_feedback_token, request.path_params["token"]
    )
    verdict = res["feedback"]["verdict"]
    return HTMLResponse(
        f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>Mica 反馈已记录</title>"
        f"<body style='font-family:system-ui;max-width:520px;margin:60px auto;padding:20px;color:#192522'>"
        f"<h2>反馈已记录：{verdict}</h2><p>该一次性签名短链已失效。你可以回到 Mica 工作区继续阅读。</p></body></html>"
    )


async def post_feedback(request: Request) -> JSONResponse:
    body = await _object_body(request)
    record = await run_in_threadpool(
        request.app.state.delivery.submit_feedback,
        target_type=_field(body, "target_type") or "knowledge_page",
        target_id=_field(body, "target_id"),
        verdict=_field(body, "verdict"),
        reason=_field(body, "reason"),
        release_id=_field(body, "release_id"),
        rule_id=_field(body, "rule_id") or None,
    )
    return JSONResponse({"feedback": record})


async def usage_metrics(request: Request) -> JSONResponse:
    usage = request.app.state.usage
    settings = request.app.state.settings
    uvk = await run_in_threadpool(usage.weekly_uvk, 7)
    precision = await run_in_threadpool(usage.delivery_precision)
    budget = await run_in_threadpool(settings.budget_summary)
    return JSONResponse({"uvk": uvk, "delivery_precision": precision, "budget": budget})


def delivery_routes() -> list[Route]:
    return [
        Route(f"{WORKSPACE_API}/delivery/channels", channels, methods=["GET", "POST"]),
        Route(
            f"{WORKSPACE_API}/delivery/channels/{{channel_id}}",
            delete_channel,
            methods=["DELETE"],
        ),
        Route(
            f"{WORKSPACE_API}/delivery/channels/{{channel_id}}/test",
            test_channel,
            methods=["POST"],
        ),
        Route(f"{WORKSPACE_API}/delivery/rules", rules, methods=["GET", "PUT"]),
        Route(f"{WORKSPACE_API}/delivery/proposals/{{proposal_id}}", decide_proposal, methods=["POST"]),
        Route(f"{WORKSPACE_API}/delivery/preview", preview, methods=["GET"]),
        Route(f"{WORKSPACE_API}/delivery/history", history, methods=["GET"]),
        Route(f"{WORKSPACE_API}/delivery/process", process_outbox, methods=["POST"]),
        Route(f"{WORKSPACE_API}/delivery/rss/{{token}}", private_rss, methods=["GET"]),
        Route(f"{WORKSPACE_API}/f/{{token}}", consume_feedback_link, methods=["GET"]),
        Route(f"{WORKSPACE_API}/feedback", post_feedback, methods=["POST"]),
        Route(f"{WORKSPACE_API}/usage", usage_metrics, methods=["GET"]),
    ]
