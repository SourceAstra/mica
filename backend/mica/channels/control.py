"""IM 对话式控制面：双层解析（确定性快轨 + LLM 结构化兜底）、白名单运维与 60 秒二次确认。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from typing import Any

from mica.channels.ops import (
    PendingConfirmStore,
    collect_health_report,
    execute_service_op,
    find_registered_service,
    get_ops_policy,
    list_models_text,
    schedule_host_reboot,
    switch_active_model,
)
from mica.channels.push import get_push_policy, update_push_policy
from mica.knowledge.workspace import WorkspaceError
from mica.remote import (
    detect_private_ips,
    get_remote_access_config,
    public_base_url,
    update_remote_access_config,
)

LOGGER = logging.getLogger(__name__)

_REMOTE_ALIASES = ("远程访问", "远程放问", "远程直连", "私有访问", "手机访问", "easytier", "私网访问")
_ENABLE_VERBS = ("打开", "开启", "启用", "启动", "恢复", "连接")
_DISABLE_VERBS = ("关闭", "关掉", "停用", "禁用", "停止", "取消", "暂停", "断开", "别推", "不要推")
_RESTART_VERBS = ("重启", "重新启动", "重连")

_CONTROL_CUE_RE = re.compile(
    r"(打开|开启|启用|关闭|关掉|停用|禁用|暂停|恢复|重启|重连|改到|改为|改成|调到|调成|设为|修改|配置|设置|切换|别推|不要推|免打扰|安静时段|远程|放问|推送|阈值|上限|输出语言|立即采集|刷新简报|自治|体检|诊断|模型|确认)"
)
_IP_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})(?:/(\d{1,2}))?\b")
_PORT_RE = re.compile(r"(?:端口|port)[:：\s]*(\d{4,5})", re.I)
_HHMM_RE = re.compile(r"(\d{1,2})[:：](\d{2})")
_RANGE_HHMM_RE = re.compile(r"(\d{1,2}[:：]\d{2})\s*(?:到|至|-|~|—)\s*(\d{1,2}[:：]\d{2})")
_CONFIRM_RE = re.compile(r"^(?:确认|确定|confirm)\s*(\d{4})$", re.I)
_CANCEL_RE = re.compile(r"^(?:取消|放弃|cancel)$", re.I)

_LANG_MAP: list[tuple[tuple[str, ...], str]] = [
    (("简体中文", "中文", "汉语"), "zh-CN"),
    (("繁体中文", "繁體"), "zh-TW"),
    (("英文", "英语", "english"), "en"),
    (("日文", "日语"), "ja"),
    (("韩文", "韩语"), "ko"),
    (("跟随来源", "原语言", "来源语言"), "source"),
]

_CHANNEL_SAFE_FIELDS = frozenset(
    {
        "push_daily_briefing",
        "push_t0_signals",
        "push_inbox_digest",
        "push_weekly_review",
        "briefing_card_limit",
    }
)

_WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_LLM_SYSTEM_PROMPT = """你是 Mica 个人知识系统的 IM 配置与运维指令解析器。
当用户要求查看/修改 Mica 配置或执行合法手机运维动作时，仅输出严格 JSON，不要输出任何额外解释或 Markdown。

