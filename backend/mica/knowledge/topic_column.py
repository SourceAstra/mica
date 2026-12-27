"""从知识专栏提炼研究问题并绑定版本化依据。"""

import hashlib
import json
import re
from concurrent.futures import Future
from threading import Lock
from typing import Any

from mica.knowledge import material_catalog as catalog
from mica.knowledge.cancellation import check_cancelled
from mica.knowledge.output_language import instruction, read_value as read_language
from mica.knowledge.relations import index_pages_by_source, is_near_dup_title, item_reading_briefs, load_active_pages
from mica.knowledge.sources import MAX_EXTRA_KEYWORDS, normalize_keywords
from mica.knowledge.topic_column_prompts import RESEARCH_USES, SUGGEST, research_prompt
from mica.knowledge.usage import canonical_signal_url
from mica.knowledge.workspace import WorkspaceError, _id, _json, _now
from mica.llm.runtime import estimate_payload_tokens, parse_model_object

_MAX_INPUT = 5200
_EMPTY_REASONS = {"insufficient_evidence", "covered", "no_open_question"}
_TIERS = {"human_verified": 3, "ai_anchored": 2, "archived_vault": 1}
_ACTIVE = f"""{catalog.SCOPES['active']}
    AND COALESCE(json_extract(ir.metadata,'$.status'),'') NOT IN ('withdrawn','revoked','deleted')
    AND NOT COALESCE(json_extract(ir.metadata,'$.withdrawn'),0)"""
