"""IM 通道统一持久化存储：Schema 驱动配置/密钥、去重、线程上下文、编号槽位与飞书旧数据迁移。"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any, Callable
from mica.platform_compat import file_lock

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
            for col, ddl in (
                ("original_hash", "TEXT NOT NULL DEFAULT ''"),
                ("is_private", "INTEGER NOT NULL DEFAULT 0"),
                ("media_type", "TEXT NOT NULL DEFAULT ''"),
                ("file_name", "TEXT NOT NULL DEFAULT ''"),
                ("note", "TEXT NOT NULL DEFAULT ''"),
                ("result_json", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col not in cols:
                    db.execute(f"ALTER TABLE mobile_inbox_items ADD COLUMN {col} {ddl}")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS mobile_inbox_url_uniq ON mobile_inbox_items(url) WHERE kind='link' AND url<>''"
            )
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS mobile_inbox_file_hash_uniq ON mobile_inbox_items(original_hash) WHERE kind='file' AND original_hash<>''"
            )
        self.migrate_legacy_feishu()
        self.recover_stale_mobile_inbox_imports(stale_seconds=0)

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
                "SELECT value, revision_id FROM workspace_settings WHERE key=?",
                (_channel_setting_key(channel_id),),
            ).fetchone()
        if row is not None:
            try:
                parsed = json.loads(row["value"])
                if isinstance(parsed, dict):
                    return {**base, **parsed, "revision_id": row["revision_id"]}
            except ValueError:
                pass
        return {**base, "revision_id": ""}

    def save_config_raw(self, channel_id: str, config: dict[str, Any]) -> None:
        with file_lock(self.workspace.root / ".channel-config.lock"):
            self._save_config_raw(channel_id, config)

    def _save_config_raw(self, channel_id: str, config: dict[str, Any]) -> None:
        current = self.get_config_raw(channel_id)
        if "revision_id" in config and config["revision_id"] != current["revision_id"]:
            raise WorkspaceError("通道配置已变化，请刷新后重试", 409)
        config = {key: value for key, value in config.items() if key != "revision_id"}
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
        out: dict[str, Any] = {"revision_id": raw["revision_id"]}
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
        with file_lock(self.workspace.root / ".channel-config.lock"):
            return self._update_config(manifest, body, validator)

    def _update_config(self, manifest: ChannelManifest, body: dict[str, Any], validator: Any = None) -> dict[str, Any]:
        cur = self.get_public_config(manifest)
        raw_cur = self.get_config_raw(manifest.id, manifest.default_config)
        if "revision_id" in body and body["revision_id"] != raw_cur["revision_id"]:
            raise WorkspaceError("通道配置已变化，请刷新后重试", 409)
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
        self._save_config_raw(manifest.id, next_cfg)
        return self.get_public_config(manifest)

    def allow_peer(self, manifest: ChannelManifest, peer_id: str, validator: Any = None) -> dict[str, Any]:
        clean = peer_id.strip()
        if not clean:
            raise WorkspaceError(f"缺少有效的 {manifest.peer_label}", 422)
        with file_lock(self.workspace.root / ".channel-config.lock"):
            cur = self.get_public_config(manifest)
            peers = list(cur.get("allowed_peers") or [])
            if clean not in peers:
                peers.append(clean)
            return self._update_config(manifest, {"allowed_peers": peers}, validator)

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

    def save_peer_state(self, channel_id: str, peer_id: str, patch: dict[str, Any] | Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        if not peer_id:
            return {}
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT state_json FROM im_peer_state WHERE channel_id=? AND peer_id=?",
                (channel_id, peer_id),
            ).fetchone()
            try:
                cur = json.loads(row["state_json"]) if row else {}
            except ValueError:
                cur = {}
            cur = cur if isinstance(cur, dict) else {}
            cur.update(patch(cur) if callable(patch) else patch)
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

    def delivery_blocked(self, channel_id: str, peer_id: str, kind: str, ref_id: str) -> bool:
        with self.workspace.connection() as db:
            row = db.execute(
                "SELECT status, created_at FROM im_delivery_log WHERE channel_id=? AND peer_id=? AND kind=? AND ref_id=? ORDER BY created_at DESC",
                (channel_id, peer_id, kind, ref_id[:160]),
            ).fetchall()
        if any(item["status"] == "ok" for item in row):
            return True
        if not row:
            return False
        if len(row) >= 5:
            return True
        last = datetime.fromisoformat(row[0]["created_at"])
        return (datetime.now(timezone.utc) - last).total_seconds() < 60 * 2 ** len(row)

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
        content: str = "",
        channel_id: str = "feishu",
        fail_reason: str = "",
        original_hash: str = "",
        media_type: str = "",
        status: str = "pending",
        is_private: bool = False,
    ) -> dict[str, Any]:
        ts = _now()
        clean_note, clean_body, clean_title = note.strip()[:2000], content.strip()[:12000], title_hint.strip()[:300]
        next_status = "captured" if status == "captured" else "pending"
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE kind='link' AND url=?", (url,)).fetchone()
            if row is not None:
                prev_note = str(row["note"] or "").strip()
                merged_note = prev_note if not clean_note or clean_note in prev_note else f"{prev_note}\n{clean_note}".strip()[:2000]
                next_body = clean_body if len(clean_body) >= len(str(row["content"] or "")) else str(row["content"] or "")
                final_status = "captured" if (next_status == "captured" or (row["status"] == "captured" and next_body)) else "pending"
                db.execute(
                    """UPDATE mobile_inbox_items
                       SET raw_url=?, title_hint=?, content=?, note=?, original_hash=?, media_type=?,
                           channel_id=?, fail_reason=?, status=?, is_private=?, updated_at=?
                       WHERE id=?""",
                    (
                        raw_url or row["raw_url"], clean_title or str(row["title_hint"] or ""), next_body, merged_note,
                        original_hash or str(row["original_hash"] or ""), media_type or str(row["media_type"] or ""),
                        channel_id, fail_reason, final_status, int(is_private), ts, row["id"],
                    ),
                )
                return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (row["id"],)).fetchone())
            item_id = _id()
            db.execute(
                """INSERT INTO mobile_inbox_items
                   (id,kind,url,raw_url,title_hint,content,note,original_hash,media_type,file_name,is_private,channel_id,fail_reason,status,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item_id, "link", url, raw_url, clean_title, clean_body, clean_note,
                 original_hash, media_type, "", int(is_private), channel_id, fail_reason, next_status, ts, ts),
            )
            return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone())

    def upsert_mobile_inbox_file(
        self,
        *,
        file_name: str,
        title_hint: str,
        media_type: str,
        original_hash: str,
        content: str = "",
        note: str = "",
        channel_id: str = "feishu",
        is_private: bool = True,
    ) -> dict[str, Any]:
        ts = _now()
        clean_title, clean_body, clean_note = (title_hint or file_name).strip()[:300], content.strip()[:12000], note.strip()[:2000]
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE kind='file' AND original_hash=?", (original_hash,)).fetchone()
            if row is not None:
                db.execute(
                    """UPDATE mobile_inbox_items
                       SET file_name=?, title_hint=?, content=?, note=?, media_type=?,
                           channel_id=?, status='captured', is_private=?, updated_at=?
                       WHERE id=?""",
                    (file_name, clean_title, clean_body or row["content"], clean_note or row["note"],
                     media_type, channel_id, int(is_private), ts, row["id"]),
                )
                return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (row["id"],)).fetchone())
            item_id = _id()
            db.execute(
                """INSERT INTO mobile_inbox_items
                   (id,kind,url,raw_url,title_hint,content,note,original_hash,media_type,file_name,is_private,channel_id,fail_reason,status,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (item_id, "file", "", "", clean_title, clean_body, clean_note,
                 original_hash, media_type, file_name, int(is_private), channel_id, "", "captured", ts, ts),
            )
            return dict(db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone())

    def get_mobile_inbox_item(self, item_id: str) -> dict[str, Any] | None:
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone()
        return dict(row) if row is not None else None

    def update_mobile_inbox_status(
        self, item_id: str, status: str, *, result: dict[str, Any] | None = None, expected_status: str | None = None,
    ) -> bool:
        guard, tail = (" AND status=?", (expected_status,)) if expected_status else ("", ())
        with self.workspace.connection(write=True) as db:
            if result is not None:
                cur = db.execute(
                    "UPDATE mobile_inbox_items SET status=?, result_json=?, updated_at=? WHERE id=?" + guard,
                    (status, json.dumps(result, ensure_ascii=False), _now(), item_id, *tail),
                )
            elif status in ("pending", "captured"):
                cur = db.execute(
                    "UPDATE mobile_inbox_items SET status=?, result_json='', updated_at=? WHERE id=?" + guard,
                    (status, _now(), item_id, *tail),
                )
            else:
                cur = db.execute(
                    "UPDATE mobile_inbox_items SET status=?, updated_at=? WHERE id=?" + guard,
                    (status, _now(), item_id, *tail),
                )
        return cur.rowcount == 1

    @staticmethod
    def _is_stale_claim(updated_at: str, stale_seconds: int) -> bool:
        if stale_seconds <= 0:
            return True
        try:
            ts = datetime.fromisoformat(updated_at)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - ts).total_seconds() >= stale_seconds
        except ValueError:
            return True

    def _recover_importing_row(
        self, db: sqlite3.Connection, item: dict[str, Any], *, stale_seconds: int
    ) -> dict[str, Any]:
        """回收中断/过期的 importing 占用：已写成功的补齐回执，未完成的退回待处理。"""
        if str(item.get("status") or "") != "importing":
            return item
        if not self._is_stale_claim(str(item.get("updated_at") or ""), stale_seconds):
            return item
        try:
            meta = json.loads(str(item.get("result_json") or "") or "{}")
        except ValueError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        prev_status = str(meta.get("prev_status") or "")
        if prev_status not in ("pending", "captured"):
            prev_status = "captured" if (item.get("original_hash") or item.get("content")) else "pending"
        dest = str(meta.get("destination") or "")
        if dest not in ("library", "discovery"):
            dest = "library" if item.get("is_private") else "discovery"

        clip_id = str(item["id"])
        claimed_at = str(meta.get("claimed_at") or "").strip()
        orig_hash = str(item.get("original_hash") or "").strip()
        url_str = str(item.get("raw_url") or item.get("url") or "").strip()
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        receipt: dict[str, Any] | None = None

        claimed_item_ids: set[str] = set()
        for prev_row in db.execute(
            "SELECT result_json FROM mobile_inbox_items WHERE id<>? AND status='imported' AND result_json<>''",
            (clip_id,),
        ).fetchall():
            try:
                pr = json.loads(str(prev_row["result_json"] or "") or "{}")
            except ValueError:
                continue
            if isinstance(pr, dict) and pr.get("item_id"):
                claimed_item_ids.add(str(pr["item_id"]))

        if dest == "library" and {"items", "item_revisions"} <= tables:
            hit = None
            if orig_hash:
                rows_h = db.execute(
                    "SELECT id, updated_at FROM items WHERE source_hash=? AND primary_topic='未分类' ORDER BY updated_at DESC",
                    (orig_hash,),
                ).fetchall()
                hit = next(
                    (r for r in rows_h if str(r["id"]) not in claimed_item_ids and (not claimed_at or str(r["updated_at"] or "") >= claimed_at)),
                    None,
                )
            elif url_str:
                rows_u = db.execute(
                    """SELECT i.id, i.updated_at FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id
                       WHERE i.primary_topic='未分类'
                         AND json_extract(ir.metadata,'$.visibility')='local_only'
                         AND json_extract(ir.metadata,'$.origin_url')=?
                       ORDER BY i.updated_at DESC""",
                    (url_str,),
                ).fetchall()
                hit = next(
                    (r for r in rows_u if str(r["id"]) not in claimed_item_ids and (not claimed_at or str(r["updated_at"] or "") >= claimed_at)),
                    None,
                )
            if hit is not None:
                receipt = {"ok": True, "clip_id": clip_id, "destination": "library", "item_id": str(hit["id"]), "status": "imported"}
        elif dest == "discovery" and {"feed_candidates", "signal_cluster_members", "signal_clusters"} <= tables:
            from mica.channels.ingest import MOBILE_SUBMIT_SOURCE_ID, normalize_url

            norm = normalize_url(str(item.get("url") or item.get("raw_url") or "").strip())
            if norm:
                cand_urls = (norm,)
            else:
                key = orig_hash or clip_id
                mtype = str(item.get("media_type") or "").strip()
                ext = {
                    "application/pdf": ".pdf",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
                    "text/html": ".html",
                    "text/markdown": ".md",
                    "text/plain": ".txt",
                }.get(mtype, "")
                cand_urls = tuple(dict.fromkeys((
                    f"https://mica.local/mobile-file/{key}{ext}",
                    f"https://mica.local/mobile-file/{key}.pdf",
                )))
            placeholders = ",".join("?" for _ in cand_urls)
            hit = db.execute(
                f"""SELECT c.id AS cand_id, sc.id AS cluster_id
                    FROM feed_candidates c
                    JOIN signal_cluster_members m ON m.candidate_id=c.id
                    JOIN signal_clusters sc ON sc.id=m.cluster_id
                    WHERE c.source_id=? AND c.url IN ({placeholders})
                    ORDER BY sc.dismissed ASC, sc.day DESC LIMIT 1""",
                (MOBILE_SUBMIT_SOURCE_ID, *cand_urls),
            ).fetchone()
            if hit is not None:
                receipt = {
                    "ok": True, "clip_id": clip_id, "destination": "discovery",
                    "candidate_id": str(hit["cand_id"]), "cluster_id": str(hit["cluster_id"]), "status": "imported",
                }

        now = _now()
        if receipt is not None:
            rjson = json.dumps(receipt, ensure_ascii=False)
            db.execute(
                "UPDATE mobile_inbox_items SET status='imported', result_json=?, updated_at=? WHERE id=? AND status='importing'",
                (rjson, now, clip_id),
            )
            return {**item, "status": "imported", "result_json": rjson}
        db.execute(
            "UPDATE mobile_inbox_items SET status=?, result_json='', updated_at=? WHERE id=? AND status='importing'",
            (prev_status, now, clip_id),
        )
        return {**item, "status": prev_status, "result_json": ""}

    def recover_stale_mobile_inbox_imports(self, *, stale_seconds: int = 0) -> int:
        """启动或定时回收卡在 importing 的手机待办条目。"""
        recovered = 0
        with self.workspace.connection(write=True) as db:
            rows = db.execute("SELECT * FROM mobile_inbox_items WHERE status='importing'").fetchall()
            for row in rows:
                updated = self._recover_importing_row(db, dict(row), stale_seconds=stale_seconds)
                if updated.get("status") != "importing":
                    recovered += 1
        return recovered

    def claim_mobile_inbox_accept(
        self, item_id: str, *, destination: str, stale_seconds: int = 120
    ) -> tuple[str, dict[str, Any]]:
        """原子校验并占用待办条目：同去向重试返回原结果，已丢弃或状态冲突直接抛 409。"""
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone()
            if row is None:
                raise WorkspaceError("该手机待办条目已不存在", 404)
            item = self._recover_importing_row(db, dict(row), stale_seconds=stale_seconds)
            st = str(item.get("status") or "")
            if st == "dismissed":
                raise WorkspaceError("该待办条目已丢弃，请刷新收件箱", 409)
            if st == "imported":
                try:
                    prev = json.loads(str(item.get("result_json") or "") or "{}")
                except ValueError:
                    prev = {}
                if isinstance(prev, dict) and prev.get("ok") and prev.get("destination") == destination:
                    return "replay", prev
                raise WorkspaceError("该待办条目已处理入库，请刷新收件箱", 409)
            if st not in ("pending", "captured"):
                raise WorkspaceError("该待办条目正在处理中，请刷新收件箱", 409)
            claim_ts = _now()
            inflight = json.dumps({"_inflight": True, "prev_status": st, "destination": destination, "claimed_at": claim_ts}, ensure_ascii=False)
            cur = db.execute(
                "UPDATE mobile_inbox_items SET status='importing', result_json=?, updated_at=? WHERE id=? AND status IN ('pending','captured')",
                (inflight, claim_ts, item_id),
            )
            if cur.rowcount != 1:
                raise WorkspaceError("该待办条目状态已变化，请刷新收件箱", 409)
            return st, item

    def dismiss_mobile_inbox_item(self, item_id: str, *, stale_seconds: int = 120) -> None:
        """原子丢弃待办条目；已入库则拒绝并提示刷新。"""
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM mobile_inbox_items WHERE id=?", (item_id,)).fetchone()
            if row is None:
                raise WorkspaceError("该手机待办条目已不存在", 404)
            item = self._recover_importing_row(db, dict(row), stale_seconds=stale_seconds)
            st = str(item.get("status") or "")
            if st == "dismissed":
                return
            if st == "importing":
                raise WorkspaceError("该待办条目正在处理中，请稍后刷新收件箱", 409)
            if st not in ("pending", "captured"):
                raise WorkspaceError("该待办条目已处理入库，无法丢弃，请刷新收件箱", 409)
            db.execute(
                "UPDATE mobile_inbox_items SET status='dismissed', updated_at=? WHERE id=? AND status IN ('pending','captured')",
                (_now(), item_id),
            )

    def delete_mobile_inbox_item(self, item_id: str) -> bool:
        with self.workspace.connection(write=True) as db:
            cur = db.execute("DELETE FROM mobile_inbox_items WHERE id=?", (item_id,))
        return cur.rowcount == 1
