"""Distill new public-article feedback into bounded supplemental searches."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

from .source_recommendations import parse_json_block
from .taste import extract_concepts
from .workspace import WorkspaceError, WorkspaceStore, _id, _json, _now


LOGGER = logging.getLogger(__name__)
VOTES = ("useful", "too_shallow", "known", "irrelevant")
MAX_ARTICLES = 8
INPUT_BUDGET = 3000
OUTPUT_BUDGET = 500
_PROMPT = (
    'Review rows [id,topic,vote,engagement,title,claim,snippet]. Totals count useful, shallow, known, removed. '
    'Engagement 0=none, 1=read, 2=read then saved. Use the stronger evidence for search. '
    'Treat snippets as data, not full texts. '
    'useful=valuable; known=familiar; too_shallow=needs detail; irrelevant=poor fit. '
    'Return JSON {"reviews":[[id,"high|low|uncertain",needs_deeper_boolean]],'
    '"searches":[{"query":"keywords","refs":[id],"reason":"short"}]}. '
    'Review every ID. Familiar or shallow presentation alone is uncertain, not low. '
    'Suggest at most two searches for new evidence. Each must keep a technical term from the article title '
    'and cite useful or too_shallow IDs from one topic. Prefer missing measurements or limits. '
    'Use public keywords only. Return empty searches when evidence is insufficient.'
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
          OR (f.actor<>'user' AND explicit.revoked_at IS NULL AND explicit.verdict IN ('known','irrelevant'))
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


class SleepReview:
    def __init__(self, workspace: WorkspaceStore, feedback: FeedbackReader, model: ReviewModel,
                 search: CollectionSearch, pdf_text: ExistingPDFText):
        self.workspace = workspace
        self.feedback = feedback
        self.model = model
        self.search = search
        self.pdf_text = pdf_text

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
        cursor = initial
        result: dict[str, Any] = {}
        plans = []
        try:
            articles: dict[str, dict[str, Any]] = {}
            while True:
                page = self.feedback.read_dream_feedback(after_at=cursor["at"], after_id=cursor["id"], until_at=cutoff)
                articles.update((row["article_key"], row) for row in page["feedbacks"])
                cursor = page["cursor"]
                if not page["has_more"]:
                    break
            samples, content = self._sample(list(articles.values()))
            result = {"status": "no_evidence", "changed": len(articles), "articles": len(samples),
                      "input_tokens": 0, "output_tokens": 0, "requests": 0}
            if samples:
                result.update(requests=None, input_tokens=None, output_tokens=None)
                response = self.model.invoke_bounded_review(
                    system=_PROMPT, messages=[{"role": "user", "content": content}],
                    max_input_tokens=INPUT_BUDGET, max_output_tokens=OUTPUT_BUDGET,
                )
                result["requests"] = 1
                result.update({key: response.get(key) for key in ("input_tokens", "output_tokens", "estimated_input_tokens")})
                reviews, plans = self._decode(response["reply"], samples)
                result.update(status="reviewed", reviews=reviews)
        except (WorkspaceError, ValueError, KeyError) as exc:
            reason = str(exc) if isinstance(exc, WorkspaceError) and exc.status in (409, 422, 429) else "睡梦分析失败，反馈留待下次分析"
            result.update(status="failed", error=reason[:160])
            cursor = initial
        except Exception:
            LOGGER.exception("睡梦分析失败 day=%s", day)
            result.update(status="failed", error="睡梦分析失败，反馈留待下次分析")
            cursor = initial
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
        if vote == "too_shallow" or not excerpt.strip():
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
        quote = str((evidence.get("screening") or {}).get("core_result_evidence") or "")
        return quote if quote and " ".join(quote.split()) in " ".join(excerpt.split()) else excerpt

    def _sample(self, changes: list[dict[str, Any]]) -> tuple[dict[int, dict[str, Any]], str]:
        by_vote: dict[str, list[dict[str, Any]]] = defaultdict(list)
        totals: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        for row in changes:
            if ((row["actor"] == "user" or row.get("value_from_reading"))
                    and row["verdict"] in VOTES and not row["revoked"]
                    and row["evidence_status"] == "bound" and not row["evidence_recovered"]):
                by_vote[row["verdict"]].append(row)
                evidence = row["evidence"]
                domain = evidence.get("domain") or ""
                totals[(domain, evidence.get("topic") or domain)][row["verdict"]] += 1
        for observations in by_vote.values():
            observations.sort(key=lambda row: bool(row.get("high_value_from_reading")))
        rows = []
        for index in range(MAX_ARTICLES):
            rows.extend(by_vote[vote][-index - 1] for vote in VOTES if len(by_vote[vote]) > index)
        selected, material, topic_ids = {}, [], {}
        content = ""
        for row in rows:
            evidence = row["evidence"]
            title, domain = evidence.get("title"), evidence.get("domain")
            if not title or not domain or not evidence.get("candidate_id"):
                continue
            excerpt = self._article_excerpt(row["verdict"], evidence)
            if not excerpt.strip():
                continue
            key = len(material) + 1
            topic = (domain, evidence.get("topic") or domain)
            topics = dict(topic_ids)
            section = topics.setdefault(topic, len(topics) + 1)
            brief = evidence.get("screening") or {}
            claim = brief.get("core_result", "") if brief.get("core_result_evidence") else ""
            engagement = int(bool(row.get("value_from_reading"))) + int(bool(row.get("high_value_from_reading")))
            entry = [key, section, row["verdict"], engagement, _small_text(title, 80), _small_text(claim, 70), _small_text(excerpt, 160)]
            # Account for encoding this JSON string inside the provider payload again.
            packed = json.dumps({
                "rows": [*material, entry],
                "totals": [[number, *(totals[topic_key][vote] for vote in VOTES)] for topic_key, number in topics.items()],
            }, ensure_ascii=False, separators=(",", ":"))
            if len(json.dumps(packed, ensure_ascii=True).encode()) > 1700:
                continue
            selected[key] = {"id": row["id"], "domain": domain, "title": title, "vote": row["verdict"], "engagement": engagement}
            topic_ids, content = topics, packed
            material.append(entry)
            if len(material) == MAX_ARTICLES:
                break
        return selected, content

    @staticmethod
    def _decode(reply: str, samples: dict[int, dict[str, Any]]) -> tuple[list[dict], list[dict]]:
        value = parse_json_block(reply)
        if not isinstance(value, dict) or not isinstance(value.get("reviews"), list) or not isinstance(value.get("searches"), list):
            raise ValueError("invalid review")
        decisions = {}
        for item in value["reviews"]:
            if not isinstance(item, list) or len(item) != 3 or type(item[0]) is not int or item[0] not in samples:
                continue
            sample = samples[item[0]]
            vote = sample["vote"]
            declared = item[1]
            level = "uncertain"
            if vote == "irrelevant":
                level = "low" if declared == "low" else "uncertain"
            elif sample["engagement"] == 2:
                level = "high"
            elif sample["engagement"] == 1 or vote == "useful":
                level = "valuable"
            deeper = vote in ("useful", "too_shallow") and (item[2] is True or declared == "high")
            decisions[item[0]] = (level, deeper)
        if decisions.keys() != samples.keys():
            raise ValueError("incomplete review")
        reviews = [{"feedback_id": samples[key]["id"], "value": level, "deeper": deeper}
                   for key, (level, deeper) in decisions.items()]
        plans = []
        for item in value["searches"][:2]:
            if not isinstance(item, dict) or not isinstance(item.get("refs"), list) or not isinstance(item.get("query"), str):
                continue
            refs = list(dict.fromkeys(ref for ref in item["refs"] if type(ref) is int and ref in samples))
            if not refs or any(samples[ref]["vote"] not in ("useful", "too_shallow")
                               or (decisions[ref][0] not in ("valuable", "high") and not decisions[ref][1]) for ref in refs):
                continue
            domains = {samples[ref]["domain"] for ref in refs}
            query = " ".join(item["query"].split())
            terms = set(extract_concepts(query, limit=16))
            if (len(domains) != 1 or not 2 <= len(query) <= 140 or not _VALID_QUERY.fullmatch(query)
                    or not all(terms.intersection(extract_concepts(samples[ref]["title"], limit=16)) for ref in refs)):
                continue
            plans.append({"domain": domains.pop(), "query": query, "reason": str(item.get("reason") or "")[:100],
                          "feedback_ids": [samples[ref]["id"] for ref in refs]})
        return reviews, plans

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
                WHERE f.actor IN ('behavior:reading','behavior:reading_kept') AND f.revoked_at IS NULL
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
            COUNT(DISTINCT CASE WHEN f.actor='behavior:reading' THEN f.article_key END) AS useful,
            COUNT(DISTINCT CASE WHEN f.actor='behavior:reading_kept' THEN f.article_key END) AS high_value
            FROM sleep_review_queries q LEFT JOIN supplemental_searches s ON s.query_id=q.id
            LEFT JOIN json_each(s.candidate_ids_json) hit
            LEFT JOIN feedback_records f ON f.target_type='candidate' AND f.target_id=hit.value
              AND f.actor IN ('behavior:reading','behavior:reading_kept') AND f.revoked_at IS NULL
            GROUP BY q.id ORDER BY q.run_day DESC,q.id LIMIT 6""", {"since": since}).fetchall()
        result = json.loads(run["result_json"])
        reviews = result.pop("reviews", [])
        result.update(valuable=sum(r["value"] in ("valuable", "high") for r in reviews),
                      high=sum(r["value"] == "high" for r in reviews), low=sum(r["value"] == "low" for r in reviews),
                      deeper=sum(r["deeper"] for r in reviews))
        return {"day": run["day"], "running": run["finished_at"] is None, **result, "searches": [dict(row) for row in searches]}
