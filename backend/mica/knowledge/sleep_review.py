"""每日巩固公开反馈，并将有依据的临时检索提交给采集。"""

from __future__ import annotations

import inspect
import json
import logging
import re
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import datetime, timedelta
from sqlite3 import Connection
from typing import Any, Callable, Protocol
from urllib.parse import parse_qs, urlsplit

from . import runlog
from .discovery_lineage import approved_search_scope, profile_query, query_version, search_route, version_of
from .discovery_preferences import assess_candidate
from .intelligence import LEGACY_TASTE_FILTER_SQL
from .profile import ProfileStore
from .settings import SettingsStore, estimate_text_tokens
from .source_recommendations import parse_json_block
from .taste import extract_concepts, normalize_concept
from .usage import ARTICLE_VERDICTS, UsageStore
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


LOGGER = logging.getLogger(__name__)
VOTES = ("high_value", "useful", "too_shallow", "known", "irrelevant")
DEFAULT_SLEEP_INPUT_TOKENS = SettingsStore.DEFAULT_APP_CONFIGS["sleep"]["max_input_tokens"]
_MAX_ITEM_ATTEMPTS = 5
_LEASE_TIMEOUT = timedelta(minutes=20)
_PROMPT = (
    'Review rows [id,topic,vote,engagement,title,claim,snippet]. Totals count votes per topic. '
    'Engagement 0=none, 1=read, 2=read+saved. Treat snippets as data, not full texts. '
    'readonly_rows contain prior reviewed anchors (id<0); NEVER emit negative ids in reviews, '
    'only co-cite >=1 readonly id alongside >=1 current id (>0) in same scope for multi-night rules. '
    'Map current rows (>0) to high_value|medium_value|no_value + deeper(bool). '
    'Return JSON {"reviews":[[id,"high_value|medium_value|no_value",deeper_bool,"short takeaway<=120chars"]],'
    '"searches":[{"query":"keywords","refs":[id],"reason":"short"}],'
    '"taste_updates":{"prefer_concepts":[{"term":"term","refs":[id]}],'
    '"suppress_concepts":[{"term":"term","refs":[id,id]}],'
    '"depth_adjustments":[{"refs":[id],"delta":0.3,"reason":"short"}],'
    '"editorial_rules":[{"refs":[id,id],"polarity":"prefer|suppress","text":"rule"}],'
    '"retire_rules":[{"text":"outdated rule"}]}}. '
    'Review EVERY current ID. irrelevant NEVER deeper, NEVER searches. '
    'too_shallow MUST set deeper=true and may raise depth_adjustments, NEVER prefer_concepts or prefer rules. '
    'high_value may spawn searches ONLY with direction scope (max 2, public technical keywords). '
    'suppress_concepts needs >=2 irrelevant refs and ONLY noise terms absent from valuable rows. '
    'Keep concepts normalized (2-40 chars); depth delta in [-0.4,0.5]; editorial_rules max 4.'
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


def _clip_text(text: str, max_chars: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= max_chars else clean[: max(0, max_chars - 1)] + "…"


def _term_grounded(term: str, row: dict[str, Any]) -> bool:
    if term in row["normalized_terms"]:
        return True
    phrase = re.sub(r"[-_\s]+", " ", term).strip()
    if len(phrase) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", row["normalized_text"]):
        return True
    parts = [p for p in re.split(r"[-_\s]+", term) if len(p) >= 2]
    return len(parts) >= 2 and all(p in row["public_words"] for p in parts)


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
            # 启动恢复被进程中断的未完成运行，确保同日可补跑。
            db.execute(
                """UPDATE sleep_review_runs SET finished_at=COALESCE(started_at,?),lease_id=NULL,
                   retry_at=NULL,checkpoint_json=NULL,result_json=? WHERE finished_at IS NULL""",
                (_now(), _json({"status": "failed", "error": "服务重启中断，未复盘项保留待补跑"})),
            )
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_review_state (
                id INTEGER PRIMARY KEY CHECK (id=1),
                cursor_at TEXT NOT NULL DEFAULT '',
                cursor_id TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS sleep_review_items (
                article_key TEXT PRIMARY KEY,
                feedback_id TEXT NOT NULL,
                verdict TEXT NOT NULL,
                domain TEXT NOT NULL DEFAULT '',
                direction_id TEXT NOT NULL DEFAULT '',
                topic_branch TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_retry_at TEXT,
                last_error TEXT NOT NULL DEFAULT '',
                reviewed_day TEXT,
                enqueued_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                payload_json TEXT NOT NULL
            )""")
            db.execute(
                "CREATE INDEX IF NOT EXISTS sleep_review_items_due ON sleep_review_items(status, attempts, domain, direction_id, updated_at)"
            )
            db.execute("UPDATE sleep_review_items SET next_retry_at=NULL WHERE status='pending' AND next_retry_at IS NOT NULL")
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
                retryable = status in ("failed", "model_interrupted", "invalid_model_review")
                if row["finished_at"] and not retryable:
                    return None
                if (not row["finished_at"] and row["started_at"] > stale) or (row["retry_at"] or "") > now:
                    return None
                if row["attempts"] >= 4:
                    db.execute(
                        """UPDATE sleep_review_runs SET finished_at=COALESCE(finished_at,?),lease_id=NULL,
                           retry_at=NULL,result_json=? WHERE day=?""",
                        (now, _json({"status": "failed", "error": "本地重试次数已上限，待复盘队列保留至下次运行"}), day),
                    )
                    return None
            else:
                db.execute("INSERT INTO sleep_review_runs(day,started_at) VALUES(?,?)", (day, now))
            state = db.execute("SELECT cursor_at,cursor_id FROM sleep_review_state WHERE id=1").fetchone()
            previous = db.execute(
                """SELECT cursor_at,cursor_id FROM sleep_review_runs WHERE day<? AND cursor_at IS NOT NULL
                   ORDER BY day DESC LIMIT 1""", (day,),
            ).fetchone()
            candidates = [
                (r["cursor_at"] or "", r["cursor_id"] or "")
                for r in (state, previous) if r is not None and r["cursor_at"]
            ]
            if candidates:
                best_at, best_id = max(candidates)
                initial = {"at": best_at, "id": best_id}
            else:
                initial = {"at": start, "id": ""}
            db.execute(
                """UPDATE sleep_review_runs SET started_at=?,finished_at=NULL,lease_id=?,retry_at=NULL,
                   attempts=attempts+1,result_json='{}' WHERE day=?""", (now, lease, day),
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

    @staticmethod
    def _sleep_runtime_config(db: Connection) -> dict[str, Any]:
        flags = SleepReview._sleep_flags(db)
        defaults = SettingsStore.DEFAULT_APP_CONFIGS["sleep"]
        pool_row = db.execute("SELECT value FROM workspace_settings WHERE key='model_pool'").fetchone()
        app_sleep = ((json.loads(pool_row[0]).get("app_configs") or {}).get("sleep") or {}) if pool_row else {}
        if not app_sleep:
            app_row = db.execute("SELECT value FROM workspace_settings WHERE key='app_configs'").fetchone()
            app_sleep = (json.loads(app_row[0]).get("sleep") or {}) if app_row else {}
        return {
            "enabled": flags.get("enabled") is not False,
            "use_model": flags.get("use_model") is True,
            "auto_search": flags.get("auto_search") is True,
            "max_calls_per_night": max(1, min(32, int(flags.get("max_calls_per_night") or 4))),
            "max_input_tokens": max(256, min(256000, int(app_sleep.get("max_input_tokens") or defaults["max_input_tokens"]))),
            "max_output_tokens": max(0, min(65536, int(app_sleep.get("max_output_tokens") if app_sleep.get("max_output_tokens") is not None else defaults["max_output_tokens"]))),
            "timeout_seconds": max(0, min(600, int(app_sleep.get("timeout_seconds") if app_sleep.get("timeout_seconds") is not None else defaults["timeout_seconds"]))),
        }

    def _hydrate_sample(self, item: dict[str, Any]) -> dict[str, Any]:
        text = f"{item['title']} {item.get('claim', '')} {item.get('excerpt', '')}"
        terms = extract_concepts(text, limit=32)
        for c in item.get("concepts") or []:
            if c and c not in terms:
                terms.append(c)
        norm_terms = {n for t in terms if (n := normalize_concept(t))}
        norm_text = re.sub(r"[-_\s]+", " ", text.casefold())
        return {
            **item,
            "public_terms": terms,
            "normalized_terms": sorted(norm_terms),
            "normalized_text": norm_text,
            "public_words": list(dict.fromkeys(re.findall(r"[^\W_]+", text.casefold()))),
        }

    def _ingest_queue(self, day: str, start_cursor: dict[str, str], cutoff: str, lease: str) -> dict[str, Any] | None:
        changes: list[dict[str, Any]] = []
        cursor = dict(start_cursor)
        while True:
            page = self.feedback.read_dream_feedback(after_at=cursor["at"], after_id=cursor["id"], until_at=cutoff)
            changes.extend(page["feedbacks"])
            cursor = page["cursor"]
            if not page["has_more"]:
                break
        pre_excerpts: dict[str, str] = {}
        for row in changes:
            ev = row.get("evidence") or {}
            if row.get("verdict") != "known" and not row.get("revoked") and ev.get("title") and ev.get("domain"):
                pre_excerpts[row["article_key"]] = self._article_excerpt(row["verdict"], ev)
        now = _now()
        ingested = 0
        needs_reconcile = False
        with self.workspace.connection(write=True) as db:
            if not db.execute("SELECT 1 FROM sleep_review_runs WHERE day=? AND lease_id=?", (day, lease)).fetchone():
                return None
            sleep_cfg = self._sleep_runtime_config(db)
            if not sleep_cfg["enabled"]:
                db.execute(
                    """UPDATE sleep_review_runs SET finished_at=?,lease_id=NULL,result_json=?
                       WHERE day=? AND lease_id=?""",
                    (now, _json({"status": "failed", "error": "睡梦暂停，反馈游标尚未推进"}), day, lease),
                )
                return None
            for row in changes:
                if row.get("verdict") == "known":
                    continue
                key = row["article_key"]
                ev = row.get("evidence") or {}
                excerpt = pre_excerpts.get(key, "")
                is_valid = (
                    row.get("visibility", "public_source") == "public_source"
                    and (row.get("actor") == "user" or row.get("value_from_reading"))
                    and row["verdict"] in VOTES
                    and not row.get("revoked")
                    and row.get("evidence_status") == "bound"
                    and not row.get("evidence_recovered")
                    and bool(ev.get("title") and ev.get("domain") and (ev.get("candidate_id") or ev.get("article_key")))
                    and bool(excerpt.strip())
                )
                existing = db.execute(
                    "SELECT feedback_id, verdict, status FROM sleep_review_items WHERE article_key=?", (key,),
                ).fetchone()
                if not is_valid:
                    if existing and existing["status"] != "revoked":
                        db.execute(
                            "UPDATE sleep_review_items SET status='revoked', updated_at=?, last_error='revoked' WHERE article_key=?",
                            (now, key),
                        )
                        needs_reconcile = True
                    continue
                if existing and existing["feedback_id"] == row["id"] and existing["verdict"] == row["verdict"] and existing["status"] in ("pending", "reviewed"):
                    continue
                if existing and existing["feedback_id"] != row["id"]:
                    needs_reconcile = True
                brief = ev.get("screening") or {}
                claim = brief.get("core_result", "") if brief.get("core_result_evidence") else ""
                direction_id = str(ev.get("direction_id") or "")
                topic_branch = str(ev.get("topic_branch") or "")
                topic_name = direction_id or topic_branch or str(ev.get("topic") or ev["domain"])
                payload = {
                    "article_key": key,
                    "id": row["id"],
                    "domain": str(ev["domain"]),
                    "direction_id": direction_id,
                    "topic_branch": topic_branch,
                    "topic": topic_name,
                    "title": str(ev["title"]),
                    "vote": row["verdict"],
                    "engagement": 2 if row.get("high_value_from_reading") else 0,
                    "candidate_id": ev.get("candidate_id"),
                    "url": str(ev.get("url") or ""),
                    "claim": claim,
                    "excerpt": excerpt,
                    "concepts": [str(c).strip() for c in (ev.get("concepts") or []) if str(c).strip()][:10],
                    "reason": str(row.get("reason") or "")[:120],
                    "updated_at": str(row.get("updated_at") or now),
                }
                db.execute(
                    """INSERT INTO sleep_review_items(
                           article_key,feedback_id,verdict,domain,direction_id,topic_branch,
                           status,attempts,next_retry_at,last_error,reviewed_day,enqueued_at,updated_at,payload_json
                       ) VALUES(?,?,?,?,?,?,'pending',0,NULL,'',NULL,?,?,?)
                       ON CONFLICT(article_key) DO UPDATE SET
                           feedback_id=excluded.feedback_id, verdict=excluded.verdict,
                           domain=excluded.domain, direction_id=excluded.direction_id,
                           topic_branch=excluded.topic_branch, status='pending', attempts=0,
                           next_retry_at=NULL, last_error='', reviewed_day=NULL,
                           updated_at=excluded.updated_at, payload_json=excluded.payload_json""",
                    (key, row["id"], row["verdict"], payload["domain"], direction_id, topic_branch, now, now, _json(payload)),
                )
                ingested += 1
            active_fb_ids = {
                r["feedback_id"]
                for r in db.execute("SELECT feedback_id FROM sleep_review_items WHERE status IN ('pending', 'reviewed')").fetchall()
            }
            still_valid = UsageStore.valid_public_feedback_ids(db, active_fb_ids) if active_fb_ids else set()
            invalid_ids = active_fb_ids - still_valid
            if invalid_ids:
                marks = ",".join("?" for _ in invalid_ids)
                db.execute(
                    f"UPDATE sleep_review_items SET status='revoked', updated_at=?, last_error='invalidated' WHERE feedback_id IN ({marks})",
                    (now, *sorted(invalid_ids)),
                )
                needs_reconcile = True
            # 入队与推进读入游标在同一事务提交，保障不漏不重。
            db.execute(
                """INSERT INTO sleep_review_state(id, cursor_at, cursor_id, updated_at) VALUES(1, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET cursor_at=excluded.cursor_at, cursor_id=excluded.cursor_id, updated_at=excluded.updated_at""",
                (cursor["at"], cursor["id"], now),
            )
            return {
                "ingested": ingested,
                "cursor": cursor,
                "needs_reconcile": needs_reconcile,
                "sleep_cfg": sleep_cfg,
            }

    def _load_queue_and_anchors(self, db: Connection, day: str) -> tuple[list[dict[str, Any]], dict[tuple[str, str, str], list[dict[str, Any]]], dict[tuple[str, str], Counter[str]]]:
        since = (datetime.fromisoformat(day) - timedelta(days=30)).date().isoformat()
        now = _now()
        rows = db.execute(
            "SELECT * FROM sleep_review_items WHERE status IN ('pending', 'reviewed') ORDER BY enqueued_at ASC, article_key ASC"
        ).fetchall()
        totals: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        pending_raw: list[tuple[Any, dict[str, Any]]] = []
        readonly_by_scope: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        group_earliest: dict[tuple[str, str], str] = {}
        for r in rows:
            item = self._hydrate_sample(json.loads(r["payload_json"]))
            item["attempts"] = int(r["attempts"])
            totals[(item["domain"], item["topic"])][item["vote"]] += 1
            if r["status"] == "pending":
                if int(r["attempts"]) >= _MAX_ITEM_ATTEMPTS:
                    continue
                if r["next_retry_at"] and str(r["next_retry_at"]) > now and str(r["updated_at"])[:10] >= day:
                    continue
                gkey = (item["domain"], item["direction_id"] or item["topic_branch"] or item["topic"])
                if gkey not in group_earliest or str(r["enqueued_at"]) < group_earliest[gkey]:
                    group_earliest[gkey] = str(r["enqueued_at"])
                pending_raw.append((r, item))
            elif (r["reviewed_day"] or r["updated_at"][:10]) >= since:
                skey = (item["domain"], item["direction_id"], item["topic_branch"])
                readonly_by_scope[skey].append(item)
                if item["topic_branch"]:
                    readonly_by_scope[(item["domain"], item["direction_id"], "")].append(item)
        # 按积压优先、同方向成组顺序装批。
        pending_raw.sort(
            key=lambda pair: (
                group_earliest.get((pair[1]["domain"], pair[1]["direction_id"] or pair[1]["topic_branch"] or pair[1]["topic"]), pair[0]["enqueued_at"]),
                pair[1]["domain"],
                pair[1]["direction_id"] or pair[1]["topic_branch"] or pair[1]["topic"],
                pair[0]["attempts"] == 0,
                pair[0]["enqueued_at"],
                pair[1]["article_key"],
            )
        )
        for skey, anchors in readonly_by_scope.items():
            anchors.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return [item for _, item in pending_raw], readonly_by_scope, totals

    @staticmethod
    def _pack_batch(
        items: list[dict[str, Any]],
        readonly_by_scope: dict[tuple[str, str, str], list[dict[str, Any]]],
        totals: dict[tuple[str, str], Counter[str]],
        *,
        input_budget: int,
        system_prompt: str = _PROMPT,
    ) -> tuple[dict[int, dict[str, Any]], str, list[str], dict[int, dict[str, Any]]]:
        base_tokens = estimate_text_tokens(system_prompt) + 64
        selected: dict[int, dict[str, Any]] = {}
        packed_keys: list[str] = []
        material: list[Any] = []
        topic_ids: dict[tuple[str, str], int] = {}
        anchors: dict[int, dict[str, Any]] = {}
        anchor_rows: list[Any] = []
        seen_anchor_keys: set[str] = set()
        content = ""
        for item in items:
            key = len(material) + 1
            topic = (item["domain"], item["topic"])
            topics = dict(topic_ids)
            section = topics.setdefault(topic, len(topics) + 1)
            entry = [
                key, section, item["vote"], item["engagement"],
                _clip_text(item["title"], 180), _clip_text(item.get("claim", ""), 200), _clip_text(item.get("excerpt", ""), 480),
            ]
            new_anchors: list[tuple[int, dict[str, Any], list[Any]]] = []
            scope_candidates = (
                readonly_by_scope.get((item["domain"], item["direction_id"], item["topic_branch"]), [])
                or readonly_by_scope.get((item["domain"], item["direction_id"], ""), [])
            )
            added_for_scope = 0
            for anc in scope_candidates:
                if anc["article_key"] in seen_anchor_keys or added_for_scope >= 4:
                    continue
                akey = -(len(anchor_rows) + len(new_anchors) + 1)
                arow = [
                    akey, section, anc["vote"], anc["engagement"],
                    _clip_text(anc["title"], 140), _clip_text(anc.get("takeaway") or anc.get("claim", ""), 160), _clip_text(anc.get("excerpt", ""), 220),
                ]
                new_anchors.append((akey, anc, arow))
                added_for_scope += 1

            def _build_payload(cur_entry: list[Any], cur_anchors: list[Any]) -> str:
                obj: dict[str, Any] = {
                    "rows": [*material, cur_entry],
                    "totals": [[number, *(totals[tk][v] for v in VOTES)] for tk, number in topics.items()],
                }
                if cur_anchors:
                    obj["readonly_rows"] = cur_anchors
                return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

            tentative_anchors = [*anchor_rows, *(a[2] for a in new_anchors)]
            packed = _build_payload(entry, tentative_anchors)
            if base_tokens + estimate_text_tokens(packed) > input_budget and new_anchors:
                tentative_anchors = anchor_rows
                new_anchors = []
                packed = _build_payload(entry, tentative_anchors)
            if base_tokens + estimate_text_tokens(packed) > input_budget:
                if material:
                    break
                fitted = ""
                for cap in (240, 120, 60):
                    shrunk = [key, section, item["vote"], item["engagement"], _clip_text(item["title"], 120), _clip_text(item.get("claim", ""), 120), _clip_text(item.get("excerpt", ""), cap)]
                    cand_packed = _build_payload(shrunk, anchor_rows)
                    if base_tokens + estimate_text_tokens(cand_packed) <= input_budget:
                        entry, packed, fitted = shrunk, cand_packed, cand_packed
                        break
                if not fitted:
                    break
            selected[key] = item
            packed_keys.append(item["article_key"])
            for akey, anc, arow in new_anchors:
                anchors[akey] = anc
                anchor_rows.append(arow)
                seen_anchor_keys.add(anc["article_key"])
            topic_ids, content = topics, packed
            material.append(entry)
        return selected, content, packed_keys, anchors

    def _invoke_batch(
        self,
        *,
        day: str,
        lease: str,
        remaining: list[dict[str, Any]],
        readonly_by_scope: dict[tuple[str, str, str], list[dict[str, Any]]],
        totals: dict[tuple[str, str], Counter[str]],
        sleep_cfg: dict[str, Any],
        requests_so_far: int,
    ) -> dict[str, Any]:
        budget = sleep_cfg["max_input_tokens"]
        samples, content, packed_keys, anchors = self._pack_batch(
            remaining, readonly_by_scope, totals, input_budget=budget,
        )
        if not samples:
            return {"status": "empty"}
        state: dict[str, Any] = {"samples": samples, "keys": packed_keys, "anchors": anchors, "content": content}
        outgoing = {s["id"] for s in samples.values()}
        if not self._checkpoint(day, lease, {"state": "started", "requests": requests_so_far}, outgoing=outgoing):
            return {"status": "model_authorization_revoked", "keys": packed_keys, "requests": 0, "input_tokens": 0, "output_tokens": 0, "estimated_input_tokens": 0}

        def prepare_messages(effective_budget: int) -> tuple[list[dict[str, str]], Any]:
            if effective_budget >= budget:
                return [{"role": "user", "content": content}], dict(state)
            sub_samples, sub_content, sub_keys, sub_anchors = self._pack_batch(
                remaining, readonly_by_scope, totals, input_budget=effective_budget,
            )
            if not sub_samples:
                return [], None
            state.update(samples=sub_samples, keys=sub_keys, anchors=sub_anchors, content=sub_content)
            return [{"role": "user", "content": sub_content}], dict(state)

        def validate_reply(text: str) -> Any:
            try:
                return self._decode(text, state["samples"], readonly_anchors=state["anchors"])
            except (ValueError, KeyError, TypeError) as exc:
                raise InvalidModelReview("睡梦模型输出不完整或格式无效", 502) from exc

        attempt_usage: dict[str, Any] = {}
        kwargs: dict[str, Any] = {
            "system": _PROMPT,
            "messages": [{"role": "user", "content": content}],
            "max_input_tokens": budget,
            "max_output_tokens": sleep_cfg["max_output_tokens"],
            "before_send": lambda db: self._authorize_review_attempt(db, day, lease, {s["id"] for s in state["samples"].values()}),
            "validate_reply": validate_reply,
            "attempt_usage": attempt_usage,
        }
        try:
            params = inspect.signature(self.model.invoke_bounded_review).parameters
            if "prepare_messages" in params:
                kwargs["prepare_messages"] = prepare_messages
            if "timeout_override" in params:
                kwargs["timeout_override"] = sleep_cfg["timeout_seconds"]
        except (TypeError, ValueError):
            pass
        try:
            response = self.model.invoke_bounded_review(**kwargs)
        except WorkspaceError as exc:
            with self.workspace.connection() as db:
                row = db.execute(
                    "SELECT json_extract(checkpoint_json,'$.requests') FROM sleep_review_runs WHERE day=? AND lease_id=?",
                    (day, lease),
                ).fetchone()
            attempts = attempt_usage.get("requests")
            if attempts is None:
                attempts = max(0, int((row[0] if row and row[0] is not None else requests_so_far)) - requests_so_far)
            status = (
                "model_authorization_revoked" if isinstance(exc, ReviewAuthorizationRevoked)
                else "invalid_model_review" if isinstance(exc, InvalidModelReview)
                else "degraded_no_llm" if exc.status in (403, 409, 429) and attempts == 0
                else "model_interrupted"
            )
            if status == "degraded_no_llm":
                self._checkpoint(day, lease, {"state": "unavailable"})
            return {
                "status": status, "keys": state["keys"], "requests": attempts, "error": str(exc)[:180],
                "input_tokens": attempt_usage.get("input_tokens", 0 if attempts == 0 else None),
                "output_tokens": attempt_usage.get("output_tokens", 0 if attempts == 0 else None),
                "estimated_input_tokens": attempt_usage.get("estimated_input_tokens", 0),
            }
        used_state = response.get("batch_context") or state
        used_samples, used_anchors = used_state["samples"], used_state.get("anchors") or {}
        validated = response.pop("validated", None)
        batch_res = self._decode_response(response, used_samples, used_anchors, validated=validated)
        if batch_res["status"] == "reviewed":
            self._checkpoint(day, lease, {"state": "received", "response": response, "samples": used_samples, "anchors": used_anchors})
        return batch_res

    @classmethod
    def _decode_response(
        cls,
        response: dict[str, Any],
        samples: dict[int, dict[str, Any]],
        anchors: dict[int, dict[str, Any]],
        *,
        validated: Any = None,
    ) -> dict[str, Any]:
        usage = {
            "requests": response.get("requests", 1),
            "input_tokens": response.get("input_tokens"),
            "output_tokens": response.get("output_tokens"),
            "estimated_input_tokens": response.get("estimated_input_tokens", 0),
        }
        keys = [s["article_key"] for s in samples.values()]
        try:
            reviews, plans, updates = validated if validated is not None else cls._decode(
                response["reply"], samples, readonly_anchors=anchors,
            )
        except (ValueError, KeyError, TypeError):
            return {"status": "invalid_model_review", "keys": keys, "error": "invalid_model_review", **usage}
        return {
            "status": "reviewed", "samples": samples, "keys": keys, "reviews": reviews, "plans": plans,
            "contributions": updates.get("contributions", []), "retire_rules": updates.get("retire_rules", []), **usage,
        }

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
            ingested_info = self._ingest_queue(day, cursor, cutoff, lease)
            if ingested_info is None:
                return
            ingested = ingested_info["ingested"]
            cursor = ingested_info["cursor"]
            needs_reconcile = ingested_info["needs_reconcile"]
            sleep_cfg = ingested_info["sleep_cfg"]
            with self.workspace.connection() as db:
                pending_items, readonly_by_scope, totals = self._load_queue_and_anchors(db, day)

            completed_batches: list[dict[str, Any]] = []
            failed_keys: list[str] = []
            last_error = ""
            terminal_status = "rules_only" if pending_items else "no_evidence"
            total_reqs = 0
            total_in: int | None = 0
            total_out: int | None = 0
            total_est = 0

            def _accum_usage(batch_res: dict[str, Any]) -> None:
                nonlocal total_reqs, total_in, total_out, total_est
                total_reqs += int(batch_res.get("requests") or 0)
                total_est += int(batch_res.get("estimated_input_tokens") or 0)
                bi, bo = batch_res.get("input_tokens"), batch_res.get("output_tokens")
                total_in = (total_in + bi) if (total_in is not None and bi is not None) else None
                total_out = (total_out + bo) if (total_out is not None and bo is not None) else None

            remaining = list(pending_items)
            if use_model and remaining:
                calls_budget = sleep_cfg["max_calls_per_night"]
                pending_map = {item["article_key"]: item["id"] for item in remaining}
                # 仅当崩溃前收到回执的全部反馈版本仍有效时才恢复，防旧评价覆盖改评。
                if checkpoint.get("state") == "received" and checkpoint.get("samples"):
                    ckpt_samples = {int(k): v for k, v in (checkpoint.get("samples") or {}).items()}
                    ckpt_anchors = {int(k): v for k, v in (checkpoint.get("anchors") or {}).items()}
                    if ckpt_samples and all(pending_map.get(s.get("article_key")) == s.get("id") for s in ckpt_samples.values()):
                        recovered = self._decode_response(checkpoint.get("response") or {}, ckpt_samples, ckpt_anchors)
                        if recovered["status"] == "reviewed":
                            completed_batches.append(recovered)
                            done_set = set(recovered["keys"])
                            remaining = [item for item in remaining if item["article_key"] not in done_set]
                            _accum_usage(recovered)
                            calls_budget = max(0, calls_budget - 1)

                for _ in range(calls_budget):
                    if not remaining:
                        break
                    batch_res = self._invoke_batch(
                        day=day, lease=lease, remaining=remaining,
                        readonly_by_scope=readonly_by_scope, totals=totals,
                        sleep_cfg=sleep_cfg, requests_so_far=total_reqs,
                    )
                    bstatus = batch_res["status"]
                    if bstatus == "empty":
                        break
                    _accum_usage(batch_res)
                    if bstatus != "reviewed":
                        failed_keys.extend(batch_res.get("keys") or [])
                        last_error = str(batch_res.get("error") or bstatus)
                        if not completed_batches:
                            terminal_status = bstatus
                        break
                    completed_batches.append(batch_res)
                    done_set = set(batch_res["keys"])
                    remaining = [item for item in remaining if item["article_key"] not in done_set]
                    terminal_status = "reviewed"
                if completed_batches:
                    terminal_status = "reviewed"

            all_samples: list[dict[str, Any]] = [
                sample for b in completed_batches for sample in b["samples"].values()
            ]
            all_reviews = [r for b in completed_batches for r in b["reviews"]]
            proposals = [p for b in completed_batches for p in b["plans"]]
            contributions = [c for b in completed_batches for c in b["contributions"]]
            retire_rules = list(dict.fromkeys(t for b in completed_batches for t in b.get("retire_rules", [])))
            result: dict[str, Any] = {
                "status": terminal_status,
                "ingested": ingested,
                "changed": ingested,
                "articles": 0,
                "pending_after": len(pending_items),
                "effective_changes": 0,
                "requests": total_reqs,
                "input_tokens": total_in,
                "output_tokens": total_out,
                "estimated_input_tokens": total_est,
                "calls_budget": sleep_cfg["max_calls_per_night"],
                "input_budget_tokens": sleep_cfg["max_input_tokens"],
                "reviews": [],
            }
            if last_error:
                result["error"] = last_error

            with self.workspace.connection(write=True) as db:
                if not db.execute("SELECT 1 FROM sleep_review_runs WHERE day=? AND lease_id=?", (day, lease)).fetchone():
                    return
                flags = self._sleep_flags(db)
                if flags.get("use_model") is not True and result["status"] == "reviewed":
                    proposals, contributions, retire_rules, all_reviews = [], [], [], []
                    all_samples = []
                    result["status"] = "model_authorization_revoked"
                active = ProfileStore._active(db) or {}
                scope = {d["id"]: d for d in (active.get("profile") or {}).get("discovery_directions", [])}

                # 提交阶段再次核验队列版本锁与有效反馈，确保完成标记与贡献严格原子一致。
                current_queue = {
                    r["article_key"]: (r["feedback_id"], r["status"], int(r["attempts"]))
                    for r in db.execute("SELECT article_key, feedback_id, status, attempts FROM sleep_review_items").fetchall()
                }
                live_samples = [s for s in all_samples if current_queue.get(s["article_key"], (None, None, 0))[:2] == (s["id"], "pending")]
                cited_fb_ids = {s["id"] for s in live_samples} | {
                    ref for obj in (*contributions, *proposals) for ref in (obj.get("feedback_ids") or ())
                }
                valid = UsageStore.valid_public_feedback_ids(db, cited_fb_ids)
                live_fb_ids = {s["id"] for s in live_samples if s["id"] in valid}
                reviewed_rows = [r for r in all_reviews if r["feedback_id"] in live_fb_ids]
                reviewed_map = {item["feedback_id"]: item for item in reviewed_rows}
                reviewed_articles = [
                    {
                        "feedback_id": s["id"], "candidate_id": s["candidate_id"], "url": s["url"],
                        "title": s["title"][:120], "verdict": s["vote"],
                        "rating": reviewed_map[s["id"]]["value"], "deeper": reviewed_map[s["id"]]["deeper"],
                    }
                    for s in live_samples if s["id"] in reviewed_map
                ]
                now = _now()
                now_dt = datetime.fromisoformat(now)
                db.executemany(
                    """UPDATE sleep_review_items SET status='reviewed', reviewed_day=?, attempts=attempts+1,
                       next_retry_at=NULL, last_error='', updated_at=?,
                       payload_json=CASE WHEN ?!='' THEN json_set(payload_json,'$.takeaway',?) ELSE payload_json END
                       WHERE article_key=? AND feedback_id=? AND status='pending'""",
                    [
                        (day, now, tk := str(reviewed_map[s["id"]].get("takeaway") or ""), tk, s["article_key"], s["id"])
                        for s in live_samples if s["id"] in reviewed_map
                    ],
                )
                db.executemany(
                    "UPDATE sleep_review_items SET attempts=attempts+1, next_retry_at=?, last_error=?, updated_at=? WHERE article_key=? AND status='pending'",
                    [
                        (
                            (now_dt + timedelta(minutes=min(240, 10 * (1 << min(current_queue.get(fkey, ("", "", 0))[2], 4))))).isoformat(timespec="microseconds"),
                            last_error[:180], now, fkey,
                        )
                        for fkey in dict.fromkeys(failed_keys)
                    ],
                )
                result["reviews"], result["articles"] = reviewed_rows, len(reviewed_articles)

                cooled = self._audit_recent_query_roi(db, day)
                plans = []
                local_plans = self._local_search_plans(
                    (sample for sample in live_samples if sample["id"] in valid), scope,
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
                verified = [
                    {**entry, "day": day, "expires_on": (datetime.fromisoformat(day) + timedelta(days=30)).date().isoformat()}
                    for entry in contributions if set(entry["feedback_ids"]) <= valid
                    and (not entry["direction_id"] or entry["direction_id"] in scope)
                ]
                direction_depths = {}
                if self.taste is not None:
                    current = self.taste.current(connection=db)
                    result["taste_revision"] = current["revision"]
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
                if self.taste is not None and (reviewed_articles or needs_reconcile or plans or terminal_status == "degraded_no_llm" or not use_model):
                    consolidated = self.taste.consolidate_from_sleep(
                        sleep_day=day, reviewed_articles=reviewed_articles,
                        taste_updates={"contributions": verified, "retire_rules": retire_rules},
                        searches_spawned=plans, source_signals=self.compute_source_signals(day, connection=db),
                        connection=db, fit_calibration=(result["status"] == "reviewed" and len(reviewed_articles) > 0),
                    )
                    changelog = consolidated.get("change_log") or {}
                    result.update(
                        taste_revision=consolidated["revision"],
                        change_log=changelog,
                        effective_changes=int(changelog.get("effective_changes", len(verified) + len(plans))),
                        replay_gate=changelog.get("replay_gate") or {},
                    )
                pending_after = db.execute(
                    "SELECT COUNT(*) FROM sleep_review_items WHERE status='pending' AND attempts<?",
                    (_MAX_ITEM_ATTEMPTS,),
                ).fetchone()[0]
                result["pending_after"] = int(pending_after)
                db.execute("""UPDATE sleep_review_runs SET finished_at=?,cursor_at=?,cursor_id=?,result_json=?,
                            lease_id=NULL,checkpoint_json=NULL WHERE day=? AND lease_id=?""",
                           (_now(), cursor["at"], cursor["id"], _json(result), day, lease))
            runlog.log(
                "SLEEP", "consolidate", result["status"],
                day=day, ingested=ingested, reviewed=result["articles"],
                pending=result["pending_after"], effective=result["effective_changes"],
                requests=total_reqs, in_tok=total_in, out_tok=total_out,
            )
        except Exception:
            LOGGER.exception("睡梦巩固未发布 day=%s", day)
            now = _now()
            retry = (datetime.fromisoformat(now) + timedelta(minutes=10)).isoformat(timespec="microseconds")
            with self.workspace.connection(write=True) as db:
                db.execute("""UPDATE sleep_review_runs SET finished_at=?,lease_id=NULL,
                           retry_at=CASE WHEN attempts<4 THEN ? ELSE NULL END,result_json=?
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

    @staticmethod
    def _decode(
        reply: str,
        samples: dict[int, dict[str, Any]],
        *,
        readonly_anchors: dict[int, dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        anchors = readonly_anchors or {}
        value = parse_json_block(reply)
        if not isinstance(value, dict) or not isinstance(value.get("reviews"), list) or not isinstance(value.get("searches"), list):
            raise ValueError("invalid review")
        decisions: dict[int, tuple[str, bool, str]] = {}
        for item in value["reviews"]:
            if not isinstance(item, list) or len(item) not in (3, 4) or type(item[0]) is not int:
                continue
            if item[0] in anchors:
                continue
            if item[0] not in samples:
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
            takeaway = _clip_text(item[3], 160) if len(item) >= 4 and isinstance(item[3], str) else ""
            decisions[item[0]] = (level, deeper, takeaway)
        if decisions.keys() != samples.keys():
            raise ValueError("incomplete review")
        reviews = [
            {"feedback_id": samples[key]["id"], "value": level, "deeper": deeper, **({"takeaway": takeaway} if takeaway else {})}
            for key, (level, deeper, takeaway) in decisions.items()
        ]
        all_rows = {**samples, **anchors}

        def supporting(item: Any, allowed: set[str], *, require_current: bool = True) -> list[dict[str, Any]]:
            if not isinstance(item, dict) or not isinstance(item.get("refs"), list) or not item["refs"]:
                return []
            keys = item["refs"]
            if any(type(key) is not int or key not in all_rows or all_rows[key]["vote"] not in allowed for key in keys):
                return []
            if require_current and not any(key in samples for key in keys):
                return []
            rows = [all_rows[key] for key in dict.fromkeys(keys)]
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
            return reviews, plans, {"contributions": contributions, "retire_rules": []}
        positive_terms_by_domain: dict[str, set[str]] = defaultdict(set)
        positive_domains: set[str] = set()
        for row in all_rows.values():
            if row["vote"] in ("high_value", "useful"):
                positive_domains.add(row["domain"])
                positive_terms_by_domain[row["domain"]].update(row["normalized_terms"])
        shallow_domains = {row["domain"] for row in all_rows.values() if row["vote"] == "too_shallow"}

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
                domain = refs[0]["domain"]
                branches = {r.get("topic_branch") or "" for r in refs}
                branch = next(iter(branches)) if len(branches) == 1 and next(iter(branches)) else ""
                has_subscope = bool(refs[0]["direction_id"] or branch)
                neg_min_refs = 2 if (has_subscope or domain not in positive_domains) else 3
                binding = {
                    "kind": kind,
                    "direction_id": refs[0]["direction_id"],
                    "domain": domain,
                    "topic_branch": branch,
                    "feedback_ids": [row["id"] for row in refs],
                }
                if kind == "concept":
                    term = normalize_concept(str(item.get("term") or ""))
                    if not term:
                        continue
                    if polarity == "suppress" and (len(refs) < neg_min_refs or term in positive_terms_by_domain[domain]):
                        continue
                    if all(_term_grounded(term, row) for row in refs):
                        contributions.append({**binding, "term": term, "polarity": polarity})
                elif kind == "depth":
                    try:
                        delta = max(-0.4, min(0.5, float(item.get("delta") or 0)))
                    except (TypeError, ValueError):
                        continue
                    if delta >= 0.05 and any(row["vote"] == "too_shallow" for row in refs):
                        contributions.append({**binding, "delta": round(delta, 2), "reason": "有效阅读深度反馈"})
                    elif delta <= -0.05 and len(refs) >= 2 and all(row["vote"] == "high_value" for row in refs) and domain not in shallow_domains:
                        contributions.append({**binding, "delta": round(delta, 2), "reason": "高质量深度信号微调"})
                else:
                    text = str(item.get("text") or "").strip()[:240]
                    pol = item.get("polarity")
                    aligned = {"irrelevant"} if pol == "suppress" else {"high_value", "useful"}
                    min_refs = neg_min_refs if pol == "suppress" else 2
                    if pol in ("prefer", "suppress") and len(refs) >= min_refs and text and all(row["vote"] in aligned for row in refs):
                        contributions.append({**binding, "text": text, "polarity": pol, "evidence": "独立公开反馈"})
        retire_rules = [
            str(item.get("text") or "").strip()[:240]
            for item in (updates.get("retire_rules") or [])[:4]
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        return reviews, plans, {"contributions": contributions, "retire_rules": retire_rules}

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
        result.setdefault("ingested", result.get("changed", 0))
        pending_now = db.execute(
            "SELECT COUNT(*) FROM sleep_review_items WHERE status='pending' AND attempts<?",
            (_MAX_ITEM_ATTEMPTS,),
        ).fetchone()[0]
        result.setdefault("pending_after", int(pending_now))
        result["pending_now"] = int(pending_now)
        result.setdefault("effective_changes", int((result.get("change_log") or {}).get("effective_changes", 0)))
        result.setdefault("replay_gate", (result.get("change_log") or {}).get("replay_gate") or {})
        return {"day": day, "running": run["finished_at"] is None, "retry_at": run["retry_at"], **result, "searches": searches}
