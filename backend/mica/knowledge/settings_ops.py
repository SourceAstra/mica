"""自治模式与审计日志、预算配额统计、微信公众平台及创作台渠道配置（SettingsStore 领域子模块）。"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from typing import Any

from mica.core.primitives import WorkspaceError
from mica.knowledge import budgets, model_usage
from mica.knowledge.workspace import _id, _json, _now
from mica.skills.spec import validate_skill_name

DEFAULT_AUTONOMY = {
    "mode": "auto_default",
    "forbid_local_external": False,
}
# 创作台专属渠道配置：演讲 PPT 经 NotebookLM（notebooklm-py CLI）按需生成，不改写正文。
DEFAULT_STUDIO_CHANNELS = {
    "ppt": {
        "enabled": False,
        "engine": "notebooklm",  # notebooklm | native
        "format": "pptx",  # pptx | pdf
        "style": "detailed",  # detailed | presenter
        "skill_name": "default_deck",  # PPT 视觉风格技能名（对应 skills/ppt/<name>/SKILL.md，或 "custom" 自定义）
        "prompt": "",  # 自定义提示词（仅当 skill_name == "custom" 时生效）
        "auto_delete_notebook": True,
        "cli_path": "",  # 可选：自定义 notebooklm 可执行文件路径，留空自动探测
    },
}
DEFAULT_WECHAT_MP = {
    "enabled": False,
    "app_id": "",
    "author": "",
    "default_thumb_media_id": "",
    "need_open_comment": 1,
    "only_fans_can_comment": 0,
}



class AutonomyAndChannelsMixin:
    """自治策略、预算与用量统计、公众号与创作台外发渠道配置。"""

    def get_autonomy(self) -> dict[str, Any]:
        raw = self.get_setting("autonomy")
        val = {**DEFAULT_AUTONOMY, **(raw.get("value") or {})}
        return {**raw, "value": val}

    def is_local_external_forbidden(self) -> bool:
        try:
            return bool(self.get_autonomy()["value"].get("forbid_local_external", False))
        except WorkspaceError:
            return False

    def set_autonomy(
        self,
        *,
        mode: str = "",
        forbid_local_external: bool | None = None,
        revision_id: str | None = None,
    ) -> dict[str, Any]:
        cur = self.get_autonomy()["value"]
        next_mode = mode or str(cur.get("mode") or "auto_default")
        if next_mode not in ("auto_default", "manual_strict"):
            raise WorkspaceError("自治模式仅支持 auto_default 或 manual_strict", 422)
        next_forbid = bool(forbid_local_external) if forbid_local_external is not None else bool(cur.get("forbid_local_external", False))
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT revision_id, value FROM workspace_settings WHERE key='autonomy'"
            ).fetchone()
            if revision_id and row and row["revision_id"] != revision_id:
                raise WorkspaceError("自治配置已在其他窗口变更，请刷新", 409)
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('autonomy',?,?,?)",
                (_json({"mode": next_mode, "forbid_local_external": next_forbid}), _id(), _now()),
            )
        return self.get_autonomy()

    def log_auto_action(
        self,
        *,
        action_type: str,
        target_ref: str,
        summary: str,
        before_state: dict[str, Any],
        after_state: dict[str, Any],
    ) -> dict[str, Any]:
        entry = {
            "id": _id(),
            "action_type": action_type,
            "target_ref": target_ref,
            "summary": summary,
            "before_state": before_state,
            "after_state": after_state,
            "undone": False,
            "created_at": _now(),
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT INTO autonomy_logs VALUES (?,?,?,?,?,?,0,?)",
                (
                    entry["id"],
                    action_type,
                    target_ref,
                    summary,
                    _json(before_state),
                    _json(after_state),
                    entry["created_at"],
                ),
            )
        return entry

    def list_autonomy_logs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.workspace.connection() as db:
            rows = db.execute(
                "SELECT * FROM autonomy_logs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "action_type": r["action_type"],
                "target_ref": r["target_ref"],
                "summary": r["summary"],
                "before_state": json.loads(r["before_state"]),
                "after_state": json.loads(r["after_state"]),
                "undone": bool(r["undone"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def undo_autonomy_log(self, log_id: str) -> dict[str, Any]:
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                "SELECT * FROM autonomy_logs WHERE id=?", (log_id,)
            ).fetchone()
            if row is None:
                raise WorkspaceError("自动处理日志不存在", 404)
            if row["undone"]:
                raise WorkspaceError("该自动处理记录已撤销", 409)
            before = json.loads(row["before_state"])
            action_type = row["action_type"]
            target_ref = row["target_ref"]
            if action_type == "source_interval_adjust":
                interval = int(before.get("interval_hours", 24))
                db.execute(
                    "UPDATE feed_sources SET interval_hours=?, revision_id=? WHERE id=?",
                    (interval, _id(), target_ref),
                )
            elif action_type == "source_auto_probation":
                db.execute(
                    "UPDATE feed_sources SET status='paused', next_run_at=NULL, revision_id=? WHERE id=?",
                    (_id(), target_ref),
                )
            elif action_type == "delivery_rule_update":
                db.execute(
                    "INSERT OR REPLACE INTO workspace_settings VALUES ('delivery_rules',?,?,?)",
                    (_json(before), _id(), _now()),
                )
            db.execute("UPDATE autonomy_logs SET undone=1 WHERE id=?", (log_id,))
        return {
            "id": log_id,
            "undone": True,
            "action_type": action_type,
            "target_ref": target_ref,
        }

    def _custom_pricing_map(self, db: sqlite3.Connection) -> dict[tuple[str, str], dict[str, Any]]:
        try:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
        except sqlite3.OperationalError:
            return {}
        if not row:
            return {}
        pool = json.loads(row[0])
        mapping: dict[tuple[str, str], dict[str, Any]] = {}
        for item in pool.get("models", []):
            if not isinstance(item, dict):
                continue
            pricing = item.get("pricing")
            model_id = str(item.get("model_id") or "").strip()
            if isinstance(pricing, dict) and model_id:
                proto = self._detect_protocol(str(item.get("base_url") or ""), str(item.get("protocol") or ""))
                mapping[(model_id, proto)] = pricing
        return mapping

    def consume_budget(
        self,
        kind: str,
        amount: int = 1,
        *,
        model: dict[str, Any] | None = None,
        estimated_input_tokens: int = 0,
        before_send: Callable[[sqlite3.Connection], None] | None = None,
    ) -> dict[str, Any]:
        with self.workspace.connection(write=True, deferred=before_send is not None) as db:
            pricing_map = self._custom_pricing_map(db) if kind == "model" else None
            kwargs: dict[str, Any] = {}
            if kind == "model" and model is not None:
                kwargs["model_id"] = str(model.get("model_id") or "").strip()
                kwargs["protocol"] = self._detect_protocol(
                    str(model.get("base_url") or ""), str(model.get("protocol") or ""),
                )
                kwargs["custom_pricing"] = model.get("pricing") if isinstance(model.get("pricing"), dict) else None
                kwargs["estimated_input_tokens"] = estimated_input_tokens
            if before_send is not None:
                before_send(db)
            return budgets.reserve(db, kind, amount, custom_pricing_map=pricing_map, **kwargs)

    def budget_summary(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return budgets.summary(db, custom_pricing_map=self._custom_pricing_map(db))

    def get_budgets(self) -> dict[str, Any]:
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            return budgets.record(db, custom_pricing_map=self._custom_pricing_map(db))

    def model_usage_summary(self, days: int) -> dict[str, Any]:
        with self.workspace.connection() as db:
            return model_usage.summary(
                db,
                days,
                custom_pricing_map=self._custom_pricing_map(db),
                daily_cost_cap_cny=budgets.read_cost_limit(db),
            )

    def update_budgets(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.workspace.connection() as db:
            pricing_map = self._custom_pricing_map(db)
        return budgets.configure(self.workspace, body, custom_pricing_map=pricing_map)

    def test_connection(self, kind: str) -> dict[str, Any]:
        if kind not in ("model", "search"):
            raise WorkspaceError("连接测试类型仅支持 model 或 search", 422)
        if kind == "model":
            pool = self.get_model_pool()
            active = next(
                (m for m in pool["models"] if m["uid"] == pool.get("active_model_uid")),
                None,
            )
            if active:
                res = self.test_model_entry(active)
                return {
                    "ok": res["ok"],
                    "status": res.get("category", "ok"),
                    "message": (
                        f"模型 {active['uid']} 连通正常（{res['latency_ms']}ms · {res.get('reply', 'OK')}）"
                        if res["ok"]
                        else res.get("error", "测试失败")
                    ),
                }
        if kind == "search":
            res = self.search_query("Mica public search connectivity", max_results=1, diagnostic=True)
            return {"ok": True, "status": "ok", "message": f"{res['provider']} 搜索连接正常"}
        setting = self.get_setting(kind)["value"]
        endpoint = setting.get("endpoint", "")
        if not endpoint:
            return {"ok": False, "status": "unconfigured", "message": "尚未配置 Endpoint"}
        res = self.discover_models(
            base_url=endpoint,
            protocol=setting.get("provider", ""),
            api_key=self._read_secrets().get(
                "model_api_key" if kind == "model" else "search_api_key", ""
            ),
        )
        return {
            "ok": res["ok"],
            "status": "ok" if res["ok"] else "error",
            "message": f"发现 {len(res['models'])} 个模型" if res["ok"] else res.get("error", "连接失败"),
        }

    def get_wechat_mp(self) -> dict[str, Any]:
        self._load_env_file()
        raw = self.get_setting("wechat_mp")
        cfg = {**DEFAULT_WECHAT_MP, **(raw.get("value") or {})}
        secret = (
            self._read_secrets().get("wechat_mp_app_secret")
            or os.environ.get("WECHAT_MP_APP_SECRET")
            or ""
        ).strip()
        return {
            **cfg,
            "secret_configured": bool(secret),
            "secret_masked": self._mask_secret_value(secret) if secret else "",
            "revision_id": raw.get("revision_id", ""),
            "updated_at": raw.get("updated_at"),
        }

    def update_wechat_mp(self, body: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_wechat_mp()
        app_id = str(body.get("app_id") if body.get("app_id") is not None else cur["app_id"]).strip()[:120]
        author = str(body.get("author") if body.get("author") is not None else cur["author"]).strip()[:60]
        thumb_id = str(
            body.get("default_thumb_media_id")
            if body.get("default_thumb_media_id") is not None
            else cur["default_thumb_media_id"]
        ).strip()[:200]
        enabled = bool(body.get("enabled")) if "enabled" in body else bool(cur["enabled"])
        need_comment = 1 if body.get("need_open_comment", cur["need_open_comment"]) else 0
        only_fans = 1 if body.get("only_fans_can_comment", cur["only_fans_can_comment"]) else 0

        if isinstance(body.get("app_secret"), str) and body["app_secret"].strip():
            self._write_secret("wechat_mp_app_secret", body["app_secret"].strip())
        elif body.get("clear_secret") is True:
            self._write_secret("wechat_mp_app_secret", "")

        value = {
            "enabled": enabled,
            "app_id": app_id,
            "author": author,
            "default_thumb_media_id": thumb_id,
            "need_open_comment": need_comment,
            "only_fans_can_comment": only_fans,
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('wechat_mp',?,?,?)",
                (_json(value), _id(), _now()),
            )
        return self.get_wechat_mp()

    def get_studio_channels(self) -> dict[str, Any]:
        from mica.knowledge.notebooklm_cli import find_notebooklm_cli
        from mica.knowledge.studio_ppt import _libreoffice

        raw = self.get_setting("studio_channels")
        stored = (raw.get("value") or {}).get("ppt") or {}
        ppt = {key: stored.get(key, default) for key, default in DEFAULT_STUDIO_CHANNELS["ppt"].items()}
        # 平滑兼容：旧版本已手写 prompt 但未配置 skill_name 时，保留为独立自定义提示词模式
        if "skill_name" not in stored and str(stored.get("prompt") or "").strip():
            ppt["skill_name"] = "custom"
        cli = find_notebooklm_cli(str(ppt.get("cli_path") or ""))
        cli_err = f"自定义 notebooklm CLI 路径无效：{ppt['cli_path']}" if str(ppt.get("cli_path") or "").strip() and not cli else ""
        pool = self.get_model_pool()
        native_ready = any(
            m.get("enabled") and (m.get("api_key_configured") or m.get("protocol") == "ollama")
            for m in pool.get("models", [])
        )
        return {
            "ppt": ppt,
            "ppt_cli_available": bool(cli),
            "ppt_cli_path": cli,
            "ppt_cli_error": cli_err,
            "native_model_available": native_ready,
            "libreoffice_available": _libreoffice() is not None,
            "revision_id": raw.get("revision_id", ""),
            "updated_at": raw.get("updated_at"),
        }

    def update_studio_channels(self, body: dict[str, Any]) -> dict[str, Any]:
        cur = self.get_studio_channels()["ppt"]
        raw_prompt = body.get("prompt") if body.get("prompt") is not None else cur.get("prompt", "")
        raw_cli = body.get("cli_path") if body.get("cli_path") is not None else cur.get("cli_path", "")
        raw_skill = body.get("skill_name") if "skill_name" in body else cur.get("skill_name", "default_deck")
        skill_text = str(raw_skill or "").strip()
        skill_name = validate_skill_name(skill_text) if skill_text else "default_deck"
        ppt = {
            "enabled": bool(body.get("enabled")) if "enabled" in body else bool(cur["enabled"]),
            "engine": body.get("engine") if body.get("engine") in ("notebooklm", "native") else cur["engine"],
            "format": body.get("format") if body.get("format") in ("pptx", "pdf") else cur["format"],
            "style": body.get("style") if body.get("style") in ("detailed", "presenter") else cur["style"],
            "skill_name": skill_name,
            "prompt": str(raw_prompt).strip()[:4000],
            "auto_delete_notebook": bool(body.get("auto_delete_notebook"))
            if "auto_delete_notebook" in body else bool(cur["auto_delete_notebook"]),
            "cli_path": str(raw_cli).strip()[:500],
        }
        with self.workspace.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO workspace_settings VALUES ('studio_channels',?,?,?)",
                (_json({"ppt": ppt}), _id(), _now()),
            )
        return self.get_studio_channels()

    def resolve_wechat_credentials(self) -> tuple[str, str, dict[str, Any]]:
        self._load_env_file()
        cfg = self.get_wechat_mp()
        secret = (
            self._read_secrets().get("wechat_mp_app_secret")
            or os.environ.get("WECHAT_MP_APP_SECRET")
            or ""
        ).strip()
        return cfg.get("app_id", ""), secret, cfg
