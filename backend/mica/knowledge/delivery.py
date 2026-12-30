"""分级送达引擎（T0–T3）、缺口点破、受限通知去敏（P01）与一次性反馈短链。"""

from __future__ import annotations

from .output_language import workspace_words
from .worker_settings import get_settings as get_worker_settings

import hashlib
import hmac
import html
import json
import os
import re
import secrets
import smtplib
from mica.ingest.http_client import build_http_client
from mica.platform_compat import file_lock
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any, Callable

from mica.knowledge.sources import public_url
from mica.knowledge.usage import ARTICLE_VERDICTS, canonical_verdict
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

CHANNEL_ADAPTERS = ("webhook", "smtp", "private_rss", "daily_markdown")
WEBHOOK_TEMPLATES = ("feishu", "wecom", "dingtalk", "slack", "generic")
DEFAULT_RULES = {
    "t0_daily_cap": 2,
    "t1_daily_cap": 5,
    "t1_time": "08:00",
    "t2_weekday": 0,
    "t2_time": "08:30",
    "quiet_start": "22:00",
    "quiet_end": "08:00",
    "timezone": "Asia/Shanghai",
    "enabled_rules": ["R1", "R2", "R3", "R4", "R5"],
}


class DeliveryStore:
    def __init__(
        self,
        workspace: WorkspaceStore,
        settings: Any,
        usage: Any,
        *,
        rate_article: Callable[..., dict[str, Any]],
    ):
        self.workspace = workspace
        self.settings = settings
        self.usage = usage
        self.rate_article = rate_article

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS delivery_channels (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    adapter TEXT NOT NULL,
                    template TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    privacy TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    token TEXT,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS delivery_rules (
                    id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS delivery_items (
                    id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    tier TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    source_ref TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    release_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    gap_hint TEXT NOT NULL,
                    gap_target_ref TEXT,
                    is_restricted INTEGER NOT NULL DEFAULT 0,
                    urgent INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL,
                    scheduled_after TEXT,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS delivery_receipts (
                    id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    state TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    detail TEXT NOT NULL,
                    at TEXT NOT NULL,
                    UNIQUE(idempotency_key, channel_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS feedback_tokens (
                    token TEXT PRIMARY KEY,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    release_id TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    rule_id TEXT,
                    expires_at TEXT NOT NULL,
                    used_at TEXT
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS delivery_proposals (
                    id TEXT PRIMARY KEY,
                    rule_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "INSERT OR IGNORE INTO delivery_rules VALUES ('default',?,?)",
                (_json(DEFAULT_RULES), _now()),
            )

    def _hmac_key(self) -> bytes:
        sec = self.settings._read_secrets()
        key = sec.get("feedback_hmac_key")
        if not key:
            key = secrets.token_hex(32)
            self.settings._write_secret("feedback_hmac_key", key)
        return key.encode("utf-8")

    def get_rules(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            row = db.execute("SELECT payload, updated_at FROM delivery_rules WHERE id='default'").fetchone()
        return {"rules": json.loads(row["payload"]), "updated_at": row["updated_at"]}

    def update_rules(self, payload: dict[str, Any]) -> dict[str, Any]:
        current = self.get_rules()["rules"]
        t0_cap = payload.get("t0_daily_cap", current["t0_daily_cap"])
        t1_cap = payload.get("t1_daily_cap", current["t1_daily_cap"])
        if type(t0_cap) is not int or not 0 <= t0_cap <= 10:
            raise WorkspaceError("T0 每日上限须在 0–10 之间", 422)
        if type(t1_cap) is not int or not 1 <= t1_cap <= 20:
            raise WorkspaceError("T1 每日上限须在 1–20 之间", 422)
        updated = {
            **current,
            "t0_daily_cap": t0_cap,
            "t1_daily_cap": t1_cap,
            "t1_time": str(payload.get("t1_time", current["t1_time"]))[:5],
            "t2_weekday": int(payload.get("t2_weekday", current["t2_weekday"])) % 7,
            "t2_time": str(payload.get("t2_time", current["t2_time"]))[:5],
            "quiet_start": str(payload.get("quiet_start", current["quiet_start"]))[:5],
            "quiet_end": str(payload.get("quiet_end", current["quiet_end"]))[:5],
            "timezone": str(payload.get("timezone", current["timezone"]))[:64],
            "enabled_rules": [
                r
                for r in payload.get("enabled_rules", current["enabled_rules"])
                if r in ("R1", "R2", "R3", "R4", "R5")
            ],
        }
        try:
            ZoneInfo(updated["timezone"])
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise WorkspaceError("送达时区无效", 422) from exc
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO delivery_rules VALUES ('default',?,?)",
                (_json(updated), _now()),
            )
        return self.get_rules()

    def list_channels(self) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM delivery_channels ORDER BY created_at DESC"
            ).fetchall()
        out = []
        for r in rows:
            cfg = json.loads(r["config_json"])
            if "smtp_password" in cfg:
                cfg.pop("smtp_password", None)
            out.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "adapter": r["adapter"],
                    "template": r["template"],
                    "config": cfg,
                    "privacy": r["privacy"],
                    "enabled": bool(r["enabled"]),
                    "token": r["token"],
                    "consecutive_failures": r["consecutive_failures"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def create_channel(
        self,
        *,
        name: str,
        adapter: str,
        template: str = "generic",
        config: dict[str, Any] | None = None,
        privacy: str = "summary",
        enabled: bool = True,
    ) -> dict[str, Any]:
        name = name.strip()
        if not name or len(name) > 200:
            raise WorkspaceError("渠道名称须为1至200字符", 422)
        if adapter not in CHANNEL_ADAPTERS:
            raise WorkspaceError("不支持的推送渠道类型", 422)
        if template not in WEBHOOK_TEMPLATES:
            raise WorkspaceError("不支持的 Webhook 模板", 422)
        if privacy not in ("summary", "full", "generic_only"):
            raise WorkspaceError("渠道隐私级别无效", 422)
        cfg = dict(config or {})
        channel_id = _id()
        token = None
        if adapter == "webhook":
            cfg["url"] = public_url(str(cfg.get("url", "")))
        elif adapter == "smtp":
            for req_field in ("host", "to_email"):
                if not str(cfg.get(req_field, "")).strip():
                    raise WorkspaceError("SMTP 渠道必须提供 host 与收件人地址", 422)
            cfg["port"] = int(cfg.get("port", 465))
            if cfg.get("password"):
                self.settings._write_secret(f"smtp_password_{channel_id}", str(cfg.pop("password")))
        elif adapter == "private_rss":
            token = secrets.token_urlsafe(24)
        elif adapter == "daily_markdown":
            cfg["sub_dir"] = "daily"

        ts = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO delivery_channels VALUES (?,?,?,?,?,?,?,?,0,?,?)",
                (
                    channel_id,
                    name,
                    adapter,
                    template,
                    _json(cfg),
                    privacy,
                    int(bool(enabled)),
                    token,
                    ts,
                    ts,
                ),
            )
        return next(c for c in self.list_channels() if c["id"] == channel_id)

    def delete_channel(self, channel_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            cur = db.execute("DELETE FROM delivery_channels WHERE id=?", (channel_id,))
            if cur.rowcount == 0:
                raise WorkspaceError("推送渠道不存在", 404)
        return {"deleted": True, "id": channel_id}

    def create_feedback_token(
        self,
        *,
        target_type: str,
        target_id: str,
        release_id: str,
        verdict: str,
        rule_id: str | None = None,
    ) -> str:
        raw_token = secrets.token_urlsafe(18)
        sig = hmac.new(self._hmac_key(), raw_token.encode(), hashlib.sha256).hexdigest()[:16]
        token = f"{raw_token}.{sig}"
        expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(
            timespec="microseconds"
        )
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO feedback_tokens VALUES (?,?,?,?,?,?,?,NULL)",
                (token, target_type, target_id, release_id, verdict, rule_id, expires),
            )
        return token

    def consume_feedback_token(self, token: str) -> dict[str, Any]:
        if "." not in token:
            raise WorkspaceError("反馈链接签名无效", 400)
        raw_token, sig = token.rsplit(".", 1)
        expected = hmac.new(self._hmac_key(), raw_token.encode(), hashlib.sha256).hexdigest()[:16]
        if not hmac.compare_digest(sig, expected):
            raise WorkspaceError("反馈链接签名校验失败", 403)
        with self.workspace.connection(write=True) as db:
            now = _now()
            row = db.execute(
                "SELECT * FROM feedback_tokens WHERE token=?", (token,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("反馈链接不存在", 404)
            if row["used_at"] is not None:
                raise WorkspaceError("该反馈链接已使用并作废", 409)
            if row["expires_at"] < now:
                raise WorkspaceError("该反馈链接已过期（超过7天）", 410)
            record = self.submit_feedback(
                target_type=row["target_type"], target_id=row["target_id"], verdict=row["verdict"],
                release_id=row["release_id"], rule_id=row["rule_id"], actor="delivery_link", connection=db,
            )
            db.execute(
                "UPDATE feedback_tokens SET used_at=? WHERE token=?", (now, token)
            )
            self._check_disturbance(db, row["rule_id"])
        return {"ok": True, "feedback": record}

    def submit_feedback(
        self, *, target_type: str, target_id: str, verdict: str, reason: str = "",
        release_id: str = "", rule_id: str | None = None, actor: str = "user", connection: Any = None,
    ) -> dict[str, Any]:
        if (target_type in ("candidate", "signal_cluster", "item", "knowledge_page")
                and canonical_verdict(verdict, reason) in ARTICLE_VERDICTS):
            record = self.rate_article(
                target_type, target_id, verdict=verdict, reason=reason,
                release_id=release_id, rule_id=rule_id, connection=connection, include_feedback=True,
            )["feedback"]
            return {
                **{key: record[key] for key in ("id", "target_type", "target_id", "verdict", "reason",
                                                "actor", "rule_id", "at", "visibility", "article_key")},
                "evidence": record.get("evidence") or json.loads(record.get("evidence_json") or "null"),
            }
        return self.usage.record_feedback(
            target_type=target_type, target_id=target_id, verdict=verdict, reason=reason,
            release_id=release_id, rule_id=rule_id, actor=actor, connection=connection,
        )

    def decide_proposal(self, proposal_id: str, downgrade: bool) -> dict[str, Any]:
        if type(downgrade) is not bool:
            raise WorkspaceError("请选择是否降低即时提醒频率", 422)
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT rule_id FROM delivery_proposals WHERE id=? AND status='pending'", (proposal_id,)).fetchone()
            if not row:
                raise WorkspaceError("该建议已处理或不存在，请刷新待办", 409)
            if downgrade:
                rules = json.loads(db.execute("SELECT payload FROM delivery_rules WHERE id='default'").fetchone()[0])
                rules["enabled_rules"] = [rule for rule in rules["enabled_rules"] if rule != row["rule_id"]]
                db.execute("UPDATE delivery_rules SET payload=?,updated_at=? WHERE id='default'", (_json(rules), _now()))
            status = "accepted" if downgrade else "declined"
            db.execute("UPDATE delivery_proposals SET status=? WHERE id=?", (status, proposal_id))
            return {"status": status}

    @staticmethod
    def _check_disturbance(db: Any, rule_id: str | None) -> None:
        """连续 5 条同规则 T0 被标不相关时，生成降级建议待办，绝不自动静默。"""
        if rule_id not in DEFAULT_RULES["enabled_rules"]:
            return
        rules = json.loads(db.execute("SELECT payload FROM delivery_rules WHERE id='default'").fetchone()[0])
        if rule_id not in rules["enabled_rules"]:
            return
        rows = db.execute(
            "SELECT verdict FROM feedback_records WHERE rule_id=? ORDER BY at DESC LIMIT 5",
            (rule_id,),
        ).fetchall()
        if len(rows) == 5 and all(r["verdict"] == "irrelevant" for r in rows):
            exists = db.execute(
                "SELECT 1 FROM delivery_proposals WHERE rule_id=? AND status='pending'",
                (rule_id,),
            ).fetchone()
            if not exists:
                db.execute(
                    "INSERT INTO delivery_proposals VALUES (?,?,?,?,'pending',?)",
                    (
                        _id(),
                        rule_id,
                        f"建议将规则 {rule_id} 由 T0 即时提醒降为 T1 每日精选",
                        f"规则 {rule_id} 最近连续 5 条推送被标记为「不相关」，建议降低打扰频率。",
                        _now(),
                    ),
                )

    @staticmethod
    def _in_quiet_hours(rules: dict[str, Any]) -> bool:
        try:
            qs = str(rules.get("quiet_start") or "").strip()
            qe = str(rules.get("quiet_end") or "").strip()
            if not (re.fullmatch(r"\d{2}:\d{2}", qs) and re.fullmatch(r"\d{2}:\d{2}", qe)):
                return False
            now_hm = datetime.now(ZoneInfo(rules.get("timezone") or "Asia/Shanghai")).strftime("%H:%M")
            if qs <= qe:
                return qs <= now_hm < qe
            return now_hm >= qs or now_hm < qe
        except Exception:
            return False

    def _render_payload(self, item: dict[str, Any], channel: dict[str, Any]) -> tuple[str, str]:
        """P01 受限通知去敏：local_only 严禁向第三方渠道发送敏感标题、摘要或私人相关性。"""
        words = workspace_words(self.workspace)
        port = (os.environ.get("MICA_PORT") or "8961").strip() or "8961"
        library_url = f"http://127.0.0.1:{port}/#library"
        is_external = channel["adapter"] in ("webhook", "smtp")
        if bool(item["is_restricted"]) and is_external:
            title = "Mica " + words["change"]
            body = f"{words['scope_local']} ({item['tier']} / {item['rule_id']})\n{library_url}"
            return title, body

        title = f"[{item['tier']} · {item['rule_id']}] {item['title']}"
        lines = [item["summary"]]
        if item.get("gap_hint"):
            lines.append(f"{words['context']}: {item['gap_hint']}")
        lines.append(library_url)
        return title, "\n".join(lines)

    def _send_to_channel(
        self, channel: dict[str, Any], title: str, body: str, idempotency_key: str
    ) -> tuple[str, str]:
        adapter = channel["adapter"]
        cfg = channel["config"]
        if adapter == "daily_markdown":
            daily_dir = self.workspace.root / "exports" / "daily"
            daily_dir.mkdir(parents=True, exist_ok=True)
            stamp = _now()[:10]
            suffix = hashlib.sha256(idempotency_key.encode()).hexdigest()[:8]
            path = daily_dir / f"{stamp}-{suffix}.md"
            content = f"# {title}\n\n{body}\n\n_idempotency_key: {idempotency_key}_\n"
            try:
                with path.open("xb", ) as stream:
                    stream.write(content.encode("utf-8"))
                return "sent", f"已写入 {path.name}"
            except FileExistsError:
                return "sent", f"幂等复用既有文件 {path.name}"

        if adapter == "private_rss":
            return "sent", "已纳入私有 RSS 订阅流"

        if adapter == "webhook":
            url = public_url(str(cfg.get("url", "")))
            tpl = channel["template"]
            if tpl == "feishu":
                payload = {"msg_type": "text", "content": {"text": f"{title}\n\n{body}"}}
            elif tpl in ("wecom", "dingtalk"):
                payload = {"msgtype": "text", "text": {"content": f"{title}\n\n{body}"}}
            elif tpl == "slack":
                payload = {"text": f"*{title}*\n{body}"}
            else:
                payload = {"title": title, "body": body, "idempotency_key": idempotency_key}
            timeout_sec = float(get_worker_settings(self.workspace)["value"]["webhook_timeout_seconds"])
            try:
                with build_http_client(timeout_sec, target_url=url, allow_proxy=True) as client:
                    resp = client.post(
                        url,
                        content=_json(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json", "User-Agent": "Mica/0.1"},
                    )
                    return ("sent", f"HTTP {resp.status_code}") if 200 <= resp.status_code < 300 else ("failed", f"HTTP {resp.status_code}")
            except Exception as exc:
                return "failed", f"Webhook 发送失败：{type(exc).__name__}"

        if adapter == "smtp":
            host = str(cfg.get("host", ""))
            port = int(cfg.get("port", 465))
            user = str(cfg.get("username", ""))
            to_email = str(cfg.get("to_email", ""))
            password = self.settings._read_secrets().get(f"smtp_password_{channel['id']}", "")
            msg = EmailMessage()
            msg["Subject"] = title
            msg["From"] = user or f"mica@{host}"
            msg["To"] = to_email
            msg.set_content(body)
            timeout = get_worker_settings(self.workspace)["value"]["smtp_timeout_seconds"]
            try:
                if port == 465:
                    with smtplib.SMTP_SSL(host, port, timeout=timeout) as smtp:
                        if user and password:
                            smtp.login(user, password)
                        smtp.send_message(msg)
                else:
                    with smtplib.SMTP(host, port, timeout=timeout) as smtp:
                        smtp.starttls()
                        if user and password:
                            smtp.login(user, password)
                        smtp.send_message(msg)
                return "sent", f"SMTP 已投递至 {to_email}"
            except Exception as exc:
                return "failed", f"SMTP 发送失败：{type(exc).__name__}"

        return "failed", "未知适配器"

    def enqueue_item(
        self,
        *,
        tier: str,
        rule_id: str,
        source_ref: str,
        target_type: str,
        target_id: str,
        release_id: str,
        title: str,
        summary: str,
        gap_hint: str,
        gap_target_ref: str | None = None,
        is_restricted: bool = True,
        urgent: bool = False,
    ) -> dict[str, Any]:
        rules = self.get_rules()["rules"]
        zone = ZoneInfo(rules["timezone"])
        today = datetime.now(zone).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        resolved_tier = "T1" if tier == "T0" and rule_id in DEFAULT_RULES["enabled_rules"] and rule_id not in rules["enabled_rules"] else tier
        with self.workspace.connection() as db:
            if resolved_tier == "T0":
                sent_today = db.execute(
                    "SELECT COUNT(*) FROM delivery_items WHERE tier='T0' AND created_at>=?",
                    (today,),
                ).fetchone()[0]
                if sent_today >= int(rules["t0_daily_cap"]):
                    resolved_tier = "T1"
                    summary = f"[T0 超限并入 T1] {summary}"

        idem = hashlib.sha256(
            f"{target_id}|{release_id}|{resolved_tier}|{rule_id}".encode()
        ).hexdigest()
        quiet_delay = (
            resolved_tier == "T0" and not urgent and self._in_quiet_hours(rules)
        )
        item = {
            "id": _id(),
            "idempotency_key": idem,
            "tier": resolved_tier,
            "rule_id": rule_id,
            "source_ref": source_ref,
            "target_type": target_type,
            "target_id": target_id,
            "release_id": release_id,
            "title": title[:300],
            "summary": summary[:800],
            "gap_hint": gap_hint[:400],
            "gap_target_ref": gap_target_ref,
            "is_restricted": bool(is_restricted),
            "urgent": bool(urgent),
            "status": "deferred_quiet" if quiet_delay else "queued",
            "scheduled_after": None,
            "created_at": _now(),
        }
        with self.workspace.connection(write=True) as db:
            existing = db.execute(
                "SELECT * FROM delivery_items WHERE idempotency_key=?", (idem,)
            ).fetchone()
            if existing is not None:
                return dict(existing) | {
                    "is_restricted": bool(existing["is_restricted"]),
                    "urgent": bool(existing["urgent"]),
                }
            db.execute(
                "INSERT INTO delivery_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item["id"],
                    idem,
                    resolved_tier,
                    rule_id,
                    source_ref,
                    target_type,
                    target_id,
                    release_id,
                    item["title"],
                    item["summary"],
                    item["gap_hint"],
                    gap_target_ref,
                    int(bool(is_restricted)),
                    int(bool(urgent)),
                    item["status"],
                    item["scheduled_after"],
                    item["created_at"],
                ),
            )
        if resolved_tier == "T0" and not quiet_delay:
            self.process_outbox(limit=get_worker_settings(self.workspace)["value"]["delivery_background_batch_size"])
        return item

    def on_knowledge_published(self, entry: dict[str, Any]) -> None:
        """知识发布后评估 T0 R1/R2/R5 与 T1，绝不发送基线期产物。"""
        if entry.get("phase") in ("baseline", "baseline_recent"):
            return
        if entry.get("change_kind") == "NO_CHANGE":
            return
        if entry.get("status") not in ("active", "disputed"):
            return

        is_restricted = entry.get("visibility", "local_only") != "public_source"
        domain = entry.get("domain", "")
        change_kind = entry.get("change_kind", "NEW")

        # 检查是否命中活跃工作任务或问题追踪 (R1) / 锁定来源 (R2)
        triggered_rule = ""
        gap_hint = f"命中关注领域「{domain}」"
        gap_target = None

        with self.workspace.connection() as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='feed_sources'"
            ).fetchone():
                src = db.execute(
                    "SELECT id, title FROM feed_sources WHERE locked=1 AND domain=? LIMIT 1",
                    (domain,),
                ).fetchone()
                if src:
                    triggered_rule = "R2"
                    gap_hint = f"锁定来源「{src['title']}」在领域「{domain}」有新知识发布"
            if not triggered_rule and change_kind in ("UPDATE", "SUPERSEDE", "CONTRADICT"):
                out = db.execute(
                    "SELECT o.id, json_extract(r.metadata,'$.title') AS title FROM outputs o JOIN output_revisions r ON r.revision_id=o.revision_id ORDER BY o.updated_at DESC LIMIT 1"
                ).fetchone()
                if out:
                    triggered_rule = "R1"
                    gap_target = out["id"]
                    gap_hint = f"{workspace_words(self.workspace)['impact']}: {out['title']} [{change_kind}]"

        tier = "T0" if triggered_rule else "T1"
        rule_id = triggered_rule or "T1_DAILY"
        self.enqueue_item(
            tier=tier,
            rule_id=rule_id,
            source_ref=entry.get("source_item_id", ""),
            target_type="knowledge_page",
            target_id=entry["id"],
            release_id=entry["revision_id"],
            title=entry["title"],
            summary=f"[{change_kind}] {entry.get('conditions', '')}",
            gap_hint=gap_hint,
            gap_target_ref=gap_target,
            is_restricted=is_restricted,
            urgent=False,
        )

    def on_question_satisfied(self, question: dict[str, Any]) -> None:
        """T0 R4：问题追踪命中过门禁新证据后即时发出「问题回响」提醒。"""
        if not question.get("notify_on_satisfied", True):
            return
        words = workspace_words(self.workspace)
        top = (question.get("matches") or [None])[0]
        ans = question.get("answer") or (
            {
                "knowledge_id": top.get("id", ""),
                "knowledge_revision_id": top.get("revision_id", ""),
                "title": top.get("title", ""),
            }
            if isinstance(top, dict)
            else {}
        )
        rel_id = ans.get("knowledge_revision_id", question["revision_id"])
        # 命中可能是资料库条目（source_type=item）：按其分流深链，恒按知识页会指向不存在的页面
        top_is_item = not question.get("answer") and isinstance(top, dict) and top.get("source_type") == "item"
        self.enqueue_item(
            tier="T0",
            rule_id="R4",
            source_ref=question["id"],
            target_type="item" if top_is_item else "knowledge_page",
            target_id=top.get("id", "") if top_is_item else ans.get("knowledge_id", question["id"]),
            release_id=rel_id,
            title=f"{words['qa_note']}: {question['text'][:80]}",
            summary=f"{words['evidence']}: {ans.get('title', '')}",
            gap_hint=f"{words['question']}: {question['text'][:60]}\n{words['evidence']}: {ans.get('title', '')}",
            gap_target_ref=question["id"],
            is_restricted=True,
            urgent=False,
        )

    def on_impact_detected(self, notice: dict[str, Any]) -> None:
        """T0 R3：活文档命中关键论断时立即触发点破提醒。"""
        if notice.get("severity") != "high":
            return
        words = workspace_words(self.workspace)
        self.enqueue_item(
            tier="T0",
            rule_id="R3",
            source_ref=notice["id"],
            target_type="knowledge_page",
            target_id=notice.get("page_id") or notice["output_id"],
            release_id=notice["release_id"],
            title=f"{words['impact']}: {notice.get('output_title', '')}",
            summary=notice.get("summary") or words["impact"],
            gap_hint=words["impact_advice"],
            gap_target_ref=notice["output_id"],
            is_restricted=True,
            urgent=True,
        )

    def process_outbox(self, limit: int = 10) -> int:
        try:
            with file_lock(self.workspace.root / ".delivery.lock", blocking=False):
                return self._process_outbox(limit)
        except BlockingIOError:
            return 0

    def _process_outbox(self, limit: int) -> int:
        channels = [c for c in self.list_channels() if c["enabled"]]
        if not channels:
            return 0
        rules = self.get_rules()["rules"]
        in_quiet = self._in_quiet_hours(rules)
        now = datetime.now(ZoneInfo(rules.get("timezone") or "Asia/Shanghai"))
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
        with self.workspace.connection() as db:
            sent_counts = dict(db.execute(
                "SELECT i.tier, COUNT(DISTINCT r.item_id) FROM delivery_receipts r JOIN delivery_items i ON i.id=r.item_id WHERE r.state='sent' AND r.at>=? GROUP BY i.tier",
                (day_start,),
            ).fetchall())
            tiers = ["T0", "T3"]
            if now.strftime("%H:%M") >= rules["t1_time"]:
                tiers.append("T1")
            if now.weekday() == rules["t2_weekday"] and now.strftime("%H:%M") >= rules["t2_time"]:
                tiers.append("T2")
            tiers = [tier for tier in tiers if tier not in ("T0", "T1") or sent_counts.get(tier, 0) < int(rules[f"{tier.lower()}_daily_cap"])]
            rows = db.execute(
                "SELECT * FROM delivery_items WHERE status IN ('queued','deferred_quiet') AND tier IN ("
                + ",".join("?" for _ in tiers)
                + ") AND (?=0 OR urgent=1) ORDER BY created_at ASC LIMIT ?",
                (*tiers, int(in_quiet), max(0, limit)),
            ).fetchall()
        processed = 0
        for row in rows:
            tier = row["tier"]
            if tier in ("T0", "T1") and sent_counts.get(tier, 0) >= int(rules[f"{tier.lower()}_daily_cap"]):
                continue
            item = dict(row) | {
                "is_restricted": bool(row["is_restricted"]),
                "urgent": bool(row["urgent"]),
            }
            any_ok = False
            for ch in channels:
                with self.workspace.connection() as db:
                    already = db.execute(
                        "SELECT state FROM delivery_receipts WHERE idempotency_key=? AND channel_id=?",
                        (item["idempotency_key"], ch["id"]),
                    ).fetchone()
                    if already and already["state"] == "sent":
                        any_ok = True
                        continue
                title, body = self._render_payload(item, ch)
                state, detail = self._send_to_channel(ch, title, body, item["idempotency_key"])
                with self.workspace.connection(write=True) as db:
                    db.execute(
                        "INSERT OR REPLACE INTO delivery_receipts VALUES (?,?,?,?,?,?,?,?)",
                        (
                            _id(),
                            item["id"],
                            ch["id"],
                            item["idempotency_key"],
                            state,
                            1,
                            detail,
                            _now(),
                        ),
                    )
                    if state == "failed":
                        db.execute(
                            "UPDATE delivery_channels SET consecutive_failures=consecutive_failures+1 WHERE id=?",
                            (ch["id"],),
                        )
                    else:
                        any_ok = True
                        db.execute(
                            "UPDATE delivery_channels SET consecutive_failures=0 WHERE id=?",
                            (ch["id"],),
                        )
            with self.workspace.connection(write=True) as db:
                db.execute(
                    "UPDATE delivery_items SET status=? WHERE id=?",
                    ("sent" if any_ok else "failed", item["id"]),
                )
            if any_ok:
                sent_counts[tier] = sent_counts.get(tier, 0) + 1
            processed += 1
        return processed

    def test_channel(self, channel_id: str) -> dict[str, Any]:
        ch = next((c for c in self.list_channels() if c["id"] == channel_id), None)
        if ch is None:
            raise WorkspaceError("推送渠道不存在", 404)
        idem = f"test-{channel_id}-{_id()}"
        state, detail = self._send_to_channel(
            ch,
            "Mica 推送渠道测试",
            "这是一条由本机 Mica 工作区发起的测试通知，不含任何业务或私有内容。",
            idem,
        )
        return {"channel_id": channel_id, "state": state, "detail": detail}

    def build_t1_preview(self) -> dict[str, Any]:
        today = _now()[:10]
        rules = self.get_rules()["rules"]
        cap = int(rules.get("t1_daily_cap", 5))
        with self.workspace.connection() as db:
            t0_ids = {
                r["target_id"]
                for r in db.execute(
                    "SELECT target_id FROM delivery_items WHERE tier='T0' AND created_at>=?",
                    (today,),
                )
            }
            rows = db.execute(
                "SELECT r.* FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE p.status IN ('active','disputed') AND json_extract(r.metadata,'$.phase')='steady' ORDER BY r.seq DESC LIMIT 20"
            ).fetchall()
        featured = []
        already_t0 = []
        for r in rows:
            meta = json.loads(r["metadata"])
            item_view = {
                "page_id": meta["id"],
                "revision_id": meta["revision_id"],
                "title": meta["title"],
                "domain": meta["domain"],
                "change_kind": meta.get("change_kind", "NEW"),
                "conditions": meta.get("conditions", ""),
                "t0_notified": meta["id"] in t0_ids,
            }
            if item_view["t0_notified"]:
                already_t0.append(item_view)
            elif len(featured) < cap:
                featured.append(item_view)
        return {
            "tier": "T1",
            "generated_at": _now(),
            "featured": featured,
            "already_notified_by_t0": already_t0,
        }

    def build_t2_weekly_digest(self) -> dict[str, Any]:
        """§11.4.4 固定七段每周回顾内容契约。"""
        week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(
            timespec="microseconds"
        )
        uvk = self.usage.weekly_uvk(days=7)
        auto_logs = self.settings.list_autonomy_logs(limit=20)
        with self.workspace.connection() as db:
            tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            domain_counts = [
                dict(r)
                for r in db.execute(
                    """SELECT json_extract(metadata,'$.primary_topic') AS domain, COUNT(*) AS count
                       FROM knowledge_revisions
                       WHERE json_extract(metadata,'$.updated_at')>=?
                         AND json_extract(metadata,'$.phase')='steady'
                       GROUP BY domain""",
                    (week_ago,),
                )
            ]
            top_changes = [
                json.loads(r["metadata"])
                for r in db.execute(
                    "SELECT metadata FROM knowledge_revisions WHERE json_extract(metadata,'$.phase')='steady' ORDER BY seq DESC LIMIT 3"
                )
            ]
            baseline_total = db.execute(
                "SELECT COUNT(*) FROM knowledge_revisions WHERE json_extract(metadata,'$.phase')='baseline'"
            ).fetchone()[0]
            output_count = db.execute(
                "SELECT COUNT(*) FROM studio_releases"
            ).fetchone()[0] if "studio_releases" in tables else 0
            impacts = [
                dict(r)
                for r in db.execute(
                    "SELECT id, output_id, severity, status, created_at FROM impact_notices WHERE status='open' LIMIT 10"
                )
            ] if "impact_notices" in tables else []
            unhealthy_sources = [
                dict(r)
                for r in db.execute(
                    "SELECT id, title, failures, last_error FROM feed_sources WHERE failures>0"
                )
            ] if "feed_sources" in tables else []

        return {
            "tier": "T2",
            "generated_at": _now(),
            "sections": {
                "1_domain_changes": {
                    "counts": domain_counts,
                    "top3": [
                        {"id": c["id"], "title": c["title"], "change_kind": c.get("change_kind")}
                        for c in top_changes
                    ],
                },
                "2_uvk_and_outputs": {
                    "uvk": uvk["uvk"],
                    "steady_published": uvk["steady_published"],
                    "finalized_outputs": output_count,
                },
                "3_baseline_progress": {"baseline_pages": baseline_total},
                "4_impact_notices": impacts,
                "5_inbox_summary": {"note": "请参阅待办收件箱前 5 项高优先级事项"},
                "6_autonomy_logs": auto_logs,
                "7_source_health": unhealthy_sources,
            },
        }

    def render_private_rss(self, token: str) -> str:
        with self.workspace.connection() as db:
            ch = db.execute(
                "SELECT * FROM delivery_channels WHERE adapter='private_rss' AND token=? AND enabled=1",
                (token,),
            ).fetchone()
            if ch is None:
                raise WorkspaceError("私有 RSS token 无效或渠道已停用", 403)
            rows = db.execute(
                "SELECT * FROM delivery_items WHERE is_restricted=0 ORDER BY created_at DESC LIMIT 30"
            ).fetchall()
        entries_xml = []
        for r in rows:
            entries_xml.append(
                f"<entry><id>urn:mica:delivery:{html.escape(r['id'])}</id>"
                f"<title>{html.escape(r['title'])}</title>"
                f"<updated>{html.escape(r['created_at'])}</updated>"
                f"<summary>{html.escape(r['summary'])}</summary></entry>"
            )
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom">'
            "<title>Mica Private Feed</title>"
            f"<updated>{html.escape(_now())}</updated>"
            + "".join(entries_xml)
            + "</feed>"
        )

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            items = db.execute(
                "SELECT * FROM delivery_items ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            out = []
            for r in items:
                receipts = [
                    dict(x)
                    for x in db.execute(
                        "SELECT channel_id, state, detail, at FROM delivery_receipts WHERE item_id=?",
                        (r["id"],),
                    )
                ]
                out.append(
                    dict(r)
                    | {
                        "is_restricted": bool(r["is_restricted"]),
                        "urgent": bool(r["urgent"]),
                        "receipts": receipts,
                    }
                )
        return out
