"""已确认的分方向发现偏好，供预览、筛选、简报与寻源共用。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from .workspace import WorkspaceError, _id

DEPTH_LEVELS = {"inherit": 0, "overview": 1, "practical": 2, "expert": 3}
EVIDENCE_TYPES = {"any", "primary", "measurement", "mechanism"}
EXAMPLE_VOTES = {"wanted", "shallow", "irrelevant"}
MAX_DIRECTIONS = 12
PROFILE_EXCLUDED_REASON = "已标为方向无关"


def reference_sample(raw: dict[str, Any]) -> dict[str, Any]:
    from .sources import public_url

    url = public_url(raw.get("url", ""))
    title = str(raw.get("title") or url).strip()[:500] or url[:500]
    return {
        "id": "ref-" + hashlib.sha256(url.encode()).hexdigest()[:32],
        "material_revision": 0, "url": url, "title": title,
        "excerpt": str(raw.get("excerpt") or "").strip()[:300],
    }


def normalize_directions(raw: Any, domains: list[str], description: str, *, inferred: bool = False) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > MAX_DIRECTIONS:
        raise WorkspaceError("发现方向必须为至多 12 项的列表", 422)

    def text(value: Any, limit: int) -> str:
        if not isinstance(value, str) or "\x00" in value or len(value) > limit:
            raise WorkspaceError("发现方向含无效文本或超出长度限制", 422)
        return value.strip()

    def terms(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > 12:
            raise WorkspaceError("每组发现关键词最多 12 项", 422)
        return list(dict.fromkeys(term for element in value if len(term := text(element, 80)) >= 2))

    directions = []
    seen_ids: set[str] = set()
    seen_examples: set[tuple[str, int]] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise WorkspaceError("发现方向必须为对象", 422)
        domain = text(item.get("domain", ""), 500)
        name = text(item.get("name", ""), 100)
        if domain not in domains or not name:
            if inferred:
                continue
            raise WorkspaceError("发现方向必须命名并属于当前画像的领域", 422)
        ident = _id() if inferred else text(item.get("id", ""), 64) or _id()
        if ident in seen_ids or not re.fullmatch(r"[a-zA-Z0-9_-]+", ident):
            raise WorkspaceError("发现方向标识无效或重复", 422)
        seen_ids.add(ident)
        depth = text(item.get("depth", "inherit"), 12)
        evidence = text(item.get("evidence", "any"), 16)
        if depth not in DEPTH_LEVELS or evidence not in EVIDENCE_TYPES:
            raise WorkspaceError("发现方向的深度或证据偏好无效", 422)
        quote = text(item.get("quote", ""), 300)
        query = text(item.get("query", ""), 300)
        examples = []
        raw_examples = [] if inferred else item.get("examples", [])
        if not isinstance(raw_examples, list) or len(raw_examples) > 5:
            raise WorkspaceError("每个发现方向最多保留 5 个校准样本", 422)
        for example in raw_examples:
            if not isinstance(example, dict):
                raise WorkspaceError("校准样本必须为对象", 422)
            reference = reference_sample(example) if example.get("url") else None
            candidate_id = reference["id"] if reference else text(example.get("candidate_id", ""), 64)
            revision = reference["material_revision"] if reference else example.get("material_revision")
            vote = text(example.get("vote", ""), 16)
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", candidate_id) or type(revision) is not int or revision < 0 or vote not in EXAMPLE_VOTES:
                raise WorkspaceError("校准样本标识或评价无效", 422)
            key = (candidate_id, revision)
            if key in seen_examples:
                raise WorkspaceError("同一候选版本只能有一个校准评价", 422)
            seen_examples.add(key)
            normalized = {"candidate_id": candidate_id, "material_revision": revision, "vote": vote}
            if reference:
                normalized.update({key: reference[key] for key in ("url", "title", "excerpt")})
            examples.append(normalized)
        directions.append({
            "id": ident, "domain": domain, "name": name, "question": text(item.get("question", ""), 500),
            "terms": terms(item.get("terms", [])), "avoid_terms": terms(item.get("avoid_terms", [])),
            "depth": depth, "evidence": evidence, "quote": quote if quote in description else "",
            "origin": "inferred" if inferred or item.get("origin") == "inferred" else "manual",
            "public_search": not inferred and item.get("public_search") is True and bool(query),
            "query": query, "examples": examples,
        })
    return directions


def public_queries(profile: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {key: direction[key] for key in ("id", "domain", "query", "depth", "evidence")}
        for direction in profile.get("discovery_directions", [])
        if direction.get("public_search") and direction.get("query")
    ]


def query_sources(profile: dict[str, Any], existing_urls: set[str]) -> list[dict[str, Any]]:
    sources = []
    seen = set(existing_urls)
    for direction in profile.get("discovery_directions", []):
        if not direction.get("public_search") or not direction.get("query"):
            continue
        url = "https://api.tavily.com/search?" + urlencode({"q": direction["query"], "topic": "general"})
        if url in seen:
            continue
        seen.add(url)
        sources.append({
            "id": "focus-" + direction["id"], "domain": direction["domain"],
            "title": ("定向检索 · " + direction["query"])[:120], "adapter": "tavily_search",
            "url": url, "interval_hours": 24, "keywords": [], "selected": False,
            "origin": "manual", "reason": "使用画像中已授权的公开检索词，登记后可试采。",
        })
    return sources


@dataclass(frozen=True)
class DirectionFit:
    status: str = "unchanged"
    direction_id: str = ""
    name: str = ""
    reason: str = ""
    weight: float = 0.0


def _match(term: str, text: str) -> bool:
    normalized = term.casefold()
    if normalized.isascii():
        pattern = r"[\s_-]+".join(re.escape(part) for part in re.split(r"[\s_-]+", normalized))
        return bool(re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", text))
    return normalized in text


def learning_topic(profile: dict[str, Any], domain: str, title: str, summary: str) -> str:
    text = f"{title} {summary}".casefold()
    best, hits = "", 0
    for direction in profile.get("discovery_directions", []):
        if direction["domain"] != domain:
            continue
        count = sum(_match(term, text) for term in direction["terms"])
        if count > hits:
            best, hits = direction["name"], count
    return f"{domain} · {best}" if best else ""


def is_confirmed_domain(profile: dict[str, Any], domain: str) -> bool:
    return any(direction["domain"] == domain for direction in profile.get("discovery_directions", []))


def assess_candidate(row: Any, profile: dict[str, Any], brief: dict[str, Any] | None = None) -> DirectionFit:
    """同一条线索在预览和正式处理使用相同的相关性、深度和证据规则。"""
    directions = [item for item in profile.get("discovery_directions", []) if item["domain"] == row["domain"]]
    if not directions:
        return DirectionFit()
    brief = brief or {}
    text = f"{row['title']} {row['excerpt'] or ''}".casefold()
    url = row["url"] if "url" in row.keys() else ""
    eligible: list[tuple[int, dict[str, Any], list[str]]] = []
    for direction in directions:
        example = next((
            e for e in direction["examples"]
            if (e.get("url") == url if e.get("url") else
                e["candidate_id"] == row["id"] and e["material_revision"] == row["material_revision"])
        ), None)
        if example and example["vote"] in ("irrelevant", "shallow"):
            status = "excluded" if example["vote"] == "irrelevant" else "review"
            reason = PROFILE_EXCLUDED_REASON if status == "excluded" else "已标为太浅"
            return DirectionFit(status, direction["id"], direction["name"], reason, -1.5)
        hits = [term for term in direction["terms"] if _match(term, text)]
        if (example and example["vote"] == "wanted") or hits:
            eligible.append((len(hits) + (20 if example else 0), direction, hits))
    if not eligible:
        return DirectionFit()
    _, direction, hits = max(eligible, key=lambda item: item[0])
    ident, name = direction["id"], direction["name"]
    excluded = next((term for term in direction["avoid_terms"] if _match(term, text)), "")
    if excluded:
        return DirectionFit("review", ident, name, f"命中降级词「{excluded}」", -1.5)
    floor = DEPTH_LEVELS[direction["depth"]] or DEPTH_LEVELS.get(profile.get("depth"), 0)
    depth = brief.get("depth")
    if brief and floor and (type(depth) is not int or depth < floor):
        return DirectionFit("review", ident, name, "未达到方向的阅读深度", -1.2)
    evidence = direction["evidence"]
    checks = {
        "any": True,
        "primary": brief.get("evidence_level") == "primary" and bool(brief.get("core_claim_evidence") or brief.get("core_result_evidence")),
        "measurement": bool(brief.get("core_result_evidence") and brief.get("metrics")),
        "mechanism": bool(brief.get("core_claim_evidence") and brief.get("core_claim") and brief.get("signal_type") in ("deep_dive", "benchmark", "breaking_change")),
    }
    if not checks[evidence]:
        return DirectionFit("review", ident, name, "当前材料尚未确认所需证据", -1.0 if brief else 0.0)
    if not brief and floor:
        return DirectionFit("review", ident, name, "材料待评估深度", 0.0)
    reason = f"命中「{'、'.join(hits[:3])}」" if hits else "已选作想看的样本"
    return DirectionFit("priority", ident, name, reason, 1.35)
