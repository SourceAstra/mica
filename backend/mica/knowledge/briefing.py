"""四阶段后台认知提纯管线（Stage 2-4）、每日智库晨报合成与一键 L2 沉淀。"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from mica.knowledge.discovery_papers import arxiv_id, paper_state
from mica.knowledge.discovery_preferences import assess_candidate
from mica.knowledge.domain_policy import policy_for
from mica.knowledge.intelligence import BRIEF_READY_SQL
from mica.knowledge.intelligence_feed import (
    canonical_signal_url,
    cluster_identity_key,
    collection_bounds,
    select_unique_active_clusters,
)
from mica.knowledge.inbox import InboxService
from mica.knowledge.output_language import read_value as read_output_language
from mica.knowledge.questions import QuestionStore
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.settings import DEFAULT_DOMAIN_POLICY
from mica.knowledge.source_excerpt import candidate_page_excerpt
from mica.knowledge.source_recommendations import parse_json_block
from mica.knowledge.sources import SourceStore, _https_get
from mica.knowledge.taste import TasteModelService, extract_concepts, normalize_concept
from mica.knowledge.usage import UsageStore, canonical_article_key, evaluation_from_feedback
from mica.knowledge.worker_settings import get_settings as get_worker_settings
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now

LOGGER = logging.getLogger(__name__)


def _match_keyword(kw: str, text_lower: str) -> bool:
    """对纯 ASCII 关键词强制词边界匹配，避免 rag 误命中 average/coverage/storage。"""
    clean = (kw or "").strip().lower()
    if not clean:
        return False
    if re.fullmatch(r"[a-z0-9_+.-]+", clean):
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(clean)}(?![a-z0-9])", text_lower))
    return clean in text_lower


_LATEX_BRACES_RE = re.compile(r"\$([^$]+)\$")
_METRIC_VALID_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|x|倍|ms|us|ns|s|gb|tb|mb|tbps|gbps|bits?|tokens?|k|m|b)(?![a-zA-Z0-9])",
    re.IGNORECASE,
)


def _strip_latex(text: str) -> str:
    def _clean_inner(m: re.Match[str]) -> str:
        inner = m.group(1)
        inner = re.sub(r"\\(?:text|mathrm|mathbf|mathit)\{([^}]*)\}", r"\1", inner)
        inner = inner.replace("{", "").replace("}", "").replace("\\", "")
        return inner

    return _LATEX_BRACES_RE.sub(_clean_inner, text).strip()


def _clean_metrics(
    raw_metrics: list[Any],
    key_points: list[str],
    title: str,
    summary: str,
) -> list[str]:
    """提取干净、完整、含量化指标的短标签（严禁暴力截断英文长句，严禁残留 LaTeX，同数值去重）。"""
    out: list[str] = []
    seen_text: set[str] = set()
    seen_nums: set[str] = set()

    def _try_add(cand: str) -> None:
        cleaned = re.sub(r"\s+", " ", _strip_latex(str(cand or ""))).strip(" ,.;:。；，")
        if not cleaned or len(cleaned) > 28:
            return
        m = _METRIC_VALID_RE.search(cleaned)
        if not m or not re.search(r"[a-zA-Z\u3400-\u9fff]", cleaned[:m.start()] + cleaned[m.end():]):
            return
        num_sig = re.sub(r"\s+", "", m.group(0)).casefold()
        key = cleaned.casefold()
        if key not in seen_text and num_sig not in seen_nums:
            seen_text.add(key)
            seen_nums.add(num_sig)
            out.append(cleaned)

    for m in raw_metrics or []:
        _try_add(str(m))
    if not out:
        for kp in key_points or []:
            _try_add(kp)
    return out[:3]


def _title_tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", (text or "").lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class BriefingService:
    def __init__(
        self,
        workspace: WorkspaceStore,
        discovery: Any,
        taste: TasteModelService,
        usage: UsageStore,
        questions: QuestionStore,
        knowledge: KnowledgeStore,
        sources: SourceStore,
        inbox: InboxService,
        models: Any,
    ):
        self.workspace = workspace
        self.discovery = discovery
        self.taste = taste
        self.usage = usage
        self.questions = questions
        self.knowledge = knowledge
        self.sources = sources
        self.inbox = inbox
        self.models = models

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS signal_clusters (
                    id TEXT PRIMARY KEY,
                    cluster_key TEXT NOT NULL,
                    day TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    why_you TEXT NOT NULL,
                    metrics_json TEXT NOT NULL DEFAULT '[]',
                    depth INTEGER NOT NULL DEFAULT 2,
                    relevance REAL NOT NULL DEFAULT 0.0,
                    novelty REAL NOT NULL DEFAULT 0.0,
                    score REAL NOT NULL DEFAULT 0.0,
                    score_breakdown_json TEXT NOT NULL DEFAULT '{}',
                    tier TEXT NOT NULL DEFAULT 'T2',
                    is_exploration INTEGER NOT NULL DEFAULT 0,
                    matched_probes_json TEXT NOT NULL DEFAULT '[]',
                    conflict_page_id TEXT,
                    conflict_summary TEXT NOT NULL DEFAULT '',
                    kept_item_id TEXT,
                    dismissed INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(day, cluster_key)
                )"""
            )
            cols = {r[1] for r in db.execute("PRAGMA table_info(signal_clusters)")}
            if "dismissed" not in cols:
                db.execute(
                    "ALTER TABLE signal_clusters ADD COLUMN dismissed INTEGER NOT NULL DEFAULT 0"
                )
            if "score_breakdown_json" not in cols:
                db.execute(
                    "ALTER TABLE signal_clusters ADD COLUMN score_breakdown_json TEXT NOT NULL DEFAULT '{}'"
                )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_signal_clusters_day_tier ON signal_clusters(day, tier, score DESC)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS signal_cluster_members (
                    cluster_id TEXT NOT NULL REFERENCES signal_clusters(id) ON DELETE CASCADE,
                    candidate_id TEXT NOT NULL REFERENCES feed_candidates(id) ON DELETE CASCADE,
                    is_primary INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (cluster_id, candidate_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS daily_briefings (
                    day TEXT PRIMARY KEY,
                    scanned_sources INTEGER NOT NULL DEFAULT 0,
                    raw_candidates INTEGER NOT NULL DEFAULT 0,
                    filtered_count INTEGER NOT NULL DEFAULT 0,
                    top_cluster_ids_json TEXT NOT NULL DEFAULT '[]',
                    synthesis_text TEXT NOT NULL DEFAULT '',
                    ideas_json TEXT NOT NULL DEFAULT '[]',
                    taste_revision INTEGER NOT NULL DEFAULT 0,
                    model_uid TEXT NOT NULL DEFAULT '',
                    generated_at TEXT NOT NULL
                )"""
            )
            if "profile_revision_id" not in {r[1] for r in db.execute("PRAGMA table_info(daily_briefings)")}:
                db.execute("ALTER TABLE daily_briefings ADD COLUMN profile_revision_id TEXT")
            self._sync_cluster_states(db)

    @staticmethod
    def _sibling_cluster_ids(db: Any, cluster_id: str) -> list[str]:
        rows = db.execute(
            """SELECT m.candidate_id, c.url
               FROM signal_cluster_members m
               JOIN feed_candidates c ON c.id=m.candidate_id
               WHERE m.cluster_id=? AND m.is_primary=1""",
            (cluster_id,),
        ).fetchall()
        if not rows:
            return [cluster_id]
        target_keys = {cluster_identity_key(cluster_id, r["candidate_id"], r["url"]) for r in rows}
        all_rows = db.execute(
            """SELECT sc.id, m.candidate_id, c.url
               FROM signal_clusters sc
               JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
               JOIN feed_candidates c ON c.id=m.candidate_id"""
        ).fetchall()
        matched = [
            r["id"]
            for r in all_rows
            if cluster_identity_key(r["id"], r["candidate_id"], r["url"]) in target_keys
        ]
        return matched or [cluster_id]

    @staticmethod
    def _sync_cluster_states(db: Any) -> None:
        """同步跨天重复簇的收藏与剔除状态，消除已剔除信息复活或已收藏状态割裂。"""
        has_feedback = bool(
            db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_records'").fetchone()
        )
        rows = db.execute(
            """SELECT sc.id, sc.kept_item_id, sc.dismissed, sc.day, sc.updated_at,
                      m.candidate_id, c.url
               FROM signal_clusters sc
               LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
               LEFT JOIN feed_candidates c ON c.id=m.candidate_id
               ORDER BY sc.day DESC, sc.updated_at DESC"""
        ).fetchall()
        active_irrelevant_ids: set[str] = set()
        if has_feedback:
            active_irrelevant_ids = {
                r["target_id"]
                for r in db.execute(
                    "SELECT target_id FROM feedback_records WHERE target_type='signal_cluster' AND verdict IN ('irrelevant','no_value') AND revoked_at IS NULL"
                ).fetchall()
            }
        groups: dict[str, list[Any]] = {}
        for r in rows:
            key = cluster_identity_key(r["id"], r["candidate_id"], r["url"])
            groups.setdefault(key, []).append(r)

        ts = _now()
        for group in groups.values():
            if len(group) <= 1:
                continue
            kept = next((r["kept_item_id"] for r in group if r["kept_item_id"]), None)
            if kept:
                missing_kept = [(kept, ts, r["id"]) for r in group if not r["kept_item_id"]]
                if missing_kept:
                    db.executemany(
                        "UPDATE signal_clusters SET kept_item_id=?, updated_at=? WHERE id=?",
                        missing_kept,
                    )
                continue
            any_dismissed = any(r["dismissed"] or r["id"] in active_irrelevant_ids for r in group)
            if any_dismissed:
                revive_blocked = [(ts, r["id"]) for r in group if not r["dismissed"]]
                if revive_blocked:
                    db.executemany(
                        "UPDATE signal_clusters SET dismissed=1, updated_at=? WHERE id=?",
                        revive_blocked,
                    )

    def _local_day(self) -> str:
        zone_name = self.discovery._policy()["value"].get("timezone", "Asia/Shanghai")
        return datetime.now(timezone.utc).astimezone(ZoneInfo(zone_name)).date().isoformat()

    def build_due(self, *, force: bool = False, day: str | None = None) -> dict[str, Any]:
        target_day = day or self._local_day()
        active_profile = self.taste.profiles.current() or {}
        profile_revision = active_profile.get("revision_id")
        prof = active_profile.get("profile") or {}
        with self.workspace.connection() as db:
            existing = db.execute("SELECT * FROM daily_briefings WHERE day=?", (target_day,)).fetchone()
            if existing and not force and existing["profile_revision_id"] == profile_revision:
                return {"day": target_day, "cached": True}

        config = get_worker_settings(self.workspace)["value"]
        taste_state = self.taste.current()
        topic_map = {
            t["name"].casefold(): t for t in (taste_state.get("topics") or [])
        }
        concept_weights: dict[str, dict[str, Any]] = taste_state.get("concept_weights") or {}
        type_weights: dict[str, dict[str, Any]] = taste_state.get("signal_type_weights") or {}
        source_signals = taste_state.get("source_signals") or {}
        proven_hosts = {str(h).lower() for h in (source_signals.get("proven_hosts") or []) if h}
        noisy_hosts = {str(h).lower() for h in (source_signals.get("noisy_hosts") or []) if h}
        health_map = {
            h["source_id"]: h for h in self.usage.source_health()
        }
        active_probes = [
            q for q in self.questions.list_questions().get("questions", [])
            if q.get("demand_state") in ("active", "open")
        ]
        focus_concepts = set(
            extract_concepts(
                f"{prof.get('task_title', '')} {prof.get('task_question', '')}",
                limit=10,
            )
        )
        primary_cutoff = (datetime.now(timezone.utc) - timedelta(hours=config["briefing_window_hours"])).isoformat(timespec="microseconds")
        fallback_cutoff = (datetime.now(timezone.utc) - timedelta(days=config["briefing_fallback_days"])).isoformat(timespec="microseconds")
        feedback_cutoff = (datetime.now(timezone.utc) - timedelta(days=config["briefing_feedback_days"])).isoformat(timespec="microseconds")

        with self.workspace.connection() as db:
            lang = read_output_language(db)["language"]
            scanned_sources = db.execute(
                "SELECT COUNT(*) FROM feed_sources WHERE status='active'"
            ).fetchone()[0]
            rows = db.execute(
                """SELECT c.id, c.source_id, c.title AS raw_title, c.url, c.excerpt, c.seen_at, c.material_revision,
                          s.title AS source_title, s.domain, s.adapter,
                          f.brief_json, f.score_json, f.cluster_key, f.screened_at
                   FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE f.decision='selected' AND c.seen_at>=? AND s.status<>'paused'
                   ORDER BY c.seen_at DESC, c.id DESC LIMIT ?""",
                (primary_cutoff, config["briefing_candidate_limit"]),
            ).fetchall()
            effective_cutoff = primary_cutoff
            # 优先窗口无精选时回溯已整理线索，漏斗统计同步切到回溯窗口
            if not rows:
                effective_cutoff = fallback_cutoff
                rows = db.execute(
                    """SELECT c.id, c.source_id, c.title AS raw_title, c.url, c.excerpt, c.seen_at, c.material_revision,
                              s.title AS source_title, s.domain, s.adapter,
                              f.brief_json, f.score_json, f.cluster_key, f.screened_at
                       FROM feed_candidates c
                       JOIN feed_sources s ON s.id=c.source_id
                       JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                       WHERE f.decision='selected' AND c.seen_at>=? AND s.status<>'paused'
                       ORDER BY c.seen_at DESC, c.id DESC LIMIT ?""",
                    (fallback_cutoff, config["briefing_fallback_candidate_limit"]),
                ).fetchall()

            raw_candidates = db.execute(
                "SELECT COUNT(*) FROM feed_candidates WHERE seen_at>=?",
                (effective_cutoff,),
            ).fetchone()[0]
            filtered_count = db.execute(
                """SELECT COUNT(*) FROM feed_candidates c
                   JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE c.seen_at>=? AND f.decision='filtered'""",
                (effective_cutoff,),
            ).fetchone()[0]

            # 加载已有活跃知识页用于本地冲突探测与智库延伸/去重评估
            pages = [
                json.loads(r["metadata"])
                for r in db.execute(
                    """SELECT kr.metadata FROM knowledge_pages kp
                       JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                       WHERE kp.status IN ('active','disputed')
                       ORDER BY kr.seq DESC LIMIT ?""",
                    (config["briefing_knowledge_page_limit"],)
                ).fetchall()
            ]
            # 统计窗口内各信源个人采纳与剔除次数，用于计算个人信源贝叶斯信任度
            src_feedback_rows = db.execute(
                """SELECT m.candidate_id, c.source_id, sc.kept_item_id, sc.dismissed
                   FROM signal_clusters sc
                   JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
                   JOIN feed_candidates c ON c.id=m.candidate_id
                   WHERE sc.updated_at>=?""",
                (feedback_cutoff,),
            ).fetchall()
            src_trust_counts: dict[str, list[int]] = {}
            for sr in src_feedback_rows:
                pair = src_trust_counts.setdefault(sr["source_id"], [0, 0])
                if sr["kept_item_id"]:
                    pair[0] += 1
                if sr["dismissed"]:
                    pair[1] += 1

            existing_clusters = {
                r["cluster_key"]: dict(r)
                for r in db.execute("SELECT * FROM signal_clusters WHERE day=?", (target_day,)).fetchall()
            }
            hist_kept_by_ident: dict[str, str] = {}
            hist_dismissed_idents: set[str] = set()
            has_feedback = bool(
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_records'").fetchone()
            )
            active_irr = (
                {
                    r["target_id"]
                    for r in db.execute(
                        "SELECT target_id FROM feedback_records WHERE target_type='signal_cluster' AND verdict IN ('irrelevant','no_value') AND revoked_at IS NULL"
                    ).fetchall()
                }
                if has_feedback
                else set()
            )
            for hr in db.execute(
                """SELECT sc.id, sc.kept_item_id, sc.dismissed, m.candidate_id, c.url
                   FROM signal_clusters sc
                   LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
                   LEFT JOIN feed_candidates c ON c.id=m.candidate_id
                   ORDER BY sc.day DESC, sc.updated_at DESC"""
            ).fetchall():
                ident = cluster_identity_key(hr["id"], hr["candidate_id"], hr["url"])
                if hr["kept_item_id"] and ident not in hist_kept_by_ident:
                    hist_kept_by_ident[ident] = hr["kept_item_id"]
                if hr["dismissed"] or hr["id"] in active_irr:
                    hist_dismissed_idents.add(ident)
            has_branches = bool(
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='domain_branches'").fetchone()
            )
            branches = (
                [dict(r) for r in db.execute("SELECT id, domain, name, locked FROM domain_branches ORDER BY locked DESC, created_at ASC").fetchall()]
                if has_branches
                else []
            )

        branch_concepts: set[str] = set()
        locked_branch_concepts: set[str] = set()
        for b in branches:
            terms = set(extract_concepts(f"{b['domain']} {b['name']}", limit=8))
            branch_concepts.update(terms)
            if b.get("locked"):
                locked_branch_concepts.update(terms)

        vault_concepts: set[str] = set()
        for p in pages:
            vault_concepts.update(
                extract_concepts(f"{p.get('title', '')} {p.get('conditions', '')}", limit=6)
            )

        # Stage 2：按 cluster_key + Jaccard 轻量化跨源聚簇
        policy_record = self.models.get_domain_prompts()
        domain_configs = {name: policy_for(policy_record, name) for name in {row["domain"] for row in rows}}
        now_utc = datetime.now(timezone.utc)

        groups: list[dict[str, Any]] = []
        by_key: dict[str, dict[str, Any]] = {}
        by_url: dict[str, dict[str, Any]] = {}
        for r in rows:
            prompts_cfg = domain_configs[r["domain"]]
            high_kws = [word.casefold() for word in prompts_cfg.get("high_keywords", [])]
            exclude_kws = [word.casefold() for word in prompts_cfg.get("exclude_keywords", [])]
            brief = json.loads(r["brief_json"]) if r["brief_json"] else {}
            score_meta = json.loads(r["score_json"]) if r["score_json"] else {}
            title = brief.get("title") or r["raw_title"]
            summary = brief.get("summary") or r["excerpt"][:360]
            if not title or not summary:
                continue
            ck = (r["cluster_key"] or brief.get("cluster_key") or "").strip().lower()
            if not ck:
                tokens = sorted(_title_tokens(title))[:5]
                ck = "-".join(tokens) or r["id"][:12]

            has_explicit_score = bool(score_meta) or "relevance" in brief
            key_points = [str(kp).strip() for kp in (brief.get("key_points") or []) if str(kp).strip()]
            raw_metrics = list(score_meta.get("metrics", brief.get("metrics", [])))
            metrics = _clean_metrics(raw_metrics, key_points, title, summary)
            hay_lower = f"{title} {summary} {r['excerpt']}".casefold()
            kw_hits = [kw for kw in high_kws if _match_keyword(kw, hay_lower)]
            excl_hits = [kw for kw in exclude_kws if _match_keyword(kw, hay_lower)]
            try:
                age_hours = max(0.0, (now_utc - datetime.fromisoformat(r["seen_at"])).total_seconds() / 3600.0)
            except Exception:
                age_hours = 72.0

            if has_explicit_score:
                relevance = float(score_meta.get("relevance", brief.get("relevance", 3.5)))
                novelty = float(score_meta.get("novelty", brief.get("novelty", 3.3)))
                depth = int(score_meta.get("depth", brief.get("depth", 2)))
                sig_type = score_meta.get("signal_type", brief.get("signal_type", "trend"))
                why_you = score_meta.get("why_you", brief.get("why_you", ""))
            else:
                adapter = r["adapter"]
                is_authoritative = adapter in ("academic_arxiv", "git_releases")
                depth = (
                    4
                    if (is_authoritative and (len(key_points) >= 2 or len(metrics) >= 1))
                    else (3 if (len(key_points) >= 1 or is_authoritative or len(metrics) >= 1) else 2)
                )
                relevance = min(4.8, 3.2 + 0.45 * len(kw_hits) + (0.3 if is_authoritative else 0.0))
                novelty = min(4.6, 3.1 + 0.25 * len(key_points) + (0.3 if metrics else 0.0) + (0.35 if age_hours <= 24 else 0.0))
                sig_type = (
                    "benchmark"
                    if metrics
                    else ("deep_dive" if adapter == "academic_arxiv" else ("breaking_change" if adapter == "git_releases" else "trend"))
                )
                why_you = ""

            ev_level = str(score_meta.get("evidence_level") or brief.get("evidence_level") or (
                "primary" if r["adapter"] in ("academic_arxiv", "git_releases") else "secondary"
            )).strip().lower()
            if ev_level not in ("primary", "secondary", "noise"):
                ev_level = "secondary"
            topic_branch = str(score_meta.get("topic_branch") or brief.get("topic_branch") or "").strip()[:120]
            k_delta = str(score_meta.get("knowledge_delta") or brief.get("knowledge_delta") or "new_evidence").strip().lower()
            if k_delta not in ("new_evidence", "data_update", "counter_evidence", "routine"):
                k_delta = "new_evidence"

            raw_concepts = [
                str(c).strip()
                for c in (score_meta.get("concepts") or brief.get("concepts") or [])
                if str(c).strip()
            ]
            if not raw_concepts:
                raw_concepts = extract_concepts(f"{title} {summary[:160]}", limit=8)
            norm_concepts: list[str] = []
            seen_concepts: set[str] = set()
            for rc in raw_concepts:
                nc = normalize_concept(rc) or rc.lower()
                if nc and nc not in seen_concepts:
                    seen_concepts.add(nc)
                    norm_concepts.append(nc)

            direction_fit = assess_candidate(
                {"id": r["id"], "material_revision": r["material_revision"], "title": r["raw_title"],
                 "excerpt": r["excerpt"], "domain": r["domain"], "url": r["url"]}, prof, brief,
            )
            if direction_fit.status == "excluded":
                continue
            item = {
                "candidate_id": r["id"],
                "source_id": r["source_id"],
                "source_title": r["source_title"],
                "adapter": r["adapter"],
                "domain": r["domain"],
                "url": r["url"],
                "seen_at": r["seen_at"],
                "excerpt": r["excerpt"],
                "age_hours": age_hours,
                "title": title,
                "summary": summary,
                "topic": brief.get("topic") or r["domain"],
                "relevance": relevance,
                "novelty": novelty,
                "depth": depth,
                "has_explicit_score": has_explicit_score,
                "signal_type": sig_type,
                "evidence_level": ev_level,
                "topic_branch": topic_branch,
                "knowledge_delta": k_delta,
                "why_you": why_you,
                "metrics": metrics,
                "kw_hits": kw_hits,
                "excl_hits": excl_hits,
                "concepts": norm_concepts[:8],
                "tokens": _title_tokens(title),
                "cluster_key": ck,
                "canon_url": canonical_signal_url(r["url"]),
                "direction_fit": direction_fit,
            }
            canon_url = item["canon_url"]
            if canon_url and canon_url in by_url:
                by_url[canon_url]["members"].append(item)
                continue
            if ck in by_key:
                by_key[ck]["members"].append(item)
                if canon_url:
                    by_url.setdefault(canon_url, by_key[ck])
                continue
            merged = None
            for grp in groups:
                if grp["domain"] == item["domain"] and _jaccard(grp["tokens"], item["tokens"]) >= 0.65:
                    merged = grp
                    break
            if merged:
                merged["members"].append(item)
                if canon_url:
                    by_url.setdefault(canon_url, merged)
            else:
                grp = {
                    "cluster_key": ck,
                    "domain": item["domain"],
                    "tokens": item["tokens"],
                    "members": [item],
                }
                groups.append(grp)
                by_key[ck] = grp
                if canon_url:
                    by_url[canon_url] = grp

        ts = _now()
        built_clusters: list[dict[str, Any]] = []
        for grp in groups:
            members = grp["members"]
            primary = max(members, key=lambda m: (m["direction_fit"].weight, m["depth"], len(m["metrics"]), len(m["excerpt"]), m["relevance"]))
            members = [primary, *(member for member in members if member is not primary)]
            fit = primary["direction_fit"]
            unique_sources = {m["source_id"] for m in members}
            avg_snr = sum(
                float((health_map.get(sid) or {}).get("snr_pct") or 65)
                for sid in unique_sources
            ) / max(1, len(unique_sources))
            branch_key = (primary.get("topic_branch") or "").strip().casefold()
            topic_entry = (
                (topic_map.get(branch_key) if branch_key else None)
                or topic_map.get(primary["topic"].casefold())
                or topic_map.get(primary["domain"].casefold())
            )
            affinity = float(topic_entry.get("affinity", 0.65)) if topic_entry else 0.55
            depth_floor = float(topic_entry.get("depth_floor", 2.0)) if topic_entry else 2.0

            # 因子 1：客观含金量（Quality 0.8..4.0），结合显式/隐式 depth、量化指标、权威源、跨源印证与内容丰富度
            is_auth = primary["adapter"] in ("academic_arxiv", "git_releases")
            is_minor_patch = bool(
                primary["adapter"] == "git_releases"
                and re.search(r"\bv?\d+\.\d+\.\d+\.\d+\b", primary["title"])
            )
            detail_bonus = min(0.35, max(0.0, (len(primary["summary"]) - 80) / 400.0))
            ev_adj = 0.45 if primary["evidence_level"] == "primary" else (-1.2 if primary["evidence_level"] == "noise" else 0.0)
            quality_score = (
                0.55 * primary["depth"]
                + (0.55 if primary["metrics"] else 0.0)
                + (0.35 if (is_auth and not is_minor_patch) else 0.0)
                + (-0.45 if is_minor_patch else 0.0)
                + (0.25 if primary["signal_type"] in ("benchmark", "contradiction") else 0.0)
                + ev_adj
                + detail_bonus
                + 0.55 * min(2, len(unique_sources) - 1)
                - 0.7 * max(0.0, depth_floor - float(primary["depth"]))
            )
            quality_score = round(max(0.4, min(4.0, quality_score)), 2)

            # 因子 2：细粒度个人品味契合（Taste -2.5..+3.2）
            matched_concepts: list[str] = []
            suppressed_concepts: list[str] = []
            c_scores: list[float] = []
            for term in primary["concepts"]:
                cw = concept_weights.get(term) or concept_weights.get(normalize_concept(term))
                if not cw:
                    continue
                sc = float(cw.get("score", 0.0))
                if abs(sc) >= 0.08:
                    c_scores.append(sc)
                    if sc >= 0.12:
                        matched_concepts.append(term)
                    elif sc <= -0.12:
                        suppressed_concepts.append(term)
            c_scores.sort(key=abs, reverse=True)
            concept_adj = (sum(c_scores[:3]) / len(c_scores[:3]) * 2.2) if c_scores else 0.0
            concept_adj = max(-1.8, min(2.0, concept_adj))
            kw_adj = min(1.0, 0.45 * len(primary["kw_hits"])) - 1.2 * len(primary["excl_hits"])
            st_score = float((type_weights.get(primary["signal_type"]) or {}).get("score", 0.0))
            st_adj = max(-0.5, min(0.6, st_score * 0.8))
            domain_adj = max(-0.3, min(0.5, (affinity - 0.5) * 1.0))
            learned_score = concept_adj + st_adj + domain_adj
            if fit.status == "priority":
                learned_score = max(0.0, learned_score)
            taste_score = round(max(-2.5, min(3.2, learned_score + kw_adj + fit.weight)), 2)

            # Stage 3 + 因子 3：智库关联度（冲突加权 / 延伸甜点区 / 重复疲劳惩罚）
            hay = f"{primary['title']} {primary['summary']} {primary['excerpt']}".casefold()
            matched_probes: list[dict[str, str]] = []
            for pq in active_probes:
                kw = str(pq.get("public_query") or pq.get("keyword") or "").strip()
                terms = [w for w in re.findall(r"[a-z0-9]{2,}|[\u4e00-\u9fff]{2,}", kw.casefold())]
                if terms and sum(1 for t in terms if t in hay) >= max(1, (len(terms) + 1) // 2):
                    matched_probes.append({"id": pq["id"], "text": pq["text"][:80], "public_query": kw[:60]})

            conflict_page_id = None
            conflict_summary = ""
            max_page_jaccard = 0.0
            c_tokens = _title_tokens(primary["title"] + " " + primary["summary"])
            for p in pages:
                p_tokens = _title_tokens(f"{p.get('title','')} {p.get('conditions','')}")
                jac = _jaccard(c_tokens, p_tokens)
                if jac > max_page_jaccard:
                    max_page_jaccard = jac
                if (
                    p.get("domain") == primary["domain"]
                    and jac >= 0.28
                    and p.get("id")
                    and (
                        primary["signal_type"] == "contradiction"
                        or any(w in hay for w in ("失效", "恶化", "替代", "deprecated", "regress", "worse", "outperform"))
                    )
                ):
                    conflict_page_id = p["id"]
                    conflict_summary = f"现有结论({p.get('title','')[:40]}): {str(p.get('conditions',''))[:110]}"
                    break

            shared_vault = [c for c in primary["concepts"] if c in vault_concepts]
            if conflict_page_id:
                vault_score = 1.5
            elif max_page_jaccard >= 0.65 and not primary["metrics"]:
                vault_score = -0.8
            elif 0.15 <= max_page_jaccard < 0.65:
                vault_score = 0.7
            elif len(shared_vault) >= 2:
                vault_score = 0.45
            else:
                vault_score = 0.0
            if primary["knowledge_delta"] == "counter_evidence":
                vault_score += 0.45
            elif primary["knowledge_delta"] == "data_update":
                vault_score += 0.2

            # 因子 4：核心课题与问题探针锚定（Anchor 0..+1.8）
            focus_hits = [c for c in primary["concepts"] if c in focus_concepts]
            branch_hits = [c for c in primary["concepts"] if c in branch_concepts]
            anchor_score = 0.0
            if matched_probes:
                anchor_score += 1.4
            if focus_hits:
                anchor_score += 0.5
            if primary["topic_branch"] or any(c in locked_branch_concepts for c in branch_hits):
                anchor_score += 0.6
            elif branch_hits:
                anchor_score += 0.35
            anchor_score = round(min(1.8, anchor_score), 2)

            # 因子 5：时效衰减与个人信源贝叶斯信任（Freshness -0.6..+0.5）
            min_age = min(m["age_hours"] for m in members)
            time_adj = 0.3 if min_age <= 24 else (0.1 if min_age <= 72 else (-0.3 if min_age > 168 else 0.0))
            trust_vals = []
            for sid in unique_sources:
                kept_n, drop_n = src_trust_counts.get(sid, [0, 0])
                trust_vals.append((kept_n + 2.0) / (kept_n + drop_n + 4.0))
            avg_trust = sum(trust_vals) / max(1, len(trust_vals))
            snr_adj = ((avg_snr - 50.0) / 100.0) * 0.25
            primary_host = (urlsplit(primary.get("url") or "").hostname or "").lower()
            host_signal_adj = 0.35 if primary_host in proven_hosts else (-0.45 if primary_host in noisy_hosts else 0.0)
            freshness_score = round(
                max(-0.6, min(0.6, time_adj + (avg_trust - 0.5) * 0.7 + snr_adj)) + host_signal_adj,
                2,
            )

            score = round(
                min(9.9, max(1.0, 2.7 + quality_score + taste_score + vault_score + anchor_score + freshness_score)),
                1,
            )

            breakdown = {
                "quality": quality_score,
                "taste": taste_score,
                "vault": round(vault_score, 2),
                "anchor": anchor_score,
                "freshness": freshness_score,
                "source_signal": host_signal_adj,
                "concepts": primary["concepts"][:6],
                "matched_concepts": matched_concepts[:4],
                "suppressed_concepts": suppressed_concepts[:3],
                "evidence_level": primary["evidence_level"],
                "topic_branch": primary["topic_branch"],
                "knowledge_delta": primary["knowledge_delta"],
            }

            if conflict_page_id:
                why_you = f"与智库《{conflict_summary[5:35]}》存在边界冲突"
            elif matched_probes:
                why_you = f"命中探针：{matched_probes[0]['text'][:32]}"
            elif fit.direction_id:
                why_you = f"{fit.name} · {fit.reason}"
            elif matched_concepts:
                why_you = f"贴合你的偏好概念：{'、'.join(matched_concepts[:3])}"
            elif shared_vault and vault_score > 0:
                why_you = f"延伸智库已有沉淀：{'、'.join(shared_vault[:2])}"
            elif primary["kw_hits"]:
                why_you = f"命中关注词：{'、'.join(primary['kw_hits'][:2])}"
            elif len(unique_sources) > 1:
                why_you = f"{len(unique_sources)} 个独立来源交叉印证 · {primary['domain']}"
            elif is_auth:
                why_you = f"{'学术论文前沿' if primary['adapter'] == 'academic_arxiv' else '官方版本发布'} · {primary['topic']}"
            elif primary["why_you"]:
                why_you = primary["why_you"]
            else:
                why_you = f"贴合关注领域：{primary['topic']}"

            if score >= 8.6 and (matched_probes or conflict_page_id):
                tier = "T0"
            elif score >= 6.4:
                tier = "T1"
            elif score >= 4.8:
                tier = "T2"
            else:
                tier = "T3"

            prev = existing_clusters.get(grp["cluster_key"])
            cluster_id = prev["id"] if prev else _id()
            member_idents = [
                cluster_identity_key(cluster_id, m["candidate_id"], m["url"]) for m in members
            ]
            kept_item_id = (prev["kept_item_id"] if prev else None) or next(
                (hist_kept_by_ident[ident] for ident in member_idents if ident in hist_kept_by_ident),
                None,
            )
            dismissed = int(prev.get("dismissed", 0)) if prev else 0
            if not kept_item_id and any(ident in hist_dismissed_idents for ident in member_idents):
                dismissed = 1
            built_clusters.append(
                {
                    "id": cluster_id,
                    "cluster_key": grp["cluster_key"],
                    "day": target_day,
                    "domain": primary["domain"],
                    "title": primary["title"],
                    "summary": primary["summary"],
                    "signal_type": primary["signal_type"],
                    "why_you": why_you[:120],
                    "metrics": primary["metrics"][:3],
                    "depth": primary["depth"],
                    "relevance": round(primary["relevance"], 2),
                    "novelty": round(primary["novelty"], 2),
                    "score": score,
                    "score_breakdown": breakdown,
                    "quality_score": quality_score,
                    "needs_direction_review": fit.status == "review",
                    "tokens": grp["tokens"],
                    "tier": tier,
                    "is_exploration": 0,
                    "matched_probes": matched_probes,
                    "conflict_page_id": conflict_page_id,
                    "conflict_summary": conflict_summary,
                    "kept_item_id": kept_item_id,
                    "dismissed": dismissed,
                    "members": members,
                    "created_at": prev["created_at"] if prev else ts,
                    "updated_at": ts,
                }
            )

        # MMR 多样性重排与跨界探索槽（防同质化与信息茧房）
        active_pool = [c for c in built_clusters if not c["dismissed"]]
        active_pool.sort(key=lambda c: (c["score"], len(c["members"])), reverse=True)
        for c in active_pool:
            if c["tier"] == "T2":
                pass
        def _mmr_val(cand: dict[str, Any]) -> float:
            max_sim = max(_jaccard(cand["tokens"], s["tokens"]) for s in selected_head)
            same_dom = sum(1 for s in selected_head if s["domain"] == cand["domain"])
            same_src = sum(1 for s in selected_head if s["members"][0]["source_id"] == cand["members"][0]["source_id"])
            dom_penalty = 0.25 * max(0, same_dom - 4)
            src_penalty = 0.45 * max(0, same_src - 2)
            return cand["score"] - 0.9 * max_sim - dom_penalty - src_penalty

        eligible_head = [c for c in active_pool if c["score"] >= 5.6 and not c["needs_direction_review"]][:config["briefing_head_candidate_limit"]]
        selected_head: list[dict[str, Any]] = []
        remaining = list(eligible_head)
        source_pick_counts: dict[str, int] = {}
        def source_head_limit(cluster: dict[str, Any]) -> int:
            domain = cluster["members"][0]["domain"]
            return (domain_configs[domain].get("policy") or {}).get(
                "max_per_source_in_briefing", DEFAULT_DOMAIN_POLICY["max_per_source_in_briefing"],
            )

        while remaining and len(selected_head) < config["briefing_head_limit"]:
            capped = [c for c in remaining if source_pick_counts.get(c["members"][0]["source_id"], 0) < source_head_limit(c)]
            if not capped:
                if len(selected_head) < config["briefing_min_head_count"]:
                    capped = remaining
                else:
                    break
            if not selected_head:
                pick = capped[0]
                remaining.remove(pick)
            else:
                pick = max(capped, key=_mmr_val)
                remaining.remove(pick)
            if pick["tier"] not in ("T0", "T1"):
                pick["tier"] = "T1"
            selected_head.append(pick)
            src_id = pick["members"][0]["source_id"]
            source_pick_counts[src_id] = source_pick_counts.get(src_id, 0) + 1

        selected_ids = {c["id"] for c in selected_head}
        # 精选之外的标记为 T2，供发现页「候补与探索」承接
        for c in built_clusters:
            if c["id"] not in selected_ids and c["tier"] in ("T0", "T1") and not c["dismissed"]:
                c["tier"] = "T2"

        # 按探索槽配额选出高客观含金量的跨界探索线索（配额为 0 时严格不插入探索槽）
        try:
            quota = float(taste_state.get("exploration_quota", 0.1))
        except (TypeError, ValueError):
            quota = 0.1
        exp_count = 0 if quota <= 0 else min(3, max(1, round(config["briefing_head_limit"] * quota)))
        if exp_count > 0:
            lead_domains = {c["domain"] for c in selected_head[:5]}
            exploration_pool = [
                c for c in built_clusters
                if not c["dismissed"] and not c["needs_direction_review"] and c["id"] not in selected_ids and c["quality_score"] >= 2.2
            ]
            cross_domain = [c for c in exploration_pool if c["domain"] not in lead_domains]
            same_domain = [c for c in exploration_pool if c["domain"] in lead_domains]
            for exploration_pick in [*cross_domain, *same_domain][:exp_count]:
                exploration_pick["is_exploration"] = 1
                exploration_pick["tier"] = "T1"
                exploration_pick["why_you"] = f"跨界探索槽（高含金量破茧）：{exploration_pick['domain']}"
                selected_head.append(exploration_pick)
                selected_ids.add(exploration_pick["id"])

        top_clusters = sorted(
            [c for c in built_clusters if c["id"] in selected_ids],
            key=lambda c: c["score"],
            reverse=True,
        )[:config["briefing_head_limit"] + exp_count]
        zone_name = self.discovery._policy()["value"].get("timezone", "Asia/Shanghai")
        today_start, _ = collection_bounds(zone_name, date_range="today")
        today_new_count = sum(
            1 for c in top_clusters if any((m.get("seen_at") or "") >= today_start for m in c["members"])
        )
        synthesis_text, ideas, used_model = self._synthesize_briefing(
            top_clusters[:config["briefing_synthesis_candidate_limit"]],
            total_top=len(top_clusters),
            today_new_count=today_new_count,
            raw_candidates=raw_candidates,
            filtered_count=filtered_count,
            lang=lang,
            idea_limit=config["briefing_idea_limit"],
        )

        with self.workspace.connection(write=True) as db:
            current = db.execute("SELECT revision_id FROM profile_active WHERE id=1").fetchone()
            if (current[0] if current else None) != profile_revision:
                return {"day": target_day, "interrupted": True}
            db.execute(
                "DELETE FROM signal_clusters WHERE day=? AND kept_item_id IS NULL AND dismissed=0",
                (target_day,),
            )
            for c in built_clusters:
                db.execute(
                    """INSERT INTO signal_clusters
                       (id,cluster_key,day,domain,title,summary,signal_type,why_you,metrics_json,
                        depth,relevance,novelty,score,score_breakdown_json,tier,is_exploration,matched_probes_json,
                        conflict_page_id,conflict_summary,kept_item_id,dismissed,created_at,updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(day,cluster_key) DO UPDATE SET
                        title=excluded.title,summary=excluded.summary,signal_type=excluded.signal_type,
                        why_you=excluded.why_you,metrics_json=excluded.metrics_json,depth=excluded.depth,
                        relevance=excluded.relevance,novelty=excluded.novelty,score=excluded.score,
                        score_breakdown_json=excluded.score_breakdown_json,
                        tier=excluded.tier,is_exploration=excluded.is_exploration,
                        matched_probes_json=excluded.matched_probes_json,conflict_page_id=excluded.conflict_page_id,
                        conflict_summary=excluded.conflict_summary,updated_at=excluded.updated_at""",
                    (
                        c["id"], c["cluster_key"], c["day"], c["domain"], c["title"], c["summary"],
                        c["signal_type"], c["why_you"], _json(c["metrics"]), c["depth"],
                        c["relevance"], c["novelty"], c["score"], _json(c["score_breakdown"]),
                        c["tier"], c["is_exploration"],
                        _json(c["matched_probes"]), c["conflict_page_id"], c["conflict_summary"],
                        c["kept_item_id"], c["dismissed"], c["created_at"], c["updated_at"],
                    ),
                )
                db.execute("DELETE FROM signal_cluster_members WHERE cluster_id=?", (c["id"],))
                for idx, m in enumerate(c["members"]):
                    db.execute(
                        "INSERT OR IGNORE INTO signal_cluster_members(cluster_id,candidate_id,is_primary) VALUES (?,?,?)",
                        (c["id"], m["candidate_id"], 1 if idx == 0 else 0),
                    )
            db.execute(
                """INSERT INTO daily_briefings
                   (day,scanned_sources,raw_candidates,filtered_count,top_cluster_ids_json,
                    synthesis_text,ideas_json,taste_revision,model_uid,generated_at,profile_revision_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(day) DO UPDATE SET
                    scanned_sources=excluded.scanned_sources,raw_candidates=excluded.raw_candidates,
                    filtered_count=excluded.filtered_count,top_cluster_ids_json=excluded.top_cluster_ids_json,
                    synthesis_text=excluded.synthesis_text,ideas_json=excluded.ideas_json,
                    taste_revision=excluded.taste_revision,model_uid=excluded.model_uid,generated_at=excluded.generated_at,
                    profile_revision_id=excluded.profile_revision_id""",
                (
                    target_day,
                    scanned_sources,
                    raw_candidates,
                    filtered_count,
                    _json([c["id"] for c in top_clusters]),
                    synthesis_text,
                    _json(ideas),
                    taste_state["revision"],
                    used_model,
                    ts,
                    profile_revision,
                ),
            )
        return {"day": target_day, "clusters": len(built_clusters), "top": len(top_clusters)}

    def _synthesize_briefing(
        self,
        top_clusters: list[dict[str, Any]],
        *,
        total_top: int,
        today_new_count: int = 0,
        raw_candidates: int,
        filtered_count: int,
        lang: str,
        idea_limit: int = 2,
    ) -> tuple[str, list[dict[str, Any]], str]:
        if not top_clusters:
            return (
                f"当前统计窗口暂未识别到高价值认知增量（已扫描 {raw_candidates} 条原始动态，静默过滤 {filtered_count} 条常规噪音）。你可前往「发现」探索候补线索或补充问题探针。",
                [],
                "",
            )
        pool = self.models.get_model_pool()
        enabled = {m["uid"]: m for m in pool["models"] if m.get("enabled") and m.get("api_key_configured")}
        model_uid = pool.get("active_model_uid") if pool.get("active_model_uid") in enabled else next(iter(enabled), "")
        if model_uid:
            try:
                digest_items = [
                    {
                        "id": c["id"],
                        "domain": c["domain"],
                        "title": c["title"],
                        "summary": c["summary"],
                        "score": c["score"],
                    }
                    for c in top_clusters
                ]
                scope_hint = (
                    f"其中 {today_new_count} 条为今日新收录，其余为近 3 天窗口内高分延续。"
                    if today_new_count > 0
                    else "以下信号均来自近 3 天历史收录窗口（今日尚无新入库的高价值信号），综述时请诚实称为「近期高价值精选回顾」，切勿称为「今日新增」。"
                )
                reply = self.models.invoke_pool_model(
                    app="screening",
                    usage_app="briefing",
                    model_uid=model_uid,
                    strict_model=False,
                    system=(
                        f"你是个人 AI 智库首席研究助理（输出语言：{lang}）。{scope_hint}\n"
                        "基于下列高价值信号，撰写：\n"
                        "1. synthesis：3至4句跨源态势综述，点出信号间的技术共性、趋势拐点或需优先复核的冲突（严禁编造输入中不存在的数字或产品）；\n"
                        f"2. ideas：至多 {idea_limit} 个需要结合多条信号或与现有架构对比的跨信号研判切入点（严禁直接给单条新闻标题加前缀复读），每项含 title、reason(<=50字)、cluster_id。\n"
                        "只输出 JSON 对象：{\"synthesis\": \"...\", \"ideas\": [...]}"
                    ),
                    messages=[{"role": "user", "content": _json(digest_items)}],
                )
                parsed = parse_json_block(reply["reply"])
                if isinstance(parsed, dict) and isinstance(parsed.get("synthesis"), str) and parsed["synthesis"].strip():
                    top_titles = {c["title"][:24].casefold() for c in top_clusters}
                    ideas = [
                        {
                            "id": _id(),
                            "title": str(i.get("title") or "").strip()[:160],
                            "reason": str(i.get("reason") or "跨信号关联建议").strip()[:120],
                            "cluster_id": str(i.get("cluster_id") or top_clusters[0]["id"]),
                            "domain": top_clusters[0]["domain"],
                        }
                        for i in (parsed.get("ideas") or [])[:idea_limit]
                        if (
                            isinstance(i, dict)
                            and str(i.get("title") or "").strip()
                            and not any(t in str(i.get("title") or "").casefold() for t in top_titles)
                        )
                    ]
                    return parsed["synthesis"].strip()[:800], ideas, reply.get("model_uid", model_uid)
            except Exception:
                pass

        domains_str = "、".join(dict.fromkeys(c["domain"] for c in top_clusters[:3]))
        lead = top_clusters[0]
        if today_new_count > 0:
            synthesis = (
                f"今日新增提纯 {today_new_count} 条高价值信号（窗口共 {total_top} 条，重点聚焦 {domains_str}）。"
                f"最高优先级动态为「{lead['title']}」（{lead['why_you']}）。"
            )
        else:
            synthesis = (
                f"今日暂未产生新增高价值信号；以下展示近 3 天窗口内提纯的 {total_top} 条高价值精选回顾（重点聚焦 {domains_str}），"
                f"最高优先级为「{lead['title']}」（{lead['why_you']}）。"
            )
        # 规则回退不伪造“今日值得动笔”复读卡片
        return synthesis, [], ""

    def _hydrate_clusters(self, db: Any, rows: list[Any]) -> list[dict[str, Any]]:
        if not rows:
            return []
        zone = self.discovery._read(db)["value"].get("timezone", "Asia/Shanghai")
        zone_info = ZoneInfo(zone)
        today_local = datetime.now(timezone.utc).astimezone(zone_info).date().isoformat()
        cluster_ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in cluster_ids)
        member_rows = db.execute(
            f"""SELECT m.cluster_id, m.is_primary, c.id AS candidate_id, c.source_id, c.title,
                       c.url, c.published_at, c.seen_at, c.excerpt, s.title AS source_title, s.adapter,
                       p.source_hash AS paper_hash, p.item_id AS paper_item_id, f.brief_json AS primary_brief_json
                FROM signal_cluster_members m
                JOIN feed_candidates c ON c.id=m.candidate_id
                JOIN feed_sources s ON s.id=c.source_id
                LEFT JOIN paper_downloads p ON p.candidate_id=c.id
                LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                WHERE m.cluster_id IN ({placeholders})
                ORDER BY m.is_primary DESC, c.seen_at DESC""",
            cluster_ids,
        ).fetchall()
        members_by_cluster: dict[str, list[dict[str, Any]]] = {cid: [] for cid in cluster_ids}
        paper_by_cluster: dict[str, dict[str, Any]] = {}
        core_by_cluster: dict[str, dict[str, str]] = {}
        for m in member_rows:
            member = dict(m)
            brief = json.loads(member.pop("primary_brief_json") or "{}")
            if m["is_primary"]:
                core_by_cluster[m["cluster_id"]] = {
                    key: brief[key] for key in ("core_claim", "core_result", "core_claim_evidence", "core_result_evidence")
                    if isinstance(brief.get(key), str) and brief[key]
                }
            paper_hash = member.pop("paper_hash")
            paper_item_id = member.pop("paper_item_id")
            if m["is_primary"] and arxiv_id(m["url"]):
                paper_by_cluster[m["cluster_id"]] = paper_state(m["candidate_id"], paper_hash, paper_item_id)
            members_by_cluster[m["cluster_id"]].append(member)

        key_by_cluster: dict[str, str] = {}
        for r in rows:
            members = members_by_cluster.get(r["id"], [])
            primary_m = members[0] if members else None
            primary_cid = str(primary_m["candidate_id"]) if primary_m and primary_m.get("candidate_id") else ""
            primary_url = str(primary_m["url"]) if primary_m and primary_m.get("url") else ""
            key_by_cluster[r["id"]] = canonical_article_key(
                url=primary_url,
                target_type="candidate" if primary_cid else "signal_cluster",
                target_id=primary_cid or r["id"],
                visibility="public_source",
            )
        eval_map = self.usage.evaluation_map_for_keys(list(key_by_cluster.values()), connection=db)

        verdict_by_key: dict[str, str] = {}
        unique_keys = [k for k in dict.fromkeys(key_by_cluster.values()) if k]
        if unique_keys:
            k_ph = ",".join("?" for _ in unique_keys)
            for f in db.execute(
                f"""SELECT article_key, verdict FROM feedback_records
                    WHERE article_key IN ({k_ph}) AND actor='user' AND revoked_at IS NULL
                      AND verdict IN ('high_value','medium_value','no_value','useful','irrelevant','known','too_shallow')
                    ORDER BY at DESC, id DESC""",
                unique_keys,
            ).fetchall():
                verdict_by_key.setdefault(f["article_key"], f["verdict"])

        fb_rows = db.execute(
            f"""SELECT target_id, verdict FROM feedback_records
                WHERE target_type='signal_cluster' AND target_id IN ({placeholders})
                  AND actor='user' AND revoked_at IS NULL
                ORDER BY at DESC, id DESC""",
            cluster_ids,
        ).fetchall()
        verdict_by_cluster: dict[str, str] = {}
        for f in fb_rows:
            verdict_by_cluster.setdefault(f["target_id"], f["verdict"])
        for cid, art_key in key_by_cluster.items():
            if art_key in verdict_by_key:
                verdict_by_cluster[cid] = verdict_by_key[art_key]
            elif cid not in verdict_by_cluster and art_key in eval_map:
                ev = eval_map[art_key]
                ev_reason = str(ev.get("reason") or "").strip()
                if ev.get("rating") == "medium_value" and ev_reason == "已知":
                    verdict_by_cluster[cid] = "known"
                elif ev.get("rating") == "medium_value" and ev_reason == "太浅":
                    verdict_by_cluster[cid] = "too_shallow"
                else:
                    verdict_by_cluster[cid] = str(ev.get("rating") or "")

        out: list[dict[str, Any]] = []
        for r in rows:
            bd = json.loads(r["score_breakdown_json"] or "{}") if "score_breakdown_json" in r.keys() else {}
            members = members_by_cluster.get(r["id"], [])
            latest_seen_at = max((m["seen_at"] for m in members if m.get("seen_at")), default="") or r["created_at"]
            try:
                latest_seen_day = datetime.fromisoformat(latest_seen_at).astimezone(zone_info).date().isoformat()
            except Exception:
                latest_seen_day = r["day"]
            out.append(
                {
                    "id": r["id"],
                    "cluster_key": r["cluster_key"],
                    "day": r["day"],
                    "latest_seen_at": latest_seen_at,
                    "latest_seen_day": latest_seen_day,
                    "is_today_new": latest_seen_day == today_local,
                    "domain": r["domain"],
                    "title": r["title"],
                    "summary": r["summary"],
                    **core_by_cluster.get(r["id"], {}),
                    "signal_type": r["signal_type"],
                    "why_you": r["why_you"],
                    "metrics": json.loads(r["metrics_json"] or "[]"),
                    "depth": r["depth"],
                    "relevance": r["relevance"],
                    "novelty": r["novelty"],
                    "score": r["score"],
                    "score_breakdown": bd,
                    "evidence_level": bd.get("evidence_level") or "secondary",
                    "topic_branch": bd.get("topic_branch") or "",
                    "knowledge_delta": bd.get("knowledge_delta") or "new_evidence",
                    "tier": r["tier"],
                    "is_exploration": bool(r["is_exploration"]),
                    "matched_probes": json.loads(r["matched_probes_json"] or "[]"),
                    "conflict_page_id": r["conflict_page_id"],
                    "conflict_summary": r["conflict_summary"],
                    "kept_item_id": r["kept_item_id"],
                    "paper": paper_by_cluster.get(r["id"]),
                    "user_verdict": verdict_by_cluster.get(r["id"]),
                    "evaluation": eval_map.get(key_by_cluster.get(r["id"], "")),
                    "members": members,
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def today_briefing(self, *, domain: str = "", day: str | None = None) -> dict[str, Any]:
        target_day = day or self._local_day()
        config = get_worker_settings(self.workspace)["value"]
        with self.workspace.connection() as db:
            briefing = db.execute("SELECT * FROM daily_briefings WHERE day=?", (target_day,)).fetchone()
            should_rebuild = briefing is None
            if not should_rebuild and briefing["top_cluster_ids_json"] == "[]":
                has_active_clusters = db.execute(
                    "SELECT 1 FROM signal_clusters WHERE day=? AND dismissed=0 LIMIT 1",
                    (target_day,),
                ).fetchone()
                if has_active_clusters:
                    should_rebuild = True
        if should_rebuild:
            self.build_due(force=True, day=target_day)
            with self.workspace.connection() as db:
                briefing = db.execute("SELECT * FROM daily_briefings WHERE day=?", (target_day,)).fetchone()

        with self.workspace.connection() as db:
            zone = self.discovery._read(db)["value"].get("timezone", "Asia/Shanghai")
            today_start, today_end = collection_bounds(zone, date_range="today")
            lang = read_output_language(db)["language"]
            today_row = db.execute(
                f"""SELECT COUNT(*) AS raw_count,
                           COUNT(CASE WHEN f.decision='filtered' THEN 1 END) AS filtered_count,
                           COUNT(CASE WHEN f.decision='selected' AND {BRIEF_READY_SQL} THEN 1 END) AS passed_count,
                           COUNT(CASE WHEN COALESCE(f.decision,'pending')<>'filtered'
                             AND (c.excerpt='' OR NOT {BRIEF_READY_SQL}) THEN 1 END) AS pending_count
                    FROM feed_candidates c
                    JOIN feed_sources s ON s.id=c.source_id
                    LEFT JOIN discovery_screenings f
                      ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE c.seen_at>=:start AND c.seen_at<:end
                      AND (:domain='' OR s.domain=:domain)""",
                {"start": today_start, "end": today_end, "domain": domain, "language": lang},
            ).fetchone()
            cluster_rows = db.execute(
                """SELECT sc.*, m.candidate_id AS _primary_candidate_id, c.url AS _primary_url
                   FROM signal_clusters sc
                   LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
                   LEFT JOIN feed_candidates c ON c.id=m.candidate_id
                   WHERE sc.day=? AND sc.dismissed=0 AND sc.tier IN ('T0','T1') AND (?='' OR sc.domain=?)
                   ORDER BY sc.score DESC, sc.updated_at DESC""",
                (target_day, domain, domain),
            ).fetchall()
            taste_state = self.taste.current()
            try:
                quota = float(taste_state.get("exploration_quota", 0.1))
            except (TypeError, ValueError):
                quota = 0.1
            exp_count = 0 if quota <= 0 else min(3, max(1, round(config["briefing_head_limit"] * quota)))
            seen_head: set[str] = set()
            dedup_head: list[Any] = []
            for cr in cluster_rows:
                ident = cluster_identity_key(cr["id"], cr["_primary_candidate_id"], cr["_primary_url"])
                if ident in seen_head:
                    continue
                seen_head.add(ident)
                dedup_head.append(cr)
                if len(dedup_head) >= config["briefing_head_limit"] + exp_count:
                    break
            signals = self._hydrate_clusters(db, dedup_head)
            domain_counts = {
                r["domain"]: r["cnt"]
                for r in db.execute(
                    "SELECT domain, COUNT(*) AS cnt FROM signal_clusters WHERE day=? AND dismissed=0 AND tier IN ('T0','T1') GROUP BY domain",
                    (target_day,),
                ).fetchall()
            }

        today_signals = [s for s in signals if s["is_today_new"]]
        recent_signals = [s for s in signals if not s["is_today_new"]]
        today_stats = {
            "day": target_day,
            "raw_count": today_row["raw_count"] if today_row else 0,
            "pending_count": today_row["pending_count"] if today_row else 0,
            "filtered_count": today_row["filtered_count"] if today_row else 0,
            "passed_count": today_row["passed_count"] if today_row else 0,
            "signal_count": len(today_signals),
        }

        probes = self.questions.list_questions().get("questions", [])
        inbox_high = self.inbox.list_items(limit=4, high_only=True)
        noise_pct = (
            round(100.0 * briefing["filtered_count"] / max(1, briefing["raw_candidates"]), 1)
            if briefing and briefing["raw_candidates"] > 0
            else 0.0
        )
        try:
            self.usage.record_signal_exposures(target_day, signals)
        except Exception:
            LOGGER.debug("记录当日简报信号曝光失败", exc_info=True)
        return {
            "day": target_day,
            "funnel": {
                "scanned_sources": briefing["scanned_sources"] if briefing else 0,
                "raw_candidates": briefing["raw_candidates"] if briefing else 0,
                "filtered_count": briefing["filtered_count"] if briefing else 0,
                "noise_filtered_pct": noise_pct,
                "distilled_count": len(signals),
            },
            "synthesis": briefing["synthesis_text"] if briefing else "",
            "generated_at": briefing["generated_at"] if briefing else _now(),
            "model_uid": briefing["model_uid"] if briefing else "",
            "signals": signals,
            "today_signals": today_signals,
            "recent_signals": recent_signals,
            "today_stats": today_stats,
            "ideas": json.loads(briefing["ideas_json"] or "[]") if briefing else [],
            "domain_counts": domain_counts,
            "probes": probes[:6],
            "high_priority_inbox": inbox_high,
            "taste_revision": taste_state["revision"],
        }

    def radar_clusters(
        self,
        *,
        domain: str = "",
        tier: str = "",
        query: str = "",
        include_exploration: bool = True,
        scope: str = "discover",
        date_range: str = "",
        day: str = "",
        source_id: str = "",
    ) -> dict[str, Any]:
        zone = self.discovery._policy()["value"]["timezone"]
        now = datetime.now(timezone.utc)
        target_day = now.astimezone(ZoneInfo(zone)).date().isoformat()
        start, end = collection_bounds(zone, day=day, date_range=date_range, now=now)
        exclude_headline = bool(scope == "discover" and not tier and not query.strip())
        with self.workspace.connection() as db:
            rows = select_unique_active_clusters(
                db,
                target_day=target_day,
                start=start,
                end=end,
                domain=domain,
                source_id=source_id,
                tier=tier,
                include_exploration=include_exploration,
                query=query,
                exclude_headline=exclude_headline,
            )[:80]
            clusters = self._hydrate_clusters(db, rows)
            queue_counts = {
                "total_candidates": db.execute("SELECT COUNT(*) FROM feed_candidates").fetchone()[0],
                "filtered": db.execute("SELECT COUNT(*) FROM discovery_screenings WHERE decision='filtered'").fetchone()[0],
                "needs_excerpt": db.execute("SELECT COUNT(*) FROM feed_candidates WHERE excerpt=''").fetchone()[0],
            }
        return {"clusters": clusters, "queue_counts": queue_counts}

    def submit_feedback(
        self, cluster_id: str, *, verdict: str, reason: str = ""
    ) -> dict[str, Any]:
        if verdict not in ("high_value", "medium_value", "no_value", "useful", "known", "too_shallow", "irrelevant"):
            raise WorkspaceError("信号反馈类型须为 high_value / medium_value / no_value / useful / known / too_shallow / irrelevant", 422)
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            if row is None:
                raise WorkspaceError("信号簇不存在", 404)
            if verdict in ("irrelevant", "no_value"):
                sibling_ids = self._sibling_cluster_ids(db, cluster_id)
                ph = ",".join("?" for _ in sibling_ids)
                db.execute(
                    f"UPDATE signal_clusters SET dismissed=1, updated_at=? WHERE id IN ({ph})",
                    (_now(), *sibling_ids),
                )
        bd = json.loads(row["score_breakdown_json"] or "{}") if "score_breakdown_json" in row.keys() else {}
        rating, eval_reason = evaluation_from_feedback(verdict, reason)
        raw_concepts = bd.get("concepts") if isinstance(bd.get("concepts"), list) else None
        is_depth = verdict in ("known", "too_shallow")
        if is_depth:
            saved = self.usage.save_depth_feedback(
                cluster_id, verdict=verdict, reason=eval_reason, release_id=row["day"],
            )
        else:
            saved = self.usage.save_reading_evaluation(
                target_type="signal_cluster", target_id=cluster_id, rating=rating,
                reason=eval_reason, concepts=raw_concepts, feedback_verdict=verdict, release_id=row["day"],
            )
        identity = saved["identity"]
        evaluation = saved["evaluation"]
        topic_branch = identity.get("topic_branch") or str(bd.get("topic_branch") or "").strip()
        concepts = (evaluation or {}).get("concepts") or identity.get("concepts") or raw_concepts or None
        replace_verdict = saved.get("previous_verdict") or ("kept_to_vault" if saved.get("had_unrated_keep") else None)
        replace_reason = saved.get("previous_reason") or ""
        taste_res = self.taste.apply_signal_feedback(
            domain=row["domain"],
            topic=topic_branch or row["domain"],
            topic_branch=topic_branch,
            title=row["title"],
            summary=row["summary"],
            signal_type=row["signal_type"],
            verdict=verdict,
            weight=0.5 if verdict in ("useful", "high_value") else 0.0,
            concepts=concepts,
            reason=eval_reason,
            visibility="public_source",
            replace_verdict=replace_verdict,
            replace_reason=replace_reason,
        )
        if not is_depth:
            self.usage.mark_evaluation_taste_applied(evaluation["article_key"])
            evaluation = {**evaluation, "taste_applied": True}
        return {
            "cluster_id": cluster_id,
            "verdict": verdict,
            "dismissed": verdict in ("irrelevant", "no_value"),
            "evaluation": evaluation,
            "taste_revision": taste_res["revision"],
            "effect": taste_res.get("last_effect", ""),
        }

    def restore_signal(self, cluster_id: str) -> dict[str, Any]:
        """撤销误剔除，恢复信号簇在首页和发现页的展示并对称回滚画像权重。"""
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            if row is None:
                raise WorkspaceError("信号簇不存在", 404)
            sibling_ids = self._sibling_cluster_ids(db, cluster_id)
            ph = ",".join("?" for _ in sibling_ids)
            active_rows = db.execute(
                f"""SELECT verdict FROM feedback_records
                    WHERE target_type='signal_cluster' AND target_id IN ({ph})
                      AND verdict IN ('irrelevant','no_value') AND revoked_at IS NULL
                    ORDER BY at DESC, id DESC""",
                sibling_ids,
            ).fetchall()
            db.execute(
                f"UPDATE signal_clusters SET dismissed=0, updated_at=? WHERE id IN ({ph})",
                (_now(), *sibling_ids),
            )
            revoked_count = 0
            for sid in sibling_ids:
                revoked_count += self.usage.revoke_feedback(
                    target_type="signal_cluster", target_id=sid, verdict="irrelevant", connection=db
                )
                revoked_count += self.usage.revoke_feedback(
                    target_type="signal_cluster", target_id=sid, verdict="no_value", connection=db
                )
            identity = self.usage.resolve_article_identity("signal_cluster", cluster_id, connection=db)
            article_key = identity["article_key"]
            if not active_rows:
                active_rows = db.execute(
                    """SELECT verdict FROM feedback_records
                       WHERE article_key=? AND verdict IN ('irrelevant','no_value') AND revoked_at IS NULL
                       ORDER BY at DESC, id DESC""",
                    (article_key,),
                ).fetchall()
            if active_rows:
                ts_rev = _now()
                revoked_count += db.execute(
                    """UPDATE feedback_records SET revoked_at=?, updated_at=?
                       WHERE article_key=? AND verdict IN ('irrelevant','no_value') AND revoked_at IS NULL""",
                    (ts_rev, ts_rev, article_key),
                ).rowcount
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "reading_evaluations" in tables:
                db.execute(
                    "DELETE FROM reading_evaluations WHERE article_key=? AND rating='no_value'",
                    (article_key,),
                )
        if revoked_count > 0 and active_rows:
            verdict_to_reverse = active_rows[0]["verdict"]
            bd = json.loads(row["score_breakdown_json"] or "{}") if "score_breakdown_json" in row.keys() else {}
            topic_branch = identity.get("topic_branch") or str(bd.get("topic_branch") or "").strip()
            concepts = identity.get("concepts") or bd.get("concepts") or None
            taste_res = self.taste.reverse_feedback(
                domain=row["domain"],
                topic=topic_branch or row["domain"],
                topic_branch=topic_branch,
                title=row["title"],
                summary=row["summary"],
                signal_type=row["signal_type"],
                verdict=verdict_to_reverse,
                concepts=concepts,
                visibility="public_source",
            )
            effect = taste_res.get("last_effect", "")
        else:
            taste_res = self.taste.current()
            effect = "该信号未被标记剔除，无需回滚权重"
        return {
            "cluster_id": cluster_id,
            "restored": True,
            "taste_revision": taste_res["revision"],
            "effect": effect,
        }

    def _anchor_and_publish_l2(
        self,
        *,
        filename: str,
        title: str,
        domain: str,
        url: str,
        day: str,
        summary: str,
        raw_excerpt: str,
        key_points: list[str],
        why_you: str,
        metrics: list[str],
        conflict_page_id: str | None,
        conflict_summary: str,
        request_id: str,
        topics: list[str] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        fetched_text = ""
        if url:
            try:
                body, final_url = _https_get(
                    url, "text/html, text/plain, application/xhtml+xml", deadline_seconds=12, check_dns=True
                )
                if not body.startswith(b"%PDF-") and b"\x00" not in body[:2048]:
                    fetched_text = candidate_page_excerpt(
                        body.decode("utf-8", errors="replace"),
                        title,
                        url,
                        final_url,
                    )
            except Exception:
                fetched_text = ""

        snapshot_parts = [
            f"# {title}",
            f"来源：{url or '公开信号聚合'}",
            "",
            "## 核心增量",
            summary,
        ]
        if fetched_text and fetched_text not in raw_excerpt:
            snapshot_parts.extend(["", "## 公开正文摘取", fetched_text])
        if raw_excerpt:
            snapshot_parts.extend(["", "## 原始短摘依据", raw_excerpt])
        snapshot_text = "\n".join(snapshot_parts).strip()

        chosen_excerpt = ""
        confidence = "exact"
        for cand in [*key_points, raw_excerpt, summary, title]:
            if cand and cand in snapshot_text:
                chosen_excerpt = cand
                break
        if not chosen_excerpt:
            chosen_excerpt = summary or title
            confidence = "fuzzy"

        item = self.workspace.import_anchored_item(
            filename=filename,
            title=title,
            domain=domain,
            data=snapshot_text.encode("utf-8"),
            text=snapshot_text,
            excerpt=chosen_excerpt,
            origin_url=url or None,
            anchor_confidence=confidence,
            topics=topics,
        )
        conditions = why_you or f"适用于 {domain}（AI 自动锚定于 {day}）"
        page = self.knowledge.publish(
            item_id=item["id"],
            item_revision_id=item["revision_id"],
            conditions=conditions,
            title=title,
            request_id=request_id,
            confirm=True,
            sections={
                "mechanism": summary,
                "solutions_conditions": conditions,
                "tradeoffs": "；".join(metrics) or "待进一步实证边界",
                "open_questions": conflict_summary or "暂无",
            },
            change_kind="CONTRADICT" if conflict_page_id else "NEW",
            allow_disputed=True,
            trust_tier="ai_anchored",
        )
        return item, page

    def _kept_l2_result(
        self, item_id: str, *, cluster_id: str | None, topics: list[str] | None,
    ) -> dict[str, Any]:
        if topics is not None:
            self.workspace.update_item_topics(item_id, topics=topics)
        with self.workspace.connection() as db:
            item = json.loads(WorkspaceStore._item(db, item_id)["metadata"])
            page = db.execute(
                """SELECT kr.metadata FROM knowledge_pages kp
                   JOIN knowledge_revisions kr ON kr.revision_id=kp.revision_id
                   WHERE json_extract(kr.metadata,'$.source_item_id')=? LIMIT 1""",
                (item_id,),
            ).fetchone()
        return {
            "cluster_id": cluster_id,
            "item": item,
            "knowledge_page": json.loads(page["metadata"]) if page else None,
            "already_kept": True,
        }

    def keep_signal(
        self, cluster_id: str, *, request_id: str = "", topics: list[str] | None = None,
    ) -> dict[str, Any]:
        """一键 L2 沉淀：自动抓文、自动定位精确摘录行号并发布为 ai_anchored 知识页。"""
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            if row is None:
                raise WorkspaceError("信号簇不存在", 404)
            primary = db.execute(
                """SELECT c.*, f.brief_json, f.score_json FROM signal_cluster_members m
                   JOIN feed_candidates c ON c.id=m.candidate_id
                   LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE m.cluster_id=? ORDER BY m.is_primary DESC LIMIT 1""",
                (cluster_id,),
            ).fetchone()

        if row["kept_item_id"]:
            return self._kept_l2_result(row["kept_item_id"], cluster_id=cluster_id, topics=topics)
        url = primary["url"] if primary else ""
        brief = json.loads(primary["brief_json"]) if primary and primary["brief_json"] else {}
        score_meta = json.loads(primary["score_json"]) if primary and primary["score_json"] else {}
        bd = json.loads(row["score_breakdown_json"] or "{}") if "score_breakdown_json" in row.keys() else {}
        topic_branch = str(bd.get("topic_branch") or score_meta.get("topic_branch") or brief.get("topic_branch") or "").strip()
        concepts = [
            str(c).strip()
            for c in (brief.get("concepts") or bd.get("concepts") or [])
            if str(c).strip()
        ]
        article_key = canonical_article_key(
            url=url, target_type="signal_cluster", target_id=cluster_id, visibility="public_source"
        )
        raw_excerpt = (primary["excerpt"] if primary else "") or row["summary"]
        key_points = [str(p).strip() for p in (brief.get("key_points") or []) if str(p).strip()]
        item, page = self._anchor_and_publish_l2(
            filename=f"signal-{cluster_id[:12]}.txt",
            title=row["title"],
            domain=row["domain"],
            url=url,
            day=row["day"],
            summary=row["summary"],
            raw_excerpt=raw_excerpt,
            key_points=key_points,
            why_you=row["why_you"],
            metrics=json.loads(row["metrics_json"] or "[]"),
            conflict_page_id=row["conflict_page_id"],
            conflict_summary=row["conflict_summary"],
            request_id=request_id or f"keep-signal:{cluster_id}",
            topics=topics,
        )
        with self.workspace.connection(write=True) as db:
            sibling_ids = self._sibling_cluster_ids(db, cluster_id)
            ph = ",".join("?" for _ in sibling_ids)
            db.execute(
                f"UPDATE signal_clusters SET kept_item_id=?, updated_at=? WHERE id IN ({ph})",
                (item["id"], _now(), *sibling_ids),
            )
        self.usage.record_event(
            target_type="signal_cluster",
            target_id=cluster_id,
            release_id=row["day"],
            action="kept_to_vault",
            visibility="public_source",
            meta={
                "article_key": article_key,
                "domain": row["domain"],
                "topic_branch": topic_branch,
                "title": row["title"],
                "concepts": concepts,
            },
        )
        existing_eval = self.usage.get_reading_evaluation("signal_cluster", cluster_id)
        if existing_eval is None:
            self.taste.apply_signal_feedback(
                domain=row["domain"],
                topic=topic_branch or row["domain"],
                topic_branch=topic_branch,
                title=row["title"],
                summary=row["summary"],
                signal_type=row["signal_type"],
                verdict="kept_to_vault",
                weight=0.8,
                concepts=concepts or None,
                visibility="public_source",
            )
        return {
            "cluster_id": cluster_id,
            "item": item,
            "knowledge_page": page,
            "already_kept": False,
            "reading_candidate_id": primary["id"] if primary else None,
            "reading_material_revision": primary["material_revision"] if primary else None,
        }

    def keep_candidate_l2(
        self, source_id: str, candidate_id: str, *, request_id: str = "",
        topics: list[str] | None = None, article_only: bool = False,
    ) -> dict[str, Any]:
        """将采集条目收入智库。旧调用可沿用信号簇，文章收藏绑定当前条目。"""
        filename = f"candidate-{candidate_id}.txt"
        with self.workspace.connection() as db:
            row = db.execute(
                """SELECT c.*, s.title AS source_title, s.domain,
                          f.brief_json, f.score_json
                   FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   LEFT JOIN discovery_screenings f
                       ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE c.source_id=? AND c.id=?""",
                (source_id, candidate_id),
            ).fetchone()
            if row is None:
                raise WorkspaceError("候选条目不存在", 404)

            cluster_row = None
            if not article_only:
                cluster_row = db.execute(
                    """SELECT sc.id AS cluster_id FROM signal_cluster_members m
                       JOIN signal_clusters sc ON sc.id=m.cluster_id
                       WHERE m.candidate_id=? AND sc.dismissed=0
                       ORDER BY sc.day DESC, sc.updated_at DESC LIMIT 1""",
                    (candidate_id,),
                ).fetchone()
            existing_item_row = db.execute(
                """SELECT i.id FROM items i
                   JOIN item_revisions r ON r.revision_id=i.revision_id
                   WHERE json_extract(r.metadata,'$.filename')=? LIMIT 1""",
                (filename,),
            ).fetchone()
            existing_item_id = existing_item_row["id"] if existing_item_row else None
            if article_only and not existing_item_id:
                existing_item_id = self.workspace.anchored_items_by_url(db, [row["url"]]).get(row["url"])

        if cluster_row:
            return self.keep_signal(cluster_row["cluster_id"], request_id=request_id, topics=topics)
        if existing_item_id:
            return self._kept_l2_result(existing_item_id, cluster_id=None, topics=topics)

        brief = json.loads(row["brief_json"]) if row["brief_json"] else {}
        score_meta = json.loads(row["score_json"]) if row["score_json"] else {}
        title = str(brief.get("title") or row["title"]).strip() or row["title"]
        summary = str(brief.get("summary") or row["excerpt"] or title).strip()
        raw_excerpt = str(row["excerpt"] or summary).strip()
        key_points = [str(p).strip() for p in (brief.get("key_points") or []) if str(p).strip()]
        why_you = str(score_meta.get("why_you") or brief.get("why_you") or f"来自知识源「{row['source_title']}」").strip()
        metrics = [str(m).strip() for m in (score_meta.get("metrics") or brief.get("metrics") or []) if str(m).strip()]
        signal_type = str(score_meta.get("signal_type") or brief.get("signal_type") or "trend")
        topic_branch = str(score_meta.get("topic_branch") or brief.get("topic_branch") or "").strip()
        concepts = [
            str(c).strip()
            for c in (score_meta.get("concepts") or brief.get("concepts") or [])
            if str(c).strip()
        ]
        article_key = canonical_article_key(
            url=row["url"] or "", target_type="candidate", target_id=candidate_id, visibility="public_source"
        )
        day = self._local_day()

        item, page = self._anchor_and_publish_l2(
            filename=filename,
            title=title,
            domain=row["domain"],
            url=row["url"] or "",
            day=day,
            summary=summary,
            raw_excerpt=raw_excerpt,
            key_points=key_points,
            why_you=why_you,
            metrics=metrics,
            conflict_page_id=None,
            conflict_summary="",
            request_id=request_id or f"keep-candidate:{candidate_id}",
            topics=topics,
        )
        self.usage.record_event(
            target_type="candidate",
            target_id=candidate_id,
            release_id=day,
            action="kept_to_vault",
            visibility="public_source",
            meta={
                "article_key": article_key,
                "domain": row["domain"],
                "topic_branch": topic_branch,
                "title": title,
                "concepts": concepts,
            },
        )
        existing_eval = self.usage.get_reading_evaluation("candidate", candidate_id)
        if existing_eval is None:
            self.taste.apply_signal_feedback(
                domain=row["domain"],
                topic=topic_branch or row["domain"],
                topic_branch=topic_branch,
                title=title,
                summary=summary,
                signal_type=signal_type,
                verdict="kept_to_vault",
                weight=0.8,
                concepts=concepts or None,
                visibility="public_source",
            )
        return {
            "cluster_id": None,
            "item": item,
            "knowledge_page": page,
            "already_kept": False,
        }

    def draft_from_signal(
        self,
        cluster_id: str,
        *,
        kind: str = "research_memo",
        title: str = "",
        request_id: str = "",
        task_profile: dict[str, Any],
    ) -> dict[str, Any]:
        """一键将高价值信号沉淀为 L2 证据并直接生成带行号引用的工坊草稿。"""
        kept = self.keep_signal(cluster_id, request_id=f"keep-for-draft:{cluster_id}")
        item = kept["item"]
        page = kept.get("knowledge_page")
        with self.workspace.connection() as db:
            row = db.execute("SELECT * FROM signal_clusters WHERE id=?", (cluster_id,)).fetchone()
            members = db.execute(
                """SELECT c.url, s.title AS source_title FROM signal_cluster_members m
                   JOIN feed_candidates c ON c.id=m.candidate_id
                   JOIN feed_sources s ON s.id=c.source_id
                   WHERE m.cluster_id=?""",
                (cluster_id,),
            ).fetchall()

        metrics = json.loads(row["metrics_json"] or "[]") if row else []
        metrics_md = "\n".join(f"- {m}" for m in metrics) if metrics else "- 待补充实测量化指标"
        sources_md = "\n".join(f"- [{m['source_title']}]({m['url']})" for m in members) or "- 内部聚合来源"
        excerpt = item.get("excerpt") or (row["summary"] if row else "")
        line_range = (
            f"L{item.get('start_line')}–L{item.get('end_line')}"
            if item.get("start_line")
            else "L1"
        )
        draft_title = (title.strip() or (row["title"] if row else item["title"]))[:500]
        generated_body = (
            f"# {draft_title}\n\n"
            f"> **Why You（切入理由）**：{row['why_you'] if row else '来自今日高价值信号'}\n\n"
            f"## 一、核心增量与判断\n\n{row['summary'] if row else item['summary']}\n\n"
            f"## 二、关键指标与适用边界\n\n{metrics_md}\n\n"
            f"## 三、一手原文精确证据（{item['id']} · {line_range}）\n\n"
            + "\n".join(f"> {line}" for line in str(excerpt).splitlines())
            + f"\n\n## 四、聚合信源参考\n\n{sources_md}\n"
        )
        out = self.workspace.create_output(
            kind=kind if kind in ("research_memo", "comparison", "decision_record", "briefing", "creation_studio") else "research_memo",
            title=draft_title,
            source_id=item["id"],
            request_id=request_id or f"draft-signal:{cluster_id}",
            task_profile=task_profile,
            generated_body=generated_body,
            generated_title=draft_title,
        )
        bd = json.loads(row["score_breakdown_json"] or "{}") if row and "score_breakdown_json" in row.keys() else {}
        topic_branch = str(bd.get("topic_branch") or "").strip()
        concepts = [str(c).strip() for c in (bd.get("concepts") or []) if str(c).strip()]
        if page and page.get("id"):
            self.usage.record_event(
                target_type="knowledge_page",
                target_id=page["id"],
                release_id=page["revision_id"],
                action="cited_in_output",
                context_ref=out["output"]["id"],
                visibility="public_source",
                meta={
                    "domain": row["domain"] if row else item.get("domain", ""),
                    "topic_branch": topic_branch,
                    "title": draft_title,
                    "concepts": concepts,
                },
            )
        self.usage.record_event(
            target_type="signal_cluster",
            target_id=cluster_id,
            release_id=row["day"] if row else _now()[:10],
            action="cited_in_output",
            context_ref=out["output"]["id"],
            visibility="public_source",
            meta={
                "domain": row["domain"] if row else item.get("domain", ""),
                "topic_branch": topic_branch,
                "title": draft_title,
                "concepts": concepts,
            },
        )
        self.taste.apply_signal_feedback(
            domain=row["domain"] if row else item.get("domain", ""),
            topic=topic_branch or (row["domain"] if row else item.get("domain", "")),
            topic_branch=topic_branch,
            title=draft_title,
            summary=row["summary"] if row else item.get("summary", ""),
            signal_type=row["signal_type"] if row else "",
            verdict="cited_in_output",
            weight=1.0,
            concepts=concepts or None,
            visibility="public_source",
        )
        return {
            "output": out["output"],
            "item": item,
            "knowledge_page": page,
        }

    def record_citation(
        self, *, target_type: str, target_id: str, output_id: str
    ) -> dict[str, Any]:
        """工坊编辑器插入智库/信号引用时回写 +1.0 学习权重（严格遵守 P01 隐私隔离）。"""
        if target_type not in ("knowledge_page", "signal_cluster"):
            raise WorkspaceError("引用目标类型无效", 422)
        domain = ""
        topic_branch = ""
        title = target_id
        release_id = target_id
        signal_type = ""
        summary_text = ""
        concepts: list[str] = []
        visibility = "public_source"
        article_key = ""
        with self.workspace.connection() as db:
            if target_type == "knowledge_page":
                row = db.execute(
                    "SELECT r.revision_id, r.metadata FROM knowledge_pages p JOIN knowledge_revisions r ON r.revision_id=p.revision_id WHERE p.id=?",
                    (target_id,),
                ).fetchone()
                if row:
                    meta = json.loads(row["metadata"])
                    domain = meta.get("domain", "")
                    title = meta.get("title", target_id)
                    summary_text = str(meta.get("conditions", ""))[:160]
                    release_id = row["revision_id"]
                try:
                    ident = self.usage.resolve_article_identity("knowledge_page", target_id, connection=db)
                    visibility = ident["visibility"]
                    topic_branch = ident["topic_branch"]
                    signal_type = ident["signal_type"]
                    concepts = ident["concepts"]
                    article_key = ident["article_key"]
                except WorkspaceError:
                    visibility = "local_only"
            else:
                row = db.execute(
                    "SELECT day, domain, title, summary, signal_type, score_breakdown_json FROM signal_clusters WHERE id=?",
                    (target_id,),
                ).fetchone()
                if row:
                    domain = row["domain"]
                    title = row["title"]
                    summary_text = str(row["summary"] or "")[:160]
                    signal_type = row["signal_type"] or ""
                    release_id = row["day"]
                    bd = json.loads(row["score_breakdown_json"] or "{}") if "score_breakdown_json" in row.keys() else {}
                    topic_branch = str(bd.get("topic_branch") or "").strip()
                    concepts = [str(c).strip() for c in (bd.get("concepts") or []) if str(c).strip()]
                try:
                    ident = self.usage.resolve_article_identity("signal_cluster", target_id, connection=db)
                    article_key = ident["article_key"]
                    if not topic_branch:
                        topic_branch = ident["topic_branch"]
                    if not concepts:
                        concepts = ident["concepts"]
                except WorkspaceError:
                    pass

        self.usage.record_event(
            target_type=target_type,
            target_id=target_id,
            release_id=release_id,
            action="cited_in_output",
            context_ref=output_id or None,
            visibility=visibility,
            meta=(
                {
                    "article_key": article_key,
                    "domain": domain,
                    "topic_branch": topic_branch,
                    "title": title,
                    "concepts": concepts,
                }
                if visibility == "public_source"
                else {"article_key": article_key}
            ),
        )
        taste_res = self.taste.apply_signal_feedback(
            domain=domain,
            topic=topic_branch or domain,
            topic_branch=topic_branch,
            title=title if visibility == "public_source" else "",
            summary=summary_text if visibility == "public_source" else "",
            signal_type=signal_type,
            verdict="cited_in_output",
            weight=1.0,
            concepts=concepts or None,
            visibility=visibility,
        )
        return {"recorded": True, "taste_revision": taste_res["revision"]}
