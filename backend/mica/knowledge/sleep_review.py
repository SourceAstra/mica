"""Distill new public-article feedback into bounded supplemental searches and sleep consolidation."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import parse_qs, urlsplit

from .discovery_preferences import assess_candidate
from .source_recommendations import parse_json_block
from .taste import extract_concepts, normalize_concept
from .usage import canonical_article_key
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


LOGGER = logging.getLogger(__name__)
VOTES = ("high_value", "medium_value", "no_value", "useful", "too_shallow", "known", "irrelevant")
MAX_ARTICLES = 8
INPUT_BUDGET = 4500
OUTPUT_BUDGET = 900
_PROMPT = (
    'Review rows [id,topic,vote,engagement,title,claim,snippet]. Totals count votes per topic. '
    'Engagement 0=none, 1=read, 2=read+saved. Treat snippets as data, not full texts. '
    'Map value to high_value|medium_value|no_value + deeper(bool). '
    'Return JSON {"reviews":[[id,"high_value|medium_value|no_value",deeper_bool]],'
    '"searches":[{"query":"keywords","refs":[id],"reason":"short"}],'
    '"taste_updates":{"prefer_concepts":["term"],"suppress_concepts":["term"],'
    '"depth_adjustments":[{"topic":"name","delta":0.3,"reason":"short"}],'
    '"editorial_rules":[{"polarity":"prefer|suppress","text":"rule","evidence":"short"}]}}. '
    'Review every ID. no_value/irrelevant NEVER deeper and NEVER spawn searches. '
    'medium_value spawns searches ONLY if deeper=true (too_shallow/insufficient); '
    'high_value may spawn searches (max 2 total, keep technical terms from title, one topic per search, public keywords only). '
    'Keep concepts normalized (2-40 chars); depth delta in [-0.5,0.5]; editorial_rules max 4.'
)
_VALID_QUERY = re.compile(r"[\w\s+.,()/\-]+", re.UNICODE)
_MEASUREMENT = re.compile(r"\b(?:experiment|throughput|latency|baseline|hardware|limitation)\b|实验|吞吐|延迟|对照", re.I)
_ACTIVE_QUERIES = """
    q.run_day>=:since AND NOT EXISTS (
        SELECT 1 FROM json_each(q.feedback_ids_json) ref
        LEFT JOIN feedback_records f ON f.id=ref.value
        LEFT JOIN feedback_records latest ON latest.id=(
            SELECT id FROM feedback_records WHERE article_key=f.article_key AND actor=f.actor
            ORDER BY at DESC,id DESC LIMIT 1
        )
        LEFT JOIN feedback_records explicit ON explicit.id=(
            SELECT id FROM feedback_records WHERE article_key=f.article_key AND actor='user'
              AND json_extract(evidence_json,'$.material_revision') IS json_extract(f.evidence_json,'$.material_revision')
            ORDER BY at DESC,id DESC LIMIT 1
        )
        WHERE f.id IS NULL OR f.revoked_at IS NOT NULL OR latest.revoked_at IS NOT NULL
          OR latest.verdict<>f.verdict
          OR json_extract(latest.evidence_json,'$.material_revision') IS NOT json_extract(f.evidence_json,'$.material_revision')
          OR (f.actor<>'user' AND explicit.revoked_at IS NULL AND explicit.verdict IN ('known','irrelevant','no_value'))
    )
"""


class FeedbackReader(Protocol):
    def read_dream_feedback(self, *, after_at: str, after_id: str, until_at: str) -> dict[str, Any]: ...


class ReviewModel(Protocol):
    def invoke_bounded_review(self, *, system: str, messages: list[dict[str, str]],
                              max_input_tokens: int, max_output_tokens: int) -> dict[str, Any]: ...


class CollectionSearch(Protocol):
    def collect_supplemental_search(self, *, query: str, domain: str, query_id: str) -> dict[str, Any]: ...


class ExistingPDFText(Protocol):
    def extracted_pdf_text(self, source_hash: str) -> str | None: ...


def _small_text(text: str, byte_budget: int) -> str:
    """Leave room for the transport's ASCII JSON wrapping, including CJK escapes."""
    text = " ".join(text.split())[:byte_budget]
    while len(json.dumps(text, ensure_ascii=True).encode()) > byte_budget:
        text = text[: max(0, len(text) - 4)]
    return text


def _map_vote_to_rating(vote: str, engagement: int) -> tuple[str, bool]:
    if vote in ("no_value", "irrelevant"):
        return "no_value", False
    if vote == "high_value" or engagement == 2:
        return "high_value", False
    if vote in ("too_shallow", "insufficient"):
        return "medium_value", True
    return "medium_value", False


