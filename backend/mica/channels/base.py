"""IM 通道插件公共底座：基类渲染转发、自动绑定白名单、二维码 SVG 工具、事件循环与通用 JSON WebSocket 长连接。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import io
import json
import logging
import threading
import time
from uuid import uuid4
from typing import Any, Callable

import httpx

from mica.ingest.http_client import build_http_client

from mica.channels.cards import (
    CardDoc,
    build_briefing_header_card,
    build_clip_receipt_card,
    build_feed_nav_card,
    build_help_card,
    build_inbox_card,
    build_reading_report_card,
    build_signal_card,
    build_updated_card,
    render_card_markdown,
    render_card_plain_text,
)
from mica.channels.protocol import (
    ActionResult,
    BriefingHeaderView,
    ChannelManifest,
    ChannelRuntime,
    ClipReceiptView,
    FeedNavView,
    HelpView,
    InboundAction,
    InboundMessage,
    InboxItemView,
    QrLoginState,
    ReadingReportView,
    SignalCardView,
)
from mica.knowledge.sources import public_url
from mica.knowledge.workspace import WorkspaceError, max_source_bytes

LOGGER = logging.getLogger(__name__)


# 纯 Python ISO/IEC 18004 二维码（Byte Mode, EC Level M, V1..V20, 最多 528 UTF-8 字节）
# 零外部依赖，确保 Windows/macOS/Linux 未安装 qrcode 包时仍可稳定渲染可扫描的 SVG 二维码。
_QR_VER_M: dict[int, tuple[int, int, int, int, int, int]] = {
    1: (26, 10, 1, 16, 0, 0),
    2: (44, 16, 1, 28, 0, 0),
    3: (70, 26, 1, 44, 0, 0),
    4: (100, 18, 2, 32, 0, 0),
    5: (134, 24, 2, 43, 0, 0),
    6: (172, 16, 4, 27, 0, 0),
    7: (196, 18, 4, 31, 0, 0),
    8: (242, 22, 2, 38, 2, 39),
    9: (292, 22, 3, 36, 2, 37),
    10: (346, 26, 4, 43, 1, 44),
    11: (404, 30, 1, 50, 4, 51),
    12: (466, 22, 6, 36, 2, 37),
    13: (532, 22, 8, 37, 1, 38),
    14: (581, 24, 4, 40, 5, 41),
    15: (655, 24, 5, 41, 5, 42),
    16: (733, 28, 7, 45, 3, 46),
    17: (815, 28, 10, 46, 1, 47),
    18: (901, 26, 9, 43, 4, 44),
    19: (991, 26, 3, 44, 11, 45),
    20: (1085, 26, 3, 41, 13, 42),
}
_QR_ALIGN: dict[int, tuple[int, ...]] = {
    1: (), 2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30),
    6: (6, 34), 7: (6, 22, 38), 8: (6, 24, 42), 9: (6, 26, 46), 10: (6, 28, 50),
    11: (6, 30, 54), 12: (6, 32, 58), 13: (6, 34, 62), 14: (6, 26, 46, 66), 15: (6, 26, 48, 70),
    16: (6, 26, 50, 74), 17: (6, 30, 54, 78), 18: (6, 30, 56, 82), 19: (6, 30, 58, 86), 20: (6, 34, 62, 90),
}
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_gf_x = 1
for _gf_i in range(255):
    _GF_EXP[_gf_i] = _gf_x
    _GF_LOG[_gf_x] = _gf_i
    _gf_x <<= 1
    if _gf_x & 0x100:
        _gf_x ^= 0x11D
for _gf_i in range(255, 512):
    _GF_EXP[_gf_i] = _GF_EXP[_gf_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_encode(data: bytes, n_ec: int) -> bytes:
    gen = [1]
    for i in range(n_ec):
        nxt = [0] * (len(gen) + 1)
        a = _GF_EXP[i]
        for j, g in enumerate(gen):
            nxt[j] ^= g
            nxt[j + 1] ^= _gf_mul(g, a)
        gen = nxt
    rem = [0] * n_ec
    for b in data:
        factor = b ^ rem[0]
        rem = rem[1:] + [0]
        if factor:
            for j in range(n_ec):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return bytes(rem)


def _qr_bch(val: int, poly: int, bits: int) -> int:
    d = val << bits
    while d.bit_length() >= poly.bit_length():
        d ^= poly << (d.bit_length() - poly.bit_length())
    return (val << bits) | d


def _pure_qr_matrix(content: str) -> list[list[bool]]:
    raw = content.encode("utf-8")
    ver = 0
    for v, (_, _, g1b, g1d, g2b, g2d) in _QR_VER_M.items():
        cap = g1b * g1d + g2b * g2d
        if (4 + (8 if v < 10 else 16)) + len(raw) * 8 <= cap * 8:
            ver = v
            break
    if not ver:
        raise ValueError("二维码内容过长（超过 528 字节）")

    _, n_ec, g1b, g1d, g2b, g2d = _QR_VER_M[ver]
    data_cap = g1b * g1d + g2b * g2d
    bits: list[int] = []

    def _push(val: int, width: int) -> None:
        for k in range(width - 1, -1, -1):
            bits.append((val >> k) & 1)

    _push(0b0100, 4)
    _push(len(raw), 8 if ver < 10 else 16)
    for b in raw:
        _push(b, 8)
    _push(0, min(4, data_cap * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    cw = bytearray()
    for i in range(0, len(bits), 8):
        byte_val = 0
        for b in bits[i : i + 8]:
            byte_val = (byte_val << 1) | b
        cw.append(byte_val)
    pad = (0xEC, 0x11)
    pi = 0
    while len(cw) < data_cap:
        cw.append(pad[pi])
        pi ^= 1

    blocks: list[bytes] = []
    ecs: list[bytes] = []
    pos = 0
    for cnt, dlen in ((g1b, g1d), (g2b, g2d)):
        for _ in range(cnt):
            blk = bytes(cw[pos : pos + dlen])
            pos += dlen
            blocks.append(blk)
            ecs.append(_rs_encode(blk, n_ec))

    stream: list[int] = []
    max_d = max(len(b) for b in blocks)
    for i in range(max_d):
        for b in blocks:
            if i < len(b):
                stream.append(b[i])
    for i in range(n_ec):
        for e in ecs:
            stream.append(e[i])

    size = ver * 4 + 17
    mat = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def _set(r: int, c: int, val: bool) -> None:
        mat[r][c] = val
        func[r][c] = True

    def _finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if 0 <= r < size and 0 <= c < size:
                    dark = 0 <= dr <= 6 and 0 <= dc <= 6 and (
                        dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                    _set(r, c, dark)

    _finder(0, 0)
    _finder(0, size - 7)
    _finder(size - 7, 0)
    for i in range(8, size - 8):
        _set(6, i, i % 2 == 0)
        _set(i, 6, i % 2 == 0)
    for r0 in _QR_ALIGN[ver]:
        for c0 in _QR_ALIGN[ver]:
            if (r0 < 9 and c0 < 9) or (r0 < 9 and c0 > size - 10) or (r0 > size - 10 and c0 < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    _set(r0 + dr, c0 + dc, max(abs(dr), abs(dc)) != 1)
    for i in range(9):
        if i != 6:
            func[8][i] = True
            func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        func[size - 1 - i][8] = True
    _set(size - 8, 8, True)
    if ver >= 7:
        vbits = _qr_bch(ver, 0x1F25, 12)
        for i in range(18):
            bit = bool((vbits >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            _set(r, c, bit)
            _set(c, r, bit)

    bit_idx = 0
    total_bits = len(stream) * 8
    up = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for c in (col, col - 1):
                if not func[r][c]:
                    if bit_idx < total_bits:
                        mat[r][c] = bool((stream[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
        up = not up
        col -= 2

    mask_fns = (
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) == 0,
        lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
        lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
    )

    def _apply_mask(m_idx: int) -> list[list[bool]]:
        fn = mask_fns[m_idx]
        g = [row[:] for row in mat]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and fn(r, c):
                    g[r][c] = not g[r][c]
        fmt = _qr_bch(m_idx, 0x537, 10) ^ 0x5412
        for i in range(15):
            bit = bool((fmt >> i) & 1)
            if i < 6:
                g[i][8] = bit
            elif i < 8:
                g[i + 1][8] = bit
            else:
                g[size - 15 + i][8] = bit
            if i < 8:
                g[8][size - 1 - i] = bit
            elif i < 9:
                g[8][15 - i] = bit
            else:
                g[8][14 - i] = bit
        return g

    def _penalty(g: list[list[bool]]) -> int:
        pen = 0
        for line in g + [[g[r][c] for r in range(size)] for c in range(size)]:
            run = 1
            for i in range(1, size):
                if line[i] == line[i - 1]:
                    run += 1
                else:
                    if run >= 5:
                        pen += run - 2
                    run = 1
            if run >= 5:
                pen += run - 2
        for r in range(size - 1):
            for c in range(size - 1):
                v = g[r][c]
                if v == g[r][c + 1] == g[r + 1][c] == g[r + 1][c + 1]:
                    pen += 3
        dark = sum(sum(row) for row in g)
        return pen + abs(dark * 20 - size * size * 10) // (size * size) * 10

    return min((_apply_mask(m) for m in range(8)), key=_penalty)


def _pure_qr_svg_data_url(content: str, *, border: int = 2) -> str:
    mat = _pure_qr_matrix(content)
    n = len(mat)
    vb = n + border * 2
    cmds: list[str] = []
    for r, row in enumerate(mat):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                cmds.append(f"M{start + border} {r + border}h{c - start}v1h-{c - start}z")
            else:
                c += 1
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#fff"/>'
        f'<path fill="#000" d="{"".join(cmds)}"/>'
        f"</svg>"
    )
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("ascii")).decode("ascii")


def qr_svg_data_url(content: str) -> str:
    """将二维码内容编码为内联 SVG Data URL；优先使用 qrcode 包，缺包时自动回退内置纯 Python 编码器。"""
    if not content:
        return ""
    try:
        import qrcode
        import qrcode.image.svg

        img = qrcode.make(content, image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2)
        buf = io.BytesIO()
        img.save(buf)
        return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        pass
    try:
        return _pure_qr_svg_data_url(content)
    except Exception:
        return ""


class QrBootstrapManager:
    """通用扫码一键创建/绑定机器人状态机（供企微 / 钉钉等扫码注册通道共用，避免重复写会话与轮询样板）。"""

    def __init__(
        self,
        *,
        channel_name: str,
        begin_fn: Callable[[], tuple[str, str, float]],
        poll_fn: Callable[[str], tuple[str, dict[str, Any] | str]],
        on_confirmed: Callable[[dict[str, Any]], None],
        wait_message: str,
        confirmed_message: str,
    ) -> None:
        self._channel_name = channel_name
        self._begin_fn = begin_fn
        self._poll_fn = poll_fn
        self._on_confirmed = on_confirmed
        self._wait_message = wait_message
        self._confirmed_message = confirmed_message
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def _prune(self, now: float) -> None:
        expired = [k for k, v in self._sessions.items() if now > v["expires_at"] + 60.0]
        for k in expired:
            self._sessions.pop(k, None)

    def start(self) -> QrLoginState:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
        token, qr_url, ttl = self._begin_fn()
        qr_id = f"qr_{uuid4().hex[:14]}"
        data_url = qr_svg_data_url(qr_url)
        with self._lock:
            self._sessions[qr_id] = {
                "token": token,
                "qr_url": qr_url,
                "qr_data_url": data_url,
                "expires_at": now + max(60.0, float(ttl or 300.0)),
                "confirmed": False,
                "confirming": False,
            }
        return QrLoginState(
            qr_id=qr_id,
            qr_url=qr_url,
            qr_data_url=data_url,
            status="wait",
            message=self._wait_message,
        )

    def poll(self, qr_id: str) -> QrLoginState:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            sess = self._sessions.get(qr_id)
        if sess is None:
            return QrLoginState(qr_id=qr_id, qr_url="", status="expired", message="二维码会话不存在或已过期，请重新生成。")
        with self._lock:
            if sess["confirmed"]:
                return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="confirmed", message=self._confirmed_message)
            if sess["confirming"]:
                return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="wait", message="正在完成机器人凭证保存与上线…")
            if now > sess["expires_at"]:
                return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="expired", message="二维码已过期，请重新生成。")
            token = sess["token"]

        try:
            status, payload = self._poll_fn(token)
        except (httpx.HTTPError, OSError, ValueError):
            return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="wait", message=self._wait_message)

        if status == "confirmed" and isinstance(payload, dict):
            with self._lock:
                if sess["confirmed"]:
                    return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="confirmed", message=self._confirmed_message)
                if sess["confirming"]:
                    return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="wait", message="正在完成机器人凭证保存与上线…")
                sess["confirming"] = True
            try:
                self._on_confirmed(payload)
            except Exception:
                with self._lock:
                    sess["confirming"] = False
                raise
            with self._lock:
                sess["confirmed"] = True
                sess["confirming"] = False
            return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="confirmed", message=self._confirmed_message)
        if status == "expired":
            return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="expired", message=str(payload or "二维码已过期，请重新生成。"))
        if status == "error":
            return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="error", message=str(payload or f"{self._channel_name}扫码授权失败。"))
        return QrLoginState(qr_id=qr_id, qr_url=sess["qr_url"], qr_data_url=sess["qr_data_url"], status="wait", message=str(payload or self._wait_message))


class AsyncLoopRunner:
    """在独立 daemon 线程内托管 asyncio 事件循环（供飞书 / 企微 / 钉钉 WS 长连接共用）。"""

    def __init__(self, thread_name: str) -> None:
        self._thread_name = thread_name
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_requested = False
        self._running = False
        self._before_stop: Callable[[], Any] | None = None
        self._shutdown_task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._running

    @property
    def stop_requested(self) -> bool:
        return self._stop_requested

    @property
    def loop(self) -> asyncio.AbstractEventLoop | None:
        return self._loop

    def start(
        self,
        target: Callable[[asyncio.AbstractEventLoop], None],
        *,
        before_stop: Callable[[], Any] | None = None,
    ) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_requested = False
            self._before_stop = before_stop
            self._thread = threading.Thread(
                target=self._entry,
                args=(target,),
                name=self._thread_name,
                daemon=True,
            )
            self._thread.start()
            return True

    def _entry(self, target: Callable[[asyncio.AbstractEventLoop], None]) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._lock:
            if self._stop_requested:
                loop.close()
                return
            self._loop = loop
            self._running = True
        try:
            target(loop)
        except asyncio.CancelledError:
            if not self._stop_requested:
                raise
        finally:
            with contextlib.suppress(Exception):
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            with contextlib.suppress(Exception):
                loop.close()
            with self._lock:
                self._running = False
                self._loop = None
                self._shutdown_task = None

    def stop(self, *, timeout: float = 4.0) -> None:
        with self._lock:
            self._stop_requested = True
            loop = self._loop
            thread = self._thread
            before_stop = self._before_stop
        if loop is not None and not loop.is_closed():
            def _shutdown() -> None:
                async def _close() -> None:
                    if before_stop is not None:
                        with contextlib.suppress(Exception):
                            res = before_stop()
                            if asyncio.iscoroutine(res):
                                await res
                    current = asyncio.current_task()
                    pending = [task for task in asyncio.all_tasks(loop) if task is not current]
                    for task in pending:
                        task.cancel()
                    if pending:
                        await asyncio.gather(*pending, return_exceptions=True)
                    loop.stop()

                if self._shutdown_task is None or self._shutdown_task.done():
                    self._shutdown_task = loop.create_task(_close())

            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_shutdown)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        with self._lock:
            if thread is not None and thread.is_alive():
                return
            self._thread = None
            self._loop = None
            self._running = False


class BaseChannelPlugin:
    """IM 通道插件公共基类：统一 runtime 绑定、白名单自动绑定与 7 类语义视图渲染分发。"""

    manifest: ChannelManifest
    card_format: str = "plain"  # "plain" | "markdown"（子类覆写 send_card 可走原生交互卡片）

    def __init__(self) -> None:
        self._runtime: ChannelRuntime | None = None
        self._lock = threading.RLock()
        self._auto_bind_until: float = 0.0
        self._http: httpx.Client | None = None

    def bind(self, runtime: ChannelRuntime) -> None:
        self._runtime = runtime

    def _rt(self) -> ChannelRuntime:
        if self._runtime is None:
            raise RuntimeError(f"{type(self).__name__} 尚未绑定 ChannelRuntime")
        return self._runtime

    def _build_status(
        self,
        *,
        configured: bool,
        running: bool,
        connected: bool,
        last_error: str = "",
        **extra: Any,
    ) -> dict[str, Any]:
        return {
            "configured": bool(configured),
            **extra,
            "running": bool(running),
            "connected": bool(connected),
            "last_error": last_error,
            "auto_bind_pending": self._auto_bind_active(),
        }

    # ---------- 首次私聊自动绑定白名单 ----------

    def _auto_bind_active(self) -> bool:
        return self._auto_bind_until > time.monotonic()

    def _arm_auto_bind(self, ttl_sec: float = 1800.0) -> None:
        with self._lock:
            self._auto_bind_until = time.monotonic() + ttl_sec

    def _consume_auto_bind(self, peer_id: str) -> bool:
        clean = peer_id.strip()
        if not clean:
            return False
        with self._lock:
            if not self._auto_bind_active():
                return False
            self._auto_bind_until = 0.0
        rt = self._rt()
        rt.allow_peer(self.manifest.id, clean)
        return True

    def _raw_config(self) -> dict[str, Any]:
        """读取未经 Schema 投影的原始配置，避免把 *_configured 合成字段写回库。"""
        rt = self._rt()
        return dict(getattr(rt, "get_config_raw", rt.get_config)(self.manifest.id) or {})

    def _validate_enabled_peers(self, config: dict[str, Any], peer_label: str) -> None:
        peers = config.get("allowed_peers") or []
        if config.get("enabled") and not peers and not self._auto_bind_active():
            raise WorkspaceError(f"私聊安全模式下，至少须配置 1 个允许访问的{peer_label}", 422)

    def _validate_enabled_config(
        self,
        config: dict[str, Any],
        secrets: dict[str, str],
        *,
        id_field: str = "",
        secret_field: str = "",
        cred_label: str = "",
        peer_label: str = "",
        allow_auto_bind_on_empty_peers: bool = False,
    ) -> None:
        if not config.get("enabled"):
            return
        if id_field and not str(config.get(id_field) or "").strip():
            raise WorkspaceError(f"启用{self.manifest.name}前必须先填写 {cred_label}", 422)
        if secret_field and not str(secrets.get(secret_field) or "").strip():
            raise WorkspaceError(f"启用{self.manifest.name}前必须先填写 {cred_label}", 422)
        if peer_label:
            if allow_auto_bind_on_empty_peers and not (config.get("allowed_peers") or []):
                self._arm_auto_bind()
                return
            self._validate_enabled_peers(config, peer_label)

    # ---------- 公共 HTTP / 文件收发 / 标准化入站分发 ----------

    def _http_client(self) -> httpx.Client:
        with self._lock:
            if self._http is None or self._http.is_closed:
                self._http = build_http_client(20.0, allow_proxy=False, follow_redirects=True)
            return self._http

    def _close_http(self) -> None:
        with self._lock:
            client = self._http
            self._http = None
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    def _dispatch_card_action(
        self,
        *,
        peer_id: str,
        action: str,
        payload: dict[str, Any],
        raw: Any = None,
    ) -> tuple[ActionResult, CardDoc | None]:
        res = self._rt().on_action(
            InboundAction(
                channel_id=self.manifest.id,
                peer_id=peer_id,
                action=action,
                payload=payload,
                raw=raw,
            )
        )
        return res, build_updated_card(res.updated_view)

    def _http_get_bytes(self, url: str) -> bytes:
        clean = (url or "").strip()
        if not clean.startswith(("http://", "https://")):
            raise WorkspaceError(f"{self.manifest.name}文件缺少有效下载地址", 422)
        limit = max_source_bytes()
        too_large = f"{self.manifest.name}文件大小超过系统设置 {limit / 1048576:g} MB 限制"
        with self._http_client().stream("GET", public_url(clean), follow_redirects=False) as resp:
            if resp.status_code != 200:
                raise WorkspaceError(f"{self.manifest.name}下载文件失败 ({resp.status_code})", 502)
            length = resp.headers.get("content-length")
            if length is not None and (not length.isdecimal() or int(length) > limit):
                raise WorkspaceError(too_large, 413)
            buf = bytearray()
            for chunk in resp.iter_bytes(65536):  # 逐块限长：对端文件大小不可信，不能整包读入
                buf.extend(chunk)
                if len(buf) > limit:
                    raise WorkspaceError(too_large, 413)
        return bytes(buf)

    def _prepare_outbound_file(
        self,
        filename: str,
        data: bytes,
        *,
        default_name: str = "paper.pdf",
        max_bytes: int = 0,
    ) -> tuple[str, str]:
        if not data:
            raise WorkspaceError("待发送文件内容为空", 422)
        if max_bytes > 0 and len(data) > max_bytes:
            raise WorkspaceError(f"文件体积超出{self.manifest.name}上限", 413)
        fname = (filename or "").strip() or default_name
        ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else "pdf"
        return fname, ext

    def _emit_inbound(
        self,
        *,
        event_id: str,
        peer_id: str,
        chat_type: str,
        message_id: str,
        msg_type: str = "text",
        text: str = "",
        urls: list[str] | None = None,
        title_hint: str = "",
        file_key: str = "",
        file_name: str = "",
        reply_to_id: str = "",
        root_id: str = "",
        context_token: str = "",
        raw: Any = None,
        auto_bind_reply: bool = False,
        peer_validator: Callable[[str], bool] | None = None,
    ) -> None:
        url_list = urls or []
        if msg_type == "text" and not text and not url_list:
            return
        self._maybe_auto_bind_dm(
            chat_type,
            peer_id,
            reply_to=message_id if auto_bind_reply else "",
            peer_validator=peer_validator,
        )
        self._rt().on_message(
            InboundMessage(
                channel_id=self.manifest.id,
                event_id=event_id,
                peer_id=peer_id,
                chat_type=chat_type,
                message_id=message_id,
                reply_to_id=reply_to_id,
                root_id=root_id,
                msg_type=msg_type,
                text=text,
                urls=url_list,
                title_hint=title_hint,
                file_key=file_key,
                file_name=file_name,
                context_token=context_token,
                raw=raw,
            )
        )

    def _maybe_auto_bind_dm(
        self,
        chat_type: str,
        peer_id: str,
        *,
        reply_to: str = "",
        peer_validator: Callable[[str], bool] | None = None,
    ) -> bool:
        if chat_type != "dm":
            return False
        if peer_validator is not None and not peer_validator(peer_id):
            return False
        if not self._consume_auto_bind(peer_id):
            return False
        with contextlib.suppress(Exception):
            self.send_text(
                peer_id,
                f"👋 已自动完成{self.manifest.name}私聊白名单绑定！之后直接在这里发消息或链接给我即可。",
                reply_to=reply_to,
            )
        return True

    def _save_bootstrapped_credentials(
        self,
        *,
        secret_field: str,
        secret_value: str,
        config_patch: dict[str, Any],
        peer_id: str = "",
        auto_bind_ttl: float = 1800.0,
    ) -> list[str]:
        rt = self._rt()
        rt.save_secret(self.manifest.id, secret_field, secret_value)
        cfg = self._raw_config()
        cfg.update(config_patch)
        peers = [str(p).strip() for p in (cfg.get("allowed_peers") or []) if str(p).strip()]
        clean_peer = peer_id.strip()
        if clean_peer and clean_peer not in peers:
            peers.append(clean_peer)
        if peers:
            cfg["allowed_peers"] = peers
        rt.save_config_raw(self.manifest.id, cfg)
        if not peers and auto_bind_ttl > 0:
            self._arm_auto_bind(auto_bind_ttl)
        return peers

    # ---------- 统一渲染发送（子类只需实现 send_text，富卡片平台再覆写 send_card） ----------

    def send_text(self, peer_id: str, text: str, *, reply_to: str = "") -> str:
        raise NotImplementedError

    def send_card(self, peer_id: str, card: CardDoc, *, reply_to: str = "") -> str:
        rendered = render_card_markdown(card) if self.card_format == "markdown" else render_card_plain_text(card)
        return self.send_text(peer_id, rendered, reply_to=reply_to)

    def render_and_send_briefing(self, peer_id: str, view: BriefingHeaderView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_briefing_header_card(view), reply_to=reply_to)

    def render_and_send_signal(self, peer_id: str, view: SignalCardView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_signal_card(view), reply_to=reply_to)

    def render_and_send_nav(self, peer_id: str, view: FeedNavView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_feed_nav_card(view), reply_to=reply_to)

    def render_and_send_report(self, peer_id: str, view: ReadingReportView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_reading_report_card(view), reply_to=reply_to)

    def render_and_send_inbox(self, peer_id: str, view: InboxItemView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_inbox_card(view), reply_to=reply_to)

    def render_and_send_help(self, peer_id: str, view: HelpView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_help_card(view), reply_to=reply_to)

    def render_and_send_clip_receipt(self, peer_id: str, view: ClipReceiptView, *, reply_to: str = "") -> str:
        return self.send_card(peer_id, build_clip_receipt_card(view), reply_to=reply_to)


class JsonWsPlugin(BaseChannelPlugin):
    """通用 JSON WebSocket 长连接插件基类（供企业微信与钉钉 Stream 零额外依赖共用）。"""

    heartbeat_interval: float = 0.0  # >0 时按周期调用 _build_heartbeat_frame

    def __init__(self, thread_name: str) -> None:
        super().__init__()
        self._runner = AsyncLoopRunner(thread_name)
        self._ws: Any = None
        self._connected = False
        self._last_error = ""
        self._pending_acks: dict[str, asyncio.Future[dict[str, Any]]] = {}

    def _is_configured(self) -> bool:
        raise NotImplementedError

    def _status_extra(self) -> dict[str, Any]:
        return {}

    def status(self) -> dict[str, Any]:
        return self._build_status(
            configured=self._is_configured(),
            running=self._runner.running,
            connected=self._connected,
            last_error=self._last_error,
            **self._status_extra(),
        )

    def _is_ready_to_start(self) -> bool:
        raise NotImplementedError

    def _resolve_ws_url(self) -> str:
        raise NotImplementedError

    async def _on_ws_open(self, ws: Any) -> bool:
        return True

    def _build_heartbeat_frame(self) -> dict[str, Any] | None:
        return None

    async def _on_ws_frame(self, ws: Any, frame: dict[str, Any]) -> bool:
        """处理单帧 JSON；返回 False 时主动断开以触发重连。"""
        return True

    def start(self) -> None:
        if not self._is_ready_to_start():
            self._connected = False
            return
        self._last_error = ""
        self._runner.start(
            lambda loop: loop.run_until_complete(self._ws_forever()),
            before_stop=lambda: self._ws.close() if self._ws is not None else None,
        )

    def stop(self) -> None:
        self._runner.stop(timeout=4.0)
        with self._lock:
            self._ws = None
            self._connected = False
        self._close_http()

    def _set_connected(self, connected: bool, error: str = "") -> None:
        self._connected = connected
        self._last_error = error
        self._rt().set_connection_state(self.manifest.id, connected=connected, error=error)

    async def _ws_forever(self) -> None:
        import websockets

        backoff = 1.0
        while not self._runner.stop_requested and self._is_ready_to_start():
            hb_task: asyncio.Task[Any] | None = None
            try:
                ws_url = await asyncio.to_thread(self._resolve_ws_url)
                connect_kwargs: dict[str, Any] = {"ping_interval": 20, "ping_timeout": 20}
                if "proxy" in inspect.signature(websockets.connect).parameters:
                    connect_kwargs["proxy"] = None
                async with websockets.connect(ws_url, **connect_kwargs) as ws:
                    self._ws = ws
                    if not await self._on_ws_open(ws):
                        raise RuntimeError("长连接认证握手失败")
                    backoff = 1.0
                    self._set_connected(True)
                    if self.heartbeat_interval > 0:
                        hb_task = asyncio.create_task(self._heartbeat_loop(ws))
                    async for raw in ws:
                        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                        try:
                            frame = json.loads(text)
                        except ValueError:
                            continue
                        if isinstance(frame, dict):
                            req_id = str((frame.get("headers") or {}).get("req_id") or "")
                            if req_id and req_id in self._pending_acks:
                                fut = self._pending_acks.pop(req_id, None)
                                if fut is not None and not fut.done():
                                    fut.set_result(frame)
                                continue
                            keep = await self._on_ws_frame(ws, frame)
                            if not keep:
                                break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if self._runner.stop_requested:
                    break
                err = f"{type(exc).__name__}: {exc}"[:200]
                self._set_connected(False, err)
                LOGGER.warning("%s 长连接中断，%.0fs 后重连：%s", self.manifest.name, backoff, err)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 30.0)
            finally:
                if hb_task is not None:
                    hb_task.cancel()
                    with contextlib.suppress(Exception):
                        await hb_task
                for fut in list(self._pending_acks.values()):
                    if not fut.done():
                        fut.set_exception(RuntimeError("WebSocket 连接已断开"))
                self._pending_acks.clear()
                self._ws = None
        self._set_connected(False, self._last_error if not self._runner.stop_requested else "")

    async def _heartbeat_loop(self, ws: Any) -> None:
        while not self._runner.stop_requested:
            await asyncio.sleep(self.heartbeat_interval)
            frame = self._build_heartbeat_frame()
            if frame is not None:
                try:
                    await ws.send(json.dumps(frame, ensure_ascii=False))
                except Exception:
                    break

    def _send_ws_json(self, frame: dict[str, Any], *, timeout: float = 10.0) -> None:
        loop = self._runner.loop
        ws = self._ws
        if loop is None or ws is None or not self._connected:
            raise WorkspaceError(f"{self.manifest.name}长连接尚未就绪，请先启用并确认已连接。", 409)
        payload = json.dumps(frame, ensure_ascii=False)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            # 防止在事件循环线程自身同步等待 fut.result() 造成死锁
            loop.create_task(ws.send(payload))
            return
        fut = asyncio.run_coroutine_threadsafe(ws.send(payload), loop)
        try:
            fut.result(timeout=timeout)
        except Exception as exc:
            raise WorkspaceError(f"{self.manifest.name}发送失败：{exc}", 502) from exc


    def _send_ws_and_wait(self, frame: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        """发送带 headers.req_id 的帧并同步等待对应回执帧（用于分片上传等强一致指令）。"""
        loop = self._runner.loop
        ws = self._ws
        if loop is None or ws is None or not self._connected:
            raise WorkspaceError(f"{self.manifest.name}长连接尚未就绪，请先启用并确认已连接。", 409)
        req_id = str((frame.get("headers") or {}).get("req_id") or "")
        if not req_id:
            raise WorkspaceError(f"{self.manifest.name}内部帧缺少 req_id", 500)
        payload = json.dumps(frame, ensure_ascii=False)

        async def _do() -> dict[str, Any]:
            ack_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
            self._pending_acks[req_id] = ack_fut
            try:
                await ws.send(payload)
                return await asyncio.wait_for(ack_fut, timeout=timeout)
            finally:
                self._pending_acks.pop(req_id, None)

        fut = asyncio.run_coroutine_threadsafe(_do(), loop)
        try:
            ack = fut.result(timeout=timeout + 2.0)
        except Exception as exc:
            raise WorkspaceError(f"{self.manifest.name}请求失败：{exc}", 502) from exc
        if int(ack.get("errcode") or 0) != 0:
            raise WorkspaceError(
                f"{self.manifest.name}接口返回错误 ({ack.get('errcode')}): {ack.get('errmsg') or ''}",
                502,
            )
        return ack
