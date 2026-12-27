"""本地人物画像：可恢复草案、候选知识源与资料审阅、原子配置激活。

仅公开人物画像维度（不含 private_constraints 与 local_only 资料）可按需用于模型结构化解析与知识源推荐；
所有私有约束与本机资料固定为 local_only。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any, Callable
from urllib.parse import urlsplit

from mica.packs.catalog import KINDS as CATALOG_SOURCE_KINDS, MAX_SOURCE_CANDIDATES, TIERS as CATALOG_SOURCE_TIERS
from .domain_policy import domain_key
from .discovery_preferences import MAX_DIRECTIONS, normalize_directions, public_queries
from .licensed_sources import PROVIDERS
from .sources import ADAPTERS, list_source_adapters, public_url
from .web_list import normalize_web_list
from .workspace import KINDS, WorkspaceError, _now

SCHEMA_VERSION = 1
_PLACEHOLDER_HOSTS = {"example.com", "example.org", "example.net", "localhost"}
PRIVACY = {
    "scope": "local_only",
    "allow_private_content_to_external_model": False,
    "external_search": False,
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _id() -> str:
    return uuid.uuid4().hex


def _text(value: Any, field: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise WorkspaceError(f"{field}必须是有效文本，且不超过{limit}字符", 422)
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise WorkspaceError(f"{field}包含无效字符", 422) from exc
    return value.strip()


def _profile(value: Any, *, complete: bool) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkspaceError("画像必须为对象", 422)
    profile = {
        key: _text(value.get(key, ""), key, limit)
        for key, limit in (
            ("description", 8000),
            ("occupation", 500),
            ("goal", 4000),
            ("task_title", 500),
            ("task_question", 4000),
            ("private_constraints", 8000),
            ("calibration_context", 6000),
            ("calibration_answer", 2000),
            ("calibration_question", 300),
        )
    }
    for key, default, allowed in (
        ("depth", "practical", {"overview", "practical", "expert"}),
        ("output_kind", "research_memo", set(KINDS)),
    ):
        selected = value.get(key, default)
        if not isinstance(selected, str) or selected not in allowed:
            raise WorkspaceError(f"{key}取值无效", 422)
        profile[key] = selected
    for key, default in (("languages", ["zh"]), ("domains", [])):
        entries = value.get(key, default)
        if not isinstance(entries, list) or len(entries) > 30:
            raise WorkspaceError(f"{key}必须为至多30项的列表", 422)
        normalized = [_text(entry, key, 500) for entry in entries]
        if any(not entry for entry in normalized):
            raise WorkspaceError(f"{key}不能包含空项", 422)
        profile[key] = list(dict.fromkeys(normalized))
    if not profile["languages"] or set(profile["languages"]) - {"zh", "en"}:
        raise WorkspaceError("资料语言只能选择zh或en，且至少一项", 422)
    if complete:
        if not profile["domains"]:
            raise WorkspaceError("请至少选择或添加一个关注主题", 422)
        profile["goal"] = profile["goal"] or "持续跟踪关注主题的更新"
    profile["task_title"] = profile["task_title"] or profile["goal"][:500]
    profile["discovery_directions"] = normalize_directions(
        value.get("discovery_directions", []), profile["domains"],
        "\n".join(profile[key] for key in ("description", "calibration_context", "calibration_answer")),
    )
    return profile


def _interpret(description: str) -> dict[str, Any]:
    """仅截取用户明确写出的原句片段；不猜测职业、领域或任务。"""
    value: dict[str, Any] = {"description": description}
    patterns = {
        "occupation": r"(?:我是一名|我是一个|我是|职业[：:])\s*([^，。；\n]{1,100})",
        "goal": r"(?:希望|目标[：:]|目的是|想要)\s*([^。；\n]+)",
        "domains": r"(?:关注|研究领域[：:]|领域[：:])\s*([^。；\n]+)",
        "task_title": r"(?:当前任务|手头任务|课题)[：:]\s*([^。；\n]{1,500})",
        "task_question": r"(?:待解问题|需要解决的问题)[：:]\s*([^。；\n]{1,4000})",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, description)
        if match:
            fragment = match.group(1).strip()
            if key == "domains":
                fragment = re.split(r"[，,]\s*(?:希望|目标|想要)", fragment)[0]
                value[key] = [
                    part.strip()[:500]
                    for part in re.split(r"[、,，]|以及|和", fragment)
                    if part.strip()
                ][:30]
            else:
                value[key] = fragment[:4000]
    return _profile(value, complete=False)


def _normalize_sources(
    raw: Any, domains: list[str], *, strict: bool
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise WorkspaceError("候选知识源列表格式无效", 422)
    if strict and len(raw) > MAX_SOURCE_CANDIDATES:
        raise WorkspaceError(f"一次最多确认 {MAX_SOURCE_CANDIDATES} 个候选知识源", 422)
    default_domain = domains[0] if domains else "未分类"
    allowed_domains = set(domains)
    out: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            if strict:
                raise WorkspaceError("候选知识源条目必须为对象", 422)
            continue
        raw_url = str(item.get("url") or "").strip()
        try:
            url = public_url(raw_url)
        except WorkspaceError:
            if strict:
                raise
            continue
        host = (urlsplit(url).hostname or "").lower()
        if host in _PLACEHOLDER_HOSTS or host.endswith(".example"):
            if strict:
                raise WorkspaceError(f"不能使用示例占位域名：{host}", 422)
            continue
        if url in seen_urls:
            continue
        title = str(item.get("title") or "").strip()[:500]
        if not title:
            if strict:
                raise WorkspaceError("知识源标题不能为空", 422)
            title = host
        adapter = str(item.get("adapter") or "rss").strip()
        if adapter in PROVIDERS:
            if strict:
                raise WorkspaceError("授权数据库需在知识源设置中单独登记和试采", 422)
            continue
        if adapter not in list_source_adapters():
            if strict:
                raise WorkspaceError(f"不支持的知识源协议：{adapter}", 422)
            adapter = "rss"
        try:
            web_list = normalize_web_list(item.get("web_list"), adapter)
        except WorkspaceError:
            if strict:
                raise
            continue
        domain = str(item.get("domain") or "").strip()[:500]
        if not domain or (allowed_domains and domain not in allowed_domains):
            domain = default_domain
        raw_iv = item.get("interval_hours", 24)
        interval_hours = raw_iv if isinstance(raw_iv, int) and not isinstance(raw_iv, bool) else 24
        interval_hours = max(1, min(interval_hours, 720))
        reason = str(item.get("reason") or "").strip()[:300]
        origin = str(item.get("origin") or "ai_recommended").strip()
        if origin not in ("builtin_catalog", "ai_recommended", "manual", "feedback_discovered", "direction_derived"):
            origin = "ai_recommended"
        raw_kws = item.get("keywords")
        if isinstance(raw_kws, str):
            kw_seq = re.split(r"[,，、\n]+", raw_kws)
        elif isinstance(raw_kws, list):
            kw_seq = [str(x) for x in raw_kws]
        else:
            kw_seq = []
        keywords: list[str] = []
        for x in kw_seq:
            t = x.strip()[:80]
            if t and t not in keywords:
                keywords.append(t)
            if len(keywords) >= 30:
                break
        sid = str(item.get("id") or "").strip()[:64] or _id()
        seen_urls.add(url)
        entry: dict[str, Any] = {
            "id": sid,
            "title": title,
            "url": url,
            "domain": domain,
            "adapter": adapter,
            "interval_hours": interval_hours,
            "keywords": keywords,
            "reason": reason,
            "selected": bool(item.get("selected", True)),
            "origin": origin,
        }
        if isinstance(item.get("direction_id"), str) and item["direction_id"]:
            entry["direction_id"] = item["direction_id"][:64]
        if item.get("profile_query") is True:
            entry["profile_query"] = True
        if web_list is not None:
            entry["web_list"] = web_list
        tier = str(item.get("tier") or "").strip()
        if tier in CATALOG_SOURCE_TIERS:
            entry["tier"] = tier
        source_kind = str(item.get("source_kind") or "").strip()
        if source_kind in CATALOG_SOURCE_KINDS:
            entry["source_kind"] = source_kind
        if isinstance(item.get("tags"), list) and item["tags"]:
            entry["tags"] = [str(t).strip()[:60] for t in item["tags"] if str(t).strip()][:10]
        if isinstance(item.get("requires_search_key"), bool):
            entry["requires_search_key"] = item["requires_search_key"]
        if item.get("key_configured") is None or isinstance(item.get("key_configured"), bool):
            if "key_configured" in item:
                entry["key_configured"] = item["key_configured"]
        if isinstance(item.get("provider"), str) and item["provider"].strip():
            entry["provider"] = item["provider"].strip()[:80]
        raw_probe = item.get("probe")
        if isinstance(raw_probe, dict) and isinstance(raw_probe.get("ok"), bool):
            probe_out: dict[str, Any] = {
                "ok": raw_probe["ok"],
                "item_count": int(raw_probe.get("item_count") or 0),
            }
            if raw_probe.get("latest_published_at"):
                probe_out["latest_published_at"] = str(raw_probe["latest_published_at"])[:64]
            if isinstance(raw_probe.get("fresh"), bool):
                probe_out["fresh"] = raw_probe["fresh"]
            if isinstance(raw_probe.get("sample_titles"), list):
                probe_out["sample_titles"] = [
                    {
                        "title": str(s.get("title") or "")[:240],
                        **({"url": str(s["url"])[:500]} if s.get("url") else {}),
                        **({"published_at": str(s["published_at"])[:64]} if s.get("published_at") else {}),
                    }
                    for s in raw_probe["sample_titles"][:3]
                    if isinstance(s, dict) and str(s.get("title") or "").strip()
                ]
            if raw_probe.get("error"):
                probe_out["error"] = str(raw_probe["error"])[:300]
            if isinstance(raw_probe.get("latency_ms"), int):
                probe_out["latency_ms"] = raw_probe["latency_ms"]
            entry["probe"] = probe_out
        out.append(entry)
        if len(out) >= MAX_SOURCE_CANDIDATES:
            break
    return out


class ProfileStore:
    def __init__(self, connection: Callable[..., Any]):
        self._connection = connection

    def open(self) -> None:
        with self._connection(write=True) as db:
            for statement in (
                "CREATE TABLE IF NOT EXISTS profile_schema (id INTEGER PRIMARY KEY CHECK(id=1), schema_version INTEGER NOT NULL)",
                "CREATE TABLE IF NOT EXISTS profile_configs (revision_id TEXT PRIMARY KEY, configured_at TEXT NOT NULL, payload TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS profile_active (id INTEGER PRIMARY KEY CHECK(id=1), revision_id TEXT NOT NULL REFERENCES profile_configs(revision_id))",
                "CREATE TABLE IF NOT EXISTS profile_draft (id INTEGER PRIMARY KEY CHECK(id=1), revision_id TEXT NOT NULL, parent_revision TEXT, stage TEXT NOT NULL, profile TEXT NOT NULL, review TEXT, sources_json TEXT NOT NULL DEFAULT '[]')",
            ):
                db.execute(statement)
            cols = {
                row[1]
                for row in db.execute("PRAGMA table_info(profile_draft)").fetchall()
            }
            if "sources_json" not in cols:
                db.execute(
                    "ALTER TABLE profile_draft ADD COLUMN sources_json TEXT NOT NULL DEFAULT '[]'"
                )
            db.execute(
                "INSERT OR IGNORE INTO profile_schema VALUES (1,?)", (SCHEMA_VERSION,)
            )
            if (
                db.execute(
                    "SELECT schema_version FROM profile_schema WHERE id=1"
                ).fetchone()[0]
                != SCHEMA_VERSION
            ):
                raise WorkspaceError("人物画像存储版本不受支持", 409)

    @staticmethod
    def _active(db: Any) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT c.* FROM profile_active a JOIN profile_configs c ON c.revision_id=a.revision_id WHERE a.id=1"
        ).fetchone()
        if row is None:
            return None
        return {
            "revision_id": row["revision_id"],
            "configured_at": row["configured_at"],
            **json.loads(row["payload"]),
        }

    @staticmethod
    def _draft(db: Any) -> Any:
        return db.execute("SELECT * FROM profile_draft WHERE id=1").fetchone()

    @staticmethod
    def _coverage(db: Any, domains: list[str]) -> tuple[list[dict[str, Any]], str]:
        if not domains:
            return [], hashlib.sha256(b"[]").hexdigest()
        placeholders = ",".join("?" for _ in domains)
        # 领域由专题绑定派生：按条目专题的绑定领域归组统计画像资料覆盖。
        rows = db.execute(
            f"""SELECT i.id,i.revision_id,r.metadata,lt.domain,
                       json_extract(r.metadata,'$.status') AS status
                FROM items i
                JOIN item_topics it ON it.item_id=i.id
                JOIN library_topics lt ON lt.topic=it.topic
                JOIN item_revisions r ON r.item_id=i.id AND r.revision_id=i.revision_id
                WHERE lt.domain IN ({placeholders}) ORDER BY lt.domain,i.id""",
            domains,
        )
        groups: dict[str, list[Any]] = {domain: [] for domain in domains}
        identities = []
        for row in rows:
            groups[row["domain"]].append(row)
            identities.append([row["id"], row["domain"], row["revision_id"]])
        coverage = []
        for domain, items in groups.items():
            samples = [json.loads(row["metadata"]) for row in items[:5]]
            coverage.append(
                {
                    "domain": domain,
                    "item_count": len(items),
                    "reviewed_count": sum(
                        item["status"] == "excerpt_reviewed" for item in items
                    ),
                    "samples": [
                        {
                            key: item.get(key, "")
                            for key in ("id", "title", "filename", "status")
                        }
                        for item in samples
                    ],
                }
            )
        return coverage, hashlib.sha256(_json(identities).encode()).hexdigest()

    def _snapshot(self, db: Any) -> dict[str, Any]:
        active, row = self._active(db), self._draft(db)
        draft = (
            None
            if row is None
            else {
                "revision_id": row["revision_id"],
                "stage": row["stage"],
                "profile": json.loads(row["profile"]),
            }
        )
        profile = draft["profile"] if draft else (active["profile"] if active else {})
        sources_raw = row["sources_json"] if row and "sources_json" in row.keys() else "[]"
        try:
            recommended_sources = json.loads(sources_raw or "[]")
            if not isinstance(recommended_sources, list):
                recommended_sources = []
        except ValueError:
            recommended_sources = []
        if row and row["stage"] == "review" and row["review"]:
            coverage = json.loads(row["review"])["coverage"]
        else:
            coverage, _ = self._coverage(db, profile.get("domains", []))
        return {
            "draft": draft,
            "active": active,
            # 引导页「已有资料分布」按专题绑定的领域统计，不再读条目上的主专题名。
            "existing_domains": [
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT lt.domain FROM item_topics it JOIN library_topics lt ON lt.topic=it.topic"
                    " JOIN items i ON i.id=it.item_id ORDER BY lt.domain"
                )
            ],
            "coverage": coverage,
            "recommended_sources": recommended_sources,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._connection() as db:
            db.execute("BEGIN")
            return self._snapshot(db)

    def current(self) -> dict[str, Any] | None:
        with self._connection() as db:
            return self._active(db)

    def _expected(self, db: Any, revision_id: str | None) -> Any:
        draft = self._draft(db)
        active = self._active(db)
        expected = (
            draft["revision_id"]
            if draft
            else (active["revision_id"] if active else None)
        )
        if revision_id != expected:
            raise WorkspaceError("画像已在其他窗口变更，请刷新后重试", 409)
        return draft

    def _save(
        self,
        profile: dict[str, Any],
        revision_id: str | None,
        stage: str,
        *,
        preserve_sources: bool = True,
    ) -> dict[str, Any]:
        with self._connection(write=True) as db:
            prev_draft = self._expected(db, revision_id)
            active = self._active(db)
            prev_sources = (
                prev_draft["sources_json"]
                if preserve_sources and prev_draft and "sources_json" in prev_draft.keys()
                else "[]"
            )
            if prev_draft and prev_sources:
                old_queries = {query["id"]: query for query in public_queries(json.loads(prev_draft["profile"]))}
                new_queries = {query["id"]: query for query in public_queries(profile)}
                changed_domains = {
                    query["domain"] for queries, other in ((old_queries, new_queries), (new_queries, old_queries))
                    for ident, query in queries.items() if query != other.get(ident)
                }
                prev_sources = _json([
                    source for source in json.loads(prev_sources)
                    if source.get("domain") in profile["domains"]
                    and (source.get("origin") != "ai_recommended" or source.get("domain") not in changed_domains)
                ])
            db.execute(
                "INSERT OR REPLACE INTO profile_draft VALUES (1,?,?,?,?,NULL,?)",
                (
                    _id(),
                    active["revision_id"] if active else None,
                    stage,
                    _json(profile),
                    prev_sources or "[]",
                ),
            )
            return self._snapshot(db)

    def interpret(
        self,
        *,
        description: str,
        revision_id: str | None = None,
        parsed_profile: dict[str, Any] | None = None,
        calibration: dict[str, str] | None = None,
        editing_profile: dict[str, Any] | None = None,
        merge_suggested_domains: bool = False,
    ) -> dict[str, Any]:
        description = _text(description, "原始需求", 8000)
        if not description:
            raise WorkspaceError("请填写人物描述与关注问题", 422)
        snapshot = self.snapshot()
        previous = (snapshot["draft"] or snapshot["active"] or {}).get("profile", {})
        baseline = editing_profile if editing_profile is not None else previous
        fields = {**_interpret(description), **(parsed_profile or {})}
        suggestions = fields.pop("discovery_directions", [])
        suggested_domains = fields.pop("suggested_domains", [])
        inferred_domains = (parsed_profile or {}).get("domains") or suggested_domains
        if not fields["domains"]:
            fields["domains"] = suggested_domains
        if editing_profile is not None:
            fields = dict(editing_profile)
            if merge_suggested_domains:
                fields["domains"] = list(dict.fromkeys([*fields["domains"], *inferred_domains]))[:30]
        fields.update(description=description, private_constraints=baseline.get("private_constraints", ""))
        for key in ("calibration_context", "calibration_answer", "calibration_question"):
            fields[key] = calibration[key] if calibration is not None else baseline.get(key, "")
        fields["discovery_directions"] = []
        prof = _profile(fields, complete=False)
        known = {}
        for direction in baseline.get("discovery_directions", []):
            if direction["domain"] in prof["domains"]:
                known[direction["domain"], direction["name"].casefold()] = direction
        evidence = "\n".join(prof[key] for key in ("description", "calibration_context", "calibration_answer"))
        for suggestion in suggestions[:6] if isinstance(suggestions, list) else ():
            try:
                for direction in normalize_directions([suggestion], prof["domains"], evidence, inferred=True):
                    key = direction["domain"], direction["name"].casefold()
                    existing = known.get(key)
                    if existing is None:
                        known[key] = direction
                    elif (editing_profile is not None and existing["origin"] == "inferred"
                          and not existing["public_search"] and not existing["examples"]):
                        known[key] = {**direction, "id": existing["id"]}
            except WorkspaceError:
                continue
        prof["discovery_directions"] = list(known.values())[:MAX_DIRECTIONS]
        return self._save(_profile(prof, complete=False), revision_id, "profile")

    def save(self, *, profile: dict, revision_id: str | None = None) -> dict[str, Any]:
        return self._save(_profile(profile, complete=True), revision_id, "materials")

    def save_sources(
        self,
        *,
        sources: list[dict[str, Any]],
        revision_id: str | None = None,
        strict: bool = True,
    ) -> dict[str, Any]:
        with self._connection(write=True) as db:
            draft = self._expected(db, revision_id)
            if draft is None:
                active = self._active(db)
                if active is None:
                    raise WorkspaceError("请先填写并保存人物画像草案", 409)
                prof = active["profile"]
                norm = _normalize_sources(sources, prof.get("domains", []), strict=strict)
                db.execute(
                    "INSERT OR REPLACE INTO profile_draft VALUES (1,?,?, 'materials', ?, NULL, ?)",
                    (_id(), active["revision_id"], _json(prof), _json(norm)),
                )
            else:
                prof = json.loads(draft["profile"])
                norm = _normalize_sources(sources, prof.get("domains", []), strict=strict)
                db.execute(
                    "UPDATE profile_draft SET revision_id=?, sources_json=? WHERE id=1",
                    (_id(), _json(norm)),
                )
            return self._snapshot(db)

    def review(
        self,
        *,
        revision_id: str,
        sources: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._connection(write=True) as db:
            draft = self._expected(db, revision_id)
            if draft is None:
                raise WorkspaceError("请先保存人物画像草案", 409)
            profile = _profile(json.loads(draft["profile"]), complete=True)
            if sources is not None:
                norm_sources = _normalize_sources(sources, profile["domains"], strict=True)
                sources_json = _json(norm_sources)
            else:
                sources_json = draft["sources_json"] if "sources_json" in draft.keys() else "[]"
            coverage, fingerprint = self._coverage(db, profile["domains"])
            selected_urls = sorted(
                s["url"] for s in json.loads(sources_json or "[]") if s.get("selected")
            )
            review = {
                "coverage": coverage,
                "fingerprint": fingerprint,
                "sources_hash": hashlib.sha256(_json(selected_urls).encode()).hexdigest(),
            }
            db.execute(
                "UPDATE profile_draft SET revision_id=?,stage='review',review=?,sources_json=? WHERE id=1",
                (_id(), _json(review), sources_json),
            )
            return self._snapshot(db)

    def activate(
        self,
        *,
        revision_id: str,
        removed_domains: list[str] | None = None,
        local_collection_time: str | None = None,
        start_sources: bool | None = None,
    ) -> dict[str, Any]:
        from .discovery import paired_collection_times

        with self._connection(write=True) as db:
            active = self._active(db)
            if active and active["revision_id"] == revision_id:
                snap = self._snapshot(db)
                snap["approved_sources"] = active.get("approved_sources", [])
                return snap
            draft = self._expected(db, revision_id)
            if draft is None or draft["stage"] != "review" or not draft["review"]:
                raise WorkspaceError("请先审阅当前草案", 409)
            if local_collection_time is not None and (
                not isinstance(local_collection_time, str)
                or (local_collection_time and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", local_collection_time))
            ):
                raise WorkspaceError("本地采集时间须为 HH:MM，也可留空使用手动采集", 422)
            if start_sources is not None and type(start_sources) is not bool:
                raise WorkspaceError("首次试采设置无效", 422)
            parent = active["revision_id"] if active else None
            if draft["parent_revision"] != parent:
                raise WorkspaceError("激活配置已变更，请重新保存草案", 409)
            profile = _profile(json.loads(draft["profile"]), complete=True)
            previous = active["profile"]["domains"] if active else []
            removed = [domain for domain in previous if domain not in profile["domains"]]
            if removed_domains is not None and (not isinstance(removed_domains, list) or not all(isinstance(d, str) for d in removed_domains)):
                raise WorkspaceError("待移除领域须为文本列表", 422)
            if removed != ([] if removed_domains is None else removed_domains):
                raise WorkspaceError("待移除的关注主题与确认内容不一致，请重新核对画像", 409)
            coverage, fingerprint = self._coverage(db, profile["domains"])
            if fingerprint != json.loads(draft["review"])["fingerprint"]:
                raise WorkspaceError("资料已变更，请重新审阅后确认", 409)
            all_sources = json.loads(
                (draft["sources_json"] if "sources_json" in draft.keys() else "[]") or "[]"
            )
            approved_sources = [s for s in all_sources if isinstance(s, dict) and s.get("selected")]
            payload = {
                "schema_version": SCHEMA_VERSION,
                "profile": profile,
                "privacy": PRIVACY,
                "coverage": coverage,
                "approved_sources": approved_sources,
                "parent_revision": parent,
                "mode": "local_basic",
                "approval": "explicit_confirmation",
            }
            db.execute(
                "INSERT INTO profile_configs VALUES (?,?,?)",
                (
                    revision_id,
                    _now(),
                    _json(payload),
                ),
            )
            now = _now()
            if parent is None and local_collection_time is not None:
                policy_row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
                policy = json.loads(policy_row[0])
                col = policy.setdefault("collection", {})
                col["enabled"] = bool(local_collection_time)
                if local_collection_time:
                    col["times"] = paired_collection_times(local_collection_time)
                col.pop("time", None)
                col.pop("model_uid", None)
                db.execute(
                    "UPDATE workspace_settings SET value=?,revision_id=?,updated_at=? WHERE key='discovery'",
                    (_json(policy), _id(), now),
                )
            if start_sources is True or (start_sources is None and parent is None and local_collection_time):
                db.executemany(
                    """INSERT INTO source_startups(profile_revision,url,payload,next_attempt_at)
                       VALUES(?,?,?,?)""",
                    [(revision_id, source["url"], _json(source), now) for source in approved_sources],
                )
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='discovery_query_decisions'").fetchone():
                from .discovery_lineage import record_query_activation

                record_query_activation(db, active or {}, profile, revision_id)
            db.execute(
                "INSERT OR REPLACE INTO profile_active VALUES (1,?)", (revision_id,)
            )
            db.execute("DELETE FROM profile_draft WHERE id=1")
            snap = self._snapshot(db)
            snap["approved_sources"] = approved_sources
            return snap

    @staticmethod
    def public_query_direction(profile: dict[str, Any], domain: str, query: str, direction_id: str = "") -> dict[str, Any] | None:
        matches = [d for d in profile.get("discovery_directions", [])
                   if d.get("public_search") is True and domain_key(d.get("domain") or "") == domain_key(domain)
                   and (d.get("query") or "").strip() == query.strip()
                   and (not direction_id or d.get("id") == direction_id)]
        return matches[0] if len(matches) == 1 else None

    def update_direction_query(
        self,
        domain: str,
        old_query: str,
        new_query: str,
        *,
        direction_id: str = "",
        db: Any | None = None,
    ) -> str | None:
        """恢复历史调优的正式检索词，继续使用画像的生效校验。"""
        from .discovery_lineage import record_query_activation

        def _apply(conn: Any) -> str | None:
            active = self._active(conn) or {}
            profile = active.get("profile") or {}
            direction = self.public_query_direction(profile, domain, old_query, direction_id)
            if direction is None or not new_query.strip():
                return None
            next_profile = {**profile, "discovery_directions": [
                {**d, "query": new_query.strip()} if d is direction else d for d in profile["discovery_directions"]
            ]}
            new_rev = _id()
            record_query_activation(conn, active, next_profile, new_rev)
            payload = {k: v for k, v in active.items() if k not in ("revision_id", "configured_at")}
            payload["profile"] = next_profile
            conn.execute("INSERT INTO profile_configs VALUES (?,?,?)", (new_rev, _now(), _json(payload)))
            conn.execute("UPDATE profile_active SET revision_id=? WHERE id=1", (new_rev,))
            return new_rev

        if db is not None:
            return _apply(db)
        with self._connection(write=True) as conn:
            return _apply(conn)
