"""IM 通道统一持久化存储：Schema 驱动配置/密钥、去重、线程上下文、编号槽位与飞书旧数据迁移。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from mica.channels.protocol import ChannelManifest, FieldSpec
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


def _channel_setting_key(channel_id: str) -> str:
    return f"channel:{channel_id}"


def _secret_key(channel_id: str, field_name: str) -> str:
    return f"channel:{channel_id}:{field_name}"


class ChannelStore:
    def __init__(self, workspace: WorkspaceStore, settings: Any):
        self.workspace = workspace
        self.settings = settings

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS im_event_dedup (
                    channel_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    PRIMARY KEY (channel_id, event_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS im_message_contexts (
                    channel_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    root_id TEXT NOT NULL DEFAULT '',
                    peer_id TEXT NOT NULL DEFAULT '',
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    visibility TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (channel_id, message_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS im_peer_state (
                    channel_id TEXT NOT NULL,
                    peer_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (channel_id, peer_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS im_delivery_log (
                    id TEXT PRIMARY KEY,
                    channel_id TEXT NOT NULL,
                    peer_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ref_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS mobile_inbox_items (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL DEFAULT 'link',
                    url TEXT NOT NULL DEFAULT '',
                    raw_url TEXT NOT NULL DEFAULT '',
                    title_hint TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '',
                    channel_id TEXT NOT NULL,
                    fail_reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            cols = {r[1] for r in db.execute("PRAGMA table_info(mobile_inbox_items)").fetchall()}
            if "original_hash" not in cols:
                db.execute("ALTER TABLE mobile_inbox_items ADD COLUMN original_hash TEXT NOT NULL DEFAULT ''")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS mobile_inbox_url_uniq ON mobile_inbox_items(url) WHERE kind='link' AND url<>''"
            )
        self.migrate_legacy_feishu()

    def migrate_legacy_feishu(self) -> None:
        """从旧版 `feishu_bot` / `feishu_message_contexts` 无损一次性迁移到 `channel:feishu` 与 `im_*` 表。"""
        with self.workspace.connection() as db:
            exists = db.execute(
                "SELECT 1 FROM workspace_settings WHERE key=?",
                (_channel_setting_key("feishu"),),
            ).fetchone()
            legacy_row = db.execute(
                "SELECT value FROM workspace_settings WHERE key='feishu_bot'"
            ).fetchone()

        if exists is None and legacy_row is not None:
            try:
                old_cfg = json.loads(legacy_row["value"])
            except ValueError:
                old_cfg = {}
            if isinstance(old_cfg, dict):
                migrated = {
                    "enabled": bool(old_cfg.get("enabled")),
                    "app_id": str(old_cfg.get("app_id") or "").strip(),
                    "allowed_peers": list(old_cfg.get("allowed_open_ids") or []),
                    "dm_only": bool(old_cfg.get("dm_only", True)),
                    "push_daily_briefing": bool(old_cfg.get("push_daily_briefing", True)),
                    "briefing_card_limit": max(1, min(10, int(old_cfg.get("briefing_card_limit", 5)))),
                }
                self.save_config_raw("feishu", migrated)

        secrets = self.settings._read_secrets()
        legacy_secret = str(secrets.get("feishu_bot_app_secret") or "").strip()
        new_secret = str(secrets.get(_secret_key("feishu", "app_secret")) or "").strip()
        if legacy_secret and not new_secret:
            self.save_secret("feishu", "app_secret", legacy_secret)

        with self.workspace.connection(write=True) as db:
            try:
                rows = db.execute("SELECT * FROM feishu_message_contexts").fetchall()
                for row in rows:
                    db.execute(
                        "INSERT OR IGNORE INTO im_message_contexts VALUES ('feishu',?,?,?,?,?,?,?,?)",
                        (
                            row["message_id"],
                            row["root_id"],
                            row["chat_id"],
                            row["target_type"],
                            row["target_id"],
                            row["visibility"],
                            row["title"],
                            row["created_at"],
                        ),
                    )
            except sqlite3.OperationalError:
                pass
            try:
                dedup_rows = db.execute("SELECT * FROM feishu_event_dedup").fetchall()
                for row in dedup_rows:
                    db.execute(
                        "INSERT OR IGNORE INTO im_event_dedup VALUES ('feishu',?,?)",
                        (row["event_id"], row["received_at"]),
                    )
            except sqlite3.OperationalError:
                pass

    def get_config_raw(self, channel_id: str, default: dict[str, Any] | None = None) -> dict[str, Any]:
        base = dict(default or {})
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT value FROM workspace_settings WHERE key=?",
                (_channel_setting_key(channel_id),),
            ).fetchone()
        if row is not None:
            try:
                parsed = json.loads(row["value"])
                if isinstance(parsed, dict):
                    return {**base, **parsed}
            except ValueError:
                pass
        return base

    def save_config_raw(self, channel_id: str, config: dict[str, Any]) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES (?,?,?,?)",
                (_channel_setting_key(channel_id), _json(config), _id(), _now()),
            )

    def get_secret(self, channel_id: str, field_name: str) -> str:
        return str(self.settings._read_secrets().get(_secret_key(channel_id, field_name)) or "").strip()

    def save_secret(self, channel_id: str, field_name: str, value: str) -> None:
        self.settings._write_secret(_secret_key(channel_id, field_name), value.strip())

    def _clean_list(self, spec: FieldSpec, raw: Any) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, str):
            items = [p.strip() for p in raw.replace("\n", ",").split(",")]
        elif isinstance(raw, list):
            items = [str(p).strip() for p in raw]
        else:
            raise WorkspaceError(f"{spec.label} 格式无效", 422)
        out: list[str] = []
        seen: set[str] = set()
        for item in items:
            if not item or item in seen:
                continue
            seen.add(item)
            out.append(item[:160])
        return out[: spec.max_items]

    def get_public_config(self, manifest: ChannelManifest) -> dict[str, Any]:
        raw = self.get_config_raw(manifest.id, manifest.default_config)
        out: dict[str, Any] = {}
        for spec in manifest.config_schema:
            if spec.field_type == "secret":
                out[f"{spec.name}_configured"] = bool(self.get_secret(manifest.id, spec.name))
            elif spec.field_type == "boolean":
                out[spec.name] = bool(raw.get(spec.name, spec.default))
            elif spec.field_type == "integer":
                val = int(raw.get(spec.name, spec.default or 0))
                if spec.min_value is not None:
                    val = max(spec.min_value, val)
                if spec.max_value is not None:
                    val = min(spec.max_value, val)
                out[spec.name] = val
            elif spec.field_type == "list":
                out[spec.name] = list(raw.get(spec.name) or spec.default or [])
            else:
                out[spec.name] = str(raw.get(spec.name) if raw.get(spec.name) is not None else (spec.default or "")).strip()
        return out

    def resolve_secrets(self, manifest: ChannelManifest) -> dict[str, str]:
        return {
            spec.name: self.get_secret(manifest.id, spec.name)
            for spec in manifest.config_schema
            if spec.field_type == "secret"
        }

    def update_config(
        self,
        manifest: ChannelManifest,
        body: dict[str, Any],
        validator: Any = None,
    ) -> dict[str, Any]:
        cur = self.get_public_config(manifest)
        raw_cur = self.get_config_raw(manifest.id, manifest.default_config)
        next_cfg: dict[str, Any] = dict(raw_cur)
        pending_secrets: dict[str, str] = {}

        for spec in manifest.config_schema:
            if spec.field_type == "readonly":
                if spec.name in raw_cur:
                    next_cfg[spec.name] = raw_cur[spec.name]
                continue
            if spec.field_type == "secret":
                val = body.get(spec.name)
                if isinstance(val, str) and val.strip():
                    pending_secrets[spec.name] = val.strip()
                elif body.get(f"clear_{spec.name}") is True:
                    pending_secrets[spec.name] = ""
                continue
            if spec.field_type == "boolean":
                next_cfg[spec.name] = bool(body[spec.name]) if spec.name in body else bool(cur.get(spec.name))
                continue
            if spec.field_type == "integer":
                raw_int = body.get(spec.name, cur.get(spec.name, spec.default))
                if type(raw_int) is not int:
                    raise WorkspaceError(f"{spec.label} 必须为整数", 422)
                if (spec.min_value is not None and raw_int < spec.min_value) or (
                    spec.max_value is not None and raw_int > spec.max_value
                ):
                    raise WorkspaceError(f"{spec.label} 须在 {spec.min_value}–{spec.max_value} 之间", 422)
                next_cfg[spec.name] = raw_int
                continue
            if spec.field_type == "list":
                next_cfg[spec.name] = (
                    self._clean_list(spec, body[spec.name]) if spec.name in body else list(cur.get(spec.name) or [])
                )
                continue
            # text
            val_text = body.get(spec.name, cur.get(spec.name, spec.default or ""))
            next_cfg[spec.name] = str(val_text or "").strip()[:200]

        merged_secrets = self.resolve_secrets(manifest)
        merged_secrets.update(pending_secrets)

        if validator is not None:
            validator(next_cfg, merged_secrets)

        for k, v in pending_secrets.items():
            self.save_secret(manifest.id, k, v)
        self.save_config_raw(manifest.id, next_cfg)
        return self.get_public_config(manifest)

    def allow_peer(self, manifest: ChannelManifest, peer_id: str, validator: Any = None) -> dict[str, Any]:
        clean = peer_id.strip()
        if not clean:
            raise WorkspaceError(f"缺少有效的 {manifest.peer_label}", 422)
        cur = self.get_public_config(manifest)
        peers = list(cur.get("allowed_peers") or [])
        if clean not in peers:
            peers.append(clean)
        return self.update_config(manifest, {"allowed_peers": peers}, validator=validator)

    def claim_event(self, channel_id: str, event_id: str) -> bool:
        if not event_id:
            return True
        with self.workspace.connection(write=True) as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO im_event_dedup VALUES (?,?,?)",
                (channel_id, event_id, _now()),
            )
            return cur.rowcount == 1

    def save_message_context(
        self,
        channel_id: str,
        *,
        message_id: str,
        root_id: str,
        peer_id: str,
        target_type: str,
        target_id: str,
        visibility: str,
        title: str = "",
    ) -> None:
        if not message_id or not target_id:
            return
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO im_message_contexts VALUES (?,?,?,?,?,?,?,?,?)",
                (channel_id, message_id, root_id, peer_id, target_type, target_id, visibility, title[:200], _now()),
            )

    def lookup_message_context(self, channel_id: str, message_id: str) -> dict[str, Any] | None:
        if not message_id:
            return None
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT * FROM im_message_contexts WHERE channel_id=? AND message_id=?",
                (channel_id, message_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_peer_state(self, channel_id: str, peer_id: str) -> dict[str, Any]:
        if not peer_id:
            return {}
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT state_json FROM im_peer_state WHERE channel_id=? AND peer_id=?",
                (channel_id, peer_id),
            ).fetchone()
        if row is None:
            return {}
        try:
            parsed = json.loads(row["state_json"])
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}

    def save_peer_state(self, channel_id: str, peer_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        if not peer_id:
            return {}
        cur = self.get_peer_state(channel_id, peer_id)
        cur.update(patch)
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO im_peer_state VALUES (?,?,?,?)",
                (channel_id, peer_id, _json(cur), _now()),
            )
        return cur

    def log_delivery(
        self,
        channel_id: str,
        peer_id: str,
        kind: str,
        *,
        ref_id: str = "",
        status: str = "ok",
        error: str = "",
    ) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO im_delivery_log VALUES (?,?,?,?,?,?,?,?)",
                (_id(), channel_id, peer_id, kind, ref_id[:160], status, error[:300], _now()),
            )

    def has_delivery(self, channel_id: str, peer_id: str, kind: str, ref_id: str) -> bool:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT 1 FROM im_delivery_log WHERE channel_id=? AND peer_id=? AND kind=? AND ref_id=? AND status='ok' LIMIT 1",
                (channel_id, peer_id, kind, ref_id[:160]),
            ).fetchone()
        return row is not None

    def count_deliveries_since(self, channel_id: str, peer_id: str, kind: str, since_iso: str) -> int:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT COUNT(*) AS cnt FROM im_delivery_log WHERE channel_id=? AND peer_id=? AND kind=? AND status='ok' AND created_at>=?",
                (channel_id, peer_id, kind, since_iso),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def list_delivery_refs_since(self, channel_id: str, peer_id: str, kind: str, since_iso: str) -> list[str]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT DISTINCT ref_id FROM im_delivery_log WHERE channel_id=? AND peer_id=? AND kind=? AND status='ok' AND created_at>=?",
                (channel_id, peer_id, kind, since_iso),
            ).fetchall()
        return [str(r["ref_id"]) for r in rows]

    def list_delivery_log(self, limit: int = 30) -> list[dict[str, Any]]:
        cap = max(1, min(100, int(limit)))
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM im_delivery_log ORDER BY created_at DESC LIMIT ?",
                (cap,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_mobile_inbox_link(
        self,
        *,
        url: str,
        raw_url: str,
        title_hint: str = "",
        note: str = "",
        channel_id: str = "feishu",
        fail_reason: str = "",
    ) -> dict[str, Any]:
        ts = _now()
        clean_note = note.strip()[:2000]
        clean_title = title_hint.strip()[:300]
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM mobile_inbox_items WHERE kind='link' AND url=?",
                (url,),
            ).fetchone()
            if row is not None:
                existing_note = str(row["content"] or "").strip()
                merged_note = (
                    existing_note
                    if not clean_note or clean_note in existing_note
                    else (f"{existing_note}\n{clean_note}".strip() if existing_note else clean_note)
                )[:2000]
                next_title = clean_title or str(row["title_hint"] or "")
                db.execute(
                    """UPDATE mobile_inbox_items
                       SET raw_url=?, title_hint=?, content=?, channel_id=?, fail_reason=?, status='pending', updated_at=?
                       WHERE id=?""",
                    (raw_url or row["raw_url"], next_title, merged_note, channel_id, fail_reason or row["fail_reason"], ts, row["id"]),
                )
                return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (row["id"],)).fetchone())
            item_id = _id()
            db.execute(
                "INSERT INTO mobile_inbox_items(id,kind,url,raw_url,title_hint,content,channel_id,fail_reason,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (item_id, "link", url, raw_url, clean_title, clean_note, channel_id, fail_reason, "pending", ts, ts),
            )
            return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone())

    def add_mobile_inbox_text(
        self,
        *,
        content: str,
        title_hint: str = "",
        channel_id: str = "feishu",
    ) -> dict[str, Any]:
        ts = _now()
        body = content.strip()[:8000]
        first_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
        title = (title_hint.strip() or first_line[:60] or "手机随手记")[:300]
        item_id = _id()
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO mobile_inbox_items(id,kind,url,raw_url,title_hint,content,channel_id,fail_reason,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (item_id, "text", "", "", title, body, channel_id, "plain_text_capture", "pending", ts, ts),
            )
            return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone())

    def get_mobile_inbox_item(self, item_id: str) -> dict[str, Any] | None:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone()
        return dict(row) if row is not None else None

    def save_mobile_inbox_capture(
        self, item_id: str, *, title: str, content: str, resolved_url: str = "", original_hash: str = "",
    ) -> dict[str, Any] | None:
        clean_body = content.strip()[:12000]
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone()
            if row is None:
                return None
            note = str(row["content"] or "").strip() if row["status"] == "pending" else ""
            body = f"[手机附言] {note}\n\n{clean_body}"[:12000] if note and not note.startswith("[手机附言]") and note not in clean_body else clean_body
            db.execute(
                "UPDATE mobile_inbox_items SET raw_url=?, title_hint=?, content=?, original_hash=?, status='captured', updated_at=? WHERE id=?",
                (resolved_url.strip() or row["raw_url"] or row["url"], title.strip()[:300] or row["title_hint"], body, original_hash, _now(), item_id),
            )
            return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone())

    def update_mobile_inbox_status(self, item_id: str, status: str) -> bool:
        with self.workspace.connection(write=True) as db:
            cur = db.execute(
                "UPDATE mobile_inbox_items SET status=?, updated_at=? WHERE id=?",
                (status, _now(), item_id),
            )
        return cur.rowcount == 1

    def delete_mobile_inbox_item(self, item_id: str) -> bool:
        with self.workspace.connection(write=True) as db:
            cur = db.execute("DELETE FROM mobile_inbox_items WHERE id=?", (item_id,))
        return cur.rowcount == 1
