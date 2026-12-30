"""本地工作区入口：全量 Store 初始化、事件联动、轻量调度与路由挂载。"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Mount
from starlette.staticfiles import StaticFiles

from mica import __version__
from mica.api import Route, cancel_operation
from mica.api.briefing import briefing_routes
from mica.api.sleep_tuning import sleep_tuning_routes
from mica.api.connectors import connector_routes
from mica.api.delivery import delivery_routes
from mica.api.inbox import inbox_routes
from mica.api.knowledge import knowledge_routes
from mica.api.mcp import mcp_routes
from mica.api.packs import pack_routes
from mica.api.questions import question_routes
from mica.api.search import search_routes
from mica.api.skills import skill_routes
from mica.api.settings import settings_routes
from mica.api.sources import source_routes
from mica.api.storage import storage_routes
from mica.api.studio import studio_routes
from mica.api.workspace import WORKSPACE_API, workspace_routes
from mica.channels import ChannelHub, channel_routes
from mica.knowledge.briefing import BriefingService
from mica.knowledge.chat import ResearchChatService
from mica.knowledge.connectors import ConnectorStore
from mica.knowledge.deep_intel import DeepIntelService
from mica.knowledge.topic_research import TopicResearchService
from mica.knowledge.delivery import DeliveryStore
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.gate import VerificationGate
from mica.knowledge.inbox import InboxService
from mica.knowledge.material_briefs import MaterialBriefStore
from mica.packs.store import PackStore
from mica.knowledge.profile import ProfileStore
from mica.knowledge.questions import QuestionStore
from mica.knowledge.reader import DocumentReaderService
from mica.knowledge.reading_reports import ReadingReports
from mica.knowledge.reading_sources import ReadingSources
from mica.knowledge import runlog, web_capture
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sleep_review import SleepReview
from mica.knowledge.sleep_tuning import SleepTuningService
from mica.knowledge.sources import DomainBranchStore, SourceStore
from mica.knowledge.storage import StorageService
from mica.knowledge.studio import StudioStore
from mica.knowledge.studio_worker import run_one
from mica.knowledge.studio_pipeline import report as pipeline_report
from mica.knowledge.taste import TasteModelService
from mica.knowledge.usage import UsageStore
from mica.knowledge.worker_settings import DEFAULT as DEFAULT_WORKER_SETTINGS, get_settings as get_worker_settings
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.mcp_server import MicaMCPService

ROOT = Path(__file__).resolve().parents[2]
LOGGER = logging.getLogger(__name__)
_LOOPBACK_IPS = frozenset({"127.0.0.1", "::1"})
_LOOPBACK_HOSTS = _LOOPBACK_IPS | {"localhost"}
_PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip")
_TOKEN_ENDPOINTS = (f"{WORKSPACE_API}/delivery/rss/", f"{WORKSPACE_API}/f/")


def _resolve_roots() -> tuple[Path, Path]:
    is_frozen = bool(getattr(sys, "frozen", False))
    frozen_root = Path(getattr(sys, "_MEIPASS", ROOT))
    exe_dir = Path(sys.executable).resolve().parent if is_frozen else ROOT
    data_env = os.environ.get("MICA_DATA_DIR", "").strip()
    frontend_env = os.environ.get("MICA_FRONTEND_DIR", "").strip()
    data_root = Path(data_env).expanduser().resolve() if data_env else (exe_dir / ".data")
    frontend_dir = (
        Path(frontend_env).expanduser().resolve()
        if frontend_env
        else ((frozen_root if is_frozen else ROOT) / "frontend" / "build")
    )
    return data_root, frontend_dir


def _local_request_error(request: Request) -> tuple[int, str] | None:
    raw_host = request.headers.get("host", "")
    host = raw_host.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        host = host[1:end] if end != -1 else ""
    else:
        host = host.partition(":")[0]
    if host not in _LOOPBACK_HOSTS:
        return 400, "Invalid host header"
    if any(header in request.headers for header in _PROXY_HEADERS):
        return 403, "此工作区禁止代理转发请求"
    if request.client is None or request.client.host not in _LOOPBACK_IPS:
        return 403, "此工作区只允许本机访问"

    if request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if (origin is not None and origin not in (f"http://{raw_host}", f"https://{raw_host}")) or (
            request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return 403, "此请求需要来自当前工作区"
    return None


class LocalWorkspaceAccess(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        path = request.url.path
        if not path.startswith("/api/") or request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return await self._respond(request, call_next)
        fields = {"method": request.method, "path": "token_endpoint" if path.startswith(_TOKEN_ENDPOINTS) else path}
        started = time.monotonic()
        runlog.log("API", "request", "started", **fields)
        try:
            response = await self._respond(request, call_next)
        except BaseException as exc:
            runlog.log("API", "request", "failed", **fields, error=type(exc).__name__)
            raise
        runlog.log("API", "request", "responded", **fields, status_code=response.status_code,
                   dur=f"{time.monotonic() - started:.2f}s")
        return response

    async def _respond(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        blocked = _local_request_error(request)
        if blocked is not None:
            status_code, error = blocked
            return JSONResponse({"ok": False, "error": error}, status_code=status_code)

        path = request.url.path
        is_api = path.startswith("/api/")

        if path.startswith(f"{WORKSPACE_API}/") and path != f"{WORKSPACE_API}/health":
            setup = f"{WORKSPACE_API}/onboarding"
            is_setup = path == setup or path.startswith(f"{setup}/")
            is_import = (
                path == f"{WORKSPACE_API}/library/import" and request.method == "POST"
            )
            is_token_endpoint = path.startswith(_TOKEN_ENDPOINTS)
            # 停止 AI 操作的取消指令：首次配置向导里也会发起 AI 调用，画像启用前必须能停止。
            is_operation_control = path.startswith(f"{WORKSPACE_API}/operations/")
            is_bootstrap_config = (
                path.startswith(f"{WORKSPACE_API}/models/")
                or path.startswith(f"{WORKSPACE_API}/search/tavily/")
                or path.startswith(f"{WORKSPACE_API}/settings/prompts")
                or path == f"{WORKSPACE_API}/settings/output-language"
                or path.startswith(f"{WORKSPACE_API}/catalog/")
                or (path == f"{WORKSPACE_API}/sources/probe" and request.method == "POST")
                or path
                in (
                    f"{WORKSPACE_API}/settings/model",
                    f"{WORKSPACE_API}/settings/search",
                    f"{WORKSPACE_API}/autonomy",
                )
            )
            if (not is_setup and not is_import and not is_token_endpoint
                    and not is_operation_control and not is_bootstrap_config):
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
        # SAMEORIGIN：允许本应用页面内嵌 iframe（智库 PDF 内联预览、伴读附件预览）；
        # 跨站 framing 依然被浏览器拒绝。
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if is_api and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        # 前端入口 HTML 不许强缓存：index.html 引用的是带内容 hash 的 JS/CSS，
        # 浏览器若启发式缓存了旧 HTML，部署后刷新仍会加载旧 bundle。资源本身带 hash 可长缓存。
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
        # 带内容 hash 的前端资源（/assets/index-xxxx.js|css）内容变更即改名，可放心长缓存
        path = request.url.path
        if path.startswith("/assets/") and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


async def health(_request: Request) -> JSONResponse:
    return JSONResponse(
        {"ok": True, "app": "mica", "version": __version__, "access": "local_only"}
    )


def _boot_banner(app: Starlette, data_root: Path) -> None:
    """启动横幅：把版本、数据库、模型池与应用路由状态写进运行日志。"""
    try:
        pool = app.state.settings.get_model_pool()
        models = [m for m in pool.get("models", []) if m.get("enabled")]
        apps = pool.get("apps") or {}
        cfgs = pool.get("app_configs") or {}
        routes = ", ".join(
            f"{name}={len(uids)}模型" + (f"/w{cfgs.get(name, {}).get('workers')}并发" if cfgs.get(name, {}).get("workers", 1) > 1 else "")
            for name, uids in apps.items() if uids
        ) or "全部跟随全局默认模型"
        runlog.log("BOOT", "mica", "up", version=__version__,
                   db=str(data_root / "runtime.sqlite"),
                   models=len(models),
                   active=next((m["uid"] for m in models if m["uid"] == pool.get("active_model_uid")), models[0]["uid"] if models else "-"),
                   routes=routes)
    except Exception as exc:  # 启动横幅失败不影响服务
        runlog.log("BOOT", "mica", "up", version=__version__, banner_error=f"{type(exc).__name__}: {exc}"[:120])


async def workspace_error(_request: Request, error: WorkspaceError) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": str(error), **({"code": error.code} if error.code else {}),
         **({"details": error.details} if error.details else {})},
        status_code=error.status,
    )


async def frontend_unavailable(_request: Request) -> PlainTextResponse:
    return PlainTextResponse(
        "前端资源尚未准备。可运行 ./deploy.sh 或使用 frontend 的 dev 入口。",
        status_code=503,
    )


async def _scheduler_loop(
    profiles: ProfileStore, name: str, tick: Callable[[dict[str, Any]], object],
    workspace: WorkspaceStore, get_wake_event: Callable[[], asyncio.Event | None] | None = None,
) -> None:
    loop = asyncio.get_running_loop()
    last_tick = loop.time()
    interval_seconds = DEFAULT_WORKER_SETTINGS["scheduler_interval_seconds"]
    while True:
        wake = get_wake_event() if get_wake_event is not None else None
        try:
            config = await run_in_threadpool(get_worker_settings, workspace)
            interval_seconds = config["value"]["scheduler_interval_seconds"]
            remaining = max(0, interval_seconds - (loop.time() - last_tick))
            if remaining:
                if wake is not None:
                    try:
                        await asyncio.wait_for(wake.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(remaining)
            # 先 clear() 再执行 tick：避免筛选运行期间新采集到达的 set() 被结束后的 clear() 吞掉。
            if wake is not None:
                wake.clear()
            active = await run_in_threadpool(profiles.current)
            if active is not None:
                await run_in_threadpool(tick, active["profile"])
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("后台任务 %s 执行失败", name)
            last_tick = loop.time()
            await asyncio.sleep(interval_seconds)
            continue
        last_tick = loop.time()


def create_app() -> Starlette:
    data_root, frontend_dir = _resolve_roots()
    if data_root.is_symlink():
        raise RuntimeError("工作区数据目录必须是独立目录")

    @asynccontextmanager
    async def lifespan(app: Starlette):
        web_capture.PROFILE_DIR = data_root / ".mica-browser"  # 内嵌浏览器的独立 profile：保留登录态，不进备份
        store = WorkspaceStore(data_root)
        await run_in_threadpool(store.open)
        materials = MaterialBriefStore(store)
        profiles = ProfileStore(store.connection)
        await run_in_threadpool(profiles.open)
        gate = VerificationGate(store)
        await run_in_threadpool(gate.open)
        usage = UsageStore(store)
        await run_in_threadpool(usage.open)
        settings = SettingsStore(store, profile_provider=profiles.current)
        await run_in_threadpool(settings.open)
        knowledge = KnowledgeStore(store, gate)
        await run_in_threadpool(knowledge.open)
        sources = SourceStore(store, settings=settings)
        await run_in_threadpool(sources.open)
        reading_sources = ReadingSources(store)
        await run_in_threadpool(reading_sources.open)
        reading_reports = ReadingReports(store, settings)
        await run_in_threadpool(reading_reports.open)
        questions = QuestionStore(store, knowledge)
        await run_in_threadpool(questions.open)
        taste = TasteModelService(store, profiles, usage, questions, settings)
        await run_in_threadpool(taste.open)
        sleep_review = SleepReview(store, usage, settings, sources, reading_sources, taste=taste)
        sleep_tuning = SleepTuningService(
            store, settings, sources, profile_provider=profiles.current,
            direction_query_updater=profiles.update_direction_query, taste_provider=taste.screening_context,
            protected_terms_provider=taste._protected_concepts,
        )
        discovery = DiscoveryService(
            store, sources, settings, taste_provider=taste.screening_context, sleep_review=sleep_review,
            sleep_tuning=sleep_tuning, profile_provider=profiles.current,
        )
        await run_in_threadpool(discovery.open)
        branches = DomainBranchStore(store)
        await run_in_threadpool(branches.open)
        delivery = DeliveryStore(store, settings, usage, rate_article=taste.rate_article)
        await run_in_threadpool(delivery.open)
        studio = StudioStore(store, gate, usage, settings=settings, on_usage_event=taste.apply_usage_event)
        await run_in_threadpool(studio.open)
        inbox = InboxService(store)
        await run_in_threadpool(inbox.open)
        briefing = BriefingService(
            store, discovery, taste, usage, questions, knowledge, sources, inbox, reading_sources, settings
        )
        await run_in_threadpool(briefing.open)
        deep_intel = DeepIntelService(store, settings, sources, knowledge)
        await run_in_threadpool(deep_intel.open)
        topic_research = TopicResearchService(store, branches, deep_intel, settings)
        await run_in_threadpool(topic_research.open)
        reader = DocumentReaderService(store, knowledge, settings, taste_context=taste.public_prompt_context)
        await run_in_threadpool(reader.open)
        from mica.search.manager import get_plugin_manager

        search_manager = get_plugin_manager(store)
        search_runtime = await run_in_threadpool(search_manager.ensure_runtime)
        from mica.core.events import EventBus

        events = EventBus()
        from mica.skills import SkillRegistry

        skills = SkillRegistry(data_root)
        chat = ResearchChatService(
            store, knowledge, settings, usage=usage, retrieval_getter=lambda: app.state.search.pipeline
        )
        await run_in_threadpool(chat.open)
        connectors = ConnectorStore(store, knowledge)
        await run_in_threadpool(connectors.open)
        packs = PackStore(store, sources, branches)
        storage = StorageService(store)
        await run_in_threadpool(storage.open)
        mcp = MicaMCPService(store, knowledge, usage, skills=skills)

        # 绑定跨支柱事件联动（统一经 EventBus 广播，单订阅者异常隔离，互不阻断核心提交）
        events.subscribe("discovery.screened", lambda p: briefing.build_due(force=True, synthesize=bool(p.get("synthesize"))))
        events.subscribe("sleep.applied", lambda _p: briefing.build_due(force=True, synthesize=False))
        events.subscribe("knowledge.published", lambda p: studio.detect_impact_from_delta(p["event"]))
        events.subscribe("knowledge.published", lambda p: delivery.on_knowledge_published(p["event"]))
        events.subscribe("knowledge.published", lambda _p: questions.refresh_due())
        events.subscribe("item.withdrawn", lambda p: studio.detect_impact_from_withdrawal(p["event"]))
        events.subscribe("question.satisfied", lambda p: delivery.on_question_satisfied(p["event"]))
        events.subscribe("studio.impact_detected", lambda p: delivery.on_impact_detected(p["event"]))

        discovery.add_screen_hook(lambda synthesize: events.emit("discovery.screened", {"synthesize": synthesize}))
        sleep_tuning.on_applied = lambda: events.emit("sleep.applied")
        knowledge.add_publish_hook(lambda event: events.emit("knowledge.published", {"event": event}))
        store.add_withdraw_hook(lambda event: events.emit("item.withdrawn", {"event": event}))
        questions.add_satisfied_hook(lambda event: events.emit("question.satisfied", {"event": event}))
        studio.add_impact_hook(lambda event: events.emit("studio.impact_detected", {"event": event}))

        app.state.events = events
        app.state.skills = skills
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
        app.state.sleep_tuning = sleep_tuning
        app.state.branches = branches
        app.state.questions = questions
        app.state.delivery = delivery
        app.state.studio = studio
        app.state.inbox = inbox
        app.state.briefing = briefing
        app.state.deep_intel = deep_intel
        app.state.topic_research = topic_research
        app.state.reader = reader
        app.state.reading_sources = reading_sources
        app.state.reading_reports = reading_reports
        app.state.search = search_runtime
        app.state.search_manager = search_manager
        app.state.chat = chat
        app.state.connectors = connectors
        app.state.packs = packs
        app.state.storage = storage
        app.state.mcp = mcp
        app.state.upload_slot = asyncio.Semaphore(1)

        channel_hub = ChannelHub(app.state)
        await run_in_threadpool(channel_hub.open)
        app.state.channel_hub = channel_hub
        channel_hub.start()

        loop = asyncio.get_running_loop()
        screen_wake = asyncio.Event()
        discovery.set_screen_wake(lambda: loop.call_soon_threadsafe(screen_wake.set))
        schedulers = [
            asyncio.create_task(_scheduler_loop(profiles, name, tick, store, wake_getter))
            for name, tick, wake_getter in (
                ("主动采集", lambda _: discovery.collect_due(), None),
                ("AI筛选与提炼", lambda _: discovery.screen_due(), lambda: screen_wake),
                ("每日睡梦", lambda _: discovery.sleep_due(), None),
                ("跨源聚簇与合成每日简报", lambda _: briefing.build_due(), None),
                ("网页封面", lambda _: reading_sources.backfill_web_covers(), None),
                ("整理本机资料", lambda _: materials.process_pending(), None),
                ("检索索引维护", lambda _: app.state.search.coordinator.drain_relation_queue(), None),
                ("刷新问题追踪", lambda _: questions.refresh_due(), None),
                ("处理送达队列", lambda _: delivery.process_outbox(get_worker_settings(store)["value"]["delivery_background_batch_size"]), None),
                ("工坊本地写稿", lambda _: run_one(app.state), None),
                ("工坊公开选题", lambda profile: pipeline_report(studio, profile, "tick"), None),
                ("手机主动推送", lambda _: channel_hub.run_push_tick(), None),
            )
        ]
        try:
            _boot_banner(app, data_root)
            yield
        finally:
            runlog.log("BOOT", "mica", "down", note="服务已停止")
            await run_in_threadpool(web_capture.shutdown)
            await run_in_threadpool(channel_hub.stop)
            for scheduler in schedulers:
                scheduler.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.gather(*schedulers)

    routes: list[BaseRoute] = [
        Route("/api/v1/health", health, methods=["GET"]),
        Route(f"{WORKSPACE_API}/operations/{{operation_id}}/cancel", cancel_operation, methods=["POST"]),
        # /library 的固定入口优先匹配，随后才匹配 /library/{item_id}。
        *knowledge_routes(),
        *workspace_routes(),
        *briefing_routes(),
        *sleep_tuning_routes(),
        *source_routes(),
        *question_routes(),
        *studio_routes(),
        *delivery_routes(),
        *inbox_routes(),
        *search_routes(),
        *skill_routes(),
        *settings_routes(),
        *connector_routes(),
        *pack_routes(),
        *storage_routes(),
        *mcp_routes(),
        *channel_routes(),
    ]
    if (frontend_dir / "index.html").is_file():
        routes.append(Mount("/", StaticFiles(directory=frontend_dir, html=True)))
    else:
        routes.append(Route("/", frontend_unavailable, methods=["GET"]))

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        exception_handlers={WorkspaceError: workspace_error},
    )
    app.add_middleware(LocalWorkspaceAccess)
    return app


app = create_app()
