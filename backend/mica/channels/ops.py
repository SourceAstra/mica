"""手机远程运维控制与 60 秒二次确认：一键体检、模型切换、预登记服务自愈、主机重启。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

from mica.knowledge import runlog
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

LOGGER = logging.getLogger(__name__)

OPS_POLICY_KEY = "im_ops_policy"

_SVC_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
_SERVICE_UNIT_RE = re.compile(r"(?:(user|system):)?([a-zA-Z0-9_.@-]{1,80})")
_SECRET_REDACT_RE = re.compile(
    r"(Bearer\s+[A-Za-z0-9._-]+|sk-[A-Za-z0-9_-]{8,}|(token|secret|password|api_key)\s*[:=]\s*\S+)",
    re.I,
)

_KNOWN_SERVICE_LABELS: dict[str, str] = {
    "anydesk": "AnyDesk 远程桌面",
    "rustdesk": "RustDesk 远程桌面",
    "todesk": "ToDesk 远程桌面",
    "sunloginclient": "向日葵远程桌面",
    "tailscaled": "Tailscale 组网",
    "zerotier-one": "ZeroTier 组网",
    "ollama": "Ollama 本地模型",
    "openclaw-gateway": "OpenClaw 网关",
    "mica": "Mica 知识服务",
    "clash-verge-service": "Clash Verge 代理服务",
    "clash": "Clash 代理服务",
    "mihomo": "Mihomo 代理服务",
    "docker": "Docker 容器引擎",
    "snap.docker.dockerd": "Docker 容器引擎 (Snap)",
    "ssh": "SSH 远程登录",
    "sshd": "SSH 远程登录",
    "nginx": "Nginx 反向代理",
    "caddy": "Caddy 反向代理",
}

_SYSTEM_NOISE_PREFIXES = (
    "systemd-",
    "dbus",
    "getty",
    "serial-getty",
    "autovt",
    "udev",
    "plymouth",
    "apt",
    "dpkg",
    "unattended",
    "ModemManager",
    "NetworkManager",
    "avahi",
    "bluetooth",
    "colord",
    "cups",
    "gdm",
    "gpu-manager",
    "irqbalance",
    "kerneloops",
    "keyboard",
    "kmod",
    "logrotate",
    "lvm2",
    "multipath",
    "netplan",
    "polkit",
    "power-profiles",
    "rsyslog",
    "rtkit",
    "snapd",
    "snap.canonical",
    "snap.cups",
    "snap.docker.nvidia-",
    "switcheroo",
    "thermald",
    "udisks",
    "upower",
    "wpa_supplicant",
    "cron",
    "anacron",
    "apparmor",
    "apport",
    "fwupd",
    "packagekit",
    "accounts-daemon",
    "whoopsie",
    "sssd",
    "alsa",
    "console-",
    "e2scrub",
    "fstrim",
    "man-db",
    "motd",
    "ntp",
    "rc-local",
    "rescue",
    "emergency",
    "grub",
    "hwclock",
    "initrd",
    "networking",
    "ufw",
    "uuidd",
    "virtlogd",
    "openvpn",
    "user@",
    "bolt",
    "brltty",
    "dmesg",
    "finalrd",
    "kdump",
    "nfs",
    "rpc",
    "rsync",
    "saned",
    "speech-",
    "spice-",
    "sysstat",
    "x11-",
    "phpsessionclean",
    "ua-",
    "ubuntu-advantage",
)


def clean_service_unit(raw: Any) -> str:
    text = str(raw or "").strip()
    if text and not _SERVICE_UNIT_RE.fullmatch(text):
        raise WorkspaceError(
            "systemd 服务名格式无效（仅支持可选前缀 user:/system: 与字母数字、._@-）：" + text[:40],
            422,
        )
    return text


def run_service_action(spec: str, action: str) -> tuple[bool, str]:
    """以固定 argv 调度已登记的 systemd 服务。"""
    if action not in ("start", "restart", "stop", "is-active"):
        return False, "不支持的服务操作"
    match = _SERVICE_UNIT_RE.fullmatch(str(spec or "").strip())
    if match is None:
        return False, "未配置有效的 systemd 服务名"
    scope, unit = match.group(1) or "user", match.group(2)
    if not sys.platform.startswith("linux"):
        return False, "当前系统不支持 systemd 服务联动"

    argv = (
        ["systemctl", "--user", action, unit]
        if scope == "user"
        else ["systemctl", action, unit]
    )
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False)
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 and scope == "system" and action != "is-active":
            low = out.lower()
            if "interactive" in low or "permission" in low or "denied" in low or "access" in low:
                proc2 = subprocess.run(
                    ["sudo", "-n", "systemctl", action, unit],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                out2 = (proc2.stdout or proc2.stderr or "").strip()
                if proc2.returncode == 0:
                    return True, out2 or "ok"
                return False, out2 or out or f"exit={proc2.returncode}"
        return proc.returncode == 0, out or ("ok" if proc.returncode == 0 else f"exit={proc.returncode}")
    except Exception as exc:
        return False, str(exc)


def _unit_stem(unit_spec: str) -> str:
    bare = unit_spec.split(":", 1)[-1]
    if bare.endswith(".service"):
        bare = bare[:-8]
    return bare


def _auto_service_name(unit_spec: str) -> str:
    stem = _unit_stem(unit_spec)
    if stem.startswith("snap.docker.dockerd"):
        stem = "dockerd"
    elif stem.startswith("snap."):
        stem = stem.split(".")[-1]
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", stem).strip("-_")[:32]
    return clean or "service"


def _running_systemd_units(user: bool) -> set[str]:
    argv = (
        ["systemctl", "--user", "list-units", "--type=service", "--state=running", "--no-pager", "--no-legend"]
        if user
        else ["systemctl", "list-units", "--type=service", "--state=running", "--no-pager", "--no-legend"]
    )
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=4, check=False)
        if proc.returncode != 0:
            return set()
        units: set[str] = set()
        for line in proc.stdout.splitlines():
            parts = line.split()
            if parts and parts[0].endswith(".service"):
                units.add(parts[0])
        return units
    except Exception:
        return set()


def discover_host_services() -> list[dict[str, Any]]:
    """探测本机已安装的用户级与常见应用级 systemd 服务，供设置页一键勾选。"""
    if not sys.platform.startswith("linux"):
        return []

    user_running = _running_systemd_units(user=True)
    sys_running = _running_systemd_units(user=False)
    items: list[dict[str, Any]] = []
    seen_units: set[str] = set()

    # 1. 用户级自定义服务（~/.config/systemd/user/*.service）
    user_dir = Path.home() / ".config" / "systemd" / "user"
    if user_dir.is_dir():
        for p in sorted(user_dir.glob("*.service")):
            if p.name.endswith("@.service"):
                continue
            unit = f"user:{p.name}"
            if unit in seen_units:
                continue
            seen_units.add(unit)
            stem = _unit_stem(p.name)
            label = _KNOWN_SERVICE_LABELS.get(stem, stem)
            items.append(
                {
                    "unit": unit,
                    "name": _auto_service_name(unit),
                    "label": label,
                    "scope": "user",
                    "running": p.name in user_running,
                    "recommended": stem in _KNOWN_SERVICE_LABELS or p.name in user_running,
                }
            )

    # 2. 系统级应用服务（剔除底层内核与系统基础设施噪音）
    try:
        proc = subprocess.run(
            ["systemctl", "list-unit-files", "--type=service", "--no-pager", "--no-legend"],
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                parts = line.split()
                if len(parts) < 2:
                    continue
                fname, state = parts[0], parts[1]
                if not fname.endswith(".service") or "@.service" in fname:
                    continue
                if state in ("alias", "masked", "static"):
                    continue
                stem = _unit_stem(fname)
                if stem.startswith(_SYSTEM_NOISE_PREFIXES):
                    continue
                unit = f"system:{fname}"
                if unit in seen_units:
                    continue
                seen_units.add(unit)
                label = _KNOWN_SERVICE_LABELS.get(stem, stem)
                running = fname in sys_running
                items.append(
                    {
                        "unit": unit,
                        "name": _auto_service_name(unit),
                        "label": label,
                        "scope": "system",
                        "running": running,
                        "recommended": stem in _KNOWN_SERVICE_LABELS or running,
                    }
                )
    except Exception:
        pass

    items.sort(key=lambda x: (not bool(x["recommended"]), not bool(x["running"]), str(x["label"]).lower()))
    return items[:60]


def _read_meminfo_mb() -> tuple[int, int] | None:
    mem_path = Path("/proc/meminfo")
    if not mem_path.is_file():
        return None
    total_kb = 0
    avail_kb = 0
    try:
        for line in mem_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
            if total_kb and avail_kb:
                break
    except Exception:
        return None
    if not total_kb:
        return None
    used_mb = max(0, (total_kb - avail_kb) // 1024)
    return used_mb, total_kb // 1024


def get_ops_policy(workspace: WorkspaceStore) -> dict[str, Any]:
    with workspace.connection() as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key=?", (OPS_POLICY_KEY,)).fetchone()
    raw: dict[str, Any] = {}
    if row is not None:
        try:
            parsed = json.loads(row["value"])
            if isinstance(parsed, dict):
                raw = parsed
        except ValueError:
            pass
    services: list[dict[str, str]] = []
    for item in raw.get("services") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        unit = str(item.get("unit") or "").strip()
        label = str(item.get("label") or name).strip()
        if name and unit and _SVC_NAME_RE.match(name):
            services.append({"name": name, "label": label[:60], "unit": unit})
    return {
        "enabled": bool(raw.get("enabled", False)),
        "allow_reboot": bool(raw.get("allow_reboot", False)),
        "services": services[:12],
    }


def update_ops_policy(workspace: WorkspaceStore, body: dict[str, Any]) -> dict[str, Any]:
    cur = get_ops_policy(workspace)
    enabled = bool(body["enabled"]) if "enabled" in body else cur["enabled"]
    allow_reboot = bool(body["allow_reboot"]) if "allow_reboot" in body else cur["allow_reboot"]
    raw_services = body.get("services", cur["services"])
    if not isinstance(raw_services, list):
        raise WorkspaceError("预登记服务列表格式无效", 422)

    cleaned: list[dict[str, str]] = []
    seen_names: set[str] = set()
    seen_units: set[str] = set()
    for item in raw_services[:12]:
        if not isinstance(item, dict):
            continue
        raw_unit = str(item.get("unit") or "").strip()
        if not raw_unit and not item.get("name"):
            continue
        unit = clean_service_unit(raw_unit)
        if not unit:
            raise WorkspaceError("请填写有效的 systemd 服务名（如 system:anydesk.service）", 422)
        if unit in seen_units:
            continue
        seen_units.add(unit)

        raw_name = str(item.get("name") or "").strip()
        if raw_name:
            if not _SVC_NAME_RE.match(raw_name):
                raise WorkspaceError(f"服务代号格式无效（仅支持字母数字_-）：{raw_name[:24]}", 422)
            base_name = raw_name
        else:
            base_name = _auto_service_name(unit)

        name = base_name
        suffix = 2
        while name.lower() in seen_names:
            name = f"{base_name[:28]}-{suffix}"
            suffix += 1
        seen_names.add(name.lower())

        stem = _unit_stem(unit)
        label = str(item.get("label") or "").strip()[:60] or _KNOWN_SERVICE_LABELS.get(stem, name)
        cleaned.append({"name": name, "label": label, "unit": unit})

    value = {"enabled": enabled, "allow_reboot": allow_reboot, "services": cleaned}
    with workspace.connection(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES (?,?,?,?)",
            (OPS_POLICY_KEY, _json(value), _id(), _now()),
        )
    return get_ops_policy(workspace)


@dataclass(slots=True)
class PendingOp:
    code: str
    action: str
    params: dict[str, Any]
    summary: str
    expires_at: float


class PendingConfirmStore:
    """线程安全的 60 秒 4 位验证码二次确认暂存器（按 channel_id + peer_id 隔离）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str], PendingOp] = {}

    def issue(
        self,
        channel_id: str,
        peer_id: str,
        *,
        action: str,
        params: dict[str, Any],
        summary: str,
        ttl_sec: float = 60.0,
    ) -> PendingOp:
        code = f"{secrets.randbelow(9000) + 1000}"
        op = PendingOp(
            code=code,
            action=action,
            params=dict(params),
            summary=summary,
            expires_at=time.monotonic() + ttl_sec,
        )
        with self._lock:
            self._pending[(channel_id, peer_id)] = op
        return op

    def has_pending(self, channel_id: str, peer_id: str) -> bool:
        with self._lock:
            op = self._pending.get((channel_id, peer_id))
            if op is None:
                return False
            if time.monotonic() > op.expires_at:
                self._pending.pop((channel_id, peer_id), None)
                return False
            return True

    def consume(self, channel_id: str, peer_id: str, code: str) -> tuple[PendingOp | None, str]:
        with self._lock:
            op = self._pending.get((channel_id, peer_id))
            if op is None:
                return None, "当前没有待确认的高危操作。"
            if time.monotonic() > op.expires_at:
                self._pending.pop((channel_id, peer_id), None)
                return None, "确认已超时（超过 60 秒），请重新发起操作指令。"
            if not secrets.compare_digest(op.code, code.strip()):
                return None, "验证码不匹配，请核对后在有效期内重试或回复「取消」。"
            self._pending.pop((channel_id, peer_id), None)
            return op, ""

    def cancel(self, channel_id: str, peer_id: str) -> bool:
        with self._lock:
            return self._pending.pop((channel_id, peer_id), None) is not None


