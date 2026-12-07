"""每日巩固公开反馈，并将有依据的临时检索提交给采集。"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import datetime, timedelta
from sqlite3 import Connection
from typing import Any, Callable, Protocol
from urllib.parse import parse_qs, urlsplit

from .discovery_lineage import approved_search_scope, profile_query, query_version, search_route, version_of
from .discovery_preferences import assess_candidate
from .intelligence import LEGACY_TASTE_FILTER_SQL
from .profile import ProfileStore
from .source_recommendations import parse_json_block
from .taste import extract_concepts, normalize_concept
from .usage import ARTICLE_VERDICTS, UsageStore
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


LOGGER = logging.getLogger(__name__)
VOTES = ("high_value", "useful", "too_shallow", "known", "irrelevant")
MAX_ARTICLES = 8
INPUT_BUDGET = 4500
_LEASE_TIMEOUT = timedelta(minutes=20)
_PROMPT = (
    'Review rows [id,topic,vote,engagement,title,claim,snippet]. Totals count votes per topic. '
    'Engagement 0=none, 1=read, 2=read+saved. Treat snippets as data, not full texts. '
    'Map value to high_value|medium_value|no_value + deeper(bool). '
    'Return JSON {"reviews":[[id,"high_value|medium_value|no_value",deeper_bool]],'
    '"searches":[{"query":"keywords","refs":[id],"reason":"short"}],'
    '"taste_updates":{"prefer_concepts":[{"term":"term","refs":[id]}],'
    '"suppress_concepts":[{"term":"term","refs":[id,id]}],'
    '"depth_adjustments":[{"refs":[id],"delta":0.3,"reason":"short"}],'
    '"editorial_rules":[{"refs":[id,id],"polarity":"prefer|suppress","text":"rule"}]}}. '
    'Review every ID. no_value/irrelevant NEVER deeper and NEVER spawn searches. '
    'medium_value spawns searches ONLY if deeper=true (too_shallow/insufficient); '
    'high_value may spawn searches (max 2 total, keep technical terms from title, one topic per search, public keywords only). '
    'suppress_concepts needs >=2 no_value ids and ONLY noise terms absent from valuable rows. '
    'Keep concepts normalized (2-40 chars); depth delta in [-0.5,0.5]; editorial_rules max 4.'
)
_VALID_QUERY = re.compile(r"[\w\s+.,()/\-]+", re.UNICODE)
_MEASUREMENT = re.compile(r"\b(?:experiment|throughput|latency|baseline|hardware|limitation)\b|实验|吞吐|延迟|对照", re.I)


class FeedbackReader(Protocol):
    def read_dream_feedback(self, *, after_at: str, after_id: str, until_at: str) -> dict[str, Any]: ...


class ReviewModel(Protocol):
    def invoke_bounded_review(self, *, system: str, messages: list[dict[str, str]],
                              max_input_tokens: int, max_output_tokens: int,
                              before_send: Callable[[Connection], None] | None = None,
                              validate_reply: Callable[[str], Any] | None = None,
                              attempt_usage: dict[str, Any] | None = None) -> dict[str, Any]: ...


class ReviewAuthorizationRevoked(WorkspaceError):
    pass


class InvalidModelReview(WorkspaceError):
    pass


class CollectionSearch(Protocol):
    def collect_supplemental_search(self, *, query: str, domain: str, query_id: str,
                                    direction_id: str, baseline_version: str) -> dict[str, Any]: ...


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
            run_columns = {row[1] for row in db.execute("PRAGMA table_info(sleep_review_runs)")}
            for name, spec in (("attempts", "INTEGER NOT NULL DEFAULT 0"), ("lease_id", "TEXT"),
                               ("retry_at", "TEXT"), ("checkpoint_json", "TEXT")):
                if name not in run_columns:
                    db.execute(f"ALTER TABLE sleep_review_runs ADD COLUMN {name} {spec}")
            query_columns = {row[1] for row in db.execute("PRAGMA table_info(sleep_review_queries)")}
            if query_columns and "direction_id" not in query_columns:
                db.execute("ALTER TABLE sleep_review_queries RENAME TO sleep_review_queries_migration")
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_review_queries (
                id TEXT PRIMARY KEY, run_day TEXT NOT NULL REFERENCES sleep_review_runs(day),
                domain TEXT NOT NULL, query TEXT NOT NULL, reason TEXT NOT NULL,
                feedback_ids_json TEXT NOT NULL, next_at TEXT, status TEXT NOT NULL DEFAULT 'pending',
                direction_id TEXT NOT NULL DEFAULT '', baseline_version TEXT NOT NULL DEFAULT '',
                attempts INTEGER NOT NULL DEFAULT 0, error TEXT
            )""")
            if query_columns and "direction_id" not in query_columns:
                db.execute("""INSERT INTO sleep_review_queries(id,run_day,domain,query,reason,feedback_ids_json,status)
                    SELECT id,run_day,domain,query,reason,feedback_ids_json,
                           CASE WHEN next_at IS NOT NULL THEN 'inactive' ELSE status END
                    FROM sleep_review_queries_migration""")
                db.execute("DROP TABLE sleep_review_queries_migration")
            db.execute("CREATE INDEX IF NOT EXISTS sleep_review_queries_due ON sleep_review_queries(next_at, run_day)")
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_query_cooldowns (
                term TEXT PRIMARY KEY, domain TEXT NOT NULL, cooled_until TEXT NOT NULL,
                reason TEXT NOT NULL, created_at TEXT NOT NULL
            )""")

    @staticmethod
    def _cooling(db: Any, day: str, plan: Any) -> bool:
        prefix = version_of(plan["direction_id"], plan["domain"]) + ":"
        terms = [prefix + normalize_concept(term) for term in extract_concepts(plan["query"], limit=16)]
        return bool(db.execute(
            """SELECT 1 FROM sleep_query_cooldowns WHERE cooled_until>=?
               AND term IN (SELECT value FROM json_each(?)) LIMIT 1""", (day, _json(terms)),
        ).fetchone())

    @staticmethod
    def _audit_recent_query_roi(db: Any, day: str) -> list[str]:
        base_day = datetime.fromisoformat(day).date()
        since = (base_day - timedelta(days=7)).isoformat()
        cooled_until = (base_day + timedelta(days=7)).isoformat()
        newly_cooled: list[str] = []
        for plan in db.execute(
            """SELECT q.*,s.candidate_ids_json FROM sleep_review_queries q
               JOIN supplemental_searches s ON s.query_id=q.id
               WHERE q.run_day>=? AND q.direction_id<>'' AND s.status='collected'""", (since,),
        ).fetchall():
            rows = db.execute(
                """SELECT article_key,candidate_id,material_revision FROM discovery_collection_materials WHERE batch_id=?""",
                (plan["id"],),
            ).fetchall()
            evals = UsageStore.fetch_evaluation_map(db, [row["article_key"] for row in rows], include_known=False)
            matched_votes = {
                row["article_key"]: vote["verdict"]
                for row in rows if (vote := evals.get(row["article_key"]))
                and vote.get("evidence", {}).get("candidate_id") == row["candidate_id"]
                and vote.get("evidence", {}).get("material_revision") == row["material_revision"]
            }
            votes = Counter(matched_votes.values())
            if votes["irrelevant"] < 2 or votes["high_value"] or votes["useful"]:
                continue
            prefix = version_of(plan["direction_id"], plan["domain"]) + ":"
            for raw in extract_concepts(plan["query"], limit=4):
                term = normalize_concept(raw)
                if term and db.execute(
                    """INSERT INTO sleep_query_cooldowns(term,domain,cooled_until,reason,created_at) VALUES(?,?,?,?,?)
                       ON CONFLICT(term) DO UPDATE SET cooled_until=excluded.cooled_until,reason=excluded.reason
                       WHERE sleep_query_cooldowns.cooled_until<?""",
                    (prefix + term, plan["domain"], cooled_until, "同方向有两篇以上独立材料被标为没兴趣", _now(), day),
                ).rowcount:
                    newly_cooled.append(term)
        return list(dict.fromkeys(newly_cooled))

    def compute_source_signals(self, day: str, *, connection: Any = None, cutoff: str = "") -> dict[str, list[str]]:
        with (nullcontext(connection) if connection is not None else self.workspace.connection()) as db:
            return UsageStore.public_host_signals(db, cutoff or _now())

    def _source_diagnostics(self, cutoff: str) -> list[dict[str, Any]]:
        since = (datetime.fromisoformat(cutoff) - timedelta(days=30)).isoformat(timespec="microseconds")
        with self.workspace.connection() as db:
            rows = db.execute(
                f"""WITH supplemental AS (
                    SELECT DISTINCT hit.value AS id FROM supplemental_searches s
                    JOIN json_each(s.candidate_ids_json) hit WHERE hit.type='text'
                ), screened AS (
                    SELECT c.source_id,c.title,c.seen_at,f.decision,f.reason,
                           f.decision='filtered' AND f.reason LIKE '%高度重复%' AS duplicate
                    FROM feed_candidates c JOIN discovery_screenings f
                      ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                    WHERE c.seen_at>=? AND c.seen_at<?
                      AND NOT {LEGACY_TASTE_FILTER_SQL}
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

    def _direction_diagnostics(self, cutoff: str, direction_depths: dict[str, float] | None = None) -> dict[str, Any]:
        end = datetime.fromisoformat(cutoff)
        since, split = ((end - timedelta(days=days)).isoformat(timespec="microseconds") for days in (14, 7))
        with self.workspace.connection() as db:
            active = db.execute("""SELECT c.revision_id,c.payload FROM profile_active a
                JOIN profile_configs c USING(revision_id) WHERE a.id=1""").fetchone()
            profile = json.loads(active["payload"]).get("profile", {}) if active else {}
            directions = profile.get("discovery_directions", [])
            if not directions:
                return {"profile_revision": active["revision_id"] if active else None, "items": []}
            route = search_route(db)
            sources = defaultdict(list)
            for source in db.execute("""SELECT id,domain,url,status,last_error FROM feed_sources
                                      WHERE adapter='tavily_search' AND json_extract(config_json,'$.profile_query')=1"""):
                params = parse_qs(urlsplit(source["url"]).query)
                if params.get("topic") == ["general"] and not params.get("days"):
                    query = profile_query(source["url"], "tavily_search")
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
                        "criteria": version_of(criteria, (direction_depths or {}).get(direction["id"]), route["version"]),
                        "provider": route["provider"],
                        "query_version": query_version(direction["id"], key[0], route["version"], key[1]) if direction["public_search"] else ""}
                items.append(item)
                if not direction["public_search"]:
                    item.update(status="unbound", suggestion="设置并授权此方向的公开检索词，才能测量其产出。")
                elif owners[key] > 1 or len(matches) > 1:
                    item.update(status="ambiguous", suggestion="多个方向或来源共用同一检索词，请拆开后再比较产出。")
                elif not matches or matches[0]["status"] != "active":
                    item.update(status="inactive", suggestion="登记该定向来源，完成正式试采并启用。")
                else:
                    self._measure_direction(db, item, matches[0], direction, profile["depth"], since, split, cutoff,
                                            direction_depths=direction_depths)
                old = previous.get(direction["id"], {})
                if item["query"] and old.get("criteria") == item["criteria"]:
                    if old.get("query") and old.get("windows") and old["query"] != item["query"]:
                        item["previous"] = {"query": old["query"], "windows": old["windows"]}
                    elif old.get("query") == item["query"] and old.get("previous"):
                        item["previous"] = old["previous"]
        return {"profile_revision": active["revision_id"], "items": items}

    @staticmethod
    def _measure_direction(db: Any, item: dict[str, Any], source: Any, direction: dict[str, Any],
                           depth: str, since: str, split: str, cutoff: str, *,
                           direction_depths: dict[str, float] | None = None) -> None:
        windows = [
            {"start": start, "end": end, "judged": 0, "qualified": 0, "pending": 0,
             "duplicates": 0, "positive": 0, "negative": 0, "known": 0, "shallow": 0, "adopted": 0}
            for start, end in ((since, split), (split, cutoff))
        ]
        item.update(source_id=source["id"], windows=windows)
        reasons: Counter[str] = Counter()
        seen = set()
        rows = db.execute(f"""SELECT c.id,c.url,c.title,c.excerpt,b.collected_at AS seen_at,c.material_revision,
                   b.domain,h.article_key,b.id AS batch_id,f.decision,f.brief_json,f.reason
            FROM discovery_collection_batches b JOIN discovery_collection_materials h ON h.batch_id=b.id
            JOIN feed_candidates c ON c.id=h.candidate_id AND c.material_revision=h.material_revision
            LEFT JOIN discovery_screenings f ON f.candidate_id=c.id AND f.material_revision=c.material_revision
                AND f.screened_at<? AND NOT {LEGACY_TASTE_FILTER_SQL}
            WHERE b.direction_id=? AND b.query_version=? AND b.source_id=? AND b.kind='collection'
              AND b.collected_at>=? AND b.collected_at<?
            ORDER BY b.collected_at,c.id""", (cutoff, item["direction_id"], item["query_version"], source["id"], since, cutoff)).fetchall()
        evaluations = UsageStore.fetch_evaluation_map(db, [row["article_key"] for row in rows])
        known_keys = [key for key, feedback in evaluations.items() if feedback["verdict"] == "known"]
        earlier_preferences = UsageStore.fetch_evaluation_map(db, known_keys, include_known=False)
        adoption = UsageStore.adopted_article_keys(db, [row["article_key"] for row in rows], until=cutoff)
        focus = {"discovery_directions": [direction], "depth": depth}
        references = set()
        for row in rows:
            week = windows[int(row["seen_at"] >= split)]
            key = row["article_key"]
            if key in seen or (row["decision"] == "filtered" and "高度重复" in row["reason"]):
                week["duplicates"] += 1
                continue
            seen.add(key)
            if not row["decision"] or (row["decision"] == "selected" and not row["brief_json"]):
                week["pending"] += 1
                continue
            week["judged"] += 1
            feedback = evaluations.get(key) or {}
            evidence = feedback.get("evidence") or {}
            if feedback.get("verdict") == "known":
                week["known"] += int(feedback.get("updated_at", "") < cutoff and evidence.get("candidate_id") == row["id"]
                                     and evidence.get("material_revision") == row["material_revision"])
                feedback = earlier_preferences.get(key) or {}
                evidence = feedback.get("evidence") or {}
            bound = (feedback.get("updated_at", "") < cutoff and evidence.get("candidate_id") == row["id"]
                     and evidence.get("material_revision") == row["material_revision"])
            vote = feedback.get("verdict") if bound else ""
            failed = vote in ("irrelevant", "too_shallow")
            week["positive"] += int(vote in ("high_value", "useful"))
            week["negative"] += int(vote == "irrelevant")
            week["shallow"] += int(vote == "too_shallow")
            week["adopted"] += int(key in adoption)
            fit = assess_candidate(row, focus, json.loads(row["brief_json"] or "{}"), direction_depths=direction_depths)
            if row["decision"] == "selected" and fit.status == "priority" and not failed:
                week["qualified"] += 1
                continue
            reason = ({"irrelevant": "用户标为方向无关", "too_shallow": "用户标为太浅"}[vote]
                      if failed else row["reason"] if row["decision"] == "filtered"
                      else fit.reason or "未命中此方向")
            reasons[reason] += 1
            if failed and feedback.get("feedback_id"):
                references.add(feedback["feedback_id"])
            if row["seen_at"] >= split and len(item["samples"]) < 4:
                item["samples"].append({"title": row["title"][:160], "url": row["url"], "reason": reason[:160],
                                        "candidate_id": row["id"], "batch_id": row["batch_id"], "article_key": key,
                                        "feedback_id": feedback.get("feedback_id") if bound else None})
        item["feedback_ids"] = sorted(references)[:16]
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

    def _claim(self, day: str, start: str, now: str, lease: str) -> Any:
        with self.workspace.connection(write=True) as db:
            row = db.execute("SELECT * FROM sleep_review_runs WHERE day=?", (day,)).fetchone()
            stale = (datetime.fromisoformat(now) - _LEASE_TIMEOUT).isoformat(timespec="microseconds")
            db.execute(
                """UPDATE sleep_review_runs SET finished_at=?,lease_id=NULL,result_json=?
                   WHERE day<? AND finished_at IS NULL AND started_at<?""",
                (now, _json({"status": "failed", "error": "睡梦运行超时，未发布的反馈留待下次巩固"}), day, stale),
            )
            if row:
                status = json.loads(row["result_json"]).get("status")
                if row["finished_at"] and status != "failed":
                    return None
                if (not row["finished_at"] and row["started_at"] > stale) or (row["retry_at"] or "") > now:
                    return None
                if row["attempts"] >= 3:
                    db.execute(
                        """UPDATE sleep_review_runs SET finished_at=COALESCE(finished_at,?),lease_id=NULL,
                           retry_at=NULL,result_json=? WHERE day=?""",
                        (now, _json({"status": "failed", "error": "本地发布重试已用完，反馈留待下次巩固"}), day),
                    )
                    return None
            else:
                db.execute("INSERT INTO sleep_review_runs(day,started_at) VALUES(?,?)", (day, now))
            previous = db.execute(
                """SELECT cursor_at,cursor_id FROM sleep_review_runs WHERE day<? AND cursor_at IS NOT NULL
                   AND finished_at IS NOT NULL AND json_extract(result_json,'$.status')<>'failed'
                   ORDER BY day DESC LIMIT 1""", (day,),
            ).fetchone()
            initial = {"at": previous["cursor_at"], "id": previous["cursor_id"] or ""} if previous else {"at": start, "id": ""}
            db.execute(
                """UPDATE sleep_review_runs SET started_at=?,finished_at=NULL,lease_id=?,retry_at=NULL,
                   attempts=attempts+1,cursor_at=NULL,cursor_id=NULL,result_json='{}' WHERE day=?""", (now, lease, day),
            )
            return initial, json.loads(row["checkpoint_json"] or "{}") if row else {}

    def _checkpoint(self, day: str, lease: str, data: dict[str, Any], *, outgoing: set[str] | None = None) -> bool:
        with self.workspace.connection(write=True) as db:
            if outgoing is not None and not self._review_authorized(db, outgoing):
                return False
            return bool(db.execute(
                "UPDATE sleep_review_runs SET checkpoint_json=? WHERE day=? AND lease_id=?",
                (_json(data), day, lease),
            ).rowcount)

    def _review_authorized(self, db: Connection, outgoing: set[str]) -> bool:
        flags = self._sleep_flags(db)
        return (flags.get("enabled") is not False and flags.get("use_model") is True
                and UsageStore.valid_public_feedback_ids(db, outgoing) == outgoing)

    def _authorize_review_attempt(self, db: Connection, day: str, lease: str, outgoing: set[str]) -> None:
        if not self._review_authorized(db, outgoing):
            raise ReviewAuthorizationRevoked("睡梦模型归纳授权或反馈已撤回", 403)
        stale = (datetime.fromisoformat(_now()) - _LEASE_TIMEOUT).isoformat(timespec="microseconds")
        updated = db.execute("""UPDATE sleep_review_runs SET checkpoint_json=json_set(
            checkpoint_json,'$.requests',COALESCE(json_extract(checkpoint_json,'$.requests'),0)+1)
            WHERE day=? AND lease_id=? AND started_at>? AND json_extract(checkpoint_json,'$.state')='started'""",
            (day, lease, stale),
        ).rowcount
        if not updated:
            raise ReviewAuthorizationRevoked("睡梦运行租约已失效", 403)

    def _review(
        self, day: str, lease: str, samples: dict[int, dict[str, Any]], content: str, *,
        use_model: bool, checkpoint: dict[str, Any],
    ) -> dict[str, Any]:
        reviews = []
        for sample in samples.values():
            rating, deeper = _map_vote_to_rating(sample["vote"], sample["engagement"])
            reviews.append({"feedback_id": sample["id"], "value": rating, "deeper": deeper})
        result = {"status": "rules_only" if samples else "no_evidence", "requests": 0,
                  "input_tokens": 0, "output_tokens": 0, "reviews": reviews, "plans": [], "contributions": []}
        if not use_model or not samples:
            return result
        validated = None
        if checkpoint.get("state") == "received":
            response = checkpoint["response"]
        elif checkpoint.get("state") == "started":
            attempts = checkpoint.get("requests")
            return {**result, "status": "model_interrupted", "requests": attempts,
                    "input_tokens": 0 if attempts == 0 else None, "output_tokens": 0 if attempts == 0 else None}
        elif checkpoint.get("state") == "unavailable":
            return {**result, "status": "degraded_no_llm"}
        else:
            outgoing = {sample["id"] for sample in samples.values()}
            if not self._checkpoint(day, lease, {"state": "started", "requests": 0}, outgoing=outgoing):
                return result

            def validate_reply(text: str) -> Any:
                try:
                    return self._decode(text, samples)
                except (ValueError, KeyError, TypeError) as exc:
                    raise InvalidModelReview("睡梦模型输出不完整或格式无效", 502) from exc

            attempt_usage: dict[str, Any] = {}
            try:
                response = self.model.invoke_bounded_review(
                    system=_PROMPT, messages=[{"role": "user", "content": content}],
                    max_input_tokens=INPUT_BUDGET, max_output_tokens=0,
                    before_send=lambda db: self._authorize_review_attempt(db, day, lease, outgoing),
                    validate_reply=validate_reply,
                    attempt_usage=attempt_usage,
                )
            except WorkspaceError as exc:
                with self.workspace.connection() as db:
                    row = db.execute("SELECT json_extract(checkpoint_json,'$.requests') FROM sleep_review_runs WHERE day=? AND lease_id=?",
                                     (day, lease)).fetchone()
                attempts = row[0] if row else attempt_usage.get("requests")
                result.update(attempt_usage, requests=attempts)
                if attempts != 0 and not attempt_usage:
                    result.update(input_tokens=None, output_tokens=None)
                if isinstance(exc, ReviewAuthorizationRevoked):
                    return {**result, "status": "model_authorization_revoked"}
                if isinstance(exc, InvalidModelReview):
                    return {**result, "status": "invalid_model_review"}
                if exc.status in (403, 409, 429) and attempts == 0:
                    self._checkpoint(day, lease, {"state": "unavailable"})
                    return {**result, "status": "degraded_no_llm"}
                return {**result, "status": "model_interrupted"}
            validated = response.pop("validated", None)
            if not self._checkpoint(day, lease, {"state": "received", "response": response, "samples": samples}):
                raise WorkspaceError("睡梦运行租约已失效", 409)
        result["requests"] = response.get("requests", 1)
        result.update({key: response.get(key) for key in ("input_tokens", "output_tokens", "estimated_input_tokens")})
        try:
            reviews, plans, updates = validated if validated is not None else self._decode(response["reply"], samples)
        except (ValueError, KeyError, TypeError):
            return {**result, "status": "invalid_model_review"}
        return {**result, "status": "reviewed", "reviews": reviews, "plans": plans,
                "contributions": updates.get("contributions", [])}

    @staticmethod
    def _local_search_plans(samples: Any, directions: dict[str, Any]) -> list[dict[str, Any]]:
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for sample in samples:
            if sample["vote"] in ("too_shallow", "high_value") and sample["direction_id"] in directions:
                grouped[sample["vote"], sample["direction_id"]].append(sample)
        reasons = {
            "too_shallow": "多篇同方向材料被标为太浅，补查这些材料共有的公开术语。",
            "high_value": "多篇同方向高价值材料共现公开术语，自动拓展深挖检索。",
        }
        plans = []
        for (vote, ident), items in sorted(grouped.items(), key=lambda kv: (kv[0][0] != "too_shallow", kv[0][1])):
            direction = directions[ident]
            baseline = direction.get("query", "")
            min_votes = 1 if (vote == "high_value" and any(r["engagement"] == 2 for r in items)) else 2
            if len(items) < min_votes or not baseline or not direction.get("public_search"):
                continue
            baseline_terms = set(extract_concepts(baseline, limit=16))
            counts = Counter(term for row in items for term in set(row["public_terms"]) if term not in baseline_terms)
            for term, votes in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
                query = f"{baseline} {term}"
                if votes < min_votes:
                    break
                if not _VALID_QUERY.fullmatch(query) or len(query) > 140 or term.casefold() in baseline.casefold():
                    continue
                plans.append({"domain": direction["domain"], "direction_id": ident, "query": query,
                              "reason": reasons[vote],
                              "feedback_ids": [row["id"] for row in items if term in row["public_terms"]]})
                break
        return plans

    def run(self, *, day: str, start: str, cutoff: str, use_model: bool = False, auto_search: bool | None = None) -> None:
        started, lease = _now(), _id()
        claim = self._claim(day, start, started, lease)
        if not claim:
            return
        cursor, checkpoint = claim
        try:
            articles: dict[str, dict[str, Any]] = {}
            while True:
                page = self.feedback.read_dream_feedback(after_at=cursor["at"], after_id=cursor["id"], until_at=cutoff)
                articles.update((row["article_key"], row) for row in page["feedbacks"])
                cursor = page["cursor"]
                if not page["has_more"]:
                    break
            samples, content = self._sample(list(articles.values()))
            # Reuse the exact sample numbers that were submitted before an interrupted local commit.
            if checkpoint.get("state") == "received":
                samples = {int(key): row for key, row in checkpoint.get("samples", {}).items()}
            result = self._review(day, lease, samples, content, use_model=use_model, checkpoint=checkpoint)
            result.update(changed=len(articles), articles=len(samples))
            proposals, contributions = result.pop("plans"), result.pop("contributions")
            with self.workspace.connection(write=True) as db:
                if not db.execute("SELECT 1 FROM sleep_review_runs WHERE day=? AND lease_id=?", (day, lease)).fetchone():
                    return
                flags = self._sleep_flags(db)
                if flags.get("enabled") is False:
                    db.execute("""UPDATE sleep_review_runs SET finished_at=?,lease_id=NULL,result_json=?
                                WHERE day=? AND lease_id=?""",
                               (_now(), _json({"status": "failed", "error": "睡梦暂停，反馈游标尚未推进"}), day, lease))
                    return
                if flags.get("use_model") is not True and result["status"] == "reviewed":
                    proposals, contributions = [], []
                    result["status"] = "model_authorization_revoked"
                    result["reviews"] = [
                        {"feedback_id": sample["id"], "value": rating, "deeper": deeper}
                        for sample in samples.values()
                        for rating, deeper in [_map_vote_to_rating(sample["vote"], sample["engagement"])]
                    ]
                active = ProfileStore._active(db) or {}
                scope = {d["id"]: d for d in (active.get("profile") or {}).get("discovery_directions", [])}
                valid = UsageStore.valid_public_feedback_ids(db, {sample["id"] for sample in samples.values()})
                result["reviews"] = [review for review in result["reviews"] if review["feedback_id"] in valid]
                reviewed = {item["feedback_id"]: item for item in result["reviews"]}
                reviewed_articles = [
                    {"feedback_id": sample["id"], "candidate_id": sample["candidate_id"], "url": sample["url"],
                     "title": sample["title"][:120],
                     "verdict": sample["vote"], "rating": reviewed[sample["id"]]["value"],
                     "deeper": reviewed[sample["id"]]["deeper"]}
                    for sample in samples.values() if sample["id"] in reviewed
                ]
                cooled = self._audit_recent_query_roi(db, day)
                plans = []
                local_plans = self._local_search_plans(
                    (sample for sample in samples.values() if sample["id"] in valid), scope,
                )
                distinct = {(plan["direction_id"], plan["query"].casefold()): plan for plan in [*local_plans, *proposals]}
                for plan in distinct.values():
                    if not set(plan["feedback_ids"]) <= valid:
                        continue
                    direction = scope.get(plan["direction_id"]) or {}
                    if not direction.get("public_search") or direction.get("domain") != plan["domain"]:
                        continue
                    baseline = query_version(direction["id"], plan["domain"], search_route(db)["version"], direction["query"])
                    if not approved_search_scope(db, direction["id"], baseline):
                        continue
                    ident = version_of(baseline, plan["query"].casefold())
                    allow_auto = flags.get("auto_search") is True if auto_search is None else (auto_search and flags.get("auto_search") is True)
                    scheduled = allow_auto and flags.get("enabled") is True
                    cooled_now = self._cooling(db, day, plan)
                    status = "cooled" if cooled_now else "pending" if scheduled else "proposed"
                    added = db.execute("""INSERT INTO sleep_review_queries
                        (id,run_day,domain,query,reason,feedback_ids_json,next_at,status,direction_id,baseline_version)
                        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                        (ident, day, plan["domain"], plan["query"], plan["reason"], _json(plan["feedback_ids"]),
                         started if status == "pending" else None, status, direction["id"], baseline),
                    ).rowcount
                    if added:
                        plans.append({**plan, "id": ident, "status": status, "baseline_version": baseline})
                        if len(plans) == 2:
                            break
                verified = [{**entry, "day": day, "expires_on": (datetime.fromisoformat(day) + timedelta(days=30)).date().isoformat()}
                            for entry in contributions if set(entry["feedback_ids"]) <= valid
                            and (not entry["direction_id"] or entry["direction_id"] in scope)]
                direction_depths = {}
                if self.taste is not None:
                    current = self.taste.current(connection=db)
                    direction_depths = {t["direction_id"]: t["depth_floor"] for t in current["topics"] if t.get("direction_id")}
                result["cooled_terms"] = cooled
                result["source_diagnostics"] = self._source_diagnostics(cutoff)
                diagnostics = self._direction_diagnostics(cutoff, direction_depths)
                result["direction_diagnostics"] = diagnostics
                for item in diagnostics["items"]:
                    query = item.get("proposed_query")
                    if not query:
                        continue
                    baseline = item["query_version"]
                    ident = version_of(baseline, query.casefold())
                    db.execute("""INSERT INTO sleep_review_queries
                        (id,run_day,domain,query,reason,feedback_ids_json,status,direction_id,baseline_version)
                        VALUES(?,?,?,?,?,?,'proposed',?,?) ON CONFLICT(id) DO NOTHING""",
                        (ident, day, item["domain"], query, item["suggestion"], _json(item.get("feedback_ids", [])),
                         item["direction_id"], baseline),
                    )
                    item["action_id"] = ident
                    row = db.execute("SELECT status FROM sleep_review_queries WHERE id=?", (ident,)).fetchone()
                    item["action_status"] = row["status"]
                    if row["status"] == "proposed":
                        plans.append({"id": ident, "query": query, "reason": item["suggestion"],
                                      "direction_id": item["direction_id"], "status": row["status"],
                                      "feedback_ids": item.get("feedback_ids", [])})
                if self.taste is not None:
                    consolidated = self.taste.consolidate_from_sleep(
                        sleep_day=day, reviewed_articles=reviewed_articles, taste_updates={"contributions": verified},
                        searches_spawned=plans, source_signals=self.compute_source_signals(day, connection=db),
                        connection=db,
                    )
                    result.update(taste_revision=consolidated["revision"], change_log=consolidated.get("change_log") or {})
                db.execute("""UPDATE sleep_review_runs SET finished_at=?,cursor_at=?,cursor_id=?,result_json=?,
                            lease_id=NULL,checkpoint_json=NULL WHERE day=? AND lease_id=?""",
                           (_now(), cursor["at"], cursor["id"], _json(result), day, lease))
        except Exception:
            LOGGER.exception("睡梦巩固未发布 day=%s", day)
            now = _now()
            retry = (datetime.fromisoformat(now) + timedelta(minutes=10)).isoformat(timespec="microseconds")
            with self.workspace.connection(write=True) as db:
                db.execute("""UPDATE sleep_review_runs SET finished_at=?,lease_id=NULL,
                           retry_at=CASE WHEN attempts<3 THEN ? ELSE NULL END,result_json=?
                           WHERE day=? AND lease_id=?""",
                           (now, retry, _json({"status": "failed", "error": "睡梦结果未发布，反馈保留供重试"}), day, lease))

    @staticmethod
    def _sleep_flags(db: Any) -> dict[str, Any]:
        row = db.execute("SELECT value FROM workspace_settings WHERE key='discovery'").fetchone()
        return json.loads(row[0]).get("sleep", {}) if row else {}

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
                and row["verdict"] != "known"
                and not row["revoked"]
                and row["evidence_status"] == "bound"
                and not row["evidence_recovered"]
            ):
                by_vote[row["verdict"]].append(row)
                evidence = row["evidence"]
                domain = evidence.get("domain") or ""
                topic_name = evidence.get("direction_id") or evidence.get("topic_branch") or evidence.get("topic") or domain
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
            topic_name = evidence.get("direction_id") or evidence.get("topic_branch") or evidence.get("topic") or domain
            topic = (domain, topic_name)
            topics = dict(topic_ids)
            section = topics.setdefault(topic, len(topics) + 1)
            brief = evidence.get("screening") or {}
            claim = brief.get("core_result", "") if brief.get("core_result_evidence") else ""
            engagement = 2 if row.get("high_value_from_reading") else 0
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
                "candidate_id": evidence.get("candidate_id"),
                "url": evidence.get("url", ""),
                "direction_id": evidence.get("direction_id") or "",
                "public_terms": extract_concepts(f"{title} {claim} {excerpt}", limit=32),
                "public_words": re.findall(r"[^\W_]+", f"{title} {claim} {excerpt}".casefold()),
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
        def supporting(item: Any, allowed: set[str]) -> list[dict[str, Any]]:
            if not isinstance(item, dict) or not isinstance(item.get("refs"), list) or not item["refs"]:
                return []
            keys = item["refs"]
            if any(type(key) is not int or key not in samples or samples[key]["vote"] not in allowed for key in keys):
                return []
            rows = [samples[key] for key in dict.fromkeys(keys)]
            return rows if len({(row["domain"], row["direction_id"]) for row in rows}) == 1 else []

        plans = []
        for item in value["searches"][:2]:
            matches = supporting(item, {"high_value", "too_shallow", "useful"})
            query = " ".join(str(item.get("query") or "").split()) if matches else ""
            if not (matches and matches[0]["direction_id"] and 2 <= len(query) <= 140 and _VALID_QUERY.fullmatch(query)):
                continue
            vocab = {word for row in matches for word in row["public_words"]}
            words = re.findall(r"[^\W_]+", query.casefold())
            if not words or not all(word in vocab or (not word.isascii() and any(word in source for source in vocab))
                                    for word in words):
                continue
            if not all(row["vote"] in ("high_value", "too_shallow") or row["engagement"] == 2 for row in matches):
                continue
            plans.append({"direction_id": matches[0]["direction_id"], "domain": matches[0]["domain"], "query": query,
                          "reason": "依据同方向已评价的公开材料", "feedback_ids": [row["id"] for row in matches]})

        updates = value.get("taste_updates")
        contributions = []
        if not isinstance(updates, dict):
            return reviews, plans, {"contributions": contributions}
        positive_terms = {
            normalize_concept(t)
            for row in samples.values()
            if row["vote"] in ("high_value", "useful")
            for t in row["public_terms"]
        } - {""}
        for field, kind, polarity, allowed, limit in (
            ("prefer_concepts", "concept", "prefer", {"high_value", "useful"}, 10),
            ("suppress_concepts", "concept", "suppress", {"irrelevant", "no_value"}, 6),
            ("depth_adjustments", "depth", "", {"too_shallow", "high_value"}, 6),
            ("editorial_rules", "rule", "", set(ARTICLE_VERDICTS) - {"known"}, 4),
        ):
            raw = updates.get(field)
            if not isinstance(raw, list):
                continue
            for item in raw[:limit]:
                refs = supporting(item, allowed)
                if not refs:
                    continue
                binding = {"kind": kind, "direction_id": refs[0]["direction_id"], "domain": refs[0]["domain"],
                           "feedback_ids": [row["id"] for row in refs]}
                if kind == "concept":
                    term = normalize_concept(str(item.get("term") or ""))
                    if polarity == "suppress" and (len(refs) < 2 or term in positive_terms):
                        continue
                    if term and all(term in {normalize_concept(t) for t in row["public_terms"]} for row in refs):
                        contributions.append({**binding, "term": term, "polarity": polarity})
                elif kind == "depth":
                    try:
                        delta = min(0.5, float(item.get("delta") or 0))
                    except (TypeError, ValueError):
                        continue
                    if delta >= 0.05 and any(row["vote"] == "too_shallow" for row in refs):
                        contributions.append({**binding, "delta": round(delta, 2), "reason": "有效阅读深度反馈"})
                else:
                    text = str(item.get("text") or "").strip()[:240]
                    pol = item.get("polarity")
                    aligned = {"irrelevant"} if pol == "suppress" else {"high_value", "useful", "too_shallow"}
                    if (pol in ("prefer", "suppress") and len(refs) >= 2 and text and
                        all(row["vote"] in aligned for row in refs)):
                        contributions.append({**binding, "text": text, "polarity": pol, "evidence": "独立公开反馈"})
        return reviews, plans, {"contributions": contributions}

    @classmethod
    def _eligible_search(cls, db: Any, plan: Any) -> bool:
        refs = set(json.loads(plan["feedback_ids_json"]))
        return bool(refs and UsageStore.valid_public_feedback_ids(db, refs) == refs
                    and approved_search_scope(db, plan["direction_id"], plan["baseline_version"]))

    def collect_due(self, day: str) -> None:
        now = _now()
        since = (datetime.fromisoformat(day) - timedelta(days=7)).date().isoformat()
        with self.workspace.connection(write=True) as db:
            flags = self._sleep_flags(db)
            if not (flags.get("enabled") and flags.get("auto_search")):
                return
            db.execute("""UPDATE sleep_review_queries SET next_at=NULL,status='expired'
                       WHERE next_at IS NOT NULL AND run_day<?""", (since,))
            rows = db.execute("""SELECT * FROM sleep_review_queries WHERE next_at<=?
                ORDER BY run_day,id LIMIT 8""", (now,)).fetchall()
            plan = None
            for row in rows:
                status = ("inactive" if not self._eligible_search(db, row) else
                          "cooled" if self._cooling(db, day, row) else "")
                if status:
                    db.execute("UPDATE sleep_review_queries SET status=?,next_at=NULL WHERE id=?", (status, row["id"]))
                    continue
                plan = row
                break
            if plan is None:
                return
            fence = (datetime.fromisoformat(now) + timedelta(hours=1)).isoformat(timespec="microseconds")
            db.execute("UPDATE sleep_review_queries SET next_at=?,attempts=attempts+1,status='running' WHERE id=?",
                       (fence, plan["id"]))
        try:
            result = self.search.collect_supplemental_search(
                query_id=plan["id"], domain=plan["domain"], query=plan["query"],
                direction_id=plan["direction_id"], baseline_version=plan["baseline_version"],
            )
        except Exception:
            LOGGER.exception("睡梦补充检索失败 query_id=%s", plan["id"])
            result = {"status": "failed", "error": "补搜未完成"}
        with self.workspace.connection(write=True) as db:
            status = result["status"]
            if status == "already_collected":
                status = "collected"
            retry = fence if status in ("failed", "busy", "unavailable") and plan["attempts"] < 2 else None
            db.execute("UPDATE sleep_review_queries SET status=?,next_at=?,error=? WHERE id=? AND next_at=?",
                       (status, retry, result.get("error"), plan["id"], fence))

    def source_focus(self, day: str) -> list[dict[str, Any]]:
        since = (datetime.fromisoformat(day) - timedelta(days=7)).date().isoformat()
        with self.workspace.connection() as db:
            plans = db.execute("""SELECT * FROM sleep_review_queries WHERE run_day>=?
                 ORDER BY run_day DESC,id LIMIT 16""", (since,)).fetchall()
            plan_focus = [{"direction_id": row["direction_id"], "domain": row["domain"], "query": row["query"],
                           "query_version": row["baseline_version"], "evidence_count": len(json.loads(row["feedback_ids_json"]))}
                          for row in plans if self._eligible_search(db, row) and not self._cooling(db, day, row)]
            run = db.execute("""SELECT result_json FROM sleep_review_runs WHERE day>=? AND finished_at IS NOT NULL
                 AND json_type(result_json,'$.direction_diagnostics.items')='array' ORDER BY day DESC LIMIT 1""", (since,)).fetchone()
            items = (json.loads(run[0]).get("direction_diagnostics", {}).get("items") or []) if run else []
            gaps = [
                {key: item.get(key) for key in ("direction_id", "domain", "query", "query_version", "suggestion", "feedback_ids", "samples")}
                for item in items if item.get("status") == "shortfall" and
                approved_search_scope(db, item["direction_id"], item.get("query_version", ""))
                and set(item.get("feedback_ids", [])) <= UsageStore.valid_public_feedback_ids(db, set(item.get("feedback_ids", [])))
            ]
        return [*gaps[:4], *plan_focus[:4]]

    def set_action(self, action_id: str, decision: str) -> dict[str, Any]:
        if decision not in ("dismiss", "restore"):
            raise WorkspaceError("不支持的检索建议操作", 422)
        with self.workspace.connection(write=True) as db:
            plan = db.execute("SELECT * FROM sleep_review_queries WHERE id=?", (action_id,)).fetchone()
            if not plan:
                raise WorkspaceError("检索建议不存在", 404)
            if plan["status"] in ("collected", "adopted"):
                raise WorkspaceError("该建议已执行，正式检索词请在人物画像中调整", 409)
            if decision == "restore" and plan["status"] != "dismissed":
                raise WorkspaceError("只有已放弃的建议可以恢复", 409)
            status = "dismissed" if decision == "dismiss" else "proposed"
            db.execute("UPDATE sleep_review_queries SET status=?,next_at=NULL WHERE id=?", (status, action_id))
            return {"id": action_id, "status": status}

    @classmethod
    def overview(cls, db: Any) -> dict[str, Any] | None:
        run = db.execute("SELECT * FROM sleep_review_runs ORDER BY day DESC LIMIT 1").fetchone()
        if run is None:
            return None
        day = run["day"]
        today = max(day, _now()[:10])
        searches = []
        for row in db.execute("""SELECT q.*,COALESCE(json_array_length(s.candidate_ids_json),0) AS imported,
                               s.source_id FROM sleep_review_queries q LEFT JOIN supplemental_searches s ON s.query_id=q.id
                               ORDER BY q.run_day DESC,q.id LIMIT 6""").fetchall():
            status = row["status"]
            scope = approved_search_scope(db, row["direction_id"], row["baseline_version"])
            if status not in ("collected", "expired", "inactive", "dismissed", "adopted") and row["direction_id"]:
                if not scope or (json.loads(row["feedback_ids_json"]) and not cls._eligible_search(db, row)):
                    status = "inactive"
                elif cls._cooling(db, today, row):
                    status = "cooled"
            hits = db.execute(
                "SELECT article_key,candidate_id,material_revision FROM discovery_collection_materials WHERE batch_id=?", (row["id"],),
            ).fetchall()
            article_keys = list(dict.fromkeys(hit["article_key"] for hit in hits))
            votes = UsageStore.fetch_evaluation_map(db, article_keys, include_known=False)
            adopted = UsageStore.adopted_article_keys(db, article_keys)
            matched_votes = {
                hit["article_key"]: vote["verdict"]
                for hit in hits if (vote := votes.get(hit["article_key"]))
                and vote.get("evidence", {}).get("candidate_id") == hit["candidate_id"]
                and vote.get("evidence", {}).get("material_revision") == hit["material_revision"]
            }
            counts = Counter(matched_votes.values())
            refs = [dict(ref) for ref in db.execute(
                """SELECT id,verdict,json_extract(evidence_json,'$.title') AS title,
                          json_extract(evidence_json,'$.candidate_id') AS candidate_id,
                          json_extract(evidence_json,'$.url') AS url
                   FROM feedback_records WHERE visibility='public_source' AND revoked_at IS NULL
                     AND id IN (SELECT value FROM json_each(?)) AND evidence_json IS NOT NULL
                   ORDER BY at DESC,id LIMIT 4""", (row["feedback_ids_json"],),
            ) if ref["title"]]
            trial = None
            if scope:
                trial_version = query_version(row["direction_id"], row["domain"], scope["route"]["version"], row["query"])
                trial = db.execute("""SELECT result_json FROM discovery_collection_batches WHERE direction_id=?
                    AND query_version=? AND kind='query_trial' AND json_extract(result_json,'$.role')='B'
                    ORDER BY collected_at DESC,id LIMIT 1""", (row["direction_id"], trial_version)).fetchone()
            searches.append({key: row[key] for key in ("id", "run_day", "direction_id", "query", "source_id", "reason", "imported", "error")}
                            | {"status": status, "feedback_ids": json.loads(row["feedback_ids_json"]),
                               "useful": counts["useful"], "high_value": counts["high_value"], "adopted": len(adopted),
                               "current_query": scope["query"] if scope else "", "profile_revision": scope["profile_revision"] if scope else None,
                               "direction_name": scope["name"] if scope else "", "feedback_refs": refs,
                               "trial": json.loads(trial[0]) if trial else None})
        result = json.loads(run["result_json"])
        for direction in (result.get("direction_diagnostics") or {}).get("items", []):
            item = next((row for row in searches if row["id"] == direction.get("action_id")), None)
            if item:
                direction["action_status"] = item["status"]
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
        return {"day": day, "running": run["finished_at"] is None, "retry_at": run["retry_at"], **result, "searches": searches}
