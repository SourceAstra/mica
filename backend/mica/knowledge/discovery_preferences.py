"""已确认的分方向发现偏好，供预览、筛选、简报与寻源共用。"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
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
        sleep_name = text(item.get("sleep_public_name", ""), 100) if not inferred else ""
        sleep_goal = text(item.get("sleep_public_goal", ""), 200) if sleep_name else ""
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
            **({"sleep_public_name": sleep_name, "sleep_public_goal": sleep_goal} if sleep_name else {}),
        })
    return directions


def public_queries(profile: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {key: direction[key] for key in ("id", "domain", "query", "depth", "evidence")}
        for direction in profile.get("discovery_directions", [])
        if direction.get("public_search") and direction.get("query")
    ]


def academic_direction_sources(profile: dict[str, Any], existing_urls: set[str]) -> list[dict[str, Any]]:
    """将已确认的发现方向零 Token/零 Key 参数化映射为 OpenAlex（及生物医学 PubMed）一手课题流。"""
    biomed_re = re.compile(
        r"医|临床|病|药|肿瘤|生物|基因|细胞|免疫|神经|"
        r"(?<![a-z0-9])(?:clinical|medical|medicine|biomed|oncology|neuro|pharma|genomic)(?![a-z0-9])",
        re.I,
    )
    sources: list[dict[str, Any]] = []
    seen = set(existing_urls)
    for direction in profile.get("discovery_directions", []):
        domain = str(direction.get("domain") or "").strip()
        name = str(direction.get("name") or "").strip()
        query = str(direction.get("query") or "").strip()
        if not domain or not query or direction.get("public_search") is not True:
            continue
        oa_url = "https://api.openalex.org/works?" + urlencode({
            "search": query,
            "filter": "is_paratext:false",
            "sort": "publication_date:desc",
            "per-page": "20",
        })
        if oa_url not in seen:
            seen.add(oa_url)
            sources.append({
                "id": "dir-openalex-" + str(direction.get("id") or "topic"),
                "domain": domain,
                "title": f"OpenAlex 方向追踪 · {(name or query)[:48]}",
                "adapter": "openalex",
                "url": oa_url,
                "interval_hours": 24,
                "keywords": [],
                "selected": True,
                "profile_query": True,
                "direction_id": direction["id"],
                "origin": "direction_derived",
                "tier": "primary",
                "source_kind": "topic",
                "reason": f"根据你的发现方向「{name or query}」自动生成的全学科一手论文流（零 Key）。",
            })
        if biomed_re.search(f"{domain} {name} {query}"):
            pm_url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?" + urlencode({
                "db": "pubmed",
                "term": query,
            })
            if pm_url not in seen:
                seen.add(pm_url)
                sources.append({
                    "id": "dir-pubmed-" + str(direction.get("id") or "topic"),
                    "domain": domain,
                    "title": f"PubMed 方向追踪 · {(name or query)[:48]}",
                    "adapter": "pubmed_eutils",
                    "url": pm_url,
                    "interval_hours": 24,
                    "keywords": [],
                    "selected": True,
                    "profile_query": True,
                    "direction_id": direction["id"],
                    "origin": "direction_derived",
                    "tier": "primary",
                    "source_kind": "topic",
                    "reason": f"根据生物医学方向「{name or query}」生成的 PubMed 官方检索流。",
                })
    return sources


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
            "profile_query": True, "direction_id": direction["id"],
            "origin": "manual", "tier": "search", "source_kind": "search",
            "reason": "使用画像中已授权的公开检索词，登记后可试采。",
        })
    return sources


def profile_query_sources(profile: dict[str, Any]) -> list[dict[str, Any]]:
    return [*query_sources(profile, set()), *academic_direction_sources(profile, set())]


def is_profile_query_source(source: dict[str, Any]) -> bool:
    return source.get("profile_query") is True or str(source.get("id") or "").startswith((
        "focus-", "dir-openalex-", "dir-pubmed-",
    ))


@dataclass(frozen=True)
class DirectionFit:
    status: str = "unchanged"
    direction_id: str = ""
    name: str = ""
    reason: str = ""
    weight: float = 0.0
    weak_match: bool = False

    @property
    def confirmed_direction_id(self) -> str:
        return "" if self.weak_match or self.status == "excluded" else self.direction_id


_TERM_SEPARATORS = re.compile(r"[\s_-]+")
_TERM_EQUIVALENTS = {
    term: forms
    for forms in (
        ("data center network", "data center networks", "datacenter network", "datacenter networks"),
        ("programmable switch", "programmable switches", "programmable network switch", "programmable network switches"),
        ("switch pipeline", "switch pipelines"),
        ("packet scheduling", "packet scheduler", "packet schedulers"),
    )
    for term in forms
}
_AMBIGUOUS_TERMS = {"p4", "dpu", "dpus"}
_DATA_PLANE_FOCUS = {
    *_TERM_EQUIVALENTS["programmable switch"], *_TERM_EQUIVALENTS["switch pipeline"],
    *_TERM_EQUIVALENTS["packet scheduling"], "data plane", "dataplane",
    "可编程交换机", "数据中心交换", "交换流水线", "数据平面", "分组调度", "包调度",
}
_DATA_PLANE_CONTEXT = (
    "data plane", "dataplane", "forwarding device", "forwarding devices", "packet forwarding",
    "packet processing", "数据平面", "转发设备", "报文转发", "分组处理",
)
_PROGRAM_CONTEXT = ("program", "programs", "programming", "compiler", "compilation", "程序", "编程", "编译")
# 每条规则依次声明方向词、对象词和必需语境组。
_RELATED_EVIDENCE = (
    (_DATA_PLANE_FOCUS | {"p4"}, ("p4",), _DATA_PLANE_CONTEXT, (*_PROGRAM_CONTEXT, "verification", "验证")),
    (_DATA_PLANE_FOCUS, ("smartnic", "smartnics"), (*_PROGRAM_CONTEXT, *_DATA_PLANE_CONTEXT)),
    (_DATA_PLANE_FOCUS, ("dpu", "dpus", "tofino", "pensando", "bluefield"),
     ("ip lookup", "forwarding table", "packet forwarding", "packet processing", "路由查表", "报文转发")),
)


def _term_key(term: str) -> str:
    normalized = term.casefold()
    return _TERM_SEPARATORS.sub(" ", normalized) if normalized.isascii() else normalized


def _match(term: str, text: str) -> bool:
    normalized = term.casefold()
    if normalized.isascii():
        pattern = _TERM_SEPARATORS.pattern.join(re.escape(part) for part in _TERM_SEPARATORS.split(normalized))
        return bool(re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", text))
    return normalized in text


def _strong_hits(terms: list[str], text: str) -> list[str]:
    hits: dict[str, str] = {}
    contextual_terms = _AMBIGUOUS_TERMS if any(_term_key(term) in _DATA_PLANE_FOCUS for term in terms) else {"p4"}
    for term in terms:
        key = _term_key(term)
        if key in contextual_terms:
            continue
        forms = _TERM_EQUIVALENTS.get(key, (key,))
        if _match(term, text):
            hits[forms[0]] = f"字面命中「{term}」"
        elif alias := next((form for form in forms if form != key and _match(form, text)), ""):
            hits.setdefault(forms[0], f"等价词形「{alias}」")
    return list(hits.values())


def _related_reason(direction: dict[str, Any], text: str) -> str:
    keys = {_term_key(term) for term in direction["terms"]}
    for focus, anchors, *contexts in _RELATED_EVIDENCE:
        if keys.isdisjoint(focus):
            continue
        if anchor := next((term for term in anchors if _match(term, text)), ""):
            support = [next((term for term in group if _match(term, text)), "") for group in contexts]
            if all(support) and not any(_match(term, text) for term in direction["avoid_terms"]):
                return f"语义关联「{'、'.join([anchor, *support])}」（候选待确认）"
    return ""


_SCOPE_STOP = frozenset("a an the of for in on to from with our new study analysis approach method based and or by toward towards evaluation framework".split())


def _example_phrases(text: str) -> set[str]:
    tokens = re.findall(r"[a-z][a-z0-9]{2,}", text.casefold())
    english = {f"{a} {b}" for a, b in zip(tokens, tokens[1:]) if a not in _SCOPE_STOP and b not in _SCOPE_STOP}
    chinese = {m[i:i+3] for m in re.findall(r"[\u4e00-\u9fff]{3,}", text) for i in range(len(m)-2)}
    return english | chinese


def prepare_ranking_scopes(profile: dict[str, Any], feedback: Sequence[dict[str, Any]] = ()) -> list[tuple[dict[str, Any], set[str]]]:
    """Use recurring phrases from distinct, user-approved samples in this direction only."""
    scopes = []
    mapped = {"high_value": "wanted", "useful": "wanted", "irrelevant": "irrelevant"}
    by_scope: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in feedback:
        if r.get("direction_id") and r.get("verdict") in mapped:
            by_scope.setdefault((r.get("domain") or "", r["direction_id"]), []).append(
                {**r, "vote": mapped[r["verdict"]]}
            )
    for d in profile.get("discovery_directions", []):
        positive: dict[str, set[str]] = {}
        negatives: set[str] = set()
        for e in [*d["examples"], *by_scope.get((d["domain"], d["id"]), [])]:
            identity = str(e.get("url") or e.get("candidate_id") or "").split("?", 1)[0].rstrip("/")
            title = str(e.get("title") or "").strip()
            if not identity or not title:
                continue
            phrases = _example_phrases(title)
            if e["vote"] == "wanted":
                positive.setdefault(identity, phrases)
            elif e["vote"] == "irrelevant":
                negatives.update(phrases)
        counts = Counter(term for sample in positive.values() for term in sample)
        recurring = {term for term, n in counts.items() if n >= 2 and term not in negatives}
        if recurring:
            scopes.append((d, recurring))
    return scopes


def evidence_ranking_direction(row: Any, scopes: list[tuple[dict[str, Any], set[str]]],
                               fit: DirectionFit, quotes: tuple[str, ...]) -> str:
    """A soft local ranking association only; never changes the confirmed feedback direction."""
    if fit.confirmed_direction_id or fit.status == "excluded" or not quotes or (fit.reason and not fit.weak_match):
        return ""
    title, excerpt = str(row["title"] or "").casefold(), str(row["excerpt"] or "").casefold()
    candidate = _example_phrases(title)
    matches = [d["id"] for d, cues in scopes if d["domain"] == row["domain"] and candidate & cues
               and not any(_match(t, title+" "+excerpt) for t in d["avoid_terms"])]
    return matches[0] if len(matches) == 1 else ""


def learning_direction(profile: dict[str, Any], row: Any, brief: dict[str, Any] | None = None) -> dict[str, Any]:
    fit = assess_candidate(row, profile, brief)
    if fit.weak_match:
        return {}
    return next((direction for direction in profile.get("discovery_directions", [])
                 if direction["id"] == fit.direction_id), {})


def is_confirmed_domain(profile: dict[str, Any], domain: str) -> bool:
    return any(direction["domain"] == domain for direction in profile.get("discovery_directions", []))


def assess_candidate(
    row: Any, profile: dict[str, Any], brief: dict[str, Any] | None = None,
    *, direction_depths: dict[str, float] | None = None,
) -> DirectionFit:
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
        hits = _strong_hits(direction["terms"], text)
        if (example and example["vote"] == "wanted") or hits:
            eligible.append((len(hits) + (20 if example else 0), direction, hits))
    if not eligible:
        weak_hits = [(d, reason) for d in directions if (reason := _related_reason(d, text))]
        if len(weak_hits) == 1:
            direction, reason = weak_hits[0]
            return DirectionFit("review", direction["id"], direction["name"],
                                reason, weak_match=True)
        if weak_hits:
            return DirectionFit("review", reason=f"多个方向 · {weak_hits[0][1]}", weak_match=True)
        return DirectionFit()
    eligible.sort(key=lambda item: item[0], reverse=True)
    if len(eligible) > 1 and eligible[0][0] == eligible[1][0]:
        return DirectionFit(reason="同时匹配多个方向")
    _, direction, hits = eligible[0]
    ident, name = direction["id"], direction["name"]
    excluded = next((term for term in direction["avoid_terms"] if _match(term, text)), "")
    if excluded:
        return DirectionFit("review", ident, name, f"命中降级词「{excluded}」", -1.5)
    floor = DEPTH_LEVELS[direction["depth"]] or DEPTH_LEVELS.get(profile.get("depth"), 0)
    floor = (direction_depths or {}).get(ident, floor)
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
    reason = "、".join(hits[:3]) if hits else "已选作想看的样本"
    return DirectionFit("priority", ident, name, reason, 1.35)
