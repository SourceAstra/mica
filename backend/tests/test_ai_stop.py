"""AI 主动停止机制的回归测试：取消令牌、路由包装、网关检查点、SSE 流、萃取任务状态机与子进程边界。

覆盖的都是真实生产代码路径：模型桩是本地 HTTP 服务，模型网关（settings._invoke_chat /
_invoke_chat_stream / invoke_pool_model / stream_pool_model）原样参与，「停止」在网关检查点生效。
"""

from __future__ import annotations

import concurrent.futures
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from mica.api import Route
from mica.api.reading_reports import _sse_stream
from mica.knowledge.cancellation import (
    OPERATIONS,
    CancelToken,
    OperationCancelled,
    bind_token,
    check_cancelled,
    copy_token_context,
    current_token,
    is_cancelled,
)
from mica.knowledge.deep_intel import DeepIntelService
from mica.knowledge.discovery import DiscoveryService
from mica.knowledge.notebooklm_cli import run_notebooklm
from mica.knowledge.settings import SettingsStore
from mica.knowledge.sources import SourceStore
from mica.knowledge.workspace import WorkspaceStore, _id, _json, _now


# ---------------------------------------------------------------- 本地模型桩


def _make_stub_server(mode: str = "chat") -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    """本地 OpenAI 兼容桩：chat 模式按 state["hold"] 事件放行后返回合法补全；stream 模式逐块推送。"""
    state: dict[str, Any] = {"requests": 0, "chunks": 0, "hold": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass
        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            self.rfile.read(length)
            if self.path.rstrip("/").endswith("/api/show"):
                body = json.dumps({"capabilities": ["completion"]}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            state["requests"] += 1
            if mode == "chat":
                hold = state["hold"]
                if hold is not None:
                    hold.wait(30)
                body = json.dumps({
                    "choices": [{"message": {"content": "[]"}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3},
                }).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            try:
                for i in range(100):
                    state["chunks"] += 1
                    chunk = json.dumps({"choices": [{"delta": {"content": f"c{i}"}}]}).encode()
                    self.wfile.write(b"data: " + chunk + b"\n\n")
                    self.wfile.flush()
                    time.sleep(0.05)
                self.wfile.write(b"data: [DONE]\n\n")
            except (BrokenPipeError, ConnectionResetError):
                pass  # 客户端取消后断开是预期行为

    class _Server(ThreadingHTTPServer):
        # 处理线程必须是 daemon：客户端取消后连接残着，非 daemon 线程会挂住 pytest 退出
        daemon_threads = True

    server = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


@pytest.fixture()
def stub_factory():
    made: list[ThreadingHTTPServer] = []

    def factory(mode: str = "chat") -> SimpleNamespace:
        server, state = _make_stub_server(mode)
        made.append(server)
        return SimpleNamespace(
            base_url=f"http://127.0.0.1:{server.server_address[1]}", state=state,
        )

    yield factory
    for server in made:
        server.shutdown()
        server.server_close()          # 释放监听 socket，失败路径也不泄漏端口


# ---------------------------------------------------------------- 公共夹具


def _make_env(tmp_path: Path) -> SimpleNamespace:
    store = WorkspaceStore(tmp_path)
    store.open()
    settings = SettingsStore(store, profile_provider=lambda: None)
    settings.open()
    SourceStore(store, settings=settings).open()  # 建 feed_sources / feed_candidates 表
    return SimpleNamespace(workspace=store, settings=settings)


def _install_pool_model(env: SimpleNamespace, base_url: str, uid: str = "stub") -> None:
    """把桩模型装进真实模型池（ollama 协议免 Key，api_key_configured 恒真）。"""
    pool = {
        "models": [{
            "uid": uid, "model_id": "stub", "label": "stub", "base_url": base_url,
            "protocol": "ollama", "enabled": True, "timeout_seconds": 25, "max_output_tokens": 256,
        }],
        "active_model_uid": uid,
    }
    with env.workspace.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES ('model_pool',?,?,?)",
            (_json(pool), _id(), _now()),
        )


def _seed_candidates(env: SimpleNamespace, *, count: int) -> None:
    """标题互异（送模前去重 jaccard < 0.78），停止前的规则阶段不会碰巧写库。"""
    adjectives = ["photonic", "ferromagnetic", "topological", "cryogenic",
                  "memristive", "plasmonic", "acoustic", "piezoelectric"]
    with env.workspace.connection(write=True) as db:
        db.execute(
            """INSERT INTO feed_sources(id,revision_id,title,url,domain,status,interval_hours,adapter)
               VALUES('s1','r1','Stub Source','https://example.com/feed','ai','active',24,'rss')"""
        )
        for i in range(count):
            word = adjectives[i % len(adjectives)]
            db.execute(
                """INSERT INTO feed_candidates(id,source_id,title,url,published_at,seen_at,excerpt,excerpt_kind,material_revision)
                   VALUES(?,?,?,?,?,?,?,?,0)""",
                (f"c{i}", "s1", f"study {i} of {word} interconnects", f"https://example.com/p/{i}",
                 "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
                 f"the {word} device report {i} measures error rate, latency and thermal headroom", "rss"),
            )


class _NoSources:
    def list(self) -> list[dict[str, Any]]: return []

    def run_startups(self, *, limit: int = 4) -> None: return None

    def run_due(self, *, limit: int = 4, daily_slot: Any = None) -> int: return 0

    def collect(self, source_id: str) -> dict[str, Any]: return {}


def _make_service(env: SimpleNamespace) -> tuple[DiscoveryService, dict[str, int]]:
    svc = DiscoveryService(env.workspace, _NoSources(), env.settings)
    svc.open()
    hooks = {"n": 0}
    svc.add_screen_hook(lambda _synthesize: hooks.__setitem__("n", hooks["n"] + 1))
    return svc, hooks


def _job(svc: DiscoveryService) -> dict[str, Any]:
    """screening 状态的空值安全视图：任务行落库前（或无记录时）screening 为 None。"""
    return svc.screening_status()["screening"] or {}


def _spawn_process(svc: DiscoveryService, outcome: dict[str, Any], key: str, release: threading.Event) -> threading.Thread:
    """后台跑 process_now；finally 里必定放行桩的 hold——断言中途失败也能让线程退出，不挂死 pytest。"""
    def run() -> None:
        try:
            outcome[key] = svc.process_now(request_model=True)
        finally:
            release.set()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def _wait_until(predicate, *, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met within timeout")


# ---------------------------------------------------------------- 路由包装：令牌生命周期


def test_route_token_lifecycle_and_cleanup():
    seen: dict[str, Any] = {}

    async def with_op(request: Request) -> JSONResponse:
        def work() -> dict[str, Any]:
            seen["token"] = current_token() is not None
            return {"ok": True}

        return JSONResponse(await run_in_threadpool(work))

    async def plain(request: Request) -> JSONResponse:
        seen["plain_token"] = current_token() is not None
        return JSONResponse({"ok": True})

    app = Starlette(routes=[
        Route("/work", with_op, methods=["POST"]),
        Route("/plain", plain, methods=["POST"]),
    ])
    client = TestClient(app)

    r = client.post("/work", headers={"X-Mica-Operation": "op-1"})
    assert r.status_code == 200
    assert seen["token"] is True                      # 令牌随上下文进入线程池工作线程
    assert OPERATIONS._operations == {}               # 请求结束即注销，注册表不残留

    client.post("/plain")
    assert seen["plain_token"] is False               # 不带请求头就没有令牌（行为与旧版一致）

    client.post("/work", headers={"X-Mica-Operation": "op-2"})
    assert OPERATIONS.cancel("op-2") is False         # 晚到的取消：令牌已注销，返回 False


def test_route_cancel_midflight_returns_499():
    gate = threading.Event()
    started = threading.Event()

    async def endpoint(request: Request) -> JSONResponse:
        def work() -> dict[str, Any]:
            try:
                started.set()
                assert gate.wait(10)                    # 模拟在途模型调用
                check_cancelled()                      # 网关「调用返回后作废」检查点
            except Exception:
                # 业务代码常见的兜底分支：OperationCancelled 继承 BaseException，吞不掉
                pass
            return {"ok": True}

        return JSONResponse(await run_in_threadpool(work))

    app = Starlette(routes=[Route("/work", endpoint, methods=["POST"])])
    client = TestClient(app)
    def cancel_inflight():
        assert started.wait(10)
        assert OPERATIONS.cancel("mid")
        gate.set()

    threading.Timer(0, cancel_inflight).start()
    r = client.post("/work", headers={"X-Mica-Operation": "mid"})
    assert r.status_code == 499
    assert r.json()["cancelled"] is True
    assert OPERATIONS._operations == {}


def test_registry_purges_stale_entries():
    OPERATIONS.begin("stale-op")
    with OPERATIONS._lock:
        token, t0 = OPERATIONS._operations["stale-op"]
        OPERATIONS._operations["stale-op"] = (token, t0 - 25 * 3600)
    OPERATIONS.begin("fresh-op")                      # begin 触发过期清理
    assert "stale-op" not in OPERATIONS._operations
    OPERATIONS.finish("fresh-op")


def test_copy_token_context_isolation():
    token = CancelToken()
    with bind_token(token):
        with concurrent.futures.ThreadPoolExecutor(2) as ex:
            # 同一 Context 不能被两个线程同时进入：每个任务各复制一份，取消状态都能看到
            futures = [ex.submit(copy_token_context().run, is_cancelled) for _ in range(2)]
            assert all(f.result(5) is False for f in futures)
    token.cancel()
    with bind_token(token):
        with concurrent.futures.ThreadPoolExecutor(1) as ex:
            assert ex.submit(copy_token_context().run, is_cancelled).result(5) is True


# ---------------------------------------------------------------- SSE 流式：令牌传递与及时终止


def _drive_sse_and_cancel(app: Starlette, operation: str) -> dict[str, Any]:
    """裸 ASGI 驱动 SSE 并在首个分块后取消。

    TestClient 的传输会把整个响应缓冲完才交给断言，注册表条目那时已注销，
    「流中取消」这个瞬间只有裸 ASGI 才测得到。
    """
    import asyncio

    outcome: dict[str, Any] = {"cancelled": False, "chunks": 0, "status": None, "finish_s": None}

    async def main() -> None:
        queue: asyncio.Queue[bytes] = asyncio.Queue()
        status: dict[str, Any] = {}

        async def receive() -> dict[str, Any]:
            await asyncio.Event().wait()              # 客户端保持连接，不主动断开
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            elif message["type"] == "http.response.body":
                await queue.put(message.get("body", b""))

        async def run_app() -> None:
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "POST", "scheme": "http", "path": "/stream",
                "raw_path": b"/stream", "query_string": b"", "root_path": "",
                "headers": [(b"content-type", b"application/json"),
                            (b"x-mica-operation", operation.encode())],
                "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 80),
            }
            await app(scope, receive, send)

        task = asyncio.create_task(run_app())
        await asyncio.wait_for(queue.get(), 5)         # 首个分块已送达
        outcome["cancelled"] = OPERATIONS.cancel(operation)
        t0 = time.monotonic()
        await asyncio.wait_for(task, 5)                # 取消后响应应很快自然结束（不靠断连）
        outcome["finish_s"] = time.monotonic() - t0
        outcome["status"] = status.get("code")
        outcome["chunks"] = queue.qsize() + 1

    asyncio.run(asyncio.wait_for(main(), 20))
    return outcome


def test_sse_stream_cancel_stops_promptly():
    produced = {"n": 0, "closed": False}

    def stream():
        try:
            for i in range(200):
                check_cancelled()                     # 与真实 _invoke_chat_stream 的逐块检查一致
                produced["n"] += 1
                yield {"type": "delta", "text": f"c{i}"}
                time.sleep(0.02)
        finally:
            produced["closed"] = True

    async def handler(request: Request) -> JSONResponse:
        assert current_token() is not None
        return _sse_stream(stream)                    # type: ignore[arg-type]

    app = Starlette(routes=[Route("/stream", handler, methods=["POST"])])
    result = _drive_sse_and_cancel(app, "sse-1")
    assert result["cancelled"] is True                # 流式期间令牌仍在注册表（响应体结束才注销）
    assert result["status"] == 200
    assert result["finish_s"] < 2                     # 及时终止，不等满 200 块（约 4 秒）
    assert produced["closed"] is True
    assert produced["n"] < 200                        # 取消后不再跑完全部 200 块
    time.sleep(0.2)
    assert OPERATIONS._operations == {}               # 流式专用生命周期：响应体结束即注销


def test_sse_stream_natural_completion_releases():
    def stream():
        for i in range(3):
            yield {"type": "delta", "text": str(i)}
        yield {"type": "done", "markdown": "x"}

    async def handler(request: Request) -> JSONResponse:
        return _sse_stream(stream)                    # type: ignore[arg-type]

    client = TestClient(Starlette(routes=[Route("/s", handler, methods=["POST"])]))
    r = client.post("/s", headers={"X-Mica-Operation": "sse-2"})
    assert r.status_code == 200
    assert "done" in r.text
    assert OPERATIONS._operations == {}


# ---------------------------------------------------------------- 模型网关：调用前后 / 流中检查点


def test_gateway_cancelled_before_call_skips_http(tmp_path, stub_factory):
    stub = stub_factory()
    env = _make_env(tmp_path)
    _install_pool_model(env, stub.base_url)
    token = CancelToken()
    token.cancel()

    with bind_token(token), pytest.raises(OperationCancelled):
        env.settings._invoke_chat(
            base_url=stub.base_url, protocol="ollama", model_id="m", api_key="",
            system="s", messages=[{"role": "user", "content": "x"}], usage_app="test",
        )
    with bind_token(token), pytest.raises(OperationCancelled):
        list(env.settings._invoke_chat_stream(
            base_url=stub.base_url, protocol="ollama", model_id="m", api_key="",
            system="s", messages=[{"role": "user", "content": "x"}], usage_app="test",
        ))
    assert stub.state["requests"] == 0                # 一次 HTTP 都没发


def test_invoke_pool_model_cancel_skips_budget(tmp_path, stub_factory):
    stub = stub_factory()
    env = _make_env(tmp_path)
    _install_pool_model(env, stub.base_url)
    before = env.settings.budget_summary()
    token = CancelToken()
    token.cancel()
    with bind_token(token), pytest.raises(OperationCancelled):
        env.settings.invoke_pool_model(
            app="reading", system="s", messages=[{"role": "user", "content": "x"}],
        )
    assert env.settings.budget_summary() == before    # 取消发生在计费之前，不烧请求额度


def test_gateway_discards_inflight_result(tmp_path, stub_factory):
    """停止后返回的补全必须作废：不返回给业务、但已发生的调用照常记账。"""
    hold = threading.Event()
    stub = stub_factory()
    stub.state["hold"] = hold
    env = _make_env(tmp_path)
    _install_pool_model(env, stub.base_url)
    token = CancelToken()
    result: dict[str, Any] = {}

    def call() -> None:
        with bind_token(token):
            try:
                result["reply"] = env.settings.invoke_pool_model(
                    app="reading", system="s", messages=[{"role": "user", "content": "hi"}],
                )
            except BaseException as exc:
                result["error"] = type(exc).__name__

    t = threading.Thread(target=call, daemon=True)
    t.start()
    _wait_until(lambda: stub.state["requests"] >= 1)
    time.sleep(0.2)
    token.cancel()
    hold.set()                                        # 桩此时才把补全返回给网关
    t.join(30)
    assert result.get("error") == "OperationCancelled"
    assert "reply" not in result                      # 在途结果作废
    with env.workspace.connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "model_token_usage_daily" in tables:
            used = db.execute("SELECT COALESCE(SUM(output_tokens),0) FROM model_token_usage_daily").fetchone()[0]
            assert used >= 1                          # 用量照常记账，不免单


def test_gateway_stream_cancel_midstream(tmp_path, stub_factory):
    stub = stub_factory(mode="stream")
    env = _make_env(tmp_path)
    _install_pool_model(env, stub.base_url)
    token = CancelToken()
    chunks: list[str] = []

    def consume() -> None:
        with bind_token(token):
            try:
                for ev in env.settings.stream_pool_model(
                    app="reading", system="s", messages=[{"role": "user", "content": "hi"}],
                ):
                    if ev["type"] == "delta":
                        chunks.append(ev["text"])
            except BaseException as exc:
                chunks.append(f"__{type(exc).__name__}")

    t = threading.Thread(target=consume, daemon=True)
    t.start()
    _wait_until(lambda: len([c for c in chunks if not c.startswith("__")]) >= 3)
    time.sleep(0.1)
    token.cancel()
    t.join(30)
    assert chunks[-1] == "__OperationCancelled"
    received = [c for c in chunks if not c.startswith("__")]
    assert 3 <= len(received) < 50                    # 流被及时关闭，远少于 100 块


# ---------------------------------------------------------------- 萃取任务：停止状态机


def test_discovery_stop_full_state_machine(tmp_path, stub_factory):
    """手动任务（线程内无请求令牌，等价定时任务）与手动停止的完整状态机。"""
    stub = stub_factory()
    env = _make_env(tmp_path)
    _install_pool_model(env, stub.base_url)
    _seed_candidates(env, count=8)
    svc, hooks = _make_service(env)

    outcome: dict[str, Any] = {}
    hold = threading.Event()
    stub.state["hold"] = hold                         # 先挂好 hold 再启动：模型调用会卡在途中直到放行
    t = _spawn_process(svc, outcome, "res", hold)
    _wait_until(lambda: _job(svc).get("running") is True)   # 落库前 screening 为 None，须容空
    _wait_until(lambda: stub.state["requests"] >= 1)  # 第一批已打到模型并卡在途中

    stopped = svc.stop_screening()
    job = stopped["screening"]
    assert job is not None                            # 已等到 running，任务行必然存在
    assert stopped["stopped"] is True
    assert job["running"] is False                    # 状态接口立即显示已停止
    assert job["error"] == "cancelled"
    assert job["result"]["cancelled"] is True
    assert job["result"]["interrupted"] is True
    assert job["result"]["has_more"] is True          # 允许立即「继续萃取」
    assert job["retry_at"] is None                    # 不安排自动续跑
    assert job["attempts"] == 0

    hold.set()                                        # 放行在途调用，网关应作废其结果
    t.join(30)
    assert not t.is_alive()
    final = _job(svc)
    assert final.get("error") == "cancelled" and final.get("finished_at")
    with env.workspace.connection() as db:
        total = db.execute("SELECT COUNT(*) FROM discovery_screenings").fetchone()[0]
        selected = db.execute("SELECT COUNT(*) FROM discovery_screenings WHERE decision='selected'").fetchone()[0]
    assert total == 0 and selected == 0               # 在途批次一条都不落库
    assert hooks["n"] == 0                            # 中断不触发简报重建

    # 停止后立刻「继续萃取」可用，再停一次仍干净收场
    hold2 = threading.Event()
    stub.state["hold"] = hold2
    t2 = _spawn_process(svc, outcome, "res2", hold2)
    _wait_until(lambda: _job(svc).get("running") is True)
    assert svc.stop_screening()["stopped"] is True
    hold2.set()
    t2.join(30)
    assert _job(svc).get("error") == "cancelled"
    assert svc._running == {}                         # 运行表清空，不泄漏
    # 空闲时停止是无害 no-op
    assert svc.stop_screening()["stopped"] is False


def test_discovery_cancel_race_before_job_row(tmp_path, stub_factory):
    """「刚点开始就点停止」的竞态：停止指令先于任务落库到达，一次模型调用都不发生。"""
    stub = stub_factory()
    env = _make_env(tmp_path)
    _install_pool_model(env, stub.base_url)
    _seed_candidates(env, count=4)
    svc, _hooks = _make_service(env)

    token = CancelToken()
    outcome: dict[str, Any] = {}

    def run() -> None:
        with bind_token(token):
            token.cancel()
            outcome["res"] = svc.process_now(request_model=True)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(30)
    assert stub.state["requests"] == 0
    job = _job(svc)
    assert job.get("error") == "cancelled"
    assert job.get("finished_at")
    with env.workspace.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM discovery_screenings").fetchone()[0] == 0


# ---------------------------------------------------------------- 其它边界


def test_deep_intel_hunt_cancelled_at_entry(tmp_path):
    """重点专题深挖在进入每个专题前检查取消（连续调用可随时中断）。"""
    store = WorkspaceStore(tmp_path)
    store.open()
    settings = SettingsStore(store, profile_provider=lambda: None)
    settings.open()
    svc = DeepIntelService(store, settings, None, None)   # 取消检查在最前，不会触碰后续依赖
    token = CancelToken()
    token.cancel()
    with bind_token(token), pytest.raises(OperationCancelled):
        svc.hunt(target_type="branch", target_id="x")


def test_run_notebooklm_cancel_kills_process():
    t0 = time.monotonic()
    with pytest.raises(OperationCancelled):
        run_notebooklm("sleep", ["30"], timeout=60, cancelled=lambda: True)
    assert time.monotonic() - t0 < 10                 # 子进程被立即结束，不等 30s


def test_run_notebooklm_normal_path_untouched():
    proc = run_notebooklm("echo", ["ok"], timeout=10)
    assert proc.returncode == 0
    assert proc.stdout.strip() == "ok"


def test_operations_route_registered():
    """真实应用的注册表：取消路由与萃取停止路由必须存在（静态检查，不启动 lifespan）。"""
    import mica.main as mica_main

    paths: set[str] = set()

    def walk(routes) -> None:
        for r in routes:
            path = getattr(r, "path", None)
            if path:
                paths.add(path)
            inner = getattr(r, "routes", None)
            if inner:
                walk(inner)

    walk(mica_main.app.routes)
    assert "/api/v1/operations/{operation_id}/cancel" in paths
    assert "/api/v1/discovery/stop" in paths