def _fmt_uptime(seconds: float) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, _ = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}天")
    if hours or parts:
        parts.append(f"{hours}小时")
    parts.append(f"{mins}分钟")
    return "".join(parts)


def _tail_log_warnings(workspace: WorkspaceStore, limit: int = 5) -> list[str]:
    candidates = [
        workspace.root.parent / "logs" / "mica.log",
    ]
    log_path = next((p for p in candidates if p.is_file()), None)
    if log_path is None:
        return []
    try:
        lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
    except Exception:
        return []
    hits = [
        line.strip()
        for line in lines
        if any(k in line for k in ("ERROR", "WARNING", "Traceback", "✗"))
    ]
    out: list[str] = []
    for line in hits[-limit:]:
        redacted = _SECRET_REDACT_RE.sub("[REDACTED]", line)
        out.append(redacted[:140])
    return out


def collect_health_report(app_state: Any, hub: Any) -> str:
    ws: WorkspaceStore = app_state.workspace
    uptime_txt = _fmt_uptime(time.monotonic() - getattr(runlog, "_T0", time.monotonic()))
    cpus = os.cpu_count() or 1
    try:
        load1, load5, _ = os.getloadavg()
        load_txt = f"负载 {load1:.2f} / {load5:.2f}（{cpus}核）"
    except Exception:
        load_txt = f"{cpus}核"

    mem = _read_meminfo_mb()
    mem_txt = f"内存 {mem[0]}/{mem[1]} MB" if mem else "内存 -"

    try:
        du = shutil.disk_usage(ws.root)
        free_gb = du.free / (1024**3)
        total_gb = du.total / (1024**3)
        disk_txt = f"磁盘可用 {free_gb:.1f}/{total_gb:.1f} GB"
    except Exception:
        disk_txt = "磁盘 -"

    db_file = getattr(ws, "db_path", ws.root / "runtime.sqlite")
    db_mb = db_file.stat().st_size / (1024**2) if Path(db_file).is_file() else 0.0

    pool = app_state.settings.get_model_pool()
    active_uid = pool.get("active_model_uid", "")
    active_m = next((m for m in pool.get("models", []) if m.get("uid") == active_uid), None)
    model_txt = f"{active_m.get('label') or active_m.get('model_id')}" if active_m else (active_uid or "-")
    budgets = app_state.settings.get_budgets()
    usage_today = budgets.get("usage") or {}
    limits = budgets.get("limits") or {}

    with ws.connection() as db:
        bad_sources = db.execute("SELECT COUNT(*) FROM feed_sources WHERE failures>0").fetchone()[0]
    inbox_cnt = len(app_state.inbox.list_items(limit=20).get("items") or [])

    chan_bits = []
    for d in hub.list_channels():
        m, c, s = d["manifest"], d["config"], d["status"]
        st = "在线" if s.get("connected") else ("启用未连" if c.get("enabled") else "停用")
        chan_bits.append(f"{m['id']}:{st}")

    lines = [
        "🩺 Mica 本机与系统体检报告",
        "",
        f"• 宿主机：{load_txt} | {mem_txt} | {disk_txt}",
        f"• Mica 进程：已运行 {uptime_txt} | 数据库 {db_mb:.1f} MB",
        f"• 模型与预算：主模型 `{model_txt}` | 今日模型调用 {usage_today.get('model', 0)}/{limits.get('model', '-')}",
        f"• 数据管线：异常信源 {bad_sources} 个 | 待审收件箱 {inbox_cnt} 项",
        f"• IM 通道：{('，'.join(chan_bits) or '-')}",
    ]

    ops_cfg = get_ops_policy(ws)
    if ops_cfg["services"]:
        svc_bits = []
        for svc in ops_cfg["services"]:
            ok, state = run_service_action(svc["unit"], "is-active")
            svc_bits.append(f"{svc['name']}({state if ok else (state or 'off')})")
        lines.append("• 预登记服务：" + " | ".join(svc_bits))

    warns = _tail_log_warnings(ws, limit=3)
    if warns:
        lines.append("")
        lines.append("最近告警日志（已脱敏）：")
        lines.extend(f"- {w}" for w in warns)
    return "\n".join(lines)