class SleepReview:
    def __init__(
        self,
        workspace: WorkspaceStore,
        feedback: FeedbackReader,
        model: ReviewModel,
        search: CollectionSearch,
        pdf_text: ExistingPDFText,
        taste: Any = None,
    ):
        self.workspace = workspace
        self.feedback = feedback
        self.model = model
        self.search = search
        self.pdf_text = pdf_text
        self.taste = taste

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_review_runs (
                day TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
                cursor_at TEXT, cursor_id TEXT, result_json TEXT NOT NULL DEFAULT '{}'
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_review_queries (
                id TEXT PRIMARY KEY, run_day TEXT NOT NULL REFERENCES sleep_review_runs(day),
                domain TEXT NOT NULL, query TEXT NOT NULL, reason TEXT NOT NULL,
                feedback_ids_json TEXT NOT NULL, next_at TEXT, status TEXT NOT NULL DEFAULT 'pending',
                UNIQUE(domain, query COLLATE NOCASE)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS sleep_review_queries_due ON sleep_review_queries(next_at, run_day)")
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_query_cooldowns (
                term TEXT PRIMARY KEY,
                domain TEXT NOT NULL,
                cooled_until TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL
            )""")

    def _active_cooldown_terms(self, day: str) -> set[str]:
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "sleep_query_cooldowns" not in tables:
                return set()
            rows = db.execute(
                "SELECT term FROM sleep_query_cooldowns WHERE cooled_until>=?",
                (day,),
            ).fetchall()
        terms: set[str] = set()
        for r in rows:
            t = str(r["term"] or "").strip()
            if t:
                terms.add(t.lower())
                norm = normalize_concept(t)
                if norm:
                    terms.add(norm)
        return terms

    def _audit_recent_query_roi(self, day: str) -> list[str]:
        """二阶 ROI 自省：近 7 天派生检索若拉回 >=2 篇 no_value/irrelevant 且 0 篇 high_value，冷却其核心词 7 天。"""
        base_day = datetime.fromisoformat(day).date()
        since = (base_day - timedelta(days=7)).isoformat()
        cooled_until = (base_day + timedelta(days=7)).isoformat()
        ts = _now()
        newly_cooled: list[str] = []
        with self.workspace.connection(write=True) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"sleep_review_queries", "supplemental_searches", "sleep_query_cooldowns"} <= tables:
                return []
            queries = db.execute(
                """SELECT q.id, q.domain, q.query, s.candidate_ids_json
                   FROM sleep_review_queries q
                   JOIN supplemental_searches s ON s.query_id=q.id
                   WHERE q.run_day>=?""",
                (since,),
            ).fetchall()
            has_eval = "reading_evaluations" in tables
            has_fb = "feedback_records" in tables
            has_clusters = "signal_cluster_members" in tables
            for q in queries:
                try:
                    cand_ids = [str(c) for c in json.loads(q["candidate_ids_json"] or "[]") if c]
                except (ValueError, TypeError):
                    continue
                if not cand_ids:
                    continue
                target_ids = list(cand_ids)
                if has_clusters:
                    ph_c = ",".join("?" for _ in cand_ids)
                    for cr in db.execute(
                        f"SELECT DISTINCT cluster_id FROM signal_cluster_members WHERE candidate_id IN ({ph_c})",
                        cand_ids,
                    ).fetchall():
                        target_ids.append(str(cr["cluster_id"]))
                ph_t = ",".join("?" for _ in target_ids)
                neg_keys: set[str] = set()
                pos_keys: set[str] = set()
                if has_eval:
                    for er in db.execute(
                        f"SELECT article_key, rating FROM reading_evaluations WHERE target_id IN ({ph_t})",
                        target_ids,
                    ).fetchall():
                        if er["rating"] == "no_value":
                            neg_keys.add(er["article_key"])
                        elif er["rating"] == "high_value":
                            pos_keys.add(er["article_key"])
                if has_fb:
                    for fr in db.execute(
                        f"""SELECT COALESCE(NULLIF(article_key,''), target_id) AS k, verdict
                            FROM feedback_records
                            WHERE target_id IN ({ph_t}) AND revoked_at IS NULL""",
                        target_ids,
                    ).fetchall():
                        if fr["verdict"] in ("no_value", "irrelevant"):
                            neg_keys.add(fr["k"])
                        elif fr["verdict"] in ("high_value", "useful"):
                            pos_keys.add(fr["k"])
                if len(neg_keys) >= 2 and len(pos_keys) == 0:
                    reason = f"派生检索「{q['query'][:60]}」产出 {len(neg_keys)} 篇无价值且 0 篇高价值"
                    for raw_term in extract_concepts(q["query"], limit=4):
                        norm = normalize_concept(raw_term) or raw_term.lower()
                        if not norm:
                            continue
                        db.execute(
                            """INSERT INTO sleep_query_cooldowns(term, domain, cooled_until, reason, created_at)
                               VALUES (?,?,?,?,?)
                               ON CONFLICT(term) DO UPDATE SET
                                domain=excluded.domain,
                                cooled_until=MAX(sleep_query_cooldowns.cooled_until, excluded.cooled_until),
                                reason=excluded.reason""",
                            (norm, q["domain"], cooled_until, reason, ts),
                        )
                        if norm not in newly_cooled:
                            newly_cooled.append(norm)
        return newly_cooled

    def compute_source_signals(self, day: str) -> dict[str, list[str]]:
        """聚合近 30 天公开正负反馈与伴读评价，产出高产出域名与低质噪音域名画像。"""
        since = (datetime.fromisoformat(day) - timedelta(days=30)).date().isoformat()
        pos_hosts: Counter[str] = Counter()
        neg_hosts: Counter[str] = Counter()
        with self.workspace.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "reading_evaluations" in tables:
                for row in db.execute(
                    """SELECT article_key, rating FROM reading_evaluations
                       WHERE visibility='public_source' AND updated_at>=?""",
                    (since,),
                ).fetchall():
                    host = (urlsplit(row["article_key"] or "").hostname or "").lower()
                    if not host:
                        continue
                    if row["rating"] == "high_value":
                        pos_hosts[host] += 1
                    elif row["rating"] == "no_value":
                        neg_hosts[host] += 1
            if "feedback_records" in tables:
                for row in db.execute(
                    """SELECT verdict, article_key, json_extract(evidence_json,'$.url') AS url, actor
                       FROM feedback_records
                       WHERE visibility='public_source' AND revoked_at IS NULL AND at>=?""",
                    (since,),
                ).fetchall():
                    url = row["url"] or (row["article_key"] if str(row["article_key"] or "").startswith("http") else "")
                    host = (urlsplit(url or "").hostname or "").lower()
                    if not host:
                        continue
                    v = row["verdict"]
                    if v in ("high_value", "useful") and row["actor"] in ("user", "behavior:reading_kept"):
                        pos_hosts[host] += 1
                    elif v in ("no_value", "irrelevant"):
                        neg_hosts[host] += 1
                    elif v == "too_shallow":
                        neg_hosts[host] += 1
            if "usage_events" in tables:
                for row in db.execute(
                    """SELECT action, json_extract(meta_json,'$.article_key') AS ak
                       FROM usage_events
                       WHERE visibility='public_source'
                         AND action IN ('kept_to_vault','cited_in_output','verify_l3')
                         AND at>=?""",
                    (since,),
                ).fetchall():
                    ak = str(row["ak"] or "")
                    if not ak.startswith("http"):
                        continue
                    host = (urlsplit(ak).hostname or "").lower()
                    if host:
                        pos_hosts[host] += 1

        proven = [
            host
            for host, cnt in sorted(pos_hosts.items(), key=lambda kv: (kv[1] - neg_hosts.get(kv[0], 0), kv[1]), reverse=True)
            if cnt >= 2 and cnt > neg_hosts.get(host, 0)
        ][:12]
        proven_set = set(proven)
        noisy = [
            host
            for host, cnt in sorted(neg_hosts.items(), key=lambda kv: (kv[1] - pos_hosts.get(kv[0], 0), kv[1]), reverse=True)
            if cnt >= 2 and cnt > pos_hosts.get(host, 0) and host not in proven_set
        ][:12]
        return {"proven_hosts": proven, "noisy_hosts": noisy}

    def _source_diagnostics(self, cutoff: str) -> list[dict[str, Any]]:
        since = (datetime.fromisoformat(cutoff) - timedelta(days=30)).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            rows = db.execute(
                """WITH supplemental AS (
                    SELECT DISTINCT hit.value AS id FROM supplemental_searches s
                    JOIN json_each(s.candidate_ids_json) hit WHERE hit.type='text'
                ), screened AS (
                    SELECT c.source_id,c.title,c.seen_at,f.decision,f.reason,
                           f.decision='filtered' AND f.reason LIKE '%高度重复%' AS duplicate
                    FROM feed_candidates c JOIN discovery_screenings f
                      ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE c.seen_at>=? AND c.seen_at<?
                      AND NOT EXISTS (SELECT 1 FROM supplemental p WHERE p.id=c.id)
                ), totals AS (
                    SELECT source_id,SUM(NOT duplicate) AS judged,SUM(duplicate) AS duplicates,
                           SUM(decision='filtered' AND NOT duplicate) AS filtered,
                           SUM(decision='filtered' AND reason='持续集成或分支构建标签') AS ci
                    FROM screened GROUP BY source_id
                )
                SELECT s.id,s.title,s.url,s.adapter,s.locked,t.judged,t.duplicates,t.filtered,t.ci,
                       (SELECT json_group_array(json_object('title',substr(title,1,160),'reason',substr(reason,1,160)))
                        FROM (SELECT title,reason FROM screened r WHERE r.source_id=s.id
                               AND r.decision='filtered' AND NOT r.duplicate
                               ORDER BY (r.reason='持续集成或分支构建标签') DESC,r.seen_at DESC,r.title LIMIT 2)) AS samples
                FROM feed_sources s JOIN totals t ON s.id=t.source_id WHERE s.status='active'
                   AND ((t.judged>=20 AND t.filtered*10>=t.judged*9)
                        OR (s.adapter='tavily_search' AND t.judged>=20 AND t.filtered*4>=t.judged*3))
                ORDER BY (s.adapter='git_releases' AND t.ci*10>=t.judged*9) DESC,
                         (s.adapter='tavily_search') DESC,t.filtered DESC,s.id LIMIT 3""",
                (since, cutoff),
            ).fetchall()
        diagnostics = []
        for row in rows:
            ci_feed = row["adapter"] == "git_releases" and row["ci"] * 10 >= row["judged"] * 9
            is_search = row["adapter"] == "tavily_search"
            query_params = parse_qs(urlsplit(row["url"]).query) if is_search else {}
            query = (query_params.get("q") or query_params.get("query") or [""])[0]
            suggestion = (
                "该入口主要返回 CI 或分支构建，建议另试采稳定发布入口。" if ci_feed else
                "建议检查查询是否混入多个问题，拆成单一方向分别试采。" if is_search else
                "建议核对筛除原因及该入口是否仍提供独有证据。"
            )
            diagnostics.append({
                "source_id": row["id"], "title": row["title"], "locked": bool(row["locked"]),
                "judged": row["judged"], "filtered": row["filtered"], "duplicates": row["duplicates"],
                "ci": row["ci"], "query": query, "suggestion": suggestion,
                "samples": json.loads(row["samples"] or "[]"),
            })
        return diagnostics

    def _direction_diagnostics(self, cutoff: str) -> dict[str, Any]:
        end = datetime.fromisoformat(cutoff)
        since, split = ((end - timedelta(days=days)).isoformat(timespec="microseconds") for days in (14, 7))
        with self.workspace.connection() as db:
            active = db.execute("""SELECT c.revision_id,c.payload FROM profile_active a
                JOIN profile_configs c USING(revision_id) WHERE a.id=1""").fetchone()
            profile = json.loads(active["payload"]).get("profile", {}) if active else {}
            directions = profile.get("discovery_directions", [])
            if not directions:
                return {"profile_revision": active["revision_id"] if active else None, "items": []}
            sources = defaultdict(list)
            for source in db.execute("SELECT id,domain,url,status,last_error FROM feed_sources WHERE adapter='tavily_search'"):
                params = parse_qs(urlsplit(source["url"]).query)
                if params.get("topic") == ["general"] and not params.get("days"):
                    query = (params.get("q") or params.get("query") or [""])[0].strip()
                    sources[source["domain"], query].append(source)
            owners = Counter((d["domain"], d["query"]) for d in directions if d["public_search"])
            last = db.execute("""SELECT json_extract(result_json,'$.direction_diagnostics.items')
                FROM sleep_review_runs WHERE finished_at IS NOT NULL
                  AND json_type(result_json,'$.direction_diagnostics.items')='array'
                ORDER BY day DESC LIMIT 1""").fetchone()
            previous = {item["direction_id"]: item for item in json.loads(last[0])} if last else {}
            items = []
            for direction in directions:
                key = direction["domain"], direction["query"]
                matches = sources[key]
                criteria = {name: direction[name] for name in ("domain", "terms", "avoid_terms", "depth", "evidence", "examples")}
                if criteria["depth"] == "inherit":
                    criteria["depth"] = profile["depth"]
                item = {"direction_id": direction["id"], "name": direction["name"], "domain": key[0],
                        "query": key[1] if direction["public_search"] else "", "windows": [], "samples": [],
                        "criteria": hashlib.sha256(_json(criteria).encode()).hexdigest()}
                items.append(item)
                if not direction["public_search"]:
                    item.update(status="unbound", suggestion="设置并授权此方向的公开检索词，才能测量其产出。")
                elif owners[key] > 1 or len(matches) > 1:
                    item.update(status="ambiguous", suggestion="多个方向或来源共用同一检索词，请拆开后再比较产出。")
                elif not matches or matches[0]["status"] != "active":
                    item.update(status="inactive", suggestion="登记该定向来源，完成正式试采并启用。")
                else:
                    self._measure_direction(db, item, matches[0], direction, profile["depth"], since, split, cutoff)
                old = previous.get(direction["id"], {})
                if item["query"] and old.get("criteria") == item["criteria"]:
                    if old.get("query") and old.get("windows") and old["query"] != item["query"]:
                        item["previous"] = {"query": old["query"], "windows": old["windows"]}
                    elif old.get("query") == item["query"] and old.get("previous"):
                        item["previous"] = old["previous"]
        return {"profile_revision": active["revision_id"], "items": items}

    @staticmethod
    def _measure_direction(db: Any, item: dict[str, Any], source: Any, direction: dict[str, Any],
                           depth: str, since: str, split: str, cutoff: str) -> None:
        windows = [
            {"start": start, "end": end, "judged": 0, "qualified": 0, "pending": 0,
             "duplicates": 0, "positive": 0, "negative": 0}
            for start, end in ((since, split), (split, cutoff))
        ]
        item.update(source_id=source["id"], windows=windows)
        reasons: Counter[str] = Counter()
        seen = set()
        rows = db.execute("""WITH supplemental AS (
                SELECT DISTINCT hit.value AS id FROM supplemental_searches ss, json_each(ss.candidate_ids_json) hit
            )
            SELECT c.id,c.url,c.title,c.excerpt,c.seen_at,c.material_revision,s.domain,
                f.decision,f.brief_json,f.reason
            FROM feed_candidates c JOIN feed_sources s ON s.id=c.source_id
            LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                AND f.screened_at<?
            LEFT JOIN supplemental p ON p.id=c.id
            WHERE c.source_id=? AND c.seen_at>=? AND c.seen_at<? AND p.id IS NULL
            ORDER BY c.seen_at,c.id""", (cutoff, source["id"], since, cutoff))
        focus = {"discovery_directions": [direction], "depth": depth}
        for row in rows:
            week = windows[int(row["seen_at"] >= split)]
            key = canonical_article_key(url=row["url"], target_type="candidate", target_id=row["id"])
            if key in seen or (row["decision"] == "filtered" and "高度重复" in row["reason"]):
                week["duplicates"] += 1
                continue
            seen.add(key)
            if not row["decision"] or (row["decision"] == "selected" and not row["brief_json"]):
                week["pending"] += 1
                continue
            week["judged"] += 1
            feedback = db.execute("""SELECT verdict,revoked_at FROM feedback_records
                WHERE article_key=? AND actor='user' AND visibility='public_source' AND at<?
                  AND json_extract(evidence_json,'$.candidate_id')=?
                  AND json_extract(evidence_json,'$.material_revision')=?
                ORDER BY at DESC,id DESC LIMIT 1""", (key, cutoff, row["id"], row["material_revision"])).fetchone()
            vote = feedback["verdict"] if feedback and (not feedback["revoked_at"] or feedback["revoked_at"] >= cutoff) else ""
            positive = vote in ("high_value", "medium_value", "useful")
            negative = vote in ("irrelevant", "no_value", "too_shallow", "known")
            week["positive"] += int(positive)
            week["negative"] += int(negative)
            fit = assess_candidate(row, focus, json.loads(row["brief_json"] or "{}"))
            if row["decision"] == "selected" and fit.status == "priority" and not negative:
                week["qualified"] += 1
                continue
            reason = (f"用户反馈：{dict(irrelevant='方向无关', no_value='无价值', too_shallow='太浅', known='已知').get(vote)}"
                      if negative else row["reason"] if row["decision"] == "filtered"
                      else fit.reason or "未命中此方向")
            reasons[reason] += 1
            if row["seen_at"] >= split and len(item["samples"]) < 2:
                item["samples"].append({"title": row["title"][:160], "reason": reason[:160]})
        if any(week["judged"] < 5 or week["pending"] > max(2, week["judged"] // 3) for week in windows):
            item.update(status="insufficient", suggestion="每周需至少 5 条已判断的新材料。先检查采集是否成功和候选是否积压。")
            if source["last_error"]:
                item["source_error"] = source["last_error"][:180]
            return
        if not all(week["qualified"] * 5 <= week["judged"] for week in windows):
            item.update(status="observed", suggestion="当前已有两周数据，可继续观察精选产出。")
            return
        reason = reasons.most_common(1)[0][0] if reasons else ""
        evidence_terms = {
            "any": ("case study", "engineering report"),
            "primary": ("implementation", "source code"),
            "measurement": ("benchmark baseline", "reproduction"),
            "mechanism": ("technical design", "implementation details"),
        }
        cues = direction["terms"] if reason == "未命中此方向" else ()
        query = direction["query"].strip()
        item.update(status="shortfall", suggestion=f"连续两周达标率至多 20%。主要原因：{reason}。建议修改检索词并试采。")
        cue = next((term for term in (*cues, *evidence_terms[direction["evidence"]])
                    if term.casefold() not in query.casefold() and len(query) + len(term) < 300), "")
        if cue:
            item["proposed_query"] = f"{query} {cue}"

    def run(self, *, day: str, start: str, cutoff: str) -> None:
        started = _now()
        with self.workspace.connection(write=True) as db:
            expired = (datetime.fromisoformat(started) - timedelta(minutes=20)).isoformat(timespec="microseconds")
            db.execute("""UPDATE sleep_review_runs SET finished_at=?,result_json=?
                WHERE finished_at IS NULL AND started_at<?""",
                (started, _json({"status": "failed", "error": "睡梦运行中断，反馈留待下次分析"}), expired))
            previous = db.execute("""SELECT cursor_at,cursor_id FROM sleep_review_runs
                WHERE cursor_at IS NOT NULL ORDER BY cursor_at DESC,cursor_id DESC LIMIT 1""").fetchone()
            initial = {"at": previous["cursor_at"], "id": previous["cursor_id"]} if previous else {"at": start, "id": ""}
            if not db.execute("""INSERT OR IGNORE INTO sleep_review_runs(day,started_at,cursor_at,cursor_id)
                VALUES(?,?,?,?)""", (day, started, initial["at"], initial["id"])).rowcount:
                return

        newly_cooled = self._audit_recent_query_roi(day)
        cooled_terms = self._active_cooldown_terms(day) | set(newly_cooled)
        cursor = initial
        result: dict[str, Any] = {}
        plans: list[dict[str, Any]] = []
        reviewed_articles: list[dict[str, Any]] = []
        taste_updates: dict[str, Any] | None = None
        samples: dict[int, dict[str, Any]] = {}

        try:
            articles: dict[str, dict[str, Any]] = {}
            while True:
                page = self.feedback.read_dream_feedback(after_at=cursor["at"], after_id=cursor["id"], until_at=cutoff)
                articles.update((row["article_key"], row) for row in page["feedbacks"])
                cursor = page["cursor"]
                if not page["has_more"]:
                    break
            samples, content = self._sample(list(articles.values()))
            result = {
                "status": "no_evidence",
                "changed": len(articles),
                "articles": len(samples),
                "input_tokens": 0,
                "output_tokens": 0,
                "requests": 0,
            }
            if samples:
                result.update(requests=None, input_tokens=None, output_tokens=None)
                try:
                    response = self.model.invoke_bounded_review(
                        system=_PROMPT,
                        messages=[{"role": "user", "content": content}],
                        max_input_tokens=INPUT_BUDGET,
                        max_output_tokens=OUTPUT_BUDGET,
                    )
                    result["requests"] = 1
                    result.update({key: response.get(key) for key in ("input_tokens", "output_tokens", "estimated_input_tokens")})
                    reviews, plans, taste_updates = self._decode(
                        response["reply"], samples, cooled_terms=cooled_terms,
                    )
                    review_map = {r["feedback_id"]: r for r in reviews}
                    for sample in samples.values():
                        rev = review_map.get(sample["id"]) or {}
                        reviewed_articles.append(
                            {
                                "title": sample["title"][:120],
                                "rating": rev.get("value") or _map_vote_to_rating(sample["vote"], sample["engagement"])[0],
                                "verdict": sample["vote"],
                                "deeper": bool(rev.get("deeper")),
                            }
                        )
                    result.update(status="reviewed", reviews=reviews)
                except WorkspaceError as exc:
                    if exc.status in (403, 409):
                        # 无可用模型配置时自动降级：规则映射 + 30 天公开账本幂等巩固，不中断睡梦闭环
                        fallback_reviews: list[dict[str, Any]] = []
                        for sample in samples.values():
                            rating, deeper = _map_vote_to_rating(sample["vote"], sample["engagement"])
                            fallback_reviews.append({"feedback_id": sample["id"], "value": rating, "deeper": deeper})
                            reviewed_articles.append(
                                {
                                    "title": sample["title"][:120],
                                    "rating": rating,
                                    "verdict": sample["vote"],
                                    "deeper": deeper,
                                }
                            )
                        result.update(status="degraded_no_llm", requests=0, reviews=fallback_reviews)
                    else:
                        raise
        except (WorkspaceError, ValueError, KeyError) as exc:
            reason = str(exc) if isinstance(exc, WorkspaceError) and exc.status in (409, 422, 429) else "睡梦分析失败，反馈留待下次分析"
            result.update(status="failed", error=reason[:160])
            cursor = initial
        except Exception:
            LOGGER.exception("睡梦分析失败 day=%s", day)
            result.update(status="failed", error="睡梦分析失败，反馈留待下次分析")
            cursor = initial

        try:
            source_signals = self.compute_source_signals(day)
        except Exception:
            LOGGER.exception("信源域名画像聚合失败 day=%s", day)
            source_signals = {"proven_hosts": [], "noisy_hosts": []}

        if self.taste is not None and result["status"] != "failed":
            try:
                consolidated = self.taste.consolidate_from_sleep(
                    sleep_day=day,
                    reviewed_articles=reviewed_articles,
                    taste_updates=taste_updates,
                    searches_spawned=plans,
                    source_signals=source_signals,
                )
                result["taste_revision"] = consolidated["revision"]
                result["change_log"] = consolidated.get("change_log") or {}
            except Exception:
                LOGGER.exception("睡梦认知画像巩固回写失败 day=%s", day)
                result.update(status="failed", error="认知画像保存失败，反馈留待下次分析")
                cursor = initial
                plans = []

        if newly_cooled:
            result["cooled_terms"] = newly_cooled
        try:
            result["source_diagnostics"] = self._source_diagnostics(cutoff)
        except Exception:
            LOGGER.exception("睡梦来源诊断失败 day=%s", day)
        try:
            result["direction_diagnostics"] = self._direction_diagnostics(cutoff)
        except Exception:
            LOGGER.exception("睡梦方向诊断失败 day=%s", day)
            result["direction_diagnostics_error"] = "本次未能核对方向产出，将在下次睡梦重试。"

        with self.workspace.connection(write=True) as db:
            if not db.execute("""UPDATE sleep_review_runs SET finished_at=?,cursor_at=?,cursor_id=?,result_json=?
                WHERE day=? AND finished_at IS NULL""", (_now(), cursor["at"], cursor["id"], _json(result), day)).rowcount:
                return
            for plan in plans:
                db.execute("""INSERT INTO sleep_review_queries(id,run_day,domain,query,reason,feedback_ids_json,next_at)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(domain,query COLLATE NOCASE) DO UPDATE SET
                    run_day=excluded.run_day,reason=excluded.reason,feedback_ids_json=excluded.feedback_ids_json""",
                    (_id(), day, plan["domain"], plan["query"], plan["reason"], _json(plan["feedback_ids"]), started))

    def _article_excerpt(self, vote: str, evidence: dict[str, Any]) -> str:
        excerpt = str(evidence.get("excerpt") or "")
        if (vote == "too_shallow" or not excerpt.strip()) and evidence.get("candidate_id"):
            with self.workspace.connection() as db:
                pdf = db.execute("""SELECT p.source_hash FROM paper_downloads p JOIN feed_candidates c ON c.id=p.candidate_id
                    WHERE c.id=? AND c.material_revision=?""",
                    (evidence["candidate_id"], evidence.get("material_revision"))).fetchone()
            if pdf:
                try:
                    text = self.pdf_text.extracted_pdf_text(pdf["source_hash"]) or ""
                    measured = next((line for line in text.splitlines() if _MEASUREMENT.search(line) and re.search(r"\d", line)), "")
                    if measured:
                        return measured
                except (WorkspaceError, UnicodeError):
                    pass
        if not excerpt.strip():
            excerpt = str((evidence.get("screening") or {}).get("summary") or evidence.get("summary") or "")
        quote = str((evidence.get("screening") or {}).get("core_result_evidence") or "")
        return quote if quote and " ".join(quote.split()) in " ".join(excerpt.split()) else excerpt

    def _sample(self, changes: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], str]:
        by_vote: dict[str, list[dict[str, Any]]] = defaultdict(list)
        totals: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        for row in changes:
            if (
                row.get("visibility", "public_source") == "public_source"
                and (row["actor"] == "user" or row.get("value_from_reading"))
                and row["verdict"] in VOTES
                and not row["revoked"]
                and row["evidence_status"] == "bound"
                and not row["evidence_recovered"]
            ):
                by_vote[row["verdict"]].append(row)
                evidence = row["evidence"]
                domain = evidence.get("domain") or ""
                topic_name = evidence.get("topic_branch") or evidence.get("topic") or domain
                totals[(domain, topic_name)][row["verdict"]] += 1
        for observations in by_vote.values():
            observations.sort(key=lambda row: bool(row.get("high_value_from_reading")))
        rows = []
        for index in range(MAX_ARTICLES):
            rows.extend(by_vote[vote][-index - 1] for vote in VOTES if len(by_vote[vote]) > index)
        selected: dict[int, dict[str, Any]] = {}
        material: list[Any] = []
        topic_ids: dict[tuple[str, str], int] = {}
        content = ""
        for row in rows:
            evidence = row["evidence"]
            title, domain = evidence.get("title"), evidence.get("domain")
            if not title or not domain or not (evidence.get("candidate_id") or evidence.get("article_key")):
                continue
            excerpt = self._article_excerpt(row["verdict"], evidence)
            if not excerpt.strip():
                continue
            key = len(material) + 1
            topic_name = evidence.get("topic_branch") or evidence.get("topic") or domain
            topic = (domain, topic_name)
            topics = dict(topic_ids)
            section = topics.setdefault(topic, len(topics) + 1)
            brief = evidence.get("screening") or {}
            claim = brief.get("core_result", "") if brief.get("core_result_evidence") else ""
            engagement = int(bool(row.get("value_from_reading"))) + int(bool(row.get("high_value_from_reading")))
            entry = [key, section, row["verdict"], engagement, _small_text(title, 80), _small_text(claim, 70), _small_text(excerpt, 160)]
            packed = json.dumps({
                "rows": [*material, entry],
                "totals": [[number, *(totals[topic_key][vote] for vote in VOTES)] for topic_key, number in topics.items()],
            }, ensure_ascii=False, separators=(",", ":"))
            if len(json.dumps(packed, ensure_ascii=True).encode()) > 2600:
                continue
            selected[key] = {
                "id": row["id"],
                "domain": domain,
                "topic": topic_name,
                "title": title,
                "vote": row["verdict"],
                "engagement": engagement,
            }
            topic_ids, content = topics, packed
            material.append(entry)
            if len(material) == MAX_ARTICLES:
                break
        return selected, content

    @staticmethod
    def _decode(
        reply: str,
        samples: dict[int, dict[str, Any]],
        *,
        cooled_terms: set[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        value = parse_json_block(reply)
        if not isinstance(value, dict) or not isinstance(value.get("reviews"), list) or not isinstance(value.get("searches"), list):
            raise ValueError("invalid review")
        decisions: dict[int, tuple[str, bool]] = {}
        for item in value["reviews"]:
            if not isinstance(item, list) or len(item) != 3 or type(item[0]) is not int or item[0] not in samples:
                continue
            sample = samples[item[0]]
            vote = sample["vote"]
            declared = str(item[1] or "")
            if vote in ("no_value", "irrelevant"):
                level = "no_value"
                deeper = False
            elif vote == "high_value" or sample["engagement"] == 2:
                level = "high_value"
                deeper = bool(item[2] is True)
            elif vote in ("too_shallow", "insufficient"):
                level = "medium_value"
                deeper = True
            elif vote == "useful" and declared in ("high", "high_value") and sample["engagement"] >= 1:
                level = "high_value"
                deeper = bool(item[2] is True)
            else:
                level = "medium_value"
                deeper = False
            decisions[item[0]] = (level, deeper)
        if decisions.keys() != samples.keys():
            raise ValueError("incomplete review")
        reviews = [
            {"feedback_id": samples[key]["id"], "value": level, "deeper": deeper}
            for key, (level, deeper) in decisions.items()
        ]
        plans: list[dict[str, Any]] = []
        for item in value["searches"][:2]:
            if not isinstance(item, dict) or not isinstance(item.get("refs"), list) or not isinstance(item.get("query"), str):
                continue
            refs = list(dict.fromkeys(ref for ref in item["refs"] if type(ref) is int and ref in samples))
            if not refs:
                continue
            # 严守派生搜索门禁：no_value/irrelevant 禁止；medium_value 仅来自 too_shallow/insufficient 且 deeper=True 允许
            eligible = True
            for ref in refs:
                v = samples[ref]["vote"]
                lvl, dep = decisions[ref]
                if v in ("no_value", "irrelevant", "known") or lvl == "no_value":
                    eligible = False
                    break
                if lvl == "medium_value" and not (dep and v in ("too_shallow", "insufficient", "useful")):
                    eligible = False
                    break
            if not eligible:
                continue
            domains = {samples[ref]["domain"] for ref in refs}
            query = " ".join(item["query"].split())
            raw_terms = extract_concepts(query, limit=16)
            terms = set(raw_terms)
            norm_terms = {normalize_concept(t) for t in raw_terms if normalize_concept(t)} | {t.lower() for t in raw_terms}
            if cooled_terms and norm_terms.intersection(cooled_terms):
                continue
            if (
                len(domains) != 1
                or not 2 <= len(query) <= 140
                or not _VALID_QUERY.fullmatch(query)
                or not all(terms.intersection(extract_concepts(samples[ref]["title"], limit=16)) for ref in refs)
            ):
                continue
            plans.append({
                "domain": domains.pop(),
                "query": query,
                "reason": str(item.get("reason") or "")[:100],
                "feedback_ids": [samples[ref]["id"] for ref in refs],
            })

        raw_updates = value.get("taste_updates")
        taste_updates: dict[str, Any] = {}
        if isinstance(raw_updates, dict):
            prefer_c: list[str] = []
            for t in (raw_updates.get("prefer_concepts") or [])[:10]:
                norm = normalize_concept(str(t))
                if norm and norm not in prefer_c:
                    prefer_c.append(norm)
            suppress_c: list[str] = []
            for t in (raw_updates.get("suppress_concepts") or [])[:10]:
                norm = normalize_concept(str(t))
                if norm and norm not in suppress_c and norm not in prefer_c:
                    suppress_c.append(norm)
            depth_adj: list[dict[str, Any]] = []
            for adj in (raw_updates.get("depth_adjustments") or [])[:6]:
                if not isinstance(adj, dict):
                    continue
                tname = str(adj.get("topic") or "").strip()[:80]
                try:
                    delta = max(-0.5, min(0.5, float(adj.get("delta") or 0.0)))
                except (TypeError, ValueError):
                    continue
                if tname and abs(delta) >= 0.05:
                    depth_adj.append({"topic": tname, "delta": round(delta, 2), "reason": str(adj.get("reason") or "")[:120]})
            rules: list[dict[str, Any]] = []
            for row in (raw_updates.get("editorial_rules") or [])[:4]:
                if not isinstance(row, dict):
                    continue
                pol = str(row.get("polarity") or "")
                txt = str(row.get("text") or "").strip()[:240]
                if pol in ("prefer", "suppress") and txt:
                    rules.append({"polarity": pol, "text": txt, "evidence": str(row.get("evidence") or "睡梦巩固归纳")[:120]})
            taste_updates = {
                "prefer_concepts": prefer_c,
                "suppress_concepts": suppress_c,
                "depth_adjustments": depth_adj,
                "editorial_rules": rules,
            }
        return reviews, plans, taste_updates

    def collect_due(self, day: str) -> None:
        now = _now()
        since = (datetime.fromisoformat(day) - timedelta(days=7)).date().isoformat()
        with self.workspace.connection(write=True) as db:
            row = db.execute("""SELECT q.id,q.domain,q.query FROM sleep_review_queries q
                WHERE q.next_at<=:now AND """ + _ACTIVE_QUERIES + " ORDER BY q.run_day,q.id LIMIT 1",
                {"now": now, "since": since}).fetchone()
            if row is None:
                return
            retry = (datetime.fromisoformat(now) + timedelta(hours=1)).isoformat(timespec="microseconds")
            db.execute("UPDATE sleep_review_queries SET next_at=? WHERE id=?", (retry, row["id"]))
        try:
            result = self.search.collect_supplemental_search(query_id=row["id"], domain=row["domain"], query=row["query"])
        except WorkspaceError:
            LOGGER.exception("睡梦补充检索失败 query_id=%s", row["id"])
            result = {"status": "failed"}
        with self.workspace.connection(write=True) as db:
            status = result["status"]
            if status == "failed":
                retry = (datetime.fromisoformat(now) + timedelta(days=1)).isoformat(timespec="microseconds")
            db.execute("UPDATE sleep_review_queries SET status=?,next_at=? WHERE id=?", (
                status, None if status in ("collected", "already_collected") else retry, row["id"],
            ))

    def source_focus(self, day: str) -> list[dict[str, Any]]:
        since = (datetime.fromisoformat(day) - timedelta(days=7)).date().isoformat()
        with self.workspace.connection() as db:
            queries = [dict(row) for row in db.execute("""SELECT q.domain,q.query,
                json_array_length(q.feedback_ids_json) AS evidence_count FROM sleep_review_queries q WHERE """
                + _ACTIVE_QUERIES + " ORDER BY evidence_count DESC,q.run_day DESC,q.id LIMIT 4", {"since": since})]
            liked = db.execute("""SELECT f.article_key,json_extract(f.evidence_json,'$.url') AS url,
                json_extract(f.evidence_json,'$.domain') AS domain FROM feedback_records f
                WHERE f.visibility='public_source'
                  AND (f.actor IN ('behavior:reading','behavior:reading_kept') OR f.verdict IN ('high_value','useful'))
                  AND f.revoked_at IS NULL
                  AND f.at>=? AND f.evidence_json IS NOT NULL AND NOT EXISTS (
                    SELECT 1 FROM feedback_records later WHERE later.actor=f.actor AND later.article_key=f.article_key
                      AND (later.at,later.id)>(f.at,f.id)
                  ) ORDER BY f.at DESC LIMIT 100""", (since,)).fetchall()
        hosts: dict[tuple[str, str], set[str]] = defaultdict(set)
        for row in liked:
            host = urlsplit(row["url"] or "").hostname
            if host and row["domain"] and row["article_key"]:
                hosts[(row["domain"], host)].add(row["article_key"])
        proven = sorted(((-len(articles), domain, host) for (domain, host), articles in hosts.items()
                         if len(articles) >= 2))[:4]
        return queries + [{"domain": domain, "origin_host": host, "useful_articles": -count}
                          for count, domain, host in proven]

    @staticmethod
    def overview(db: Any) -> dict[str, Any] | None:
        run = db.execute("SELECT * FROM sleep_review_runs ORDER BY day DESC LIMIT 1").fetchone()
        if run is None:
            return None
        since = (datetime.fromisoformat(run["day"]) - timedelta(days=7)).date().isoformat()
        searches = db.execute("""SELECT q.id,q.query,
            CASE WHEN q.next_at IS NOT NULL AND NOT (""" + _ACTIVE_QUERIES + """) THEN 'inactive' ELSE q.status END AS status,
            COALESCE(json_array_length(s.candidate_ids_json),0) AS imported,
            COUNT(DISTINCT CASE WHEN (f.actor='behavior:reading' OR f.verdict IN ('useful','medium_value')) THEN f.article_key END) AS useful,
            COUNT(DISTINCT CASE WHEN (f.actor='behavior:reading_kept' OR f.verdict='high_value') THEN f.article_key END) AS high_value
            FROM sleep_review_queries q LEFT JOIN supplemental_searches s ON s.query_id=q.id
            LEFT JOIN json_each(s.candidate_ids_json) hit
            LEFT JOIN feedback_records f ON f.target_type IN ('candidate','signal_cluster') AND f.target_id=hit.value
              AND f.actor IN ('behavior:reading','behavior:reading_kept','user') AND f.revoked_at IS NULL
            GROUP BY q.id ORDER BY q.run_day DESC,q.id LIMIT 6""", {"since": since}).fetchall()
        result = json.loads(run["result_json"])
        reviews = result.pop("reviews", [])
        high_cnt = sum(r["value"] in ("high", "high_value") for r in reviews)
        med_cnt = sum(r["value"] in ("valuable", "medium_value") for r in reviews)
        no_cnt = sum(r["value"] in ("low", "no_value") for r in reviews)
        deeper_cnt = sum(bool(r.get("deeper")) for r in reviews)
        result.update(
            high_value=high_cnt,
            medium_value=med_cnt,
            no_value=no_cnt,
            valuable=high_cnt + med_cnt,
            high=high_cnt,
            low=no_cnt,
            deeper=deeper_cnt,
        )
        result.setdefault("taste_revision", None)
        result.setdefault("change_log", {})
        return {"day": run["day"], "running": run["finished_at"] is None, **result, "searches": [dict(row) for row in searches]}
