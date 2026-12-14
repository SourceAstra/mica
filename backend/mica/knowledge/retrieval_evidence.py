"""问答、伴读和创作台共享的原文引用与单篇上下文。"""

from __future__ import annotations

from typing import Any

from mica.core.primitives import WorkspaceError
from mica.search.pipeline import get_search_runtime
from mica.search.port import ChunkHit, RetrievalFilter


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


def scoped_context(
    workspace: Any, doc_key: str, revision: str, text: str, query: str, budget: int, *, truncated: bool = False,
) -> dict[str, Any]:
    result = {"doc_key": doc_key, "revision_id": revision, "evidence": []}
    if not truncated and len(text) <= budget:
        return {**result, "body_text": text, "match_mode": "full_text"}
    if not query.strip():
        return {**result, "body_text": text[:budget], "match_mode": "overview"}
    rt = get_search_runtime(workspace)
    rt.coordinator.ensure_indexed(sync_relations=False)
    hits = rt.pipeline.search_chunks(
        query, RetrievalFilter(doc_keys=(doc_key,), scope="all"), limit=3, max_excerpt_chars=budget,
    ).hits
    refs = [citation(h) for h in hits if h.doc_key == doc_key and h.revision_id == revision and h.evidence_text]
    if not refs:
        prefix = "[全文概览回退 · 未命中具体段落]\n"
        return {**result, "body_text": (prefix + text)[:budget], "match_mode": "overview_fallback"}
    selected, segments = [], []
    remaining = budget
    for ref in refs:
        segment = ref["excerpt"]
        if len(segment) > remaining and selected:
            continue
        segments.append(segment[:remaining])
        selected.append(ref)
        remaining -= len(segment) + 2
        if remaining <= 0:
            break
    return {**result, "body_text": "\n\n".join(segments), "match_mode": selected[0]["match_mode"], "evidence": selected}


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
