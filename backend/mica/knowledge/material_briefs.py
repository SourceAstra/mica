"""本机资料提要与正文定位，独立于人工核对和知识发布。"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterator

from .output_language import DEFAULT as DEFAULT_LANGUAGE
from .worker_settings import get_settings as get_worker_settings

if TYPE_CHECKING:
    from .workspace import WorkspaceStore

VERSION = 1
MATERIAL_TABLE = """CREATE TABLE IF NOT EXISTS material_briefs (
    item_id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    text_hash TEXT NOT NULL,
    processor_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ready','no_text','failed')),
    result_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
)"""
ITEMS = f"""
    FROM items i JOIN item_revisions r ON r.item_id=i.id AND r.revision_id=i.revision_id
    LEFT JOIN material_briefs b ON b.item_id=i.id AND b.text_hash=r.text_hash
                                AND b.processor_version={VERSION}
"""
ELIGIBLE = """
    json_extract(r.metadata,'$.status')<>'withdrawn'
    AND COALESCE(json_extract(r.metadata,'$.origin'),'')<>'feed_metadata'
"""
BRIEF_COLUMNS = "r.metadata,b.status AS brief_status,b.result_json AS brief_result,b.updated_at AS brief_updated"

_FRONT_MATTER = re.compile(r"\A---[ \t]*\n.*?\n---[ \t]*(?:\n|$)", re.S)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?^ {0,3}\1[^\n]*$", re.M | re.S)
_BLOCK = re.compile(r"\n[ \t]*\n|^ {0,3}#{1,6}[ \t]+[^\n]+\n?", re.M)
_TERM = re.compile(r"[a-z0-9][a-z0-9_+.-]+|[\u3400-\u9fff]", re.I)
_BREAK = re.compile(r"[。！？!?；;]|\.(?=\s|$)")
_SPAN_LIMIT = 260


def _passages(text: str) -> Iterator[str]:
    body = _FENCE.sub("\n\n", _FRONT_MATTER.sub("", text, count=1))
    for block in _BLOCK.split(body):
        rest = block.strip()
        if rest.startswith(("https://", "http://")) and not any(ch.isspace() for ch in rest):
            continue
        while len(rest) > _SPAN_LIMIT:
            window = rest[:_SPAN_LIMIT]
            boundary = max((hit.end() for hit in _BREAK.finditer(window)), default=0)
            cut = boundary if boundary > _SPAN_LIMIT // 3 else _SPAN_LIMIT
            whitespace = max(window.rfind(" "), window.rfind("\n"))
            if cut == _SPAN_LIMIT and whitespace > _SPAN_LIMIT // 2:
                cut = whitespace
            yield rest[:cut].rstrip()
            rest = rest[cut:].lstrip()
        if rest:
            yield rest


def build_brief(text: str, title: str) -> dict[str, Any]:
    """给出互补原文片段及其在当前抽取文本中的行号。"""
    title_terms = set(_TERM.findall(title.casefold()))
    normalized_title = " ".join(title.casefold().split())
    passages: dict[str, set[str]] = {}
    for quote in _passages(text):
        if " ".join(quote.casefold().split()) != normalized_title:
            terms = set(_TERM.findall(quote.casefold()))
            if terms:
                passages[quote] = terms
    if not passages:
        fallback = text.strip()[:_SPAN_LIMIT]
        if not fallback:
            return {}
        passages[fallback] = set()

    frequency = Counter(term for terms in passages.values() for term in terms)
    scores = {}
    for position, (quote, terms) in enumerate(passages.items()):
        relevance = sum(frequency[term] > 1 for term in terms) / max(len(terms), 1)
        title_match = len(terms & title_terms) / max(len(title_terms), 1)
        scores[quote] = title_match + relevance / 2 + 0.3 / (position + 1) + 0.2 * min(len(quote), 150) / 150

    selected = []
    covered: set[str] = set()
    for quote in sorted(scores, key=scores.__getitem__, reverse=True):
        terms = passages[quote]
        if selected and len(terms - covered) * 3 < len(terms):
            continue
        offset = text.find(quote)
        if offset == -1 or any(
            offset < previous + len(value["text"]) and previous < offset + len(quote)
            for previous, value in selected
        ):
            continue
        start_line = text.count("\n", 0, offset) + 1
        selected.append((offset, {"text": quote, "start_line": start_line, "end_line": start_line + quote.count("\n")}))
        covered.update(terms)
        if len(selected) == 3:
            break
    excerpts = [excerpt for _, excerpt in sorted(selected, key=lambda value: value[0])]
    return {
        "method": "local_extract",
        "summary": "\n".join(" ".join(excerpt["text"].split()) for excerpt in excerpts),
        "excerpts": excerpts,
    }


def item_view(row: Any, *, detail: bool = False, policy: dict[str, Any] | None = None) -> dict[str, Any]:
    item = json.loads(row["metadata"])
    if item["status"] == "withdrawn" or item.get("origin") == "feed_metadata":
        return item
    status = row["brief_status"] or "pending"
    result = json.loads(row["brief_result"]) if row["brief_result"] else {}
    policy = policy or DEFAULT_LANGUAGE
    material = {"status": status, "updated_at": row["brief_updated"], "language": "source", "language_mode": "source", "target_language": policy["language"]}
    localized = result.get("localized", {}).get(policy["language"])
    if policy["language"] != "source" and not localized:
        material["language_note"] = "当前提要保留来源语言；可使用已授权私有模型按输出语言生成。"
    if status == "ready":
        item["summary"] = result["summary"]
        if localized:
            item.update(title=localized["title"], summary=localized["summary"])
            material.update(language=policy["language"], language_mode="model", model_uid=localized["model_uid"], language_note="目标语言提要由私有模型生成；原文摘录仍须人工核对。")
        material["method"] = result["method"]
        if detail:
            material["excerpts"] = result["excerpts"]
    elif status == "failed":
        material["error"] = result.get("error")
    item["material"] = material
    return item


class MaterialBriefStore:
    def __init__(self, workspace: WorkspaceStore):
        self.workspace = workspace

    def localize(self, item_id: str, *, revision_id: str, settings: Any) -> dict[str, Any]:
        from mica.core.primitives import WorkspaceError, json_dumps as _json, now_iso as _now
        from .source_recommendations import parse_json_block

        config = settings.get_output_language()
        policy = config["value"]
        if policy["language"] == "source":
            return {"item": self.workspace.get_item(item_id)["item"]}
        if not policy["private_model_uid"]:
            raise WorkspaceError("尚未授权本地资料的私有边界模型；原文提要保持来源语言。请先在输出语言设置中选择模型", 409)
        with self.workspace.connection() as db:
            row = db.execute(f"SELECT i.revision_id,r.text_hash,{BRIEF_COLUMNS} {ITEMS} WHERE i.id=? AND {ELIGIBLE}", (item_id,)).fetchone()
        if row is None or row["revision_id"] != revision_id:
            raise WorkspaceError("资料不存在、已撤回或版本已变化，请刷新后重试", 409)
        meta = json.loads(row["metadata"])
        text = self.workspace.read_object(row["text_hash"]).decode("utf-8")
        result = json.loads(row["brief_result"]) if row["brief_status"] == "ready" and row["brief_result"] else build_brief(text, meta["title"])
        if not result.get("summary"):
            raise WorkspaceError("资料暂无可读正文，无法按目标语言生成提要", 409)
        response = settings.invoke_pool_model(
            app="reading",
            model_uid=policy["private_model_uid"], strict_model=True, has_local_only=True,
            system="你是本地资料提要翻译编辑。只依据给定标题和原文片段，生成目标语言标题与简洁提要。只输出JSON对象，字段title和summary。不得添加片段未提供的事实、数字或判断，不输出或改写原文引文。",
            messages=[{"role": "user", "content": _json({"title": meta["title"], "source_excerpt": result["summary"]})}],
        )
        try:
            parsed = parse_json_block(response["reply"])
        except ValueError as exc:
            raise WorkspaceError("私有模型未返回有效JSON，保留原文提要", 502) from exc
        if not isinstance(parsed, dict) or not all(isinstance(parsed.get(k), str) and parsed[k].strip() for k in ("title", "summary")):
            raise WorkspaceError("私有模型未返回有效标题和提要，保留原文结果", 502)
        title, summary = parsed["title"].strip(), parsed["summary"].strip()
        numbers = lambda value: set(re.findall(r"\d+(?:[.,]\d+)*", value))
        if len(title) > 500 or len(summary) > 4000 or numbers(title + summary) - numbers(meta["title"] + result["summary"]):
            raise WorkspaceError("目标语言结果超过上限或引入新数字，未覆盖原文提要", 502)
        result.setdefault("localized", {})[policy["language"]] = {"title": title, "summary": summary, "model_uid": response["model_uid"], "created_at": _now()}
        with self.workspace.connection(write=True) as db:
            current = db.execute("SELECT revision_id FROM items WHERE id=?", (item_id,)).fetchone()
            setting = db.execute("SELECT revision_id FROM workspace_settings WHERE key='output_language'").fetchone()
            if current is None or current[0] != revision_id or setting is None or setting[0] != config["revision_id"]:
                raise WorkspaceError("资料或输出语言设置在处理期间已变化，结果未覆盖", 409)
            old = db.execute("SELECT result_json FROM material_briefs WHERE item_id=? AND text_hash=? AND processor_version=? AND status='ready'", (item_id, row["text_hash"], VERSION)).fetchone()
            if old:
                persisted = json.loads(old[0])
                persisted.setdefault("localized", {}).update(result["localized"])
                result = persisted
            db.execute("""INSERT INTO material_briefs VALUES(?,?,?,?,?,?) ON CONFLICT(item_id) DO UPDATE SET
                text_hash=excluded.text_hash,processor_version=excluded.processor_version,status=excluded.status,
                result_json=excluded.result_json,updated_at=excluded.updated_at""",
                (item_id, row["text_hash"], VERSION, "ready", _json(result), _now()))
        return {"item": self.workspace.get_item(item_id)["item"]}

    def counts(self) -> dict[str, int]:
        with self.workspace.connection() as db:
            rows = db.execute(
                f"SELECT COALESCE(b.status,'pending'),COUNT(*) {ITEMS} WHERE {ELIGIBLE} GROUP BY 1"
            ).fetchall()
        return {"pending": 0, "ready": 0, "no_text": 0, "failed": 0, **dict(rows)}

    def process_pending(self, *, retry_failed: bool = False) -> dict[str, Any]:
        from mica.core.primitives import WorkspaceError

        batch_size = get_worker_settings(self.workspace)["value"]["material_batch_size"]
        with self.workspace.connection() as db:
            rows = db.execute(
                f"""SELECT i.id,r.text_hash,json_extract(r.metadata,'$.title') AS title
                    {ITEMS} WHERE {ELIGIBLE} AND (b.item_id IS NULL OR (? AND b.status='failed'))
                    ORDER BY b.item_id IS NOT NULL,i.updated_at DESC,i.id LIMIT ?""",
                (retry_failed, batch_size),
            ).fetchall()
        results = []
        updated = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        for row in rows:
            try:
                text = self.workspace.read_object(row["text_hash"]).decode("utf-8")
                result = build_brief(text, row["title"])
                status = "ready" if result.get("summary") else "no_text"
            except (WorkspaceError, UnicodeError):
                status, result = "failed", {"error": "抽取文本无法读取或校验"}
            results.append((
                VERSION, status, json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                updated, row["id"], row["text_hash"],
            ))
        written = 0
        if results:
            with self.workspace.connection(write=True) as db:
                written = db.executemany(
                    f"""INSERT INTO material_briefs(item_id,text_hash,processor_version,status,result_json,updated_at)
                        SELECT i.id,r.text_hash,?,?,?,? FROM items i
                        JOIN item_revisions r ON r.item_id=i.id AND r.revision_id=i.revision_id
                        WHERE i.id=? AND r.text_hash=? AND {ELIGIBLE}
                        ON CONFLICT(item_id) DO UPDATE SET text_hash=excluded.text_hash,
                            processor_version=excluded.processor_version,status=excluded.status,
                            result_json=excluded.result_json,updated_at=excluded.updated_at
                        WHERE material_briefs.text_hash<>excluded.text_hash
                           OR material_briefs.processor_version<>excluded.processor_version
                           OR material_briefs.status='failed'""",
                    results,
                ).rowcount
        return {"written": written, "counts": self.counts()}
