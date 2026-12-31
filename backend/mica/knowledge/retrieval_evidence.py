"""问答、伴读和创作台共享的原文引用与单篇上下文。"""

from __future__ import annotations

import re
from typing import Any

from mica.core.primitives import WorkspaceError
from mica.search.pipeline import get_search_runtime
from mica.search.port import ChunkHit, RetrievalFilter

_HEADING_RE = re.compile(r"(?m)^(#{1,3}[ \t]+[^\n]+)")
_TABLE_BLOCK_RE = re.compile(r"(?m)(?:^\|[^\n]+\|\r?\n){2,}(?:^\|[^\n]+\|)?")


def _outline(text: str, limit: int) -> str:
    if limit < 80:
        return ""
    lines = [m.group(1).strip()[:80] for m in _HEADING_RE.finditer(text)]
    return "\n".join(lines)[:limit]


def _table_blocks(text: str, limit: int, covered: str = "") -> str:
    if limit < 120:
        return ""
    parts, used = [], 0
    for m in _TABLE_BLOCK_RE.finditer(text):
        block = m.group(0).strip()
        if len(block) < 40 or (covered and block[:60] in covered):
            continue
        if used + len(block) > limit:
            if not parts:
                parts.append(block[:limit])
            break
        parts.append(block)
        used += len(block) + 2
    return "\n\n".join(parts)


def citation(hit: ChunkHit) -> dict[str, Any]:
    report = hit.doc_key.startswith("report:")
    return {
        "target_type": hit.source_type, "id": hit.source_id,
        "page_id": hit.source_id if hit.source_type == "knowledge_page" else "",
        "source_item_id": hit.source_item_id or (hit.source_id if hit.source_type == "item" else ""),
        "title": f"{hit.title}（伴读报告）" if report else hit.title,
        "evidence_kind": "report" if report else hit.source_type,
        "domain": hit.domain or "未分类", "excerpt": hit.evidence_text,
        **{key: getattr(hit, key) for key in (
            "doc_key", "revision_id", "text_hash", "visibility", "trust_tier", "match_mode",
            "section_path", "passage_id", "passage_end_id", "char_start", "char_end",
            "page_start", "page_end", "start_line", "end_line",
        )},
    }


def record_citation(usage: Any, ref: dict[str, Any]) -> None:
    if usage is not None and ref["evidence_kind"] in ("item", "knowledge_page"):
        usage.record_event(
            target_type=ref["target_type"], target_id=ref["id"], release_id=ref["revision_id"],
            action="cited_in_answer", actor="user", visibility=ref["visibility"],
        )


def _format_segment(ref: dict[str, Any], max_len: int) -> str:
    loc = " · ".join(filter(None, (
        f"§{ref['section_path']}" if ref.get("section_path") else "",
        f"P{ref['page_start']}" if ref.get("page_start") else "",
    )))
    head = f"[{loc}]\n" if loc else ""
    return (head + ref["excerpt"])[:max_len]