允许的 action 与 params 白名单：
1. {"action": "status", "params": {}} — 查看当前运行配置与状态
2. {"action": "ops.health", "params": {}} — 本机 CPU/内存/磁盘、Mica 与通道健康体检
3. {"action": "model.list", "params": {}} — 查看模型池可用模型
4. {"action": "model.switch", "params": {"query": "模型名或序号"}} — 切换默认主模型
5. {"action": "remote.enable", "params": {"bind_ip": "可选IP", "bind_port": 可选整数, "allowed_cidrs": ["可选CIDR"]}} — 开启 A2 私有远程访问及联动组网服务
6. {"action": "remote.restart", "params": {}} — 重启远程访问桥接及联动 EasyTier 服务
7. {"action": "remote.disable", "params": {}} — 关闭私有远程访问及联动组网服务
8. {"action": "push.update", "params": {"enabled": bool, "daily_time": "HH:MM", "skip_empty_daily": bool, "t0_min_score": float(6.0-10.0), "t0_include_conflict": bool, "t0_daily_cap": int(0-20), "inbox_time": "HH:MM", "weekly_weekday": int(0-6,0=周一), "weekly_time": "HH:MM", "quiet_start": "HH:MM", "quiet_end": "HH:MM"}} — 修改全局主动推送日程与防打扰规则
9. {"action": "push.run_now", "params": {}} — 立即检查并推送一次
10. {"action": "channel.update", "params": {"channel_id": "feishu或weixin(不提则留空)", "push_daily_briefing": bool, "push_t0_signals": bool, "push_inbox_digest": bool, "push_weekly_review": bool, "briefing_card_limit": int(1-10)}} — 修改某 IM 通道推送订阅项
11. {"action": "autonomy.set", "params": {"mode": "auto_default"|"manual_strict"}} — 切换自治模式
12. {"action": "language.set", "params": {"language": "zh-CN"|"zh-TW"|"en"|"ja"|"ko"|"source"}} — 修改输出语言
13. {"action": "briefing.refresh", "params": {}} — 刷新今日简报
14. {"action": "discovery.collect", "params": {}} — 立即采集订阅源
15. {"action": "ops.service", "params": {"name": "服务代号或名称", "op": "status"|"start"|"restart"|"stop"}} — 操作预登记的本机服务
16. {"action": "ops.reboot", "params": {}} — 重启宿主机电脑（后端强制 60 秒 4 位验证码二次确认）

