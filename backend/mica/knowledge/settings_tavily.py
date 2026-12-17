"""Tavily 联网检索密钥池、月度熔断隔离与检索调度（SettingsStore 领域子模块）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from mica.core.primitives import WorkspaceError
from mica.knowledge import budgets
from mica.knowledge.workspace import _now

DEFAULT_SEARCH = {
    "version": 2,
    "enabled": False,
    "provider": "tavily",
    "endpoint": "https://api.tavily.com/search",
    "public_terms_only": True,
    "daily_search_cap": budgets.DAILY_DEFAULTS["search"],
    "active_fingerprint": "",
}

try:
    _TAVILY_TZ = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:
    _TAVILY_TZ = timezone.utc


def _shanghai_month_bounds() -> tuple[str, str]:
    now = datetime.now(_TAVILY_TZ)
    month = now.strftime("%Y-%m")
    if now.month == 12:
        nxt = now.replace(year=now.year + 1, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        nxt = now.replace(month=now.month + 1, day=1, hour=0, minute=0, second=0, microsecond=0)
    return month, nxt.isoformat(timespec="seconds")


def _key_fingerprint(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _split_key_list(raw: str) -> list[str]:
    out: list[str] = []
    for tok in re.split(r"[\s,;]+", raw or ""):
        k = tok.strip().strip("\"'")
        if k and k not in out:
            out.append(k)
    return out


def _tavily_failover_reason(status_code: int, body_text: str) -> tuple[bool, bool, str]:
    """返回 (是否顺延切换下一组, 是否关入本月小黑屋, 人类可读原因)。"""
    if status_code == 432:
        return True, True, "HTTP 432 本月额度已耗尽"
    if status_code == 429:
        return True, True, "HTTP 429 配额/限流耗尽"
    if status_code in (401, 403):
        return True, True, f"HTTP {status_code} 密钥无效或无权限"
    low = (body_text or "").lower()
    if status_code >= 400 and any(
        tok in low
        for tok in ("quota", "usage limit", "plan limit", "credit", "exhausted", "exceeded", "rate limit")
    ):
        return True, True, f"HTTP {status_code} 额度耗尽"
    if status_code >= 500:
        return True, False, f"HTTP {status_code} 服务端临时异常"
    return False, False, f"Tavily HTTP {status_code}: {(body_text or '')[:180]}"



class TavilyPoolMixin:
    """Tavily 密钥池管理、月度小黑屋隔离与多 Key 故障转移检索。"""

    def _raw_search_setting(self) -> dict[str, Any]:
        from .search_providers import normalize
        with self.workspace.connection() as db:
            row = db.execute("SELECT value FROM workspace_settings WHERE key='search'").fetchone()
        config = normalize(json.loads(row["value"]) if row else dict(DEFAULT_SEARCH))
        return {**config, "endpoint": config["providers"]["tavily"]["endpoint"], "api_key_env": config["providers"]["tavily"].get("api_key_env", "")}

    def search_query(self, query: str, **options: Any) -> dict[str, Any]:
        from .search_providers import SearchProviders
        return SearchProviders(self).query(query, **options)

    def search_key_configured(self, provider: str) -> bool:
        """目录源按 provider 名引用密钥；此处只回答是否已配置，不返回密钥值。"""
        provider = (provider or "").strip().lower()
        if provider == "tavily":
            return bool(self._collect_tavily_keys())
        from .search_providers import DEFAULTS
        meta = DEFAULTS.get(provider) or {}
        self._load_env_file()
        env_name = str(meta.get("api_key_env") or f"SEARCH_{provider.upper()}_API_KEY")
        if os.environ.get(env_name, "").strip():
            return True
        if provider == "searxng":
            endpoint = str((self._raw_search_setting().get("providers") or {}).get("searxng", {}).get("endpoint") or "").strip()
            return bool(endpoint)
        return bool(self._read_secrets().get(f"search_{provider}_api_key", "").strip())

    def _collect_tavily_keys(self) -> list[dict[str, str]]:
        """汇总工作区多Key/单Key及 config/secrets.env 环境变量中的 Tavily 资源池（保序去重）。"""
        self._load_env_file()
        secrets = self._read_secrets()
        candidates: list[tuple[str, str]] = []
        configured_env = self._raw_search_setting().get("api_key_env", "")
        if configured_env:
            for k in _split_key_list(os.environ.get(configured_env, "")):
                candidates.append((k, f"env:{configured_env}"))
        for k in _split_key_list(secrets.get("search_api_keys", "")):
            candidates.append((k, "工作区密钥池"))
        for k in _split_key_list(secrets.get("search_api_key", "")):
            candidates.append((k, "工作区单密钥"))
        for k in _split_key_list(os.environ.get("TAVILY_API_KEYS", "")):
            candidates.append((k, "env:TAVILY_API_KEYS"))
        for k in _split_key_list(os.environ.get("TAVILY_API_KEY", "")):
            candidates.append((k, "env:TAVILY_API_KEY"))
        for idx in range(2, 11):
            env_name = f"TAVILY_API_KEY_{idx}"
            for k in _split_key_list(os.environ.get(env_name, "")):
                candidates.append((k, f"env:{env_name}"))

        entries: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw, source in candidates:
            if raw in seen:
                continue
            seen.add(raw)
            entries.append(
                {
                    "key": raw,
                    "fingerprint": _key_fingerprint(raw),
                    "masked": self._mask_secret_value(raw),
                    "source": source,
                }
            )
        return entries

    def _set_active_tavily_fp(self, fp: str) -> None:
        # 资源池状态不回写配置快照，避免搜索期间覆盖新选中的提供方/地址。
        with self.workspace.connection(write=True) as db:
            db.execute("UPDATE workspace_settings SET value=json_set(value,'$.active_fingerprint',?) WHERE key='search'", (fp,))

    def get_tavily_pool_status(self) -> dict[str, Any]:
        cfg = self._raw_search_setting()
        entries = self._collect_tavily_keys()
        month, next_reset = _shanghai_month_bounds()
        with self.workspace.connection() as db:
            rows = {
                r["fingerprint"]: dict(r)
                for r in db.execute("SELECT * FROM tavily_key_pool_state").fetchall()
            }
        active_fp = str(cfg.get("active_fingerprint") or "")
        slots: list[dict[str, Any]] = []
        avail = 0
        jailed = 0
        for idx, item in enumerate(entries, start=1):
            fp = item["fingerprint"]
            st = rows.get(fp) or {}
            in_jail = bool(st.get("jailed_month")) and st.get("jailed_month") == month
            if in_jail:
                jailed += 1
            else:
                avail += 1
            slots.append(
                {
                    "index": idx,
                    "fingerprint": fp,
                    "masked": item["masked"],
                    "source": item["source"],
                    "status": "jailed" if in_jail else "available",
                    "is_active": bool(active_fp and active_fp == fp and not in_jail),
                    "jailed_month": month if in_jail else "",
                    "jailed_until": (st.get("jailed_until") or next_reset) if in_jail else "",
                    "reason": (st.get("reason") or "") if in_jail else "",
                    "last_used_at": st.get("last_used_at") or "",
                }
            )
        if not any(s["is_active"] for s in slots):
            first_ok = next((s for s in slots if s["status"] == "available"), None)
            if first_ok:
                first_ok["is_active"] = True
                active_fp = first_ok["fingerprint"]
        return {
            "current_month": month,
            "next_reset_at": next_reset,
            "total_keys": len(entries),
            "available_keys": avail,
            "jailed_keys": jailed,
            "active_fingerprint": active_fp,
            "endpoint": cfg.get("endpoint") or "https://api.tavily.com/search",
            "enabled": bool(cfg.get("enabled", False)),
            "daily_search_cap": int(cfg.get("daily_search_cap", budgets.DAILY_DEFAULTS["search"])),
            "keys": slots,
        }

    def jail_tavily_key(
        self, fingerprint: str, *, reason: str = "手动移入本月小黑屋", last_status: int = 0
    ) -> dict[str, Any]:
        fp = (fingerprint or "").strip()
        entries = self._collect_tavily_keys()
        if not fp or not any(e["fingerprint"] == fp for e in entries):
            raise WorkspaceError("未找到对应的 Tavily Key 槽位", 404)
        month, next_reset = _shanghai_month_bounds()
        now = _now()
        with self.workspace.connection(write=True) as db:
            prev = db.execute(
                "SELECT last_used_at FROM tavily_key_pool_state WHERE fingerprint=?",
                (fp,),
            ).fetchone()
            last_used = prev["last_used_at"] if prev else ""
            db.execute(
                """INSERT OR REPLACE INTO tavily_key_pool_state
                   (fingerprint, jailed_month, jailed_until, reason, last_status, last_used_at, updated_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (fp, month, next_reset, reason[:240], int(last_status), last_used, now),
            )
        return self.get_tavily_pool_status()

    def release_tavily_keys(
        self, *, fingerprint: str = "", release_all: bool = False
    ) -> dict[str, Any]:
        fp = (fingerprint or "").strip()
        with self.workspace.connection(write=True) as db:
            if release_all or not fp:
                db.execute(
                    "UPDATE tavily_key_pool_state SET jailed_month='', jailed_until='', reason='', updated_at=?",
                    (_now(),),
                )
            else:
                db.execute(
                    "UPDATE tavily_key_pool_state SET jailed_month='', jailed_until='', reason='', updated_at=? WHERE fingerprint=?",
                    (_now(), fp),
                )
        return self.get_tavily_pool_status()

    def _mark_tavily_success(self, fp: str) -> None:
        now = _now()
        with self.workspace.connection(write=True) as db:
            db.execute(
                """INSERT OR REPLACE INTO tavily_key_pool_state
                   (fingerprint, jailed_month, jailed_until, reason, last_status, last_used_at, updated_at)
                   VALUES (?,'','','',200,?,?)""",
                (fp, now, now),
            )
        self._set_active_tavily_fp(fp)

    def tavily_search(
        self,
        query: str,
        *,
        max_results: int | None = None,
        topic: str = "general",
        search_depth: str = "basic",
        days: int | None = None,
        consume_budget: bool = True,
        only_fingerprint: str = "",
    ) -> dict[str, Any]:
        """执行 Tavily 检索；配额耗尽(429/432)或鉴权失效时关入本月小黑屋并无缝切换下一组 Key。"""
        if not isinstance(query, str) or not query.strip() or len(query) > 1000:
            raise WorkspaceError("请提供不超过1000字符的公开搜索关键词", 422)
        q = query.strip()
        cfg = self._raw_search_setting()
        parameters = cfg["parameters"]
        endpoint = str(cfg.get("endpoint") or "https://api.tavily.com/search").strip()
        parts = urlsplit(endpoint)
        if parts.scheme != "https" or not parts.netloc:
            raise WorkspaceError("Tavily 搜索接口必须使用合法 HTTPS 地址", 422)

        entries = self._collect_tavily_keys()
        if not entries:
            raise WorkspaceError("尚未配置任何 Tavily API Key（请在工作区或 config/secrets.env 中配置）", 409)

        pool = self.get_tavily_pool_status()
        status_map = {s["fingerprint"]: s for s in pool["keys"]}
        fp_only = (only_fingerprint or "").strip()
        if fp_only:
            target = next((e for e in entries if e["fingerprint"] == fp_only), None)
            if target is None:
                raise WorkspaceError("指定的 Tavily Key 不存在", 404)
            ordered = [(i + 1, e) for i, e in enumerate(entries) if e["fingerprint"] == fp_only]
        else:
            healthy = [
                (i + 1, e)
                for i, e in enumerate(entries)
                if status_map[e["fingerprint"]]["status"] == "available"
            ]
            if not healthy:
                raise WorkspaceError(
                    f"本月（{pool['current_month']}）全部 {len(entries)} 组 Tavily Key 均已耗尽并关入小黑屋，将于 {pool['next_reset_at'][:10]} 自动重置，或点击「移出小黑屋」/补充新 Key。",
                    429,
                )
            active_fp = pool["active_fingerprint"]
            start = next((idx for idx, (_, e) in enumerate(healthy) if e["fingerprint"] == active_fp), 0)
            ordered = healthy[start:] + healthy[:start]

        eff_topic = topic if topic in ("general", "news", "finance") else "general"
        eff_days = max(1, min(int(days or parameters["tavily_days"]), 30))
        req_payload: dict[str, Any] = {
            "query": q,
            "topic": eff_topic,
            "search_depth": "advanced" if search_depth == "advanced" else "basic",
            "max_results": max(1, min(int(max_results or parameters["default_results"]), 10)),
            "include_answer": True,
            "days": eff_days,
        }
        if eff_topic != "news":  # Tavily 的 days 仅作用于 news；general 需显式传 time_range
            req_payload["time_range"] = "day" if eff_days <= 1 else "week" if eff_days <= 7 else "month"

        if consume_budget:
            self.consume_budget("search", 1)
        client = self._build_http_client(parameters["http_timeout_seconds"], target_url=endpoint)
        failover_events: list[str] = []
        last_err = "Tavily 请求失败"
        try:
            for slot_idx, item in ordered:
                api_key = item["key"]
                fp = item["fingerprint"]
                masked = item["masked"]
                try:
                    resp = client.post(
                        endpoint,
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": f"Bearer {api_key}",
                        },
                        json={**req_payload, "api_key": api_key},
                    )
                except httpx.HTTPError as exc:
                    msg = f"Key#{slot_idx}({masked}) 网络异常: {type(exc).__name__}"
                    failover_events.append(msg)
                    last_err = msg
                    continue

                if resp.status_code >= 400:
                    should_failover, should_jail, reason = _tavily_failover_reason(
                        resp.status_code, resp.text[:260]
                    )
                    if should_jail:
                        self.jail_tavily_key(fp, reason=reason, last_status=resp.status_code)
                        msg = f"Key#{slot_idx}({masked}) {reason}，已关入本月小黑屋"
                        failover_events.append(msg)
                        last_err = msg
                        continue
                    if should_failover:
                        msg = f"Key#{slot_idx}({masked}) {reason}，已顺延下一组"
                        failover_events.append(msg)
                        last_err = msg
                        continue
                    raise WorkspaceError(reason, 502)

                try:
                    data = resp.json()
                except ValueError as exc:
                    raise WorkspaceError("Tavily 返回内容不是合法 JSON", 502) from exc

                self._mark_tavily_success(fp)
                results = [
                    {
                        "title": str(r.get("title") or "").strip(),
                        "url": str(r.get("url") or "").strip(),
                        "content": str(r.get("content") or "")[:900],
                        "score": r.get("score") or 0,
                        "published_date": str(r.get("published_date") or "")[:40],
                    }
                    for r in (data.get("results") or [])
                    if isinstance(r, dict)
                ]
                return {
                    "ok": True,
                    "query": q,
                    "answer": str(data.get("answer") or ""),
                    "results": results,
                    "used_key_index": slot_idx,
                    "used_key_fingerprint": fp,
                    "used_key_masked": masked,
                    "failover_events": failover_events,
                    "pool": self.get_tavily_pool_status(),
                }
        finally:
            client.close()

        raise WorkspaceError(
            f"{last_err}（已尝试 {len(ordered)} 组 Key；可用池请检查小黑屋状态）",
            429,
        )

    def test_tavily_pool(
        self, *, fingerprint: str = "", query: str = "open source knowledge base"
    ) -> dict[str, Any]:
        try:
            res = self.tavily_search(
                query,
                max_results=2,
                topic="general",
                search_depth="basic",
                consume_budget=False,
                only_fingerprint=fingerprint,
            )
            switch_tip = (
                f"（期间自动切换：{' -> '.join(res['failover_events'])}）"
                if res["failover_events"]
                else ""
            )
            return {
                "ok": True,
                "used_key_index": res["used_key_index"],
                "used_key_fingerprint": res["used_key_fingerprint"],
                "used_key_masked": res["used_key_masked"],
                "result_count": len(res["results"]),
                "failover_events": res["failover_events"],
                "pool": res["pool"],
                "message": f"Key#{res['used_key_index']}（{res['used_key_masked']}）检索成功，返回 {len(res['results'])} 条结果{switch_tip}",
            }
        except WorkspaceError as exc:
            return {
                "ok": False,
                "error": exc.message,
                "failover_events": [],
                "pool": self.get_tavily_pool_status(),
                "message": exc.message,
            }

    def update_search(self, body: dict[str, Any]) -> dict[str, Any]:
        from .search_providers import SearchProviders
        return SearchProviders(self).update(body)