def scoped_context(
    workspace: Any, doc_key: str, revision: str, text: str, query: str, budget: int, *, truncated: bool = False,
) -> dict[str, Any]:
    result = {"doc_key": doc_key, "revision_id": revision, "evidence": []}
    if budget <= 0:
        return {**result, "body_text": "", "match_mode": "empty"}
    if not truncated and len(text) <= budget:
        return {**result, "body_text": text, "match_mode": "full_text"}
    if not query.strip():
        if budget < 900 or len(text) <= budget:
            return {**result, "body_text": text[:budget], "match_mode": "overview"}
        head_cap = budget * 55 // 100
        tail_cap = budget * 20 // 100
        mid_cap = budget - head_cap - tail_cap
        head, tail = text[:head_cap].rstrip(), text[-tail_cap:].lstrip()
        skeleton = "\n\n".join(filter(None, (_outline(text, mid_cap // 2), _table_blocks(text, mid_cap // 2, head + tail))))
        body = "\n\n…\n\n".join(filter(None, (head, skeleton, tail)))[:budget]
        return {**result, "body_text": body, "match_mode": "skeleton"}
    rt = get_search_runtime(workspace)
    rt.coordinator.ensure_indexed(sync_relations=False)
    hits = rt.pipeline.search_chunks(
        query, RetrievalFilter(doc_keys=(doc_key,), scope="all"), limit=6, max_excerpt_chars=budget,
    ).hits
    refs = [citation(h) for h in hits if h.doc_key == doc_key and h.revision_id == revision and h.evidence_text]
    if not refs:
        prefix = "[全文概览回退 · 未命中具体段落]\n"
        return {**result, "body_text": (prefix + text)[:budget], "match_mode": "overview_fallback"}
    outline = _outline(text, min(400, budget * 12 // 100))
    prefix_parts = [f"[结构大纲]\n{outline}"] if outline else []
    selected, segments = [], list(prefix_parts)
    remaining = budget - sum(len(p) + 2 for p in segments)
    for ref in refs:
        if remaining <= 40:
            break
        segment = _format_segment(ref, remaining)
        if len(segment) > remaining and selected:
            continue
        segments.append(segment)
        selected.append(ref)
        remaining -= len(segment) + 2
    if remaining >= 160:
        tables = _table_blocks(text, remaining - 16, "\n\n".join(segments))
        if tables:
            segments.append(f"[关键表格]\n{tables}")
    return {**result, "body_text": "\n\n".join(segments)[:budget], "match_mode": selected[0]["match_mode"] if selected else "overview", "evidence": selected}


def item_context(workspace: Any, raw: dict[str, Any], query: str, budget: int) -> dict[str, Any]:
    item = raw["item"]
    if item.get("withdrawn") or item.get("status") in {"withdrawn", "deleted", "revoked"}:
        raise WorkspaceError("资料已撤回授权", 409)
    text = raw.get("text") or ""
    if not text.strip():
        raise WorkspaceError("资料暂无可读正文", 409)
    partial = (item.get("extraction") or {}).get("status") in {"truncated", "failed", "needs_ocr"}
    return scoped_context(workspace, f"item:{item['id']}", item["revision_id"], text, query, budget,
                          truncated=partial or raw.get("truncated", False))


def bound_context(workspace: Any, entry: dict[str, Any], query: str, budget: int) -> dict[str, Any]:
    key, revision = f"item:{entry['source_item_id']}", entry["source_revision_id"]
    raw = workspace.get_item(entry["source_item_id"])
    if (raw["item"].get("withdrawn") or raw["item"].get("status") in {"withdrawn", "deleted", "revoked"}
            or (entry["visibility"] == "public_source" and raw["item"].get("visibility") != "public_source")):
        raise WorkspaceError("原文授权已变更", 409)
    if raw["item"]["revision_id"] != revision:
        return {"doc_key": key, "revision_id": revision, "match_mode": "bound_excerpt",
                "body_text": entry["excerpt"][:budget], "evidence": []}
    return item_context(workspace, raw, query, budget)


def _source_tier(origin: str, kind: str, text_chars: int = 0) -> str:
    if kind == "knowledge_page":
        return "智库知识页"
    if kind == "note":
        return "精读笔记"
    return "仅检索摘录·未读全文" if origin == "signal_snapshot" and text_chars < 1500 else "一手/原始资料"


def assemble_references(
    workspace: Any,
    knowledge: Any,
    refs: list[dict[str, Any]],
    *,
    query: str = "",
    budget: int = 40000,
    primary_ref_id: str = "",
    use_primary_as_draft: bool = False,
    strict: bool = False,
    source_id: str | None = None,
    supplements: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """统一参考材料装配原语：L1 全量轻索引 + L2 按权重/相关性取段，杜绝尾部硬截断。"""
    kinds = ("knowledge_page", "item", "note")
    groups: dict[tuple[str, str], bool] = {}
    for pos, ref in enumerate([*(refs or []), *(supplements or [])]):
        if not isinstance(ref, dict):
            continue
        kind = str(ref.get("type") or ref.get("target_type") or "").strip()
        rid = str(ref.get("id") or "").strip()
        if kind in kinds and rid:
            groups.setdefault((kind, rid), pos >= len(refs or []))
    normalized = sorted(groups, key=lambda pair: (groups[pair], kinds.index(pair[0])))

    loaded: list[dict[str, Any]] = []
    cited_pages: list[dict[str, Any]] = []
    covered_items: set[str] = set()
    item_versions: dict[str, str] = {}
    policy_domains: list[str | None] = []
    has_local_only = False
    primary_source_id = source_id

    def _domain(topic: Any) -> str | None:
        with workspace.connection() as db:
            return workspace._topic_bound_domain(db, topic)

    def _load_item(iid: str) -> None:
        nonlocal has_local_only, primary_source_id
        try:
            doc = workspace.get_item(iid)
        except WorkspaceError:
            return
        it = doc["item"]
        if workspace._inert(it):
            if strict:
                raise WorkspaceError("所选资料已撤回授权，请重新选择写作材料", 409)
            return
        item_versions[iid] = it["revision_id"]
        policy_domains.append(_domain(it.get("primary_topic")))
        if it.get("visibility") != "public_source":
            has_local_only = True
        if primary_source_id is None:
            primary_source_id = it["id"]
        loaded.append({
            "type": "item", "id": iid, "title": it.get("title") or "未命名资料",
            "topic": it.get("primary_topic") or "", "url": str(it.get("origin_url") or ""),
            "origin": str(it.get("origin") or ""), "visibility": it.get("visibility") or "local_only",
            "revision_id": it["revision_id"], "summary": (it.get("summary") or it.get("excerpt") or "")[:240],
            "doc": doc,
        })

    for kind, rid in normalized:
        if kind == "knowledge_page":
            if knowledge is None:
                continue
            try:
                detail = knowledge.get(rid)
            except WorkspaceError:
                continue
            entry = detail["entry"]
            if entry.get("evidence_status") == "unavailable" or entry.get("status") == "retracted":
                if strict:
                    raise WorkspaceError("所选知识页已撤回或证据失效，请重新选择写作材料", 409)
                continue
            policy_domains.append(_domain(entry.get("primary_topic")))
            cited_pages.append(entry)
            if entry.get("visibility") != "public_source":
                has_local_only = True
            sid = entry.get("source_item_id")
            if sid:
                covered_items.add(sid)
                if primary_source_id is None:
                    primary_source_id = sid
            url, origin, source_revision = "", "", ""
            if sid:
                try:
                    src_item = workspace.get_item(sid)["item"]
                    source_revision = src_item["revision_id"]
                    url, origin = str(src_item.get("origin_url") or ""), str(src_item.get("origin") or "")
                except WorkspaceError:
                    pass
            loaded.append({
                "type": "knowledge_page", "id": rid, "title": entry.get("title") or "未命名知识页",
                "topic": entry.get("primary_topic") or "未分类", "url": url, "origin": origin,
                "visibility": entry.get("visibility") or "local_only", "revision_id": entry["revision_id"],
                "summary": (entry.get("conditions") or entry.get("excerpt") or "")[:240],
                "detail": detail, "entry": entry, "source_revision": source_revision,
            })
        elif kind == "item":
            if rid in covered_items:
                try:
                    it = workspace.get_item(rid)["item"]
                    if not workspace._inert(it):
                        item_versions[rid] = it["revision_id"]
                except WorkspaceError:
                    pass
                continue
            covered_items.add(rid)
            _load_item(rid)
        else:
            with workspace.connection() as db:
                row = db.execute("SELECT * FROM user_notes WHERE id=?", (rid,)).fetchone()
                if row is None:
                    continue
                policy_domains.append(_domain(row["topic"]))
            has_local_only = True
            loaded.append({
                "type": "note", "id": rid, "title": row["title"] or "精读笔记",
                "topic": row["topic"] or "", "url": "", "origin": "user_note",
                "visibility": "local_only", "revision_id": row["updated_at"] or "",
                "summary": str(row["body"] or "")[:200], "text": str(row["body"] or ""),
            })
    if source_id and source_id not in covered_items:
        _load_item(source_id)

    if not loaded:
        return {
            "index_text": "", "corpus_text": "", "items": [], "contexts": [],
            "has_local_only": False, "cited_pages": [], "item_versions": {},
            "policy_domains": policy_domains, "titles": [], "primary_title": "",
            "primary_source_id": primary_source_id,
        }

    primary_idx = 0 if use_primary_as_draft else -1
    if use_primary_as_draft and primary_ref_id:
        primary_idx = next((i for i, x in enumerate(loaded) if x["id"] == primary_ref_id
                            or x.get("entry", {}).get("source_item_id") == primary_ref_id), 0)
    if primary_idx > 0:
        loaded.insert(0, loaded.pop(primary_idx))
    primary_title = loaded[0]["title"] if use_primary_as_draft else ""

    for i, x in enumerate(loaded, 1):
        x["ref_id"] = f"R{i}"
        x["is_primary"] = bool(use_primary_as_draft and i == 1)
        x["tier"] = _source_tier(x["origin"], x["type"], len((x["doc"].get("text") or "").strip()) if x["type"] == "item" else 0)
    separator = "\n\n---\n\n"
    headers = [f"### [{x['ref_id']} | {'主文底稿' if x['is_primary'] else '参考佐证'} | " for x in loaded]
    overhead = len(separator) * len(loaded) + sum(len(h) + len("仅检索摘录]\n") for h in headers)
    for summaries in (True, False):
        index_text = "\n".join(["### 参考材料索引（正文关键论断请标注 [R#]）", *(
            f"- [{x['ref_id']}] {x['title']} | {x['tier']} | {x['url'] or '智库:' + (x['topic'] or '未分类')}"
            + (f" | {x['summary']}" if summaries else "") for x in loaded)])
        body_budget = budget - len(index_text) - overhead
        if body_budget >= 240 * len(loaded):
            break
    else:
        raise WorkspaceError("参考材料索引超出上下文预算，请减少来源或缩短标题", 422)
    raw_sizes = []
    for x in loaded:
        if x["type"] == "knowledge_page":
            raw_sizes.append(len(x["detail"].get("markdown") or "") + len(x["entry"].get("excerpt") or "") + 3000)
        elif x["type"] == "item":
            raw_sizes.append(len(x["doc"].get("text") or x["summary"]))
        else:
            raw_sizes.append(len(x["text"]))

    weights = [2 if x["is_primary"] else 1 for x in loaded]
    allocs = [0] * len(loaded)
    rem_budget, rem_weight = body_budget, sum(weights)
    for i in sorted(range(len(loaded)), key=lambda j: raw_sizes[j] / weights[j]):
        share = rem_budget * weights[i] // max(1, rem_weight)
        take = min(raw_sizes[i] + 200, share)
        allocs[i] = take
        rem_budget -= take
        rem_weight -= weights[i]

    blocks, contexts, items_meta = [], [], []
    for x, alloc, header in zip(loaded, allocs, headers):
        if x["type"] == "knowledge_page":
            entry = x["entry"]
            excerpt = f"- 已核验摘录：{entry.get('excerpt', '')[:min(400, alloc // 4)]}\n"
            remaining = alloc - len(excerpt)
            source_head = "\n#### 绑定原文节选\n"
            md_cap = remaining * 55 // 100 if entry.get("source_item_id") else remaining
            pg = scoped_context(workspace, f"page:{x['id']}", entry["revision_id"],
                                x["detail"].get("markdown") or "", query, md_cap)
            md_txt = pg.pop("body_text")
            coverage, raw_txt = pg["match_mode"], ""
            if entry.get("source_item_id") and remaining > len(md_txt) + len(source_head):
                try:
                    orig = bound_context(workspace, entry, query, remaining - len(md_txt) - len(source_head))
                    raw_txt = orig.pop("body_text").strip()
                    pg["source_context"] = orig
                    if coverage == "full_text":
                        coverage = orig["match_mode"]
                except WorkspaceError:
                    pass
            contexts.append(pg)
            if entry.get("source_item_id") and not raw_txt:
                coverage = "bound_excerpt"
            text_body = excerpt + md_txt + (source_head + raw_txt if raw_txt else "")
        elif x["type"] == "item":
            it_text = (x["doc"].get("text") or "").strip()
            if it_text:
                ctx = item_context(workspace, x["doc"], query, alloc)
                text_body = ctx.pop("body_text")
                coverage = "excerpt_only" if x["origin"] == "signal_snapshot" and len(it_text) < 1500 else ctx["match_mode"]
                contexts.append(ctx)
            else:
                text_body = x["summary"][:alloc]
                coverage = "excerpt_only"
        else:
            ctx = scoped_context(workspace, f"note:{x['id']}", x["revision_id"], x["text"], query, alloc)
            text_body = ctx.pop("body_text")
            coverage = ctx["match_mode"]
            contexts.append(ctx)
        label = "仅检索摘录" if coverage == "excerpt_only" else ("全文" if coverage == "full_text" else "按段召回")
        blocks.append(f"{header}{label}]\n{text_body}")
        items_meta.append({
            "ref_id": x["ref_id"], "type": x["type"], "id": x["id"], "title": x["title"],
            "url": x["url"], "tier": x["tier"], "coverage": coverage, "chars": len(text_body),
            "visibility": x["visibility"], "revision_id": x["revision_id"], "text_body": text_body,
            "source_revision": x.get("source_revision", ""),
        })

    return {
        "index_text": index_text,
        "corpus_text": separator.join([index_text, *blocks]),
        "items": items_meta,
        "contexts": contexts,
        "has_local_only": has_local_only,
        "cited_pages": cited_pages,
        "item_versions": item_versions,
        "policy_domains": policy_domains,
        "titles": [x["title"] for x in loaded],
        "primary_title": primary_title,
        "primary_source_id": primary_source_id,
    }