若用户输入不是系统配置或运维指令（而是知识问答或普通聊天），必须返回：{"action": "none", "params": {}}。"""


def _norm_hhmm(raw: str) -> str:
    m = _HHMM_RE.search(raw)
    if not m:
        return ""
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return ""
    return f"{hh:02d}:{mm:02d}"


def _has_any(text: str, words: tuple[str, ...]) -> bool:
    return any(w in text for w in words)


class ChannelController:
    def __init__(self, app_state: Any, store: Any, hub: Any):
        self.state = app_state
        self.store = store
        self.hub = hub
        self.confirm = PendingConfirmStore()

    @staticmethod
    def looks_like_control(text: str) -> bool:
        return bool(_CONTROL_CUE_RE.search(text))

    def parse_fast(
        self, text: str, current_channel_id: str, *, peer_id: str = ""
    ) -> tuple[str, dict[str, Any]] | None:
        clean = text.strip()
        low = clean.lower()

        m_conf = _CONFIRM_RE.match(clean)
        if m_conf:
            return "ops.confirm", {"code": m_conf.group(1)}
        if _CANCEL_RE.match(clean) and peer_id and self.confirm.has_pending(current_channel_id, peer_id):
            return "ops.cancel", {}

        if low in ("查看配置", "当前配置", "系统配置", "查看设置", "系统状态", "当前状态", "状态", "/config", "/status"):
            return "status", {}

        if low in ("体检", "系统体检", "健康检查", "诊断", "系统诊断", "电脑状态", "/health"):
            return "ops.health", {}

        if low in ("查看模型", "模型列表", "模型池", "有哪些模型", "/models"):
            return "model.list", {}

        m_switch = re.match(r"^(?:切换|换|改|使用|切到)(?:默认)?模型(?:为|成|到)?\s+(.+)$", clean)
        if m_switch:
            return "model.switch", {"query": m_switch.group(1).strip()}

        if low in ("立即采集", "马上采集", "采集一次", "/collect"):
            return "discovery.collect", {}

        if low in ("刷新简报", "重新生成简报", "更新简报", "生成简报"):
            return "briefing.refresh", {}

        if low in ("立即推送", "检查推送", "立即主动推送", "主动推送一次"):
            return "push.run_now", {}

        # 远程访问 / EasyTier 开关与重启
        if _has_any(low, _REMOTE_ALIASES):
            if _has_any(low, _RESTART_VERBS):
                return "remote.restart", {}
            has_dis = _has_any(low, _DISABLE_VERBS)
            has_en = _has_any(low, _ENABLE_VERBS)
            if has_dis and not has_en:
                return "remote.disable", {}
            if has_en:
                params: dict[str, Any] = {}
                m_ip = _IP_RE.search(clean)
                if m_ip:
                    params["bind_ip"] = m_ip.group(1)
                    if m_ip.group(2):
                        params["allowed_cidrs"] = [f"{m_ip.group(1)}/{m_ip.group(2)}"]
                m_port = _PORT_RE.search(clean)
                if m_port:
                    params["bind_port"] = int(m_port.group(1))
                return "remote.enable", params

        # 重启宿主机电脑（严格匹配避免误伤文章问题）
        if _has_any(low, ("重启电脑", "重新启动电脑", "重启主机", "重启机器", "重启服务器", "把电脑重启", "帮我重启电脑")):
            return "ops.reboot", {}

        # 预登记本机服务启停/重启/查状态
        svc = find_registered_service(self.state.workspace, clean)
        if svc is not None:
            if _has_any(low, _RESTART_VERBS):
                return "ops.service", {"name": svc["name"], "op": "restart"}
            if _has_any(low, ("启动", "开启", "打开")):
                return "ops.service", {"name": svc["name"], "op": "start"}
            if _has_any(low, ("停止", "关闭", "关掉", "停用")):
                return "ops.service", {"name": svc["name"], "op": "stop"}
            if "状态" in clean:
                return "ops.service", {"name": svc["name"], "op": "status"}

        # 分通道订阅项（明确提到推送类别 + 开/关）
        sub_patch: dict[str, Any] = {}
        target_cid = "weixin" if "微信" in clean else ("feishu" if "飞书" in clean else current_channel_id)
        is_enable = _has_any(low, _ENABLE_VERBS)
        is_disable = _has_any(low, _DISABLE_VERBS)
        if is_enable ^ is_disable:
            flag = is_enable
            if any(k in low for k in ("t0", "高优", "实时信号", "即时信号")):
                sub_patch["push_t0_signals"] = flag
            if any(k in low for k in ("待审", "收件箱")):
                sub_patch["push_inbox_digest"] = flag
            if any(k in low for k in ("周报", "每周复盘", "趋势复盘")):
                sub_patch["push_weekly_review"] = flag
            if any(k in low for k in ("每日简报", "每天简报", "每日推送")) and not _HHMM_RE.search(clean):
                sub_patch["push_daily_briefing"] = flag
            if sub_patch:
                sub_patch["channel_id"] = target_cid
                return "channel.update", sub_patch

        if any(k in low for k in ("主动推送", "自动推送", "定时推送")) and (is_enable ^ is_disable):
            return "push.update", {"enabled": is_enable}

        if any(k in low for k in ("安静时段", "免打扰", "勿扰")):
            if _has_any(low, ("关闭", "取消", "停用")):
                return "push.update", {"quiet_start": "00:00", "quiet_end": "00:00"}
            m_rng = _RANGE_HHMM_RE.search(clean)
            if m_rng:
                qs = _norm_hhmm(m_rng.group(1))
                qe = _norm_hhmm(m_rng.group(2))
                if qs and qe:
                    return "push.update", {"quiet_start": qs, "quiet_end": qe}

        hhmm = _norm_hhmm(clean)
        if hhmm and _has_any(low, ("改到", "改为", "调到", "调成", "设为", "时间")):
            if any(k in low for k in ("收件箱", "待审")):
                return "push.update", {"inbox_time": hhmm}
            if any(k in low for k in ("简报", "日报", "早上", "每天", "每日")):
                return "push.update", {"daily_time": hhmm}

        m_score = re.search(r"(?:t0|高优).*(?:阈值|分数|评分).*?(\d+(?:\.\d+)?)", low)
        if m_score:
            return "push.update", {"t0_min_score": float(m_score.group(1))}
        m_cap = re.search(r"(?:t0|高优|实时).*(?:上限|最多).*?(\d{1,2})", low)
        if m_cap:
            return "push.update", {"t0_daily_cap": int(m_cap.group(1))}

        if "严格手动" in clean or ("自治" in clean and "手动" in clean):
            return "autonomy.set", {"mode": "manual_strict"}
        if "默认自动" in clean or ("自治" in clean and "自动" in clean):
            return "autonomy.set", {"mode": "auto_default"}

        if any(k in low for k in ("输出语言", "写作语言", "切换语言", "语言改", "语言设")):
            for keys, code in _LANG_MAP:
                if any(k in low for k in keys):
                    return "language.set", {"language": code}

        return None

    def parse_llm(self, text: str, current_channel_id: str) -> tuple[str, dict[str, Any]] | None:
        try:
            sys_prompt = f"{_LLM_SYSTEM_PROMPT}\n当前对话所在通道：{current_channel_id}"
            res = self.state.settings.invoke_pool_model(
                app="chat",
                usage_app="im_control",
                system=sys_prompt,
                messages=[{"role": "user", "content": text}],
            )
            raw = str(res.get("reply") or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```[^\n]*\n?", "", raw)
                raw = re.sub(r"\n?```$", "", raw).strip()
            start = raw.find("{")
            end = raw.rfind("}")
            if start == -1 or end == -1 or end <= start:
                return None
            parsed = json.loads(raw[start : end + 1])
            if not isinstance(parsed, dict):
                return None
            action = str(parsed.get("action") or "").strip()
            params = parsed.get("params")
            if action == "none" or not action or action in ("ops.confirm", "ops.cancel"):
                return None
            if not isinstance(params, dict):
                params = {}
            return action, params
        except Exception as exc:
            LOGGER.debug("IM LLM 配置意图解析回退：%s", exc)
            return None

    def _reconfigure_remote_sync(self, *, service_action: str = "") -> dict[str, Any]:
        loop = getattr(self.state, "main_loop", None)
        bridge = getattr(self.state, "remote_bridge", None)
        if loop is None or bridge is None:
            return {"state": "unknown", "error": ""}
        fut = asyncio.run_coroutine_threadsafe(bridge.reconfigure(service_action=service_action), loop)
        return fut.result(timeout=15)

    def _pick_unique_vpn_ip(self) -> dict[str, str] | None:
        detected = detect_private_ips()
        if not detected:
            return None
        vpn_hits = [
            d
            for d in detected
            if d["iface"].lower().startswith(("et", "easytier", "wg", "tailscale", "zt"))
            or d["ip"].startswith("10.126.")
            or ipaddress.ip_address(d["ip"]) in ipaddress.ip_network("100.64.0.0/10")
        ]
        if len(vpn_hits) == 1:
            return vpn_hits[0]
        if len(detected) == 1:
            return detected[0]
        return None

    def _format_status(self) -> str:
        rcfg = get_remote_access_config(self.state.workspace)
        rstatus = self.state.remote_bridge.status() if hasattr(self.state, "remote_bridge") else rcfg
        ppolicy = get_push_policy(self.state.workspace)
        ops_cfg = get_ops_policy(self.state.workspace)
        autonomy = self.state.settings.get_autonomy()["value"]["mode"]
        lang = self.state.settings.get_output_language()["value"]["language"]

        lines = ["⚙️ Mica 当前运行配置：", ""]
        svc_hint = (
            f" | 联动服务 {rstatus.get('service_unit')}({rstatus.get('service_state') or '-'})"
            if rstatus.get("service_unit")
            else ""
        )
        if rcfg["enabled"]:
            err = f"（{rstatus.get('error')}）" if rstatus.get("error") else ""
            lines.append(
                f"• 私有远程访问：已开启 | {public_base_url(self.state.workspace)} | 状态={rstatus.get('state', '-')}{svc_hint}{err}"
            )
        else:
            lines.append(f"• 私有远程访问：已关闭（仅限本机访问）{svc_hint}")

        quiet_desc = (
            "已关闭"
            if ppolicy["quiet_start"] == ppolicy["quiet_end"]
            else f"{ppolicy['quiet_start']}–{ppolicy['quiet_end']}"
        )
        lines.append(
            f"• 全局主动推送：{'开启' if ppolicy['enabled'] else '暂停'} | "
            f"简报 {ppolicy['daily_time']} | 收件箱 {ppolicy['inbox_time']} | "
            f"周报 {_WEEKDAY_NAMES[ppolicy['weekly_weekday']]} {ppolicy['weekly_time']} | "
            f"T0 >= {ppolicy['t0_min_score']} (上限 {ppolicy['t0_daily_cap']}/天) | "
            f"安静 {quiet_desc}"
        )

        for detail in self.hub.list_channels():
            m, c, s = detail["manifest"], detail["config"], detail["status"]
            subs = [
                lbl
                for key, lbl in (
                    ("push_daily_briefing", "每日简报"),
                    ("push_t0_signals", "T0信号"),
                    ("push_inbox_digest", "待审"),
                    ("push_weekly_review", "周报"),
                )
                if c.get(key)
            ]
            state_txt = "在线" if s.get("connected") else ("已启用" if c.get("enabled") else "未启用")
            lines.append(f"• 通道[{m['name']}]：{state_txt} | 推送内容：{('、'.join(subs) or '无')}（上限 {c.get('briefing_card_limit', 5)} 条）")

        svc_names = "、".join(s["name"] for s in ops_cfg["services"]) or "无"
        ops_state = "已开启" if ops_cfg["enabled"] else "已关闭"
        lines.append(
            f"• 远程运维：{ops_state} | 重启电脑={'允许(60秒确认)' if ops_cfg['allow_reboot'] else '未授权'} | 服务={svc_names}"
        )
        lines.append(f"• 自治模式：{'默认自动' if autonomy == 'auto_default' else '严格手动'} | 输出语言：{lang}")
        return "\n".join(lines)

    def _execute_confirmed(
        self, action: str, params: dict[str, Any], *, current_channel_id: str, peer_id: str
    ) -> str:
        if action == "ops.reboot":
            return schedule_host_reboot(self.state, current_channel_id, peer_id, self.store)

        if action == "ops.service":
            return execute_service_op(
                self.state,
                name=str(params.get("name") or ""),
                op=str(params.get("op") or "status"),
            )

        if action == "remote.restart":
            cur = get_remote_access_config(self.state.workspace)
            if not cur.get("bind_ip") or not cur.get("allowed_cidrs"):
                return "尚未配置远程访问 IP 与允许网段，请先发送「打开远程访问 <IP>」。"
            cfg = update_remote_access_config(
                self.state.workspace,
                {**cur, "enabled": True, "mode": "private_cidr"},
            )
            st = self._reconfigure_remote_sync(service_action="restart")
            notes = []
            if st.get("error"):
                notes.append(f"桥接：{st['error']}")
            if st.get("service_error"):
                notes.append(st["service_error"])
            tail = "\n⚠️ " + "；".join(notes) if notes else ""
            svc_line = f"\n• 联动服务：{st['service_unit']}（{st.get('service_state') or '-'}）" if st.get("service_unit") else ""
            return (
                f"✅ 已重启 A2 私有远程访问\n"
                f"• 访问地址：{cfg['public_base_url']}\n"
                f"• 桥接状态：{st.get('state', '-')}{svc_line}{tail}"
            )

        return "未定义的高危确认动作。"

    def execute(
        self,
        action: str,
        params: dict[str, Any],
        *,
        current_channel_id: str,
        peer_id: str = "",
    ) -> str:
        if action == "ops.confirm":
            op, err = self.confirm.consume(current_channel_id, peer_id, str(params.get("code") or ""))
            if op is None:
                return err
            self.store.log_delivery(current_channel_id, peer_id, "ops_confirm", ref_id=op.action, status="ok")
            return self._execute_confirmed(op.action, op.params, current_channel_id=current_channel_id, peer_id=peer_id)

        if action == "ops.cancel":
            cancelled = self.confirm.cancel(current_channel_id, peer_id)
            return "已取消待确认的高危操作。" if cancelled else "当前没有待取消的操作。"

        if action == "status":
            return self._format_status()

        if action == "ops.health":
            if not get_ops_policy(self.state.workspace)["enabled"]:
                return "手机远程运维总开关当前已关闭；请先在本机 Mica「设置 → 手机 → 远程运维」中开启。"
            return collect_health_report(self.state, self.hub)

        if action == "model.list":
            return list_models_text(self.state)

        if action == "model.switch":
            return switch_active_model(self.state, str(params.get("query") or ""))

        if action == "ops.reboot":
            ops_cfg = get_ops_policy(self.state.workspace)
            if not ops_cfg["enabled"]:
                return "手机远程运维总开关当前已关闭；请先在本机 Mica「设置 → 手机 → 远程运维」中开启。"
            if not ops_cfg["allow_reboot"]:
                return "本机尚未授权通过手机重启电脑；请先在本机 Mica「设置 → 手机 → 远程运维」开启授权。"
            pending = self.confirm.issue(
                current_channel_id,
                peer_id,
                action="ops.reboot",
                params={},
                summary="重启宿主机电脑",
            )
            return (
                "⚠️ 高危确认：即将【重启宿主机电脑】\n"
                f"请在 60 秒内回复「确认 {pending.code}」执行重启，或回复「取消」放弃。"
            )

        if action == "ops.service":
            ops_cfg = get_ops_policy(self.state.workspace)
            if not ops_cfg["enabled"]:
                return "手机远程运维总开关当前已关闭；请先在本机 Mica「设置 → 手机 → 远程运维」中开启。"
            name = str(params.get("name") or "").strip()
            op_kind = str(params.get("op") or "status").strip().lower()
            if op_kind not in ("status", "start", "restart", "stop"):
                return "不支持的服务操作（仅支持 status/start/restart/stop）。"
            svc = find_registered_service(self.state.workspace, name)
            if svc is None:
                return f"未找到已登记的运维服务「{name}」；请在本地 Mica「设置 → 手机 → 远程运维」先勾选授权。"
            if op_kind == "status":
                return execute_service_op(self.state, name=svc["name"], op="status")
            pending = self.confirm.issue(
                current_channel_id,
                peer_id,
                action="ops.service",
                params={"name": svc["name"], "op": op_kind},
                summary=f"{op_kind} {svc['label']} ({svc['unit']})",
            )
            return (
                f"⚠️ 二次确认：即将对服务「{svc['label']}」（`{svc['unit']}`）执行 `{op_kind}`\n"
                f"请在 60 秒内回复「确认 {pending.code}」执行，或回复「取消」放弃。"
            )

        if action == "remote.restart":
            cur = get_remote_access_config(self.state.workspace)
            if cur.get("service_unit"):
                pending = self.confirm.issue(
                    current_channel_id,
                    peer_id,
                    action="remote.restart",
                    params={},
                    summary=f"重启远程访问与 {cur['service_unit']}",
                )
                return (
                    f"⚠️ 二次确认：即将重启远程访问及联动服务 `{cur['service_unit']}`\n"
                    f"请在 60 秒内回复「确认 {pending.code}」执行，或回复「取消」放弃。"
                )
            return self._execute_confirmed("remote.restart", {}, current_channel_id=current_channel_id, peer_id=peer_id)

        if action == "remote.enable":
            cur = get_remote_access_config(self.state.workspace)
            bind_ip = str(params.get("bind_ip") or cur.get("bind_ip") or "").strip()
            bind_port = int(params.get("bind_port") or cur.get("bind_port") or 8961)
            cidrs = params.get("allowed_cidrs") or cur.get("allowed_cidrs") or []
            base_url = str(params.get("public_base_url") or cur.get("public_base_url") or "").strip()

            if not bind_ip:
                picked = self._pick_unique_vpn_ip()
                if picked is None:
                    detected = detect_private_ips()
                    if not detected:
                        return "当前未探测到可用的私网或 EasyTier 虚拟网卡 IP；请先启动 EasyTier（或配置联动服务），或回复「打开远程访问 10.126.126.1」。"
                    cand_lines = "\n".join(f"• {d['iface']}: {d['ip']} ({d['cidr']})" for d in detected)
                    return (
                        "本机存在多个私网地址且暂未识别到唯一 EasyTier 虚拟网卡，请指定需要监听的 IP：\n"
                        f"{cand_lines}\n\n回复「打开远程访问 <IP>」即可立即开启。"
                    )
                bind_ip = picked["ip"]
                if not cidrs:
                    cidrs = [picked["cidr"]]
            elif not cidrs:
                try:
                    net = ipaddress.ip_network(f"{bind_ip}/24", strict=False)
                    cidrs = [str(net)]
                except ValueError as exc:
                    raise WorkspaceError(f"无效 IP 地址：{bind_ip}", 422) from exc

            if not base_url:
                base_url = f"http://{bind_ip}:{bind_port}"

            cfg = update_remote_access_config(
                self.state.workspace,
                {
                    "enabled": True,
                    "mode": "private_cidr",
                    "bind_ip": bind_ip,
                    "bind_port": bind_port,
                    "allowed_cidrs": cidrs,
                    "public_base_url": base_url,
                },
            )
            st = self._reconfigure_remote_sync(service_action="start")
            notes = []
            if st.get("error"):
                notes.append(st["error"])
            if st.get("service_error"):
                notes.append(st["service_error"])
            tail = "\n⚠️ " + "；".join(notes) if notes else ""
            svc_line = f"\n• 联动服务：{st['service_unit']}（{st.get('service_state') or '-'}）" if st.get("service_unit") else ""
            return (
                f"✅ 已开启 A2 私有远程访问\n"
                f"• 访问地址：{cfg['public_base_url']}\n"
                f"• 允许网段：{', '.join(cfg['allowed_cidrs'])}\n"
                f"• 桥接状态：{st.get('state', '-')}{svc_line}{tail}"
            )

        if action == "remote.disable":
            update_remote_access_config(self.state.workspace, {"enabled": False, "mode": "off"})
            st = self._reconfigure_remote_sync(service_action="stop")
            svc_line = f"（联动服务 {st['service_unit']} 状态：{st.get('service_state') or '-'}）" if st.get("service_unit") else ""
            svc_err = f"\n⚠️ {st['service_error']}" if st.get("service_error") else ""
            return f"✅ 已关闭 A2 私有远程访问，当前工作区已恢复仅限本机回环访问。{svc_line}{svc_err}"

        if action == "push.update":
            allowed = {
                "enabled",
                "daily_time",
                "skip_empty_daily",
                "t0_min_score",
                "t0_include_conflict",
                "t0_daily_cap",
                "inbox_time",
                "weekly_weekday",
                "weekly_time",
                "quiet_start",
                "quiet_end",
            }
            patch = {k: v for k, v in params.items() if k in allowed}
            if not patch:
                return "未识别到需要修改的推送规则参数；可发送「查看配置」确认当前设置。"
            updated = update_push_policy(self.state.workspace, patch)
            quiet_desc = (
                "已关闭"
                if updated["quiet_start"] == updated["quiet_end"]
                else f"{updated['quiet_start']}–{updated['quiet_end']}"
            )
            return (
                f"✅ 已更新全局主动推送规则\n"
                f"• 状态：{'启用' if updated['enabled'] else '暂停'}\n"
                f"• 每日简报：{updated['daily_time']} | 收件箱：{updated['inbox_time']}\n"
                f"• T0 高优：评分 >= {updated['t0_min_score']}，每日上限 {updated['t0_daily_cap']} 条\n"
                f"• 安静时段：{quiet_desc}"
            )

        if action == "push.run_now":
            res = self.hub.run_push_tick(force=True)
            return f"✅ 已执行主动推送检查：发送 {res.get('sent', 0)} 条，失败 {res.get('errors', 0)} 条。"

        if action == "channel.update":
            target_cid = str(params.get("channel_id") or current_channel_id).strip()
            plugin = self.hub.get_plugin(target_cid)
            if plugin is None:
                return f"未找到通道插件：{target_cid}"
            patch = {k: v for k, v in params.items() if k in _CHANNEL_SAFE_FIELDS}
            if not patch:
                return "未识别到可修改的推送订阅字段（仅支持简报/T0/待审/周报开关与条数上限）。"
            cfg = self.store.update_config(plugin.manifest, patch, validator=plugin.validate_config)
            subs = [
                label
                for key, label in (
                    ("push_daily_briefing", "每日简报"),
                    ("push_t0_signals", "T0 高优信号"),
                    ("push_inbox_digest", "待审收件箱"),
                    ("push_weekly_review", "每周复盘"),
                )
                if cfg.get(key)
            ]
            return (
                f"✅ 已更新「{plugin.manifest.name}」主动推送内容\n"
                f"• 当前开启：{('、'.join(subs) or '全部关闭')}\n"
                f"• 简报条数上限：{cfg.get('briefing_card_limit', 5)} 条"
            )

        if action == "autonomy.set":
            mode = str(params.get("mode") or "")
            self.state.settings.set_autonomy(mode=mode)
            return f"✅ 已将自治模式切换为：{'默认自动演进' if mode == 'auto_default' else '严格手动'}。"

        if action == "language.set":
            lang = str(params.get("language") or "")
            cur = self.state.settings.get_output_language()
            self.state.settings.update_output_language(
                {
                    "language": lang,
                    "private_model_uid": cur["value"].get("private_model_uid", ""),
                    "revision_id": cur["revision_id"],
                }
            )
            return f"✅ 已将全局输出语言切换为：{lang}。"

        if action == "briefing.refresh":
            res = self.state.briefing.build_due(force=True, synthesize=True)
            cnt = len(res.get("signals") or [])
            return f"✅ 今日简报已重新聚簇与合成，当前共 {cnt} 条精选信号；发送「今日简报」即可查看。"

        if action == "discovery.collect":
            self.hub.submit(self.state.discovery.collect_due)
            return "✅ 已在后台启动订阅源采集，新信号经筛选后会加入今日简报（若开启 T0 推送将自动下发）。"

        return "暂不支持通过对话执行该操作（安全白名单已拦截）。"
