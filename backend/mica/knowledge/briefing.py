"""四阶段后台认知提纯管线（Stage 2-4）、每日智库晨报合成与一键 L2 沉淀。"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from mica.platform_compat import file_lock
from mica.knowledge.cover_extract import save_candidate_cover, schedule_web_cover_backfill
from mica.knowledge.discovery_papers import arxiv_id, paper_state
from mica.knowledge.discovery_preferences import assess_candidate, evaluate_sleep_evidence, evidence_ranking_direction, prepare_ranking_scopes
from mica.knowledge.adapters import get_adapter_cap
from mica.knowledge.domain_policy import policy_for
from mica.knowledge.intelligence import (
    BRIEF_READY_SQL,
    IntelligenceBrief,
    SCREENING_FILTERED_SQL,
    _fallback_cluster_key,
    _source_brief,
)
from mica.knowledge.intelligence_feed import (
    canonical_signal_url,
    cluster_identity_key,
    collection_bounds,
    select_unique_active_clusters,
)
from mica.knowledge.discovery_papers import DiscoveryPapers, has_pdf_attachment
from mica.knowledge.inbox import InboxService
from mica.knowledge.material_catalog import load_item_topics_map
from mica.knowledge.output_language import read_value as read_output_language
from mica.knowledge.questions import QuestionStore
from mica.knowledge.reading_reports import is_placeholder_title
from mica.knowledge.releases import KnowledgeStore
from mica.knowledge.sources import list_active_domain_branches
from mica.knowledge.source_excerpt import is_complete_quote, normalize_grouped_numbers, source_ranking_quotes, verify_structured_claims
from mica.knowledge.source_recommendations import parse_model_object
from mica.knowledge.sources import SourceStore
from mica.knowledge.taste import (
    DIRECTION_TOPIC_BASELINE_AFFINITY,
    TasteModelService,
    extract_concepts,
    normalize_concept,
    prepare_taste_lookup,
    live_preferences,
    score_cluster_with_taste,
)
from mica.knowledge.usage import UsageStore, canonical_article_key, is_primary_source as _is_primary_source, parse_source_tier
from mica.knowledge.worker_settings import get_settings as get_worker_settings
from mica.knowledge.workspace import WorkspaceError, WorkspaceStore, _id, _json, _now, utc_now

LOGGER = logging.getLogger(__name__)
_RANKING_VERSION = 1


def _evidence_text(value: Any) -> str:
    return " ".join(str(value or "").casefold().split())


def _official_arxiv_rss(feed_url: str, article_url: str) -> bool:
    feed, article = urlsplit(feed_url or ""), urlsplit(article_url or "")
    return (feed.scheme == article.scheme == "https" and feed.hostname in ("arxiv.org", "rss.arxiv.org")
            and feed.path.startswith("/rss/") and article.hostname == "arxiv.org"
            and bool(re.fullmatch(r"/abs/\d{4}\.\d{4,5}(?:v\d+)?", article.path)))


def _resolve_ranking_examples(db: Any, profile: dict[str, Any]) -> dict[str, Any]:
    """Resolve saved candidate examples against the exact material revision, locally."""
    directions = profile.get("discovery_directions") or []
    keys = {e["candidate_id"] for d in directions for e in d["examples"] if e.get("candidate_id") and not e.get("url")}
    if not keys:
        return profile
    args = tuple(keys)
    rows = db.execute(f"SELECT id,material_revision,title FROM feed_candidates WHERE id IN ({','.join('?' for _ in args)})", args)
    titles = {(r["id"],r["material_revision"]):r["title"] for r in rows}
    return {**profile, "discovery_directions": [{**d, "examples": [
        {**e, "title": titles.get((e.get("candidate_id"), e.get("material_revision")), "")} if not e.get("url") else e
        for e in d["examples"]]} for d in directions]}


def _bound_conclusion(brief: dict[str, Any], excerpt: str) -> tuple[str, str, frozenset[str]] | None:
    claim = _evidence_text(brief.get("core_claim_evidence"))
    result = _evidence_text(brief.get("core_result_evidence"))
    if claim and result and claim in excerpt and result in excerpt:
        return claim, result, frozenset(re.findall(r"\d+(?:[.,]\d+)*", excerpt))
    return None


def _contains_new_evidence(quotes: tuple[str, ...], previous_excerpt: str) -> bool:
    return bool(previous_excerpt and any(quote not in previous_excerpt for quote in quotes))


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
        metric_text = normalize_grouped_numbers(cleaned)
        m = _METRIC_VALID_RE.search(metric_text)
        if not m or not re.search(r"[a-zA-Z\u3400-\u9fff]", metric_text[:m.start()] + metric_text[m.end():]):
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


_TITLE_SITE_SUFFIX_RE = re.compile(r"\s+(?:—|–|\||::|-)\s+[^—–|]{2,80}$")


def _title_tokens(text: str) -> set[str]:
    from mica.knowledge.discovery import TITLE_TOKEN_RE

    raw = (text or "").strip()
    stripped = _TITLE_SITE_SUFFIX_RE.sub("", raw).strip()
    if len(stripped) >= 6:
        raw = stripped
    return set(TITLE_TOKEN_RE.findall(raw.lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    from mica.search.primitives import jaccard

    return jaccard(a, b)


def _source_tier_from_row(row: Any) -> str:
    return parse_source_tier(row["source_config_json"]) if hasattr(row, "keys") and "source_config_json" in row.keys() else ""


def _cluster_article_key(cluster_id: str, candidate_id: str | None, url: str | None) -> str:
    return canonical_article_key(
        url=url or "", target_type="candidate" if candidate_id else "signal_cluster",
        target_id=candidate_id or cluster_id,
    )


def _split_rated_cluster_rows(db: Any, rows: list[Any]) -> tuple[list[Any], list[Any]]:
    keys = [_cluster_article_key(row["id"], row["_primary_candidate_id"], row["_primary_url"]) for row in rows]
    evaluated = UsageStore.fetch_evaluation_map(db, keys)
    unrated, rated = [], []
    for row, key in zip(rows, keys, strict=True):
        vote = _cluster_evaluation(row["_primary_candidate_id"], row["_primary_feed_content_revision"], evaluated.get(key))
        (rated if vote else unrated).append(row)
    return unrated, rated


def _cluster_evaluation(candidate_id: str | None, revision: int | None,
                        vote: dict[str, Any] | None) -> dict[str, Any] | None:
    if vote and revision:
        evidence = vote.get("evidence") or {}
        if evidence.get("candidate_id") != candidate_id or (evidence.get("material_revision") or 0) < revision:
            return None
    return vote


def _legacy_dismissed_cluster_ids(db: Any) -> set[str]:
    return {r["target_id"] for r in db.execute(
        """SELECT target_id FROM feedback_records WHERE target_type='signal_cluster' AND actor='user'
           AND verdict IN ('irrelevant','no_value') AND revoked_at IS NULL AND COALESCE(article_key,'')=''"""
    )}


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
        reading_sources: Any,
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
        self.reading_sources = reading_sources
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
            cols = {r[1] for r in db.execute("PRAGMA table_info(daily_briefings)")}
            if "profile_revision_id" not in cols:
                db.execute("ALTER TABLE daily_briefings ADD COLUMN profile_revision_id TEXT")
            if "ranking_version" not in cols:
                db.execute("ALTER TABLE daily_briefings ADD COLUMN ranking_version INTEGER NOT NULL DEFAULT 0")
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
        """按主文章身份同步跨天信号的收藏与评价状态。"""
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
        legacy_dismissed_ids = _legacy_dismissed_cluster_ids(db) if has_feedback else set()
        groups: dict[str, list[Any]] = {}
        for r in rows:
            key = _cluster_article_key(r["id"], r["candidate_id"], r["url"])
            groups.setdefault(key, []).append(r)

        votes = UsageStore.fetch_evaluation_map(db, list(groups), include_known=False) if has_feedback else {}
        ts = _now()
        affected_days = set()
        dismissal_updates = []
        for key, group in groups.items():
            kept = next((r["kept_item_id"] for r in group if r["kept_item_id"]), None)
            if kept:
                missing_kept = [(kept, ts, r["id"]) for r in group if not r["kept_item_id"]]
                if missing_kept:
                    db.executemany(
                        "UPDATE signal_clusters SET kept_item_id=?, updated_at=? WHERE id=?",
                        missing_kept,
                    )
            vote = votes.get(key)
            if vote:
                dismissed = int(vote["verdict"] == "irrelevant")
            elif not kept and len(group) > 1:
                dismissed = int(any(r["dismissed"] or r["id"] in legacy_dismissed_ids for r in group))
            else:
                continue
            changed = [r for r in group if r["dismissed"] != dismissed]
            dismissal_updates.extend((dismissed, ts, r["id"]) for r in changed)
            affected_days.update(r["day"] for r in changed)
        db.executemany("UPDATE signal_clusters SET dismissed=?, updated_at=? WHERE id=?", dismissal_updates)
        db.executemany("UPDATE daily_briefings SET taste_revision=0 WHERE day=?", [(day,) for day in affected_days])

    def _local_day(self) -> str:
        zone_name = self.discovery._policy()["value"].get("timezone", "Asia/Shanghai")
        return utc_now().astimezone(ZoneInfo(zone_name)).date().isoformat()

    def build_due(self, *, force: bool = False, day: str | None = None, synthesize: bool = True) -> dict[str, Any]:
        with file_lock(self.workspace.root / ".briefing.lock"):
            return self._build_due(force=force, day=day, synthesize=synthesize)

    def _build_due(self, *, force: bool, day: str | None, synthesize: bool) -> dict[str, Any]:
        local_day = self._local_day()
        target_day = day or local_day
        is_historical_day = target_day != local_day
        active_profile = self.taste.profiles.current() or {}
        profile_revision = active_profile.get("revision_id")
        prof = active_profile.get("profile") or {}
        taste_state = self.taste.current()
        with self.workspace.connection() as db:
            existing = db.execute("SELECT * FROM daily_briefings WHERE day=?", (target_day,)).fetchone()
            existing_row = dict(existing) if existing else None
            if (existing_row and not force and existing_row["profile_revision_id"] == profile_revision
                and existing_row["taste_revision"] == taste_state["revision"]
                and (is_historical_day or existing_row["ranking_version"] == _RANKING_VERSION)):
                return {"day": target_day, "cached": True}

            preferences = live_preferences(db, taste_state)
        config = get_worker_settings(self.workspace)["value"]
        taste_lookup = prepare_taste_lookup(taste_state)
        taste_lookup["preferences"] = preferences
        direction_topics = taste_lookup["direction_topics"]
        direction_depths = {key: t["depth_floor"] for key, t in direction_topics.items()}
        learning_refs = self.taste.feedback_references()
        proven_hosts = taste_lookup["proven_hosts"]
        noisy_hosts = taste_lookup["noisy_hosts"]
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
        now_utc = utc_now()
        primary_cutoff = (now_utc - timedelta(hours=config["briefing_window_hours"])).isoformat(timespec="microseconds")
        fallback_cutoff = (now_utc - timedelta(days=config["briefing_fallback_days"])).isoformat(timespec="microseconds")
        feedback_cutoff = (now_utc - timedelta(days=config["briefing_feedback_days"])).isoformat(timespec="microseconds")

        with self.workspace.connection() as db:
            ranking_scopes = prepare_ranking_scopes(_resolve_ranking_examples(db, prof), learning_refs)
            lang = read_output_language(db)["language"]
            zone = self.discovery._read(db)["value"].get("timezone", "Asia/Shanghai")
            day_start, day_end = collection_bounds(zone, day=target_day, now=now_utc)
            scanned_sources = db.execute(
                "SELECT COUNT(*) FROM feed_sources WHERE status='active'"
            ).fetchone()[0]
            candidate_sql = """SELECT c.id, c.source_id, c.title AS raw_title, c.url, c.excerpt, c.seen_at, c.material_revision,
                          s.title AS source_title, s.domain, s.adapter, s.url AS source_feed_url, s.config_json AS source_config_json,
                          f.brief_json, f.score_json, f.cluster_key, f.screened_at
                   FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE f.decision='selected' AND c.seen_at>=? AND (?='' OR c.seen_at<?) AND s.status<>'paused'
                   ORDER BY c.seen_at DESC, c.id DESC LIMIT ?"""
            if is_historical_day:
                effective_cutoff = day_start
                effective_end = day_end
                rows = db.execute(
                    candidate_sql, (day_start, day_end, day_end, config["briefing_candidate_limit"]),
                ).fetchall()
            else:
                effective_cutoff = primary_cutoff
                effective_end = ""
                rows = db.execute(
                    candidate_sql, (primary_cutoff, "", "", config["briefing_candidate_limit"]),
                ).fetchall()
                # 优先窗口无精选时回溯已整理线索，漏斗统计同步切到回溯窗口
                if not rows:
                    effective_cutoff = fallback_cutoff
                    rows = db.execute(
                        candidate_sql, (fallback_cutoff, "", "", config["briefing_fallback_candidate_limit"]),
                    ).fetchall()

            dedup_rows = db.execute(
                """SELECT c.id, c.source_id, c.title AS raw_title, c.url, c.seen_at, s.domain
                   FROM feed_candidates c
                   JOIN feed_sources s ON s.id=c.source_id
                   JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE f.decision='filtered' AND f.reason LIKE '%高度重复（送模前去重）%'
                     AND c.seen_at>=? AND (?='' OR c.seen_at<?) AND s.status<>'paused'
                   ORDER BY c.seen_at DESC LIMIT 200""",
                (effective_cutoff, effective_end, effective_end),
            ).fetchall()

            raw_candidates = db.execute(
                "SELECT COUNT(*) FROM feed_candidates WHERE seen_at>=? AND (?='' OR seen_at<?)",
                (effective_cutoff, effective_end, effective_end),
            ).fetchone()[0]
            filtered_count = db.execute(
                f"""SELECT COUNT(*) FROM feed_candidates c
                   JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                   WHERE c.seen_at>=? AND (?='' OR c.seen_at<?) AND {SCREENING_FILTERED_SQL}""",
                (effective_cutoff, effective_end, effective_end),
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
            seen_trust = set()
            for sr in src_feedback_rows:
                ident = sr["source_id"], sr["candidate_id"], bool(sr["kept_item_id"]), bool(sr["dismissed"])
                if ident in seen_trust:
                    continue
                seen_trust.add(ident)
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
            historical_articles: dict[str, str] = {}
            hist_dismissed_articles: set[str] = set()
            has_feedback = bool(
                db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='feedback_records'").fetchone()
            )
            legacy_dismissed_ids = _legacy_dismissed_cluster_ids(db) if has_feedback else set()
            for hr in db.execute(
                """SELECT sc.id, sc.kept_item_id, sc.dismissed, m.candidate_id, c.url
                   FROM signal_clusters sc
                   LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
                   LEFT JOIN feed_candidates c ON c.id=m.candidate_id
                   ORDER BY sc.day DESC, sc.updated_at DESC"""
            ).fetchall():
                ident = cluster_identity_key(hr["id"], hr["candidate_id"], hr["url"])
                article_key = _cluster_article_key(hr["id"], hr["candidate_id"], hr["url"])
                historical_articles[hr["id"]] = article_key
                if hr["kept_item_id"] and ident not in hist_kept_by_ident:
                    hist_kept_by_ident[ident] = hr["kept_item_id"]
                if hr["dismissed"] or hr["id"] in legacy_dismissed_ids:
                    hist_dismissed_articles.add(article_key)
            branches = list_active_domain_branches(db)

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

        article_keys = {r["id"]: canonical_article_key(url=r["url"], target_type="candidate", target_id=r["id"]) for r in rows}
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            reading_votes = self.usage.fetch_evaluation_map(db, list(article_keys.values()))
            prior_votes = self.usage.fetch_evaluation_map(
                db, [key for key, vote in reading_votes.items() if vote["verdict"] == "known"], include_known=False,
            )
            known_evidence = self.usage.known_article_evidence(db)
        known_excerpts = {
            excerpt for evidence in known_evidence if len(excerpt := _evidence_text(evidence.get("excerpt"))) >= 80
        }
        known_conclusions = {
            signature for evidence in known_evidence
            if (signature := _bound_conclusion(evidence.get("screening") or {}, _evidence_text(evidence.get("excerpt"))))
        }
        groups: list[dict[str, Any]] = []
        by_key: dict[str, list[dict[str, Any]]] = {}
        by_url: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            article_key = article_keys[r["id"]]
            vote = reading_votes.get(article_key) or {}
            verdict = vote.get("verdict")
            preference = (prior_votes.get(article_key) or {}).get("verdict") if verdict == "known" else verdict
            prompts_cfg = domain_configs[r["domain"]]
            high_kws = [word.casefold() for word in prompts_cfg.get("high_keywords", [])]
            exclude_kws = [word.casefold() for word in prompts_cfg.get("exclude_keywords", [])]
            brief = json.loads(r["brief_json"]) if r["brief_json"] else {}
            score_meta = json.loads(r["score_json"]) if r["score_json"] else {}
            title = brief.get("title") or r["raw_title"]
            summary = brief.get("summary") or r["excerpt"]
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

            source_tier = _source_tier_from_row(r)
            if has_explicit_score:
                relevance = float(score_meta.get("relevance", brief.get("relevance", 3.5)))
                novelty = float(score_meta.get("novelty", brief.get("novelty", 3.3)))
                depth = int(score_meta.get("depth", brief.get("depth", 2)))
                sig_type = score_meta.get("signal_type", brief.get("signal_type", "trend"))
                why_you = score_meta.get("why_you", brief.get("why_you", ""))
            else:
                adapter = r["adapter"]
                is_authoritative = _is_primary_source(adapter, source_tier)
                depth = (
                    4
                    if (is_authoritative and (len(key_points) >= 2 or len(metrics) >= 1))
                    else (3 if (len(key_points) >= 1 or is_authoritative or len(metrics) >= 1) else 2)
                )
                vendor_penalty = -0.35 if source_tier == "vendor" else 0.0
                relevance = max(1.0, min(4.8, 3.2 + 0.45 * len(kw_hits) + (0.3 if is_authoritative else 0.0) + vendor_penalty))
                novelty = min(4.6, 3.1 + 0.25 * len(key_points) + (0.3 if metrics else 0.0) + (0.35 if age_hours <= 24 else 0.0))
                sig_type = "benchmark" if metrics else (get_adapter_cap(adapter).default_signal_type or "trend")
                why_you = ""

            ev_level = str(score_meta.get("evidence_level") or brief.get("evidence_level") or (
                "secondary" if source_tier == "vendor" else ("primary" if _is_primary_source(r["adapter"], source_tier) else "secondary")
            )).strip().lower()
            if ev_level not in ("primary", "secondary", "noise"):
                ev_level = "secondary"
            topic_branch = str(score_meta.get("topic_branch") or brief.get("topic_branch") or "").strip()[:120]
            k_delta = str(score_meta.get("knowledge_delta") or brief.get("knowledge_delta") or "new_evidence").strip().lower()
            if k_delta not in ("new_evidence", "data_update", "counter_evidence", "routine"):
                k_delta = "new_evidence"
            excerpt = _evidence_text(r["excerpt"])
            quotes = tuple(quote for field in ("core_claim_evidence", "core_result_evidence")
                           if (quote := _evidence_text(brief.get(field))) and quote in excerpt)
            prior = vote.get("evidence") or {}
            same_material = (prior.get("candidate_id") == r["id"] and prior.get("material_revision") == r["material_revision"])
            conclusion = _bound_conclusion(brief, excerpt)
            repeat = excerpt in known_excerpts or (k_delta == "routine" and conclusion in known_conclusions)
            same_excerpt = bool(excerpt and excerpt == _evidence_text(prior.get("excerpt")))
            original_vote = not prior and vote.get("target_type") == "candidate" and vote.get("target_id") == r["id"]
            already_known = (verdict == "known" and (same_material or same_excerpt or original_vote or repeat)) or (
                not verdict and repeat
            )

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

            direction_row = {"id": r["id"], "material_revision": r["material_revision"], "title": r["raw_title"],
                             "excerpt": r["excerpt"], "domain": r["domain"], "url": r["url"]}
            direction_fit = assess_candidate(direction_row, prof, brief, direction_depths=direction_depths)
            raw_excerpt = str(r["excerpt"] or "")
            primary_ok = ev_level == "primary" and (
                _is_primary_source(r["adapter"], source_tier) or _official_arxiv_rss(r["source_feed_url"], r["url"])
            )
            verified_claims = verify_structured_claims(
                brief.get("verified_claims") or brief.get("quantitative_claims"), raw_excerpt
            ) if primary_ok else ()
            source_quotes = tuple(dict.fromkeys((
                *source_ranking_quotes(raw_excerpt),
                *(c["verbatim_quote"] for c in verified_claims),
                *(q for q in quotes if is_complete_quote(q)),
                *(
                    q for raw in (brief.get("ranking_evidence_quotes") or ()) if isinstance(raw, str)
                    and (q := _evidence_text(raw)) and q in excerpt and is_complete_quote(q)
                ),
            ))) if primary_ok else ()
            soft_direction = evidence_ranking_direction(direction_row, ranking_scopes, direction_fit, source_quotes)
            if direction_fit.status == "excluded":
                continue
            item = {
                "candidate_id": r["id"],
                "article_key": article_key,
                "dismissed": preference == "irrelevant" if preference else article_key in hist_dismissed_articles,
                "source_id": r["source_id"],
                "source_title": r["source_title"],
                "adapter": r["adapter"],
                "source_tier": source_tier,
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
                "source_title_tokens": _title_tokens(r["raw_title"]),
                "cluster_key": ck,
                "canon_url": canonical_signal_url(r["url"]),
                "grounded_quotes": quotes,
                "ranking_quotes": source_quotes,
                "verified_claims": verified_claims,
                "preference_matches": brief.get("preference_matches") or (),
                "evidence_direction_id": soft_direction,
                "evidence_text": excerpt,
                "direction_fit": direction_fit,
                "already_known": already_known,
                "reviewed": already_known or bool(verdict and (same_material or same_excerpt or original_vote)),
            }
            canon_url = item["canon_url"]
            def compatible(group: dict[str, Any]) -> bool:
                first = group["members"][0]
                return not (_contains_new_evidence(quotes, first["evidence_text"])
                            or _contains_new_evidence(first["grounded_quotes"], excerpt))

            merged = next((grp for grp in by_url.get(canon_url, []) if compatible(grp)), None)
            if merged is None:
                hinted = by_key.get(ck, [])
                merged = next((grp for grp in hinted if grp["domain"] == item["domain"]
                               and set(quotes).intersection(grp["members"][0]["grounded_quotes"])
                               and compatible(grp)), None)
                if merged is None:
                    merged = next((grp for grp in groups if grp["domain"] == item["domain"]
                                   and _jaccard(grp["members"][0]["source_title_tokens"], item["source_title_tokens"]) >= 0.65
                                   and compatible(grp)), None)
            if merged:
                merged["members"].append(item)
            else:
                merged = {
                    "cluster_key": ck if ck not in by_key else f"{ck}-{r['id']}",
                    "domain": item["domain"],
                    "tokens": item["tokens"],
                    "members": [item],
                }
                groups.append(merged)
                by_key.setdefault(ck, []).append(merged)
            if canon_url:
                url_groups = by_url.setdefault(canon_url, [])
                if not any(grp is merged for grp in url_groups):
                    url_groups.append(merged)

        ts = _now()
        built_clusters: list[dict[str, Any]] = []
        from .discovery import _is_duplicate_title, _title_sig

        dedup_indexed = [
            (dr, _title_sig(dr["raw_title"]))
            for dr in dedup_rows
            if _title_sig(dr["raw_title"]) is not None
        ]
        for grp in groups:
            members = [member for member in grp["members"] if not member["dismissed"]] or grp["members"]
            primary = max(members, key=lambda m: (m["direction_fit"].weight, m["depth"], len(m["metrics"]), len(m["excerpt"]), m["relevance"]))
            members = [primary, *(member for member in members if member is not primary)]
            p_sig = _title_sig(primary.get("title") or "")
            existing_cids = {m["candidate_id"] for m in members}
            existing_urls = {m["url"] for m in members}
            attached_dups: list[dict[str, Any]] = []
            dedup_threshold = float(((domain_configs.get(primary["domain"]) or {}).get("policy") or {}).get("dedup_threshold", 0.78))
            if p_sig is not None and dedup_indexed:
                for dr, d_sig in dedup_indexed:
                    if dr["domain"] != primary["domain"] or dr["id"] in existing_cids or dr["url"] in existing_urls:
                        continue
                    if _is_duplicate_title(*d_sig, *p_sig, dedup_threshold):
                        attached_dups.append({
                            "candidate_id": dr["id"],
                            "source_id": dr["source_id"],
                            "url": dr["url"],
                            "seen_at": dr["seen_at"],
                        })
                        existing_cids.add(dr["id"])
                        existing_urls.add(dr["url"])
            fit = primary["direction_fit"]
            confirmed_direction_id = fit.confirmed_direction_id
            domain = primary["domain"]
            unique_sources = {m["source_id"] for m in members} | {d["source_id"] for d in attached_dups}
            avg_snr = sum(
                float((health_map.get(sid) or {}).get("snr_pct") or 65)
                for sid in unique_sources
            ) / max(1, len(unique_sources))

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
            already_known = all(member["already_known"] for member in members)
            known_penalty = 0.65 if already_known else 0.0
            if primary["knowledge_delta"] == "counter_evidence":
                vault_score += 0.45
            elif primary["knowledge_delta"] == "data_update":
                vault_score += 0.2

            # 因子 4：核心课题与问题追踪锚定（Anchor 0..+1.8）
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

            has_dom_dirs = any(d.get("domain") == domain for d in (prof.get("discovery_directions") or []))
            sleep_allowed, sleep_reason, sleep_dir_evidence, sleep_scale = evaluate_sleep_evidence(
                fit,
                title=primary["title"],
                excerpt=primary["excerpt"],
                quotes=primary.get("ranking_quotes") or (),
                metrics=primary["metrics"],
                evidence_direction_id=primary.get("evidence_direction_id") or "",
                allow_domain_scope=not has_dom_dirs,
            )
            scored = score_cluster_with_taste(
                {
                    "domain": domain,
                    "confirmed_direction_id": confirmed_direction_id,
                    "topic_branch": primary.get("topic_branch") or "",
                    "topic": primary["topic"],
                    "title": primary["title"],
                    "summary": primary["summary"],
                    "concepts": primary["concepts"],
                    "depth": primary["depth"],
                    "metrics": primary["metrics"],
                    "grounded_quotes": primary.get("ranking_quotes") or (),
                    "verified_claims": primary.get("verified_claims") or (),
                    "preference_matches": primary["preference_matches"],
                    "excerpt": primary["excerpt"],
                    "evidence_direction_id": primary.get("evidence_direction_id") or "",
                    "evidence_preference_blocked": not sleep_allowed,
                    "sleep_evidence_scale": sleep_scale,
                    "adapter": primary["adapter"],
                    "source_tier": primary.get("source_tier", ""),
                    "signal_type": primary["signal_type"],
                    "evidence_level": primary["evidence_level"],
                    "source_id": primary["source_id"],
                    "unique_sources": list(unique_sources),
                    "kw_hits": primary["kw_hits"],
                    "excl_hits": primary["excl_hits"],
                    "age_hours": min(m["age_hours"] for m in members),
                    "url": primary.get("url") or "",
                    "vault_score": vault_score,
                    "anchor_score": anchor_score,
                    "known_penalty": known_penalty,
                    "avg_snr": avg_snr,
                    "src_trust_counts": src_trust_counts,
                    "proven_hosts": proven_hosts,
                    "noisy_hosts": noisy_hosts,
                    "fit_weight": fit.weight,
                    "baseline_affinity": DIRECTION_TOPIC_BASELINE_AFFINITY,
                },
                taste_lookup,
            )
            quality_score = scored["quality"]
            taste_score = scored["taste"]
            freshness_score = scored["freshness"]
            host_signal_adj = scored["host_signal_adj"]
            matched_concepts = scored["matched_concepts"]
            suppressed_concepts = scored["suppressed_concepts"]
            topic_entry = scored["topic_entry"]
            is_auth = scored["is_auth"]
            score = scored["score"]

            matched_ids = scored["sleep_rule_ids"] or scored["shadow_sleep_rule_ids"]
            preference = next((r for r in preferences if matched_ids and r["id"] == matched_ids[0]), None)
            preference_text = preference["text"] if preference else ""
            if preference and scored["sleep_evidence"] > 0 and preference["replay"]["status"] == "pending":
                preference_text = f"试用中 · {preference_text}"
            breakdown = {
                "quality": quality_score,
                "taste": taste_score,
                "calibration": scored["calibration"],
                "sleep_evidence": scored["sleep_evidence"],
                "sleep_rule_ids": scored["sleep_rule_ids"],
                "shadow_sleep_rule_ids": scored.get("shadow_sleep_rule_ids") or [],
                "shadow_sleep_evidence_quote": scored.get("shadow_sleep_evidence_quote") or "",
                "sleep_direction_evidence": sleep_dir_evidence,
                "sleep_evidence_quote": scored.get("sleep_evidence_quote") or "",
                "sleep_evidence_reason": (
                    f"{preference_text or sleep_reason}｜对口依据：「{sleep_dir_evidence}」｜加分依据：「{scored.get('sleep_evidence_quote') or ''}」"
                    if scored["sleep_evidence"] > 0
                    else (
                        f"观察中，未加分 · {preference_text or sleep_reason}｜对口依据：「{sleep_dir_evidence}」｜候选依据：「{scored.get('shadow_sleep_evidence_quote') or ''}」"
                        if scored.get("shadow_sleep_rule_ids")
                        else (sleep_reason if not sleep_allowed else f"{sleep_reason}，未命中已验证偏好")
                    )
                ),
                "taste_revision": taste_state["revision"],
                "direction_id": fit.direction_id,
                "feedback_refs": [ref for ref in learning_refs if ref["domain"] == primary["domain"]
                                  and (ref["direction_id"] == confirmed_direction_id if confirmed_direction_id else
                                       not ref["direction_id"] and set(primary["concepts"]).intersection(ref["concepts"]))][:4],
                "vault": round(vault_score, 2),
                "known_penalty": known_penalty,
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
            elif scored["sleep_evidence"] > 0 and preference_text:
                why_you = f"符合选材偏好 · {preference_text}"
            elif fit.direction_id or fit.weak_match:
                why_you = " · ".join(part for part in (fit.name, fit.reason) if part)
            elif matched_concepts:
                why_you = f"贴合你的偏好概念：{'、'.join(matched_concepts[:3])}"
            elif shared_vault and vault_score > 0:
                why_you = f"延伸智库已有沉淀：{'、'.join(shared_vault[:2])}"
            elif primary["kw_hits"]:
                why_you = f"命中关注词：{'、'.join(primary['kw_hits'][:2])}"
            elif len(unique_sources) > 1:
                why_you = f"{len(unique_sources)} 个独立来源交叉印证 · {primary['domain']}"
            elif is_auth:
                why_you = f"{'官方版本发布' if primary['adapter'] == 'git_releases' else '一手研究前沿'} · {primary['topic']}"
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

            cluster_key = grp["cluster_key"]
            prev = existing_clusters.get(cluster_key)
            if prev and (prev["dismissed"] or prev["kept_item_id"]) and historical_articles.get(prev["id"]) != primary["article_key"]:
                # 保留原文章的信号 ID，供跨日撤销以及收藏回查。
                article_suffix = hashlib.sha256(primary["article_key"].encode()).hexdigest()[:16]
                cluster_key = f"{cluster_key}:{article_suffix}"
                prev = existing_clusters.get(cluster_key)
            cluster_id = prev["id"] if prev else _id()
            member_idents = [
                cluster_identity_key(cluster_id, m["candidate_id"], m["url"]) for m in members
            ]
            kept_item_id = (prev["kept_item_id"] if prev else None) or next(
                (hist_kept_by_ident[ident] for ident in member_idents if ident in hist_kept_by_ident),
                None,
            )
            latest_seen_at = max(m["seen_at"] for m in (*members, *attached_dups))
            built_clusters.append(
                {
                    "id": cluster_id,
                    "cluster_key": cluster_key,
                    "day": target_day,
                    "is_today_new": not is_historical_day and day_start <= latest_seen_at < day_end,
                    "domain": primary["domain"],
                    "title": primary["title"],
                    "summary": primary["summary"],
                    "signal_type": primary["signal_type"],
                    "why_you": why_you[:120],
                    "metrics": primary["metrics"][:3],
                    "depth": primary["depth"],
                    "relevance": round(primary["relevance"], 2),
                    "novelty": round(min(2.0, primary["novelty"]) if already_known else primary["novelty"], 2),
                    "score": score,
                    "score_breakdown": breakdown,
                    "quality_score": quality_score,
                    "needs_direction_review": fit.status == "review",
                    "reviewed": all(member["reviewed"] for member in members),
                    "tokens": grp["tokens"],
                    "tier": tier,
                    "is_exploration": 0,
                    "matched_probes": matched_probes,
                    "conflict_page_id": conflict_page_id,
                    "conflict_summary": conflict_summary,
                    "kept_item_id": kept_item_id,
                    "dismissed": int(primary["dismissed"]),
                    "members": members,
                    "extra_members": attached_dups,
                    "created_at": prev["created_at"] if prev else ts,
                    "updated_at": ts,
                }
            )

        # MMR 多样性重排与跨界探索槽（防同质化与信息茧房）
        active_pool = [c for c in built_clusters if not c["dismissed"]]
        active_pool.sort(key=lambda c: (not c["is_today_new"], c["reviewed"], -c["score"], -len(c["members"])))
        for c in active_pool:
            if c["tier"] == "T2":
                pass
        def _mmr_val(cand: dict[str, Any]) -> float:
            max_sim = max((_jaccard(cand["tokens"], s["tokens"]) for s in selected_head), default=0.0)
            same_dom = sum(1 for s in selected_head if s["domain"] == cand["domain"])
            same_src = sum(1 for s in selected_head if s["members"][0]["source_id"] == cand["members"][0]["source_id"])
            dom_penalty = 0.25 * max(0, same_dom - 4)
            src_penalty = 0.45 * max(0, same_src - 2)
            return cand["score"] - 0.9 * max_sim - dom_penalty - src_penalty

        eligible_head = [c for c in active_pool if c["score"] >= 5.6 and not c["needs_direction_review"]][:config["briefing_head_candidate_limit"]]
        selected_head: list[dict[str, Any]] = []
        remaining = list(eligible_head)
        while remaining and len(selected_head) < config["briefing_head_limit"]:
            pick = max(remaining, key=lambda c: (c["is_today_new"], not c["reviewed"], _mmr_val(c)))
            remaining.remove(pick)
            if pick["tier"] not in ("T0", "T1"):
                pick["tier"] = "T1"
            selected_head.append(pick)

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
                if not c["reviewed"] and not c["dismissed"] and not c["needs_direction_review"]
                and c["id"] not in selected_ids and c["quality_score"] >= 2.2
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
            key=lambda c: (not c["is_today_new"], c["reviewed"], -c["score"]),
        )[:config["briefing_head_limit"] + exp_count]
        top_cluster_ids = _json([c["id"] for c in top_clusters])
        today_new_count = sum(c["is_today_new"] for c in top_clusters)
        if (not synthesize and existing_row and existing_row.get("model_uid")
                and existing_row.get("synthesis_text") and top_clusters
                and existing_row["top_cluster_ids_json"] == top_cluster_ids):
            synthesis_text = existing_row["synthesis_text"]
            ideas = json.loads(existing_row.get("ideas_json") or "[]")
            used_model = existing_row["model_uid"]
        else:
            synthesis_text, ideas, used_model = self._synthesize_briefing(
                top_clusters[:config["briefing_synthesis_candidate_limit"]],
                total_top=len(top_clusters),
                today_new_count=today_new_count,
                raw_candidates=raw_candidates,
                filtered_count=filtered_count,
                lang=lang,
                idea_limit=config["briefing_idea_limit"], use_model=synthesize and (force or existing_row is None),
            )

        with self.workspace.connection(write=True) as db:
            current = db.execute("SELECT revision_id FROM profile_active WHERE id=1").fetchone()
            if (current[0] if current else None) != profile_revision:
                return {"day": target_day, "interrupted": True}
            if not db.execute("SELECT 1 FROM taste_models WHERE revision=? AND is_active=1",
                              (taste_state["revision"],)).fetchone():
                return {"day": target_day, "interrupted": True}
            if preferences and preferences != live_preferences(db):
                return {"day": target_day, "interrupted": True}
            if not force and db.execute(
                "SELECT 1 FROM daily_briefings WHERE day=? AND taste_revision=? AND profile_revision_id IS ?"
                " AND (? OR ranking_version=?)",
                (target_day, taste_state["revision"], profile_revision, is_historical_day, _RANKING_VERSION),
            ).fetchone():
                return {"day": target_day, "cached": True}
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
                        conflict_summary=excluded.conflict_summary,dismissed=excluded.dismissed,
                        updated_at=excluded.updated_at""",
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
                for idx, m in enumerate([*c["members"], *c.get("extra_members", [])]):
                    db.execute(
                        "INSERT OR IGNORE INTO signal_cluster_members(cluster_id,candidate_id,is_primary) VALUES (?,?,?)",
                        (c["id"], m["candidate_id"], 1 if idx == 0 else 0),
                    )
            db.execute(
                """INSERT INTO daily_briefings
                   (day,scanned_sources,raw_candidates,filtered_count,top_cluster_ids_json,
                    synthesis_text,ideas_json,taste_revision,model_uid,generated_at,profile_revision_id,ranking_version)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(day) DO UPDATE SET
                    scanned_sources=excluded.scanned_sources,raw_candidates=excluded.raw_candidates,
                    filtered_count=excluded.filtered_count,top_cluster_ids_json=excluded.top_cluster_ids_json,
                    synthesis_text=excluded.synthesis_text,ideas_json=excluded.ideas_json,
                    taste_revision=excluded.taste_revision,model_uid=excluded.model_uid,generated_at=excluded.generated_at,
                    profile_revision_id=excluded.profile_revision_id,
                    ranking_version=excluded.ranking_version""",
                (
                    target_day,
                    scanned_sources,
                    raw_candidates,
                    filtered_count,
                    top_cluster_ids,
                    synthesis_text,
                    _json(ideas),
                    taste_state["revision"],
                    used_model,
                    ts,
                    profile_revision,
                    _RANKING_VERSION,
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
        use_model: bool = True,
    ) -> tuple[str, list[dict[str, Any]], str]:
        if not top_clusters:
            return (
                f"当前统计窗口暂未识别到高价值认知增量（已扫描 {raw_candidates} 条原始动态，静默过滤 {filtered_count} 条常规噪音）。你可前往「发现」探索候补线索或补充问题追踪。",
                [],
                "",
            )
        pool = self.models.get_model_pool() if use_model else {}
        enabled = {m["uid"]: m for m in pool.get("models", []) if m.get("enabled") and m.get("api_key_configured")}
        if enabled:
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
                    system=(
                        f"你是个人 AI 智库首席研究助理（输出语言：{lang}）。{scope_hint}\n"
                        "基于下列高价值信号，撰写：\n"
                        "1. synthesis：3至4句跨源态势综述，点出信号间的技术共性、趋势拐点或需优先复核的冲突（严禁编造输入中不存在的数字或产品）；\n"
                        f"2. ideas：至多 {idea_limit} 个需要结合多条信号或与现有架构对比的跨信号研判切入点（严禁直接给单条新闻标题加前缀复读），每项含 title、reason(<=50字)、cluster_id。\n"
                        "只输出 JSON 对象：{\"synthesis\": \"...\", \"ideas\": [...]}"
                    ),
                    messages=[{"role": "user", "content": _json(digest_items)}],
                    validate_reply=lambda raw: parse_model_object(raw, synthesis=str),
                )
                parsed = reply.get("validated") or parse_model_object(reply["reply"], synthesis=str)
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
                    return parsed["synthesis"].strip()[:800], ideas, reply.get("model_uid", "")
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
        today_local = utc_now().astimezone(zone_info).date().isoformat()
        cluster_ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in cluster_ids)
        member_rows = db.execute(
            f"""SELECT m.cluster_id, m.is_primary, c.id AS candidate_id, c.source_id, c.title,
                       c.url, COALESCE(c.publication_date,c.published_at) AS published_at,
                       c.publication_date_source, c.seen_at, c.excerpt, c.feed_content_revision,
                       c.cover_hash, c.cover_kind, c.cover_meta, s.title AS source_title, s.adapter,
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
        primary_material: dict[str, tuple[str | None, int | None]] = {}
        paper_by_cluster: dict[str, dict[str, Any]] = {}
        core_by_cluster: dict[str, dict[str, str]] = {}
        original_ready: dict[str, bool] = {}
        cover_attempts = 0
        web_cover_missing: list[tuple[str, str]] = []
        for m in member_rows:
            member = dict(m)
            revision = member.pop("feed_content_revision")
            brief = json.loads(member.pop("primary_brief_json") or "{}")
            if m["is_primary"]:
                primary_material[m["cluster_id"]] = (m["candidate_id"], revision)
                core_by_cluster[m["cluster_id"]] = {
                    key: brief[key] for key in ("core_claim", "core_result", "core_claim_evidence", "core_result_evidence")
                    if isinstance(brief.get(key), str) and brief[key]
                }
                original_ready[m["cluster_id"]] = self.reading_sources.ready_for_keep(db, m["candidate_id"])
            paper_hash = member.pop("paper_hash")
            paper_item_id = member.pop("paper_item_id")
            if m["is_primary"] and paper_hash and not member["cover_hash"] and cover_attempts < 6:
                cover_attempts += 1
                cover = save_candidate_cover(self.workspace, m["candidate_id"], pdf_hash=paper_hash)
                if cover[0]:
                    member["cover_hash"], member["cover_kind"], member["cover_meta"] = cover
            elif m["is_primary"] and not member["cover_hash"] and str(m["url"] or "").startswith(("http://", "https://")):
                web_cover_missing.append((m["candidate_id"], str(m["url"])))
            if m["is_primary"] and arxiv_id(m["url"]):
                paper_by_cluster[m["cluster_id"]] = paper_state(m["candidate_id"], paper_hash, paper_item_id)
            members_by_cluster[m["cluster_id"]].append(member)
        if web_cover_missing:
            schedule_web_cover_backfill(self.workspace, web_cover_missing)

        key_by_cluster: dict[str, str] = {}
        for r in rows:
            members = members_by_cluster.get(r["id"], [])
            primary_m = members[0] if members else None
            primary_cid = str(primary_m["candidate_id"]) if primary_m and primary_m.get("candidate_id") else ""
            primary_url = str(primary_m["url"]) if primary_m and primary_m.get("url") else ""
            key_by_cluster[r["id"]] = _cluster_article_key(r["id"], primary_cid, primary_url)
        eval_map = self.usage.evaluation_map_for_keys(list(key_by_cluster.values()), connection=db)

        kept_topics = load_item_topics_map(db, [r["kept_item_id"] for r in rows if r["kept_item_id"]])

        out: list[dict[str, Any]] = []
        for r in rows:
            candidate_id, revision = primary_material.get(r["id"], (None, None))
            evaluation = _cluster_evaluation(candidate_id, revision, eval_map.get(key_by_cluster[r["id"]]))
            bd = json.loads(r["score_breakdown_json"] or "{}") if "score_breakdown_json" in r.keys() else {}
            members = members_by_cluster.get(r["id"], [])
            primary_m = members[0] if members else None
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
                    "kept_topics": kept_topics.get(r["kept_item_id"] or "", []),
                    "cover_hash": (primary_m or {}).get("cover_hash") or "",
                    "cover_kind": (primary_m or {}).get("cover_kind") or "",
                    "cover_meta": (primary_m or {}).get("cover_meta") or "",
                    "paper": paper_by_cluster.get(r["id"]),
                    # 没有出处的聚合信号没有原件可取，视为已就绪
                    "original_ready": not (primary_m and primary_m.get("url")) or original_ready.get(r["id"], False),
                    "user_verdict": evaluation.get("verdict") if evaluation else None,
                    "evaluation": evaluation,
                    "members": members,
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
            )
        return out

    def _refresh_local_ranking(self, target_day: str, *, create: bool = False) -> Any:
        """Refresh a ranking snapshot without model calls or exposure records."""
        with self.workspace.connection() as db:
            briefing = db.execute("SELECT * FROM daily_briefings WHERE day=?", (target_day,)).fetchone()
            if briefing is None and not create:
                return None
            current = db.execute("SELECT revision FROM taste_models WHERE is_active=1").fetchone()
            profile = db.execute("SELECT revision_id FROM profile_active WHERE id=1").fetchone()
            should_rebuild = briefing is None or (
                current is not None and briefing["taste_revision"] != current[0]
            ) or (briefing["profile_revision_id"] != (profile[0] if profile else None)) or (
                briefing["ranking_version"] != _RANKING_VERSION and target_day == self._local_day()
            )
            rebuild_empty = False
            if create and not should_rebuild and briefing["top_cluster_ids_json"] == "[]":
                rebuild_empty = db.execute(
                    "SELECT 1 FROM signal_clusters WHERE day=? AND dismissed=0 LIMIT 1",
                    (target_day,),
                ).fetchone() is not None
        if should_rebuild or rebuild_empty:
            self.build_due(force=rebuild_empty, day=target_day, synthesize=False)
            with self.workspace.connection() as db:
                briefing = db.execute("SELECT * FROM daily_briefings WHERE day=?", (target_day,)).fetchone()

        return briefing

    def today_briefing(self, *, domain: str = "", day: str | None = None, unrated_only: bool = False) -> dict[str, Any]:
        target_day = day or self._local_day()
        config = get_worker_settings(self.workspace)["value"]
        briefing = self._refresh_local_ranking(target_day, create=True)

        with self.workspace.connection() as db:
            zone = self.discovery._read(db)["value"].get("timezone", "Asia/Shanghai")
            today_start, today_end = collection_bounds(zone, day=target_day, now=utc_now())
            review_service = self.discovery.sleep_review
            learning = review_service.overview(db) if review_service else None
            pending_sources = len(self.discovery.pending_recommendations(db))
            today_row = db.execute(
                f"""SELECT COUNT(*) AS raw_count,
                           COUNT(CASE WHEN {SCREENING_FILTERED_SQL} THEN 1 END) AS filtered_count,
                           COUNT(CASE WHEN f.decision='selected' AND {BRIEF_READY_SQL} THEN 1 END) AS passed_count,
                           COUNT(CASE WHEN NOT {SCREENING_FILTERED_SQL}
                             AND (c.excerpt='' OR f.decision IS NOT 'selected' OR NOT {BRIEF_READY_SQL})
                             THEN 1 END) AS pending_count
                    FROM feed_candidates c
                    JOIN feed_sources s ON s.id=c.source_id
                    LEFT JOIN discovery_screenings f
                      ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE c.seen_at>=:start AND c.seen_at<:end
                      AND (:domain='' OR s.domain=:domain)""",
                {"start": today_start, "end": today_end, "domain": domain},
            ).fetchone()
            cluster_rows = db.execute(
                """SELECT sc.*, m.candidate_id AS _primary_candidate_id, c.url AS _primary_url,
                          c.feed_content_revision AS _primary_feed_content_revision
                   FROM signal_clusters sc
                   LEFT JOIN signal_cluster_members m ON m.cluster_id=sc.id AND m.is_primary=1
                   LEFT JOIN feed_candidates c ON c.id=m.candidate_id
                   WHERE sc.day=? AND sc.dismissed=0 AND sc.tier IN ('T0','T1') AND (?='' OR sc.domain=?)
                   ORDER BY sc.score DESC, sc.updated_at DESC, sc.cluster_key""",
                (target_day, domain, domain),
            ).fetchall()
            if unrated_only:
                cluster_rows = _split_rated_cluster_rows(db, cluster_rows)[0]
            if briefing:
                head_order = {key: i for i, key in enumerate(json.loads(briefing["top_cluster_ids_json"] or "[]"))}
                cluster_rows.sort(key=lambda row: head_order.get(row["id"], len(head_order)))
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
            "taste_revision": briefing["taste_revision"] if briefing else None,
            "sleep_learning": learning,
            "pending_source_suggestions": pending_sources,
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
        unrated_only: bool = False,
    ) -> dict[str, Any]:
        zone = self.discovery._policy()["value"]["timezone"]
        now = utc_now()
        target_day = now.astimezone(ZoneInfo(zone)).date().isoformat()
        start, end = collection_bounds(zone, day=day, date_range=date_range, now=now)
        exclude_headline = bool(scope == "discover" and not tier and not query.strip())
        self._refresh_local_ranking(target_day)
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
            )
            if unrated_only:
                unrated_rows, rated_rows = _split_rated_cluster_rows(db, rows)
                rows = unrated_rows + rated_rows
            clusters = self._hydrate_clusters(db, rows[:80])
            queue_counts = {
                "total_candidates": db.execute("SELECT COUNT(*) FROM feed_candidates").fetchone()[0],
                "filtered": db.execute(f"SELECT COUNT(*) FROM discovery_screenings f WHERE {SCREENING_FILTERED_SQL}").fetchone()[0],
                "needs_excerpt": db.execute("SELECT COUNT(*) FROM feed_candidates WHERE excerpt=''").fetchone()[0],
            }
        return {"clusters": clusters, "queue_counts": queue_counts}

    def submit_feedback(self, cluster_id: str, *, verdict: str, reason: str = "") -> dict[str, Any]:
        return {"cluster_id": cluster_id, **self.taste.rate_article("signal_cluster", cluster_id, verdict=verdict, reason=reason)}

    def restore_signal(self, cluster_id: str) -> dict[str, Any]:
        return {"cluster_id": cluster_id, **self.taste.restore_article("signal_cluster", cluster_id)}

    def _keep_original(
        self, *, candidate_id: str, url: str, filename: str, title: str, domain: str,
        raw_excerpt: str, key_points: list[str], topics: list[str] | None, require_original: bool = True,
    ) -> tuple[dict[str, Any] | None, str]:
        """收藏即原件：PDF/网页快照直接入库并锚定原文逐字片段；只有全文入库全文快照；取不到退回摘要快照。"""
        text, source = "", None
        if candidate_id and url:
            if require_original:
                with self.workspace.connection() as db:
                    ready = self.reading_sources.ready_for_keep(db, candidate_id)
                if not ready:
                    raise WorkspaceError("入库前请先取回网页原文或下载 PDF 原件", 409)
            try:
                # 桌面端只认已取回到本地的原件；IM 端没有「先下载」入口，保留入库时自动取件。
                # 重抓到的正文若与已绑定外部报告的版本不同，宁可退回摘要快照，也不让报告失联
                source = (self.reading_sources.captured_candidate(candidate_id) if require_original
                          else self.reading_sources.prepare("candidate", candidate_id, upgrade_excerpt=True, budget=15, preserve_external=True))
                if source is not None and source.coverage == "full_text":
                    text = self.workspace.read_object(source.text_hash).decode("utf-8")
            except WorkspaceError:
                source = None
        if source is None or source.coverage != "full_text" or not text:
            return None, ""
        if not source.has_original:  # 只有全文（无内核或旧壳全文无原件）：条目仍以全文入库
            return None, text
        try:
            if has_pdf_attachment(url):
                papers = DiscoveryPapers(self.workspace)
                paper = papers.read_download(candidate_id)
                if not paper.item_id:
                    papers.keep(paper, text, topics=topics, extraction=source.extraction,
                                on_imported=lambda db, item: self.reading_sources.link_item(db, item, source))
                with self.workspace.connection() as db:
                    row = db.execute("SELECT item_id FROM paper_downloads WHERE candidate_id=? AND source_hash=?",
                                     (candidate_id, source.source_hash)).fetchone()
                if row is None or not row["item_id"]:
                    return None, text
                with self.workspace.connection() as db:
                    return json.loads(WorkspaceStore._item(db, row["item_id"])["metadata"]), text
            verbatim = [quote for quote in [*key_points, raw_excerpt] if quote and quote in text]
            excerpt = verbatim[0] if verbatim else text.strip().split("\n", 1)[0]
            item = self.workspace.import_anchored_item(
                filename=filename.rsplit(".", 1)[0] + ".html", title=title, domain=domain,
                data=self.workspace.read_object(source.source_hash), text=text, excerpt=excerpt,
                origin_url=url, anchor_confidence="exact" if verbatim else "fuzzy",
                topics=topics, media_type="text/html",
            )
            with self.workspace.connection(write=True) as db:
                self.reading_sources.link_item(db, item, source)
            return item, text
        except WorkspaceError:
            return None, text  # 原件入库失败退回全文快照，不丢全文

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
        candidate_id: str = "",
        require_original: bool = True,
        domain_hint: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        # domain_hint：用户在选专题弹窗切了领域时，新建专题按它绑定；缺省沿用来源领域。
        domain = (domain_hint or "").strip() or domain
        item, fetched_text = self._keep_original(
            candidate_id=candidate_id, url=url, filename=filename, title=title, domain=domain,
            raw_excerpt=raw_excerpt, key_points=key_points, topics=topics,
            require_original=require_original,
        )
        if item is not None and item["media_type"] == "application/pdf":
            return item, None  # PDF 原件沿用论文收藏语义：入库不自动发布知识页
        if item is None:
            snapshot_parts = [
                f"# {title}",
                f"来源：{url or '公开信号聚合'}",
                "",
                "## 核心增量",
                summary,
            ]
            if fetched_text and fetched_text not in raw_excerpt:
                snapshot_parts.extend(["", "## 公开正文全文", fetched_text])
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
        self, item_id: str, *, cluster_id: str | None, topics: list[str] | None, domain_hint: str = "",
    ) -> dict[str, Any]:
        if topics is not None:
            self.workspace.update_item_topics(item_id, topics=topics, domain=domain_hint)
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
        require_original: bool = True, domain_hint: str = "",
    ) -> dict[str, Any]:
        """一键 L2 沉淀：定位精确摘录行号并发布为 ai_anchored 知识页；桌面端不联网（原件须已取回），IM 端自动取件。"""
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
            return self._kept_l2_result(row["kept_item_id"], cluster_id=cluster_id, topics=topics, domain_hint=domain_hint)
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
            candidate_id=primary["id"] if primary else "",
            require_original=require_original,
            domain_hint=domain_hint,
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
        domain_hint: str = "",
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
                   WHERE json_extract(r.metadata,'$.filename') LIKE ? LIMIT 1""",
                (filename.rsplit(".", 1)[0] + ".%",),  # 同一条目可能以 .txt 摘要或 .html 原件入库
            ).fetchone()
            existing_item_id = existing_item_row["id"] if existing_item_row else None
            if article_only and not existing_item_id:
                existing_item_id = self.workspace.anchored_items_by_url(db, [row["url"]]).get(row["url"])

        if cluster_row:
            return self.keep_signal(cluster_row["cluster_id"], request_id=request_id, topics=topics, domain_hint=domain_hint)
        if existing_item_id:
            return self._kept_l2_result(existing_item_id, cluster_id=None, topics=topics, domain_hint=domain_hint)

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
            domain_hint=domain_hint,
            topics=topics,
            candidate_id=candidate_id,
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
            "reading_candidate_id": row["id"],
            "reading_material_revision": row["material_revision"],
        }

    def promote_candidate_to_signal(
        self, candidate_id: str, *, kept_item_id: str | None = None,
        reason: str = "用户已正评或收录智库，自动纳入精选信号",
    ) -> str | None:
        """用户正评或收录智库后，立即置为 selected 并写入精选信号池。"""
        now = _now()
        with self.workspace.connection(write=True) as db:
            row = db.execute(
                f"""SELECT c.*,s.domain,f.brief_json,f.model_uid,f.score_json,{BRIEF_READY_SQL} AS brief_ready
                    FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
                    LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE c.id=?""", (candidate_id,),
            ).fetchone()
            if row is None:
                return None
            lang = read_output_language(db)["language"]
            brief_dict = json.loads(row["brief_json"]) if row["brief_ready"] and row["brief_json"] else asdict(
                _source_brief(row["title"], row["excerpt"], lang, domain=row["domain"]) or IntelligenceBrief(
                    row["title"], row["excerpt"] or row["title"], "source",
                    topic=row["domain"], language=lang, why_you=reason[:60],
                    cluster_key=_fallback_cluster_key(row["title"], row["domain"]),
                )
            )
            cluster_key = str(brief_dict.get("cluster_key") or _fallback_cluster_key(row["title"], row["domain"]))[:64]
            if is_placeholder_title(str(row["title"] or "")):
                cluster_key = f"mobile-{candidate_id}"[:64]  # 标题仍为链接占位：无语义可聚簇，独立成簇防同公众号链接同日撞键误合并
            db.execute(
                """INSERT INTO discovery_screenings
                   (candidate_id,decision,reason,model_uid,screened_at,material_revision,brief_json,score_json,cluster_key,taste_revision)
                   VALUES (?,'selected',?,?,?,?,?,?,?,?)
                   ON CONFLICT(candidate_id) DO UPDATE SET
                       decision='selected',reason=excluded.reason,screened_at=excluded.screened_at,material_revision=excluded.material_revision,
                       brief_json=COALESCE(NULLIF(discovery_screenings.brief_json,''),excluded.brief_json),cluster_key=COALESCE(discovery_screenings.cluster_key,excluded.cluster_key)""",
                (candidate_id, reason, row["model_uid"] or "", now, row["material_revision"],
                 _json(brief_dict), row["score_json"], cluster_key, self.taste.current(connection=db)["revision"]),
            )
            hit = db.execute(
                "SELECT sc.id FROM signal_cluster_members m JOIN signal_clusters sc ON sc.id=m.cluster_id WHERE m.candidate_id=? ORDER BY sc.day DESC LIMIT 1",
                (candidate_id,),
            ).fetchone()
            if hit:
                db.execute("UPDATE signal_clusters SET dismissed=0,kept_item_id=COALESCE(?,kept_item_id),updated_at=? WHERE id=?",
                           (kept_item_id, now, hit["id"]))
                return str(hit["id"])
            zone_name = (self.discovery._policy()["value"].get("timezone") if getattr(self, "discovery", None) else None) or "Asia/Shanghai"
            try:
                dt = datetime.fromisoformat(row["seen_at"])
                cand_day = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo(zone_name)).date().isoformat()
            except (TypeError, ValueError):
                cand_day = self._local_day()
            db.execute(
                """INSERT INTO signal_clusters(id,cluster_key,day,domain,title,summary,signal_type,why_you,score,tier,kept_item_id,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,6.8,'T1',?,?,?)
                   ON CONFLICT(day,cluster_key) DO UPDATE SET
                       dismissed=0,kept_item_id=COALESCE(excluded.kept_item_id,signal_clusters.kept_item_id),updated_at=excluded.updated_at""",
                (_id(), cluster_key, cand_day, row["domain"], str(brief_dict.get("title") or row["title"]).strip() or row["title"],
                 str(brief_dict.get("summary") or row["excerpt"] or row["title"]).strip(),
                 str(brief_dict.get("signal_type") or "trend"), str(brief_dict.get("why_you") or reason).strip(),
                 kept_item_id, now, now),
            )
            cluster_id = str(db.execute("SELECT id FROM signal_clusters WHERE day=? AND cluster_key=?", (cand_day, cluster_key)).fetchone()["id"])
            has_primary = bool(db.execute("SELECT 1 FROM signal_cluster_members WHERE cluster_id=? AND is_primary=1", (cluster_id,)).fetchone())
            db.execute("INSERT OR IGNORE INTO signal_cluster_members(cluster_id,candidate_id,is_primary) VALUES (?,?,?)",
                       (cluster_id, candidate_id, 0 if has_primary else 1))
        return cluster_id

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
        page_id = (page or {}).get("id")
        # 聚簇可能更换主条目，起草引用的仍是已锚定的材料。
        citation_source = ("knowledge_page", page_id) if page_id else ("item", item["id"])
        with self.workspace.connection(write=True) as db:
            self.usage.record_event(
                target_type="signal_cluster",
                target_id=cluster_id,
                release_id=row["day"] if row else _now()[:10],
                action="cited_in_output",
                context_ref=out["output"]["id"],
                citation_source=citation_source,
                on_learning_event=self.taste.apply_usage_event,
                connection=db,
            )
            if page_id:
                self.usage.record_event(
                    target_type="knowledge_page",
                    target_id=page_id,
                    release_id=page["revision_id"],
                    action="cited_in_output",
                    context_ref=out["output"]["id"],
                    connection=db,
                )
        return {
            "output": out["output"],
            "item": item,
            "knowledge_page": page,
        }

    def record_citation(
        self, *, target_type: str, target_id: str, output_id: str
    ) -> dict[str, Any]:
        """记录工坊引用，并把有效的公开文章引用用于画像学习。"""
        if target_type not in ("knowledge_page", "signal_cluster", "deep_intel"):
            raise WorkspaceError("引用目标类型无效", 422)
        with self.workspace.connection(write=True) as db:
            if target_type == "knowledge_page":
                row = db.execute("SELECT revision_id FROM knowledge_pages WHERE id=?", (target_id,)).fetchone()
            elif target_type == "signal_cluster":
                row = db.execute("SELECT day FROM signal_clusters WHERE id=?", (target_id,)).fetchone()
            else:
                row = db.execute("SELECT created_at FROM deep_intel_findings WHERE id=?", (target_id,)).fetchone()
            self.usage.record_event(
                target_type=target_type,
                target_id=target_id,
                release_id=row[0] if row else target_id,
                action="cited_in_output",
                context_ref=output_id or None,
                on_learning_event=self.taste.apply_usage_event,
                connection=db,
            )
            return {"recorded": True, "taste_revision": self.taste.current(connection=db)["revision"]}