def list_models_text(app_state: Any) -> str:
    pool = app_state.settings.get_model_pool()
    active_uid = str(pool.get("active_model_uid") or "")
    models = [m for m in pool.get("models", []) if m.get("enabled")]
    if not models:
        return "当前模型池中没有已启用的模型。"
    lines = ["🧠 Mica 模型池（已启用）：", ""]
    for idx, m in enumerate(models, start=1):
        uid = str(m.get("uid") or "")
        label = str(m.get("label") or m.get("model_id") or uid)
        model_id = str(m.get("model_id") or "")
        mark = " ✅当前默认" if uid == active_uid else ""
        priv = " [本地私有边界]" if m.get("is_private_boundary") else ""
        lines.append(f"{idx}. {label}（`{model_id}`）{priv}{mark}")
    lines.append("")
    lines.append("发送「切换模型 <名称或序号>」即可立即切换默认模型。")
    return "\n".join(lines)


def switch_active_model(app_state: Any, query: str) -> str:
    clean = query.strip()
    if not clean:
        return list_models_text(app_state)
    pool = app_state.settings.get_model_pool()
    models = [m for m in pool.get("models", []) if m.get("enabled")]
    if not models:
        return "当前模型池中没有已启用的模型。"

    target: dict[str, Any] | None = None
    if clean.isdigit():
        idx = int(clean) - 1
        if 0 <= idx < len(models):
            target = models[idx]
    if target is None:
        low = clean.lower()
        exact = [
            m
            for m in models
            if low in (str(m.get("uid") or "").lower(), str(m.get("label") or "").lower(), str(m.get("model_id") or "").lower())
        ]
        if len(exact) == 1:
            target = exact[0]
        else:
            fuzzy = [
                m
                for m in models
                if low in str(m.get("label") or "").lower() or low in str(m.get("model_id") or "").lower()
            ]
            if len(fuzzy) == 1:
                target = fuzzy[0]
            elif len(fuzzy) > 1:
                names = "、".join(str(m.get("label") or m.get("model_id")) for m in fuzzy[:5])
                return f"匹配到多个模型（{names}），请说更精确的名称或直接发送「查看模型」后按序号切换。"

    if target is None:
        return f"未找到已启用的模型「{clean}」；发送「查看模型」查看可用列表。"

    uid = str(target["uid"])
    with app_state.workspace.connection(write=True) as db:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
        raw_pool = json.loads(row["value"]) if row else {}
        if not isinstance(raw_pool, dict):
            raw_pool = {}
        raw_pool["active_model_uid"] = uid
        db.execute(
            "INSERT OR REPLACE INTO workspace_settings VALUES ('model_pool',?,?,?)",
            (_json(raw_pool), _id(), _now()),
        )
    label = str(target.get("label") or target.get("model_id") or uid)
    return f"✅ 已将默认模型切换为：{label}（`{target.get('model_id')}`）。"


