"""本地工作区入口：全量 Store 初始化、事件联动、轻量调度与路由挂载。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.staticfiles import StaticFiles

from mica import __version__
from mica.api.briefing import briefing_routes
from mica.api.connectors import connector_routes
from mica.api.delivery import delivery_routes
from mica.api.inbox import inbox_routes
from mica.api.knowledge import knowledge_routes
from mica.api.mcp import mcp_routes
from mica.api.packs import pack_routes
from mica.api.questions import question_routes
from mica.api.settings import settings_routes
from mica.api.sources import source_routes
from mica.api.storage import storage_routes
from mica.api.studio import studio_routes
from mica.api.workspace import WORKSPACE_API, workspace_routes
from mica.knowledge.briefing import BriefingService
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.connectors import ConnectorStore
from mica.knowledge.deep_intel import DeepIntelService
from mica.knowledge.delivery import DeliveryStore
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.inbox import InboxService
from mica.knowledge.material_briefs import MaterialBriefStore
from mica.knowledge.packs import PackStore
from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.reader import DocumentReaderService
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import DomainBranchStore, SourceStore, WatchTargetStore
from mica.knowledge.storage import StorageService
from mica.knowledge.studio import StudioStore
from mica.knowledge.taste import TasteModelService
from mica.knowledge.usage import UsageStore
from mica.knowledge.worker_settings import DEFAULT as DEFAULT_WORKER_SETTINGS, get_settings as get_worker_settings
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.mcp_server import MicaMCPService

ROOT = Path(__file__).resolve().parents[2]
LOGGER = logging.getLogger(__name__)


class LocalWorkspaceAccess(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        peer = request.client.host if request.client else ""
        if peer not in ("127.0.0.1", "::1") or any(
            header in request.headers
            for header in (
                "forwarded",
                "x-forwarded-for",
                "x-forwarded-host",
                "x-forwarded-proto",
                "x-real-ip",
            )
        ):
            return JSONResponse(
                {"ok": False, "error": "此工作区只允许本机访问"}, status_code=403
            )

        path = request.url.path
        is_api = path.startswith("/api/")
        if is_api:
            origin = request.headers.get("origin")
            host = request.headers.get("host", "")
            if (
                origin is not None
                and origin not in (f"http://{host}", f"https://{host}")
            ) or (request.headers.get("sec-fetch-site") == "cross-site"):
                return JSONResponse(
                    {"ok": False, "error": "此请求需要来自当前工作区"}, status_code=403
                )

        if path.startswith(f"{WORKSPACE_API}/") and path != f"{WORKSPACE_API}/health":
            setup = f"{WORKSPACE_API}/onboarding"
            is_setup = path == setup or path.startswith(f"{setup}/")
            is_import = (
                path == f"{WORKSPACE_API}/library/import" and request.method == "POST"
            )
            is_token_endpoint = (
                path.startswith(f"{WORKSPACE_API}/delivery/rss/")
                or path.startswith(f"{WORKSPACE_API}/f/")
            )
            is_bootstrap_config = (
                path.startswith(f"{WORKSPACE_API}/models/")
                or path.startswith(f"{WORKSPACE_API}/search/tavily/")
                or path.startswith(f"{WORKSPACE_API}/settings/prompts")
                or path == f"{WORKSPACE_API}/settings/output-language"
                or path.startswith(f"{WORKSPACE_API}/catalog/")
                or path
                in (
                    f"{WORKSPACE_API}/settings/model",
                    f"{WORKSPACE_API}/settings/search",
                    f"{WORKSPACE_API}/autonomy",
                )
            )
            if not is_setup and not is_import and not is_token_endpoint and not is_bootstrap_config:
                active = await run_in_threadpool(request.app.state.profiles.current)
                if active is None:
                    return JSONResponse(
                        {
                            "ok": False,
                            "error": "请先确认并启用人物画像",
                            "code": "onboarding_required",
                        },
                        status_code=409,
                        headers={"Cache-Control": "no-store"},
                    )
                request.state.active_profile = active

        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if is_api:
            response.headers["Cache-Control"] = "no-store"
        return response


async def health(_request: Request) -> JSONResponse:
    return JSONResponse(
        {"ok": True, "app": "mica", "version": __version__, "access": "local_only"}
    )


async def workspace_error(_request: Request, error: WorkspaceError) -> JSONResponse:
    return JSONResponse({"ok": False, "error": str(error)}, status_code=error.status)


async def frontend_unavailable(_request: Request) -> PlainTextResponse:
    return PlainTextResponse(
        "前端资源尚未准备。可运行 ./deploy.sh 或使用 frontend 的 dev 入口。",
        status_code=503,
    )


async def _scheduler_loop(
    profiles: ProfileStore, name: str, tick: Callable[[dict[str, Any]], object],
    workspace: WorkspaceStore, get_change_event: Callable[[], asyncio.Event],
) -> None:
    loop = asyncio.get_running_loop()
    last_tick = loop.time()
    interval_seconds = DEFAULT_WORKER_SETTINGS["scheduler_interval_seconds"]
    while True:
        changed = get_change_event()
        try:
            config = await run_in_threadpool(get_worker_settings, workspace)
            interval_seconds = config["value"]["scheduler_interval_seconds"]
            remaining = max(0, interval_seconds - (loop.time() - last_tick))
            if remaining:
                try:
                    await asyncio.wait_for(changed.wait(), timeout=remaining)
                    continue
                except asyncio.TimeoutError:
                    pass
            active = await run_in_threadpool(profiles.current)
            if active is not None:
                await run_in_threadpool(tick, active["profile"])
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("后台任务 %s 执行失败", name)
            last_tick = loop.time()
            try:
                await asyncio.wait_for(get_change_event().wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                pass
            continue
        last_tick = loop.time()


def create_app() -> Starlette:
    data_root = ROOT / "workspace-data"
    if data_root.is_symlink():
        raise RuntimeError("工作区数据目录必须是独立目录")

    @asynccontextmanager
    async def lifespan(app: Starlette):
        store = WorkspaceStore(data_root)
        await run_in_threadpool(store.open)
        materials = MaterialBriefStore(store)
        profiles = ProfileStore(store.connection)
        await run_in_threadpool(profiles.open)
        gate = VerificationGate(store)
        await run_in_threadpool(gate.open)
        usage = UsageStore(store)
        await run_in_threadpool(usage.open)
        settings = SettingsStore(store)
        await run_in_threadpool(settings.open)
        knowledge = KnowledgeStore(store, gate)
        await run_in_threadpool(knowledge.open)
        sources = SourceStore(store, settings=settings)
        await run_in_threadpool(sources.open)
        questions = QuestionStore(store, knowledge)
        await run_in_threadpool(questions.open)
        taste = TasteModelService(store, profiles, usage, questions, settings)
        await run_in_threadpool(taste.open)
        discovery = DiscoveryService(
            store, sources, settings, taste_provider=taste.public_prompt_context
        )
        await run_in_threadpool(discovery.open)
        branches = DomainBranchStore(store)
        await run_in_threadpool(branches.open)
        watches = WatchTargetStore(store)
        await run_in_threadpool(watches.open)
        delivery = DeliveryStore(store, settings, usage)
        await run_in_threadpool(delivery.open)
        studio = StudioStore(store, gate, usage, settings=settings)
        await run_in_threadpool(studio.open)
        inbox = InboxService(store)
        await run_in_threadpool(inbox.open)
        briefing = BriefingService(
            store, discovery, taste, usage, questions, knowledge, sources, inbox, settings
        )
        await run_in_threadpool(briefing.open)
        deep_intel = DeepIntelService(store, settings, sources, knowledge)
        await run_in_threadpool(deep_intel.open)
        reader = DocumentReaderService(store, knowledge, settings)
        await run_in_threadpool(reader.open)
        chat = ResearchChatService(store, knowledge, settings)
        await run_in_threadpool(chat.open)
        discovery.add_screen_hook(lambda: briefing.build_due(force=True))
        connectors = ConnectorStore(store, knowledge)
        await run_in_threadpool(connectors.open)
        packs = PackStore(store, sources, branches)
        storage = StorageService(store)
        await run_in_threadpool(storage.open)
        mcp = MicaMCPService(store, knowledge, usage)

        # 绑定跨支柱事件联动（均在提交后触发，互不阻断核心提交）
        knowledge.add_publish_hook(studio.detect_impact_from_delta)
        knowledge.add_publish_hook(delivery.on_knowledge_published)
        knowledge.add_publish_hook(lambda _e: questions.refresh_due())
        store.add_withdraw_hook(studio.detect_impact_from_withdrawal)
        questions.add_satisfied_hook(delivery.on_question_satisfied)
        studio.add_impact_hook(delivery.on_impact_detected)

        app.state.workspace = store
        app.state.materials = materials
        app.state.profiles = profiles
        app.state.gate = gate
        app.state.usage = usage
        app.state.settings = settings
        app.state.knowledge = knowledge
        app.state.sources = sources
        app.state.taste = taste
        app.state.discovery = discovery
        app.state.branches = branches
        app.state.watches = watches
        app.state.questions = questions
        app.state.delivery = delivery
        app.state.studio = studio
        app.state.inbox = inbox
        app.state.briefing = briefing
        app.state.deep_intel = deep_intel
        app.state.reader = reader
        app.state.chat = chat
        app.state.connectors = connectors
        app.state.packs = packs
        app.state.storage = storage
        app.state.mcp = mcp
        app.state.upload_slot = asyncio.Semaphore(1)

        app.state.worker_schedule_changed = asyncio.Event()
        schedulers = [
            asyncio.create_task(_scheduler_loop(profiles, name, tick, store, lambda: app.state.worker_schedule_changed))
            for name, tick in (
                ("采集公开来源", lambda _: discovery.collect_due()),
                ("推荐公开来源", discovery.recommend_due),
                ("预处理公开情报", lambda _: discovery.screen_due()),
                ("提炼个人认知画像", lambda _: taste.evolve_if_due()),
                ("跨源聚簇与合成每日简报", lambda _: briefing.build_due()),
                ("整理本机资料", lambda _: materials.process_pending()),
                ("刷新问题探针", lambda _: questions.refresh_due()),
                ("处理送达队列", lambda _: delivery.process_outbox(get_worker_settings(store)["value"]["delivery_background_batch_size"])),
            )
        ]
        try:
            yield
        finally:
            for scheduler in schedulers:
                scheduler.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*schedulers)

    routes: list[BaseRoute] = [
        Route("/api/v1/health", health, methods=["GET"]),
        # /library 的固定入口优先匹配，随后才匹配 /library/{item_id}。
        *knowledge_routes(),
        *workspace_routes(),
        *briefing_routes(),
        *source_routes(),
        *question_routes(),
        *studio_routes(),
        *delivery_routes(),
        *inbox_routes(),
        *settings_routes(),
        *connector_routes(),
        *pack_routes(),
        *storage_routes(),
        *mcp_routes(),
    ]
    frontend = ROOT / "frontend" / "build"
    if (frontend / "index.html").is_file():
        routes.append(Mount("/", StaticFiles(directory=frontend, html=True)))
    else:
        routes.append(Route("/", frontend_unavailable, methods=["GET"]))

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        exception_handlers={WorkspaceError: workspace_error},
    )
    app.add_middleware(LocalWorkspaceAccess)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    return app


app = create_app()