_ITEMS = f"FROM items i JOIN item_revisions ir ON ir.revision_id=i.revision_id {catalog.JOIN}"
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS topic_column_suggest_cache (
        column_name TEXT PRIMARY KEY, snapshot_hash TEXT NOT NULL, result_id TEXT NOT NULL,
        payload_json TEXT NOT NULL, updated_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS topic_research_scope (
        branch_id TEXT PRIMARY KEY REFERENCES domain_branches(id) ON DELETE CASCADE,
        scope_json TEXT NOT NULL CHECK(json_valid(scope_json)))""",
)


def match_key(domain: str, name: str) -> str:
    return f"{domain.strip().casefold()}::{name.strip().casefold()}"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _space(value: str) -> str:
    return " ".join(value.split())


def _brief(kind: str, parts: list[str]) -> str:
    cap = 220 if kind in ("reading", "external") else 150
    result = ""
    for part in parts:
        for unit in re.split(r"(?<=[。！？!?])|(?<=\.)\s+|\n+", part):
            candidate = _space(f"{result} {unit}")
            if len(candidate) <= cap:
                result = candidate
    return result


def _read_docs(db, column: str, ids: list[str] | None = None) -> list[dict[str, Any]]:
    if ids == []:
        return []
    filter_ids = f" AND i.id IN ({','.join('?' for _ in ids)})" if ids else ""
    rows = db.execute(
        f"""SELECT i.id,i.revision_id,i.updated_at,ir.metadata {_ITEMS}
            WHERE {_ACTIVE} AND {catalog.DOMAIN}{filter_ids} ORDER BY i.updated_at DESC,i.id""",
        (*catalog.domain_args(column), *(ids or [])),
    ).fetchall()
    reports = item_reading_briefs(db, [r["id"] for r in rows], current_only=True)
    has_pages = db.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_pages'").fetchone()
    pages = index_pages_by_source(load_active_pages(db)) if has_pages and ids is None else {}
    docs = []
    for row in rows:
        meta = json.loads(row["metadata"])
        kind, reading = reports.get(row["id"], ("", ("", [])))
        brief = _brief(kind, [reading[0], *reading[1]])
        if not brief:
            for kind in ("summary", "excerpt"):
                brief = _brief(kind, [str(meta.get(kind) or "")])
                if brief:
                    break
        page = pages.get(row["id"]) or {}
        docs.append({
            "id": row["id"], "revision_id": row["revision_id"], "updated_at": row["updated_at"],
            "title": _space(str(meta.get("title") or ""))[:200], "brief": brief, "brief_kind": kind,
            "visibility": "public_source" if meta.get("visibility") == "public_source" and kind != "external" else "local_only",
            "trust_tier": page.get("trust_tier") or meta.get("trust_tier") or "archived_vault",
            "source_hash": meta.get("source_sha256") or "", "url": canonical_signal_url(meta.get("origin_url") or "") or "",
        })
    return docs


def _sample(docs):
    ranked = sorted((d for d in docs if d["brief"]), key=lambda d: (
        d["brief_kind"] in ("reading", "external"), _TIERS.get(d["trust_tier"], 1), d["updated_at"], d["id"],
    ), reverse=True)
    seen = set()
    titles: list[str] = []
    tokens: list[set[str]] = []
    unique = []
    for doc in ranked:
        origin = doc["url"]
        identity = doc["source_hash"] or origin or doc["id"]
        if identity in seen:
            continue
        if is_near_dup_title(doc["title"], titles, tokens):
            continue
        seen.add(identity)
        unique.append(doc)
    head = unique[:20]
    origins = {d["url"] for d in head if d["url"]}
    tail = sorted(unique[20:], key=lambda d: (d["url"] not in origins, d["updated_at"], d["id"]), reverse=True)
    return head + tail[:8]


def read_scope(db, branch_id: str, column: str):
    if not catalog.scope_table(db):
        return None
    row = db.execute("SELECT scope_json FROM topic_research_scope WHERE branch_id=?", (branch_id,)).fetchone()
    if row is None:
        return None
    scope = json.loads(row[0])
    if scope.get("v") != 1:
        raise WorkspaceError("专题研究范围版本不受支持", 409)
    refs = scope["refs"]
    docs = {d["id"]: d for d in _read_docs(db, column, [r["item_id"] for r in refs])} if column and not scope.get("retired") else {}
    evidence = []
    for ref in refs:
        doc = docs.get(ref["item_id"])
        if (not doc or doc["revision_id"] != ref["revision_id"] or doc["brief_kind"] != ref["brief_kind"]
                or doc["visibility"] != ref["visibility"] or _digest(doc["brief"]) != ref["brief_hash"]):
            continue
        quote = doc["brief"][ref["start"]:ref["end"]]
        evidence.append({**doc, "summary": quote, "quote": quote})
    return {**scope, "evidence": evidence, "stale": bool(scope.get("retired")) or len(evidence) != len(refs)}


def _checked_candidate(value, docs, names, questions, domain):
    limits = {"name": 60, "angle": 160, "test": 200}
    if not isinstance(value, dict) or value.keys() != {*limits, "keywords", "evidence"}:
        return None
    strings = {k: _space(value[k]) if isinstance(value[k], str) else "" for k in limits}
    raw = value["keywords"]
    if (any(not 0 < len(strings[k]) <= n for k, n in limits.items())
            or not isinstance(raw, list) or not 1 <= len(raw) <= MAX_EXTRA_KEYWORDS
            or any(not isinstance(k, str) or not 0 < len(_space(k)) <= 120 for k in raw)):
        return None
    key = match_key(domain, strings["name"])
    question = strings["angle"].casefold()
    evidence = value["evidence"]
    if key in names or question in questions or not isinstance(evidence, list) or not 1 <= len(evidence) <= 4:
        return None
    refs, seen = [], set()
    for entry in evidence:
        if not isinstance(entry, dict) or entry.keys() != {"id", "quote"}:
            return None
        idx, quote = entry["id"], entry["quote"]
        if type(idx) is not int or not 1 <= idx <= len(docs) or idx in seen or not isinstance(quote, str):
            return None
        quote = _space(quote)
        doc = docs[idx - 1]
        start = doc["brief"].find(quote)
        if start < 0 or not 0 < len(quote) <= 120:
            return None
        seen.add(idx)
        refs.append({
            "item_id": doc["id"], "revision_id": doc["revision_id"], "title": doc["title"],
            "brief_kind": doc["brief_kind"], "visibility": doc["visibility"], "brief_hash": _digest(doc["brief"]),
            "start": start, "end": start + len(quote), "quote": quote,
        })
    names.add(key)
    questions.add(question)
    return {**strings, "candidate_id": _id(), "keywords": normalize_keywords([_space(k) for k in raw]), "evidence": refs}


class TopicColumnService:
    def __init__(self, workspace, branches, settings):
        self.workspace, self.branches, self.settings = workspace, branches, settings
        self._lock = Lock()
        self._requests: dict[tuple[str, str, bool], Future] = {}

    @staticmethod
    def open(db):
        for sql in _SCHEMA:
            db.execute(sql)

    def columns(self):
        with self.workspace.connection() as db:
            return [
                {"topic": r[0], "domain": r[1], "count": r[2]}
                for r in db.execute(f"""
                    SELECT l.topic,l.domain,(SELECT COUNT(*) {_ITEMS} WHERE {_ACTIVE}
                    AND {catalog.DOMAIN.replace('?', 'l.topic')}) AS n
                    FROM library_topics l WHERE l.topic NOT IN ('未分类','历史情报') AND l.topic NOT LIKE '旧版%'
                    AND n>0 ORDER BY n DESC,l.topic
                """)
            ]

    def _snapshot(self, db, column, count, language, public_only, research_use, public_goal):
        domain = db.execute("SELECT domain FROM library_topics WHERE topic=?", (column,)).fetchone()
        if not domain or column == "未分类" or column == "历史情报" or column.startswith("旧版"):
            raise WorkspaceError("知识专栏不存在或已归档", 404)
        domain = domain[0]
        docs = _read_docs(db, column)
        scopes = {r[0]: json.loads(r[1]) for r in db.execute("SELECT branch_id,scope_json FROM topic_research_scope")}
        branches = [b for b in self.branches.list(include_archived=True, db=db)
                    if b["column_name"] == column or b["domain"] in (column, domain)]
        previous = []
        for branch in branches:
            scope = scopes.get(branch["id"])
            fields = {"angle": scope["angle"]} if scope else {"keywords": branch["keywords"]}
            # 排重用名称/关键词属公开上下文；只有已立项 scope 显式标记私有才继承私有边界
            previous.append(({"name": branch["name"], **fields}, bool(scope and scope["private"])))
        selected = _sample([d for d in docs if d["visibility"] == "public_source"] if public_only else docs)
        system = research_prompt(SUGGEST, research_use, "suggest")
        payload = {"column_name": column, "max_topics": count, **({"public_goal": public_goal} if public_goal else {}),
                   "existing_topics": [topic for topic, private in previous if not public_only or not private]}
        while True:
            payload["documents"] = [
                {"id": i, **{k: d[k] for k in ("title", "brief_kind", "brief")}} for i, d in enumerate(selected, 1)
            ]
            messages = [{"role": "user", "content": _json(payload)}]
            if not selected or estimate_payload_tokens({"system": system + "\n\n" + instruction(language), "messages": messages}) <= _MAX_INPUT:
                break
            if len(selected) == 1:
                raise WorkspaceError("专题提炼输入超出预算", 422)
            selected.pop()
        private = not public_only and (any(d["visibility"] != "public_source" for d in selected)
                                       or any(private for _, private in previous))
        names = {match_key(domain, b["name"]) for b in branches}
        questions = {_space(p["angle"]).casefold() for p, _ in previous if "angle" in p}
        digest = _digest(_json([3, system, research_use, language, domain, public_only, private, payload, selected, sorted(names), sorted(questions)]))
        return digest, domain, len(docs), selected, private, names, questions, messages, system

    @staticmethod
    def _cached(db, column):
        return db.execute("SELECT * FROM topic_column_suggest_cache WHERE column_name=?", (column,)).fetchone()

    def suggest_from_column(self, **params):
        return list(self.suggest_events(**params))[-1]["result"]

    def suggest_events(self, *, column_name, count=4, refresh=False, privacy_mode="default",
                       research_use="engineering", public_goal=""):
        if not column_name or type(count) is not int or not 1 <= count <= 5 or type(refresh) is not bool:
            raise WorkspaceError("请选择专栏，并指定 1–5 个候选的上限", 422)
        if privacy_mode not in ("default", "public_only", "allow_once"):
            raise WorkspaceError("专题提炼的隐私选项无效", 422)
        if not isinstance(research_use, str) or research_use not in RESEARCH_USES:
            raise WorkspaceError("研究用途无效", 422)
        if not isinstance(public_goal, str) or len(public_goal) > 200:
            raise WorkspaceError("公开研究目标最多 200 字符", 422)
        public_goal = _space(public_goal)
        public_only = privacy_mode == "public_only"
        allow_local = privacy_mode == "allow_once"
        yield {"type": "progress", "phase": "prepare"}
        check_cancelled()
        language = self.settings.get_output_language()["value"]["language"]
        snapshot_args = (column_name, count, language, public_only, research_use, public_goal)
        with self.workspace.connection() as db:
            db.execute("BEGIN")
            snapshot = self._snapshot(db, *snapshot_args)
            old = self._cached(db, column_name)
        digest, domain, total, docs, private, names, questions, messages, system = snapshot
        if old and old["snapshot_hash"] == digest and not refresh:
            yield {"type": "done", "result": self._view(json.loads(old["payload_json"]), total, cached=True)}
            return

        key = (column_name, digest, allow_local)
        with self._lock:
            pending = self._requests.get(key)
            if pending is None:
                self._requests[key] = future = Future()
        if pending is not None:
            if docs:
                yield {"type": "progress", "phase": "model"}
            yield {"type": "done", "result": pending.result()}
            return

        def recheck(db):
            check_cancelled()
            current = self._cached(db, column_name)
            if ((current["result_id"] if current else None) != (old["result_id"] if old else None)
                    or read_language(db)["language"] != language
                    or self._snapshot(db, *snapshot_args)[0] != digest):
                raise WorkspaceError("专栏资料、专题或语言设置已更新，请重新提炼", 409)

        def validate(raw):
            parsed = parse_model_object(raw, topics=list)
            topics, reason = parsed["topics"], parsed.get("empty_reason")
            if not topics and isinstance(reason, str) and reason in _EMPTY_REASONS:
                return [], reason, 0
            if not topics or len(topics) > count or reason != "":
                raise WorkspaceError("专题提炼返回结构无效", 502)
            known_names, known_questions = names.copy(), questions.copy()
            candidates = [c for topic in topics if (c := _checked_candidate(topic, docs, known_names, known_questions, domain))]
            if not candidates:
                raise WorkspaceError("专题提炼未返回可核验的候选", 502)
            return candidates, "", len(topics) - len(candidates)

        try:
            if docs:
                yield {"type": "progress", "phase": "model"}
                reply = self.settings.invoke_pool_model(
                    app="research", usage_app="research", has_local_only=private, allow_local=allow_local,
                    require_complete=True, max_input_tokens=_MAX_INPUT, validate_reply=validate,
                    system=system, messages=messages, before_send=recheck,
                )
                candidates, reason, rejected = reply.get("validated") or validate(reply["reply"])
                yield {"type": "progress", "phase": "save"}
            else:
                candidates, reason, rejected = [], "insufficient_evidence", 0
            check_cancelled()
            result = {
                "column_name": column_name, "domain": domain, "result_id": _id(), "sampled_docs": len(docs),
                "candidates": candidates, "empty_reason": reason, "rejected_count": rejected,
                "private": private, "public_only": public_only, "count": count, "language": language,
                "research_use": research_use, "public_goal": public_goal,
                "input_ids": [d["id"] for d in docs],
            }
            with self.workspace.connection(write=True, deferred=True) as db:
                recheck(db)
                db.execute("INSERT OR REPLACE INTO topic_column_suggest_cache VALUES (?,?,?,?,?)",
                           (column_name, digest, result["result_id"], _json(result), _now()))
            view = self._view(result, total)
            future.set_result(view)
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with self._lock:
                del self._requests[key]
        yield {"type": "done", "result": view}

    @staticmethod
    def _view(result, total, *, cached=False):
        view = {k: v for k, v in result.items() if k not in ("count", "language", "input_ids")}
        view["candidates"] = [
            {**c, "evidence": [{k: r[k] for k in ("item_id", "title", "brief_kind", "quote")} for r in c["evidence"]]}
            for c in result["candidates"]
        ]
        return {**view, "total_docs": total, "cached": cached}

    def create_from_column(self, *, column_name, result_id, candidate_ids):
        if (not column_name or not result_id or not isinstance(candidate_ids, list) or not 1 <= len(candidate_ids) <= 5
                or any(not isinstance(cid, str) or not cid for cid in candidate_ids) or len(set(candidate_ids)) != len(candidate_ids)):
            raise WorkspaceError("请选择有效且不重复的候选专题", 422)
        with self.workspace.connection(write=True, deferred=True) as db:
            language = read_language(db)["language"]
            row = self._cached(db, column_name)
            if not row or row["result_id"] != result_id:
                raise WorkspaceError("建议已更新，请重新提炼", 409)
            result = json.loads(row["payload_json"])
            research_use = result.get("research_use", "")
            public_goal = result.get("public_goal", "")
            snapshot = self._snapshot(db, column_name, result["count"], language,
                                      result.get("public_only", False), research_use, public_goal)
            if snapshot[0] != row["snapshot_hash"]:
                raise WorkspaceError("专栏资料或专题已更新，请重新提炼", 409)
            candidates = {c["candidate_id"]: c for c in result["candidates"]}
            if not all(cid in candidates for cid in candidate_ids):
                raise WorkspaceError("候选专题不属于该次提炼", 422)
            created = []
            for cid in candidate_ids:
                c = candidates[cid]
                branch = self.branches.create(domain=result["domain"], name=c["name"], keywords=c["keywords"],
                                              column_name=column_name, db=db, reject_existing=True)
                refs = [{k: v for k, v in r.items() if k not in ("quote", "title")} for r in c["evidence"]]
                scope = {"v": 1, "angle": c["angle"], "test": c["test"], "refs": refs,
                         "private": result["private"], "input_ids": result["input_ids"],
                         "research_use": research_use, "public_goal": public_goal}
                db.execute("INSERT INTO topic_research_scope VALUES (?,?)", (branch["id"], _json(scope)))
                created.append(branch)
            db.execute("DELETE FROM topic_column_suggest_cache WHERE column_name=?", (column_name,))
        return created