def find_registered_service(workspace: WorkspaceStore, name_or_text: str) -> dict[str, str] | None:
    low = name_or_text.strip().lower()
    if not low:
        return None
    ops_cfg = get_ops_policy(workspace)
    for svc in ops_cfg["services"]:
        if svc["name"].lower() == low or svc["label"].lower() == low:
            return svc
    for svc in ops_cfg["services"]:
        if svc["name"].lower() in low or svc["label"].lower() in low:
            return svc
    return None


def execute_service_op(app_state: Any, *, name: str, op: str) -> str:
    policy = get_ops_policy(app_state.workspace)
    if not policy["enabled"]:
        return "手机远程运维总开关当前已关闭；请先在本机 Mica「设置 → 手机 → 远程运维」中开启。"
    svc = find_registered_service(app_state.workspace, name)
    if svc is None:
        return f"未找到已登记的运维服务「{name}」；请先在本机 Mica「设置 → 手机 → 远程运维」中勾选。"
    action = "is-active" if op == "status" else op
    ok, detail = run_service_action(svc["unit"], action)
    if op == "status":
        return f"🔍 服务「{svc['label']}」（`{svc['unit']}`）状态：{detail or ('active' if ok else 'inactive')}"
    if ok:
        return f"✅ 已执行 {op} 服务「{svc['label']}」（`{svc['unit']}`）：{detail}"
    return f"❌ 执行 {op} 服务「{svc['label']}」（`{svc['unit']}`）失败：{detail}"


def _do_reboot_os() -> None:
    try:
        if sys.platform.startswith("linux"):
            proc = subprocess.run(["systemctl", "reboot"], capture_output=True, text=True, timeout=10, check=False)
            if proc.returncode != 0:
                subprocess.run(["sudo", "-n", "systemctl", "reboot"], capture_output=True, text=True, timeout=10, check=False)
        elif sys.platform == "win32":
            subprocess.run(["shutdown", "/r", "/t", "5"], capture_output=True, text=True, timeout=10, check=False)
        elif sys.platform == "darwin":
            subprocess.run(["sudo", "-n", "shutdown", "-r", "now"], capture_output=True, text=True, timeout=10, check=False)
    except Exception as exc:
        LOGGER.warning("执行主机重启失败：%s", exc)


def schedule_host_reboot(app_state: Any, channel_id: str, peer_id: str, store: Any) -> str:
    policy = get_ops_policy(app_state.workspace)
    if not policy["enabled"] or not policy["allow_reboot"]:
        return "本机尚未开启远程运维或未授权远程重启电脑；请先在本机 Mica「设置 → 手机 → 远程运维」中开启。"
    store.log_delivery(channel_id, peer_id, "ops_reboot", ref_id=_now()[:19], status="ok")
    timer = threading.Timer(2.5, _do_reboot_os)
    timer.daemon = True
    timer.start()
    return (
        "🔄 主机重启指令已下发，电脑将在约 3 秒后开始重启。\n"
        "重启期间服务将短暂离线；若为无桌面权限受限环境，需预先为当前用户配置 `systemctl reboot` 免密或 polkit 授权。"
    )
