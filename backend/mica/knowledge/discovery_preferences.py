"""已确认的分方向发现偏好，供预览、筛选、简报与寻源共用。"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from .source_excerpt import split_sentences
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
            **({"aliases": aliases} if (aliases := terms(item.get("aliases", []))) else {}),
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
    matched_terms: tuple[str, ...] = ()
    via_example: bool = False
    direction_terms: tuple[str, ...] = ()

    @property
    def confirmed_direction_id(self) -> str:
        return "" if self.weak_match or self.status == "excluded" else self.direction_id


_TERM_SEPARATORS = re.compile(r"[\s_-]+")
# 仅过滤通用英语虚词与高频泛学术词，不包含任何行业/硬件/芯片/网络领域词表。
_STEM_STOP = frozenset(
    "a an the of for in on to from with and or by at as is are be via into over under up down out per non "
    "data center scale control level system systems model models method methods approach framework "
    "based using high large multi real time new fast".split()
)
_CJK_STOP_CHARS = frozenset("的和与在中有于对为及等")


def _term_key(term: str) -> str:
    normalized = term.casefold().strip()
    return _TERM_SEPARATORS.sub(" ", normalized) if normalized.isascii() else normalized


def _is_short_alnum_code(key: str) -> bool:
    """2 字符以内的字母+数字短代号（如 P4/L2/V8/5G）单凭字面易歧义，需结合方向语境触发。"""
    return len(key) <= 2 and key.isascii() and any(c.isalpha() for c in key) and any(c.isdigit() for c in key)


def _word_morphs(word: str) -> list[str]:
    """通用英语词形变化（单复数与 -ing/-er 派生），零领域硬编码。"""
    forms = [word]
    if not word.isascii() or len(word) < 4:
        return forms
    if word.endswith("ies") and len(word) >= 5:
        forms.append(word[:-3] + "y")
    elif word.endswith("y") and word[-2] not in "aeiou":
        forms.append(word[:-1] + "ies")
    if word.endswith(("tches", "shes", "xes", "zes", "sses")) and len(word) >= 5:
        forms.append(word[:-2])
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        forms.append(word[:-1])
    else:
        forms.append(word + ("es" if word.endswith(("ch", "sh", "x", "z", "s")) else "s"))
    if word.endswith("ing") and len(word) >= 6:
        base = word[:-3]
        forms.extend((base + "er", base + "ers"))
    elif word.endswith("ers") and len(word) >= 6:
        forms.extend((word[:-3] + "ing", word[:-1]))
    elif word.endswith("er") and len(word) >= 5:
        forms.extend((word[:-2] + "ing", word + "s"))
    return list(dict.fromkeys(forms))


def _term_forms(term: str) -> tuple[str, ...]:
    """生成通用词形与相邻复合词空格变体（如 data center networks <-> datacenter networks）。"""
    key = _term_key(term or "")
    if not key:
        return ()
    if not key.isascii():
        return (key,)
    parts = key.split()
    forms = [key]
    prefix = " ".join(parts[:-1])
    for morph in _word_morphs(parts[-1]):
        forms.append(f"{prefix} {morph}".strip() if prefix else morph)
    if 2 <= len(parts) <= 3:
        for form in list(forms):
            fp = form.split()
            if len(fp) == 2:
                forms.append(fp[0] + fp[1])
            elif len(fp) == 3:
                forms.append(fp[0] + fp[1] + " " + fp[2])
                forms.append(fp[0] + " " + fp[1] + fp[2])
    return tuple(dict.fromkeys(forms))


def _stem_token(tok: str) -> str:
    w = tok.casefold()
    if not w.isascii() or len(w) < 4 or w in _STEM_STOP:
        return ""
    for suf in (
        "ability", "ibility", "ations", "ation", "ments", "ment", "ities", "ity",
        "ings", "ing", "able", "ible", "ers", "er", "ies", "es", "ed", "s",
    ):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            w = w[:-len(suf)]
            break
    if len(w) >= 5 and w[-1] == w[-2] and w[-1] in "bdgmnprt":
        w = w[:-1]
    return "" if w in _STEM_STOP else w


def _extract_stems(text: str) -> set[str]:
    low = text.casefold()
    stems = {s for tok in re.findall(r"[a-z][a-z0-9]{3,}", low) if (s := _stem_token(tok))}
    for seg in re.findall(r"[\u4e00-\u9fff]{2,}", low):
        for i in range(len(seg) - 1):
            bg = seg[i : i + 2]
            if not any(ch in _CJK_STOP_CHARS for ch in bg):
                stems.add(bg)
    return stems


def _match(term: str, text: str) -> bool:
    normalized = term.casefold()
    if normalized.isascii():
        pattern = _TERM_SEPARATORS.pattern.join(re.escape(part) for part in _TERM_SEPARATORS.split(normalized))
        return bool(re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", text))
    return normalized in text


def _direction_match_terms(direction: dict[str, Any]) -> list[str]:
    """合并方向主词与用户可编辑的双语任务别名（零全局词表硬编码）。"""
    return list(dict.fromkeys([*(direction.get("terms") or ()), *(direction.get("aliases") or ())]))


def _strong_hits(terms: list[str], text: str, *, alias_keys: set[str] | None = None) -> list[str]:
    hits: dict[str, str] = {}
    alias_keys = alias_keys or set()
    for term in terms:
        key = _term_key(term)
        if not key or _is_short_alnum_code(key):
            continue
        forms = _term_forms(term)
        canonical = forms[0]
        if _match(term, text):
            label = "别名命中" if key in alias_keys else "字面命中"
            hits[canonical] = f"{label}「{term}」"
        elif alias := next((form for form in forms if form != key and _match(form, text)), ""):
            hits.setdefault(canonical, f"等价词形「{alias}」")
    return list(hits.values())


def _related_reason(direction: dict[str, Any], title: str, excerpt: str) -> str:
    """零硬编码组合词干弱关联：从用户自身方向词提取词干，跨词干共现且标题命中时进入待确认。"""
    full_text = f"{title} {excerpt}".casefold()
    if any(_match(term, full_text) for term in direction["avoid_terms"]):
        return ""
    title_stems = _extract_stems(title)
    full_stems = _extract_stems(full_text)
    stem_to_terms: dict[str, set[int]] = {}
    all_terms = _direction_match_terms(direction)
    for idx, term in enumerate(all_terms):
        key = _term_key(term)
        if not key or _is_short_alnum_code(key):
            continue
        for stem in _extract_stems(key):
            stem_to_terms.setdefault(stem, set()).add(idx)
    matched_stems = set(stem_to_terms) & full_stems
    matched_title_stems = set(stem_to_terms) & title_stems
    contributing_terms = {idx for s in matched_stems for idx in stem_to_terms[s]}
    if len(matched_stems) >= 3 and len(contributing_terms) >= 2 and len(matched_title_stems) >= 1:
        shown = sorted(matched_stems)[:4]
        return f"语义关联「{'、'.join(shown)}」（候选待确认）"
    for term in all_terms:
        key = _term_key(term)
        if _is_short_alnum_code(key) and _match(key, full_text) and len(matched_stems) >= 2:
            shown = [term, *sorted(matched_stems)[:3]]
            return f"语义关联「{'、'.join(shown)}」（候选待确认）"
    return ""


_SCOPE_STOP = frozenset("a an the of for in on to from with our new study analysis approach method based and or by toward towards evaluation framework".split())
# 通用谓词/语篇结构正则（不含任何领域词或指标词表）：用于区分「被测指标」「背景对比」与「本文研究对象/设计约束/验证机制」。
_METRIC_PRED_BEFORE = re.compile(
    r"\b(?:reduces?|lowers?|decreases?|cuts?|minimizes?|improves?|increases?|boosts?|enhances?|achieves?|attains?|yields?|measures?|"
    r"outperforms?|lower|higher|better|faster|slower|smaller|larger|"
    r"(?:by\s+(?:up\s+to\s+)?)?\d[\d.,%×x~-]*\s*(?:%|×|x)?\s+(?:on|in|for))\b|"
    r"(?:降低|减少|提升|提高|改善|优化|缩短|增加)",
    re.IGNORECASE,
)
_ENV_MODIFIER_AFTER = re.compile(
    r"^\s+(?:conditions?|dynamics|traces?|environments?|settings?|scenarios?|fluctuations?)\b|"
    r"^(?:条件|环境|波动|动态|场景)",
    re.IGNORECASE,
)
_METRIC_NOUN_AFTER = re.compile(
    r"\b(?:reduction|gain|improvement|increase|decrease|drop|violation|violations|overhead|bounds?|by\s+\d|than\b|compared\b|vs\.?\b)\b|"
    r"(?:下降|提升|降低|改善|减少|增加)",
    re.IGNORECASE,
)
_STUDY_FRAME_RE = re.compile(
    r"\b(?:our\s+(?:design|system|approach|method|algorithm|technique|architecture|prototype|framework|solution|work)|"
    r"we\s+(?:design|propose|present|build|implement|develop|introduce|study|investigate|formulate|prototype)|"
    r"this\s+(?:paper|work|study)\s+(?:proposes?|presents?|introduces?|studies|investigates|addresses|tackles|solves)|"
    r"challenging|challenge|constraints?|fundamental\s+(?:problem|issue|limitation|challenge)|"
    r"diminishing|degrading|bottlenecks?|ineffective|insufficient|"
    r"avoids?|eliminates?|prevents?|implemented\s+on|prototyped\s+on|deployed\s+on)\b|"
    r"(?:本文|我们)(?:提出|设计|实现|构建|研究|解决)|(?:设计约束|核心问题|关键挑战|瓶颈|失效|不足|避免|消除|部署在)",
    re.IGNORECASE,
)
_CONTRAST_PREFIX_RE = re.compile(
    r"^(?:unlike|in contrast to|contrary to|compared (?:to|with)|relative to|while (?:existing|prior|traditional|conventional|legacy)|"
    r"whereas (?:existing|prior|traditional|conventional)|不同于|与.{1,24}相比)",
    re.IGNORECASE,
)




def _is_measured_metric_role(term: str, quotes: Sequence[str], metrics: Sequence[str]) -> bool:
    """按谓词-论元语法判断：该方向词在本文中是否仅作为被测指标/结果度量出现，而非研究对象。"""
    forms = _term_forms(term)
    if any(any(_match(form, str(m or "").casefold()) for form in forms) for m in metrics):
        return True
    for quote in quotes:
        ql = str(quote or "").casefold()
        for form in forms:
            pat = r"[\s_-]+".join(re.escape(p) for p in re.split(r"[\s_-]+", form)) if form.isascii() else re.escape(form)
            rx = re.compile(rf"(?<![a-z0-9]){pat}(?![a-z0-9])" if form.isascii() else pat)
            for m in rx.finditer(ql):
                left = ql[max(0, m.start() - 40): m.start()]
                right = ql[m.end(): min(len(ql), m.end() + 40)]
                if _METRIC_PRED_BEFORE.search(left) or _METRIC_NOUN_AFTER.search(right):
                    return True
    return False


def _effective_clause(sent: str) -> str:
    """若句子以背景/基线对比从句开头（如 'Unlike X, our Y...'），仅检验主句陈述的本文工作。"""
    if _CONTRAST_PREFIX_RE.search(sent.strip()):
        parts = re.split(r"[,，]", sent, maxsplit=1)
        return parts[1].strip() if len(parts) > 1 else ""
    return sent


def _match_in_prose(form: str, clause: str) -> bool:
    """在正文句子中匹配方向词；若英文单词仅作为专有名词词组一部分（如 'Radio Access Network'）出现，则不视作独立命中。"""
    normalized = form.casefold()
    if not normalized.isascii():
        return normalized in clause.casefold()
    pattern = _TERM_SEPARATORS.pattern.join(re.escape(part) for part in _TERM_SEPARATORS.split(normalized))
    rx = re.compile(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", re.IGNORECASE)
    single_word = " " not in normalized and "-" not in normalized and "_" not in normalized
    for m in rx.finditer(clause):
        token = clause[m.start():m.end()]
        if single_word and token[:1].isupper():
            before = clause[:m.start()]
            if re.search(r"[A-Z][a-z]+\s+$", before):
                continue
        after = clause[m.end():]
        if _ENV_MODIFIER_AFTER.search(after):
            continue
        return True
    return False


def _is_plain_single_word(term: str) -> bool:
    key = _term_key(term or "").strip()
    return bool(key) and key.isascii() and " " not in key and "-" not in key and "_" not in key


def _direction_task_anchors(direction_terms: Sequence[str], exclude_term: str) -> tuple[str, ...]:
    """当方向包含多个复合任务词（>=2）时，保留完整复合任务词作为锚点，避免把复合词拆成泛化单词放水。"""
    excluded = set(_term_forms(exclude_term))
    compound_terms = [
        _term_key(raw or "").strip()
        for raw in direction_terms
        if _term_key(raw or "").strip() and not _is_plain_single_word(raw) and _term_key(raw or "").strip() not in excluded
    ]
    if len(set(compound_terms)) < 2:
        return ()
    return tuple(dict.fromkeys(compound_terms))


def _links_to_direction_task(term: str, direction_terms: Sequence[str], title: str, excerpt: str) -> bool:
    if not _is_plain_single_word(term) or not direction_terms:
        return True
    anchors = _direction_task_anchors(direction_terms, term)
    if not anchors:
        return True
    full_text = f"{title or ''} {excerpt or ''}".casefold()
    return any(
        any(_match(form, full_text) for form in _term_forms(anchor))
        for anchor in anchors
    )


def _find_direction_evidence_sentence(
    term: str,
    title: str,
    excerpt: str,
    quotes: Sequence[str] = (),
    metrics: Sequence[str] = (),
    direction_terms: Sequence[str] = (),
) -> str:
    """从标题和摘要中找出能证明文章以该词为研究对象、设计约束或验证机制的原句（不限单词/多词）。"""
    if _is_measured_metric_role(term, quotes, metrics):
        return ""
    if not _links_to_direction_task(term, direction_terms, title, excerpt):
        return ""
    forms = _term_forms(term)
    clean_title = (title or "").strip()
    if clean_title and any(_match(form, clean_title.casefold()) for form in forms):
        return clean_title
    for sent in split_sentences(excerpt or ""):
        clause = _effective_clause(sent)
        if not clause:
            continue
        cl = clause.casefold()
        if any(_match_in_prose(form, clause) for form in forms) and _STUDY_FRAME_RE.search(cl):
            return sent
    return ""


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
    if fit.confirmed_direction_id or fit.status in ("excluded", "review") or fit.weak_match or not quotes or fit.reason:
        return ""
    title, excerpt = str(row["title"] or "").casefold(), str(row["excerpt"] or "").casefold()
    candidate = _example_phrases(title)
    if not candidate:
        return ""
    matches = [d["id"] for d, cues in scopes if d["domain"] == row["domain"] and candidate & cues
               and not any(_match(t, title + " " + excerpt) for t in d["avoid_terms"])]
    return matches[0] if len(matches) == 1 else ""


def evaluate_sleep_evidence(
    fit: DirectionFit,
    *,
    title: str = "",
    excerpt: str = "",
    quotes: Sequence[str] = (),
    metrics: Sequence[str] = (),
    evidence_direction_id: str = "",
    allow_domain_scope: bool = False,
) -> tuple[bool, str, str, float]:
    """方向门与子任务覆盖度调制合二为一：返回 (是否通过, 简明原因, 对口依据句, 加分比例 0.0~1.0)。"""
    if fit.status == "excluded":
        return False, "方向已排除", "", 0.0
    if fit.status == "review" or fit.weak_match:
        return False, f"方向待确认（{fit.reason or '弱匹配'}）", "", 0.0
    if fit.confirmed_direction_id:
        if fit.via_example:
            return True, "显式校准正样本", (title or "").strip(), 1.0
        if not fit.matched_terms:
            return False, "缺少具体方向依据", "", 0.0
        non_metric = [t for t in fit.matched_terms if not _is_measured_metric_role(t, quotes, metrics)]
        if not non_metric:
            return False, f"仅命中被测指标词「{'、'.join(fit.matched_terms[:3])}」", "", 0.0
        evidenced = [
            (t, ev) for t in non_metric
            if (ev := _find_direction_evidence_sentence(t, title, excerpt, quotes, metrics, direction_terms=fit.direction_terms))
        ]
        if evidenced:
            ev_term, ev_sent = evidenced[0]
            if len({_term_key(t) for t, _ in evidenced}) >= 2:
                scale = 1.0
            else:
                ev_ascii = _term_key(ev_term).isascii()
                all_same = {_term_key(t) for t in fit.direction_terms if _term_key(t) and _term_key(t).isascii() == ev_ascii}
                matched_same = {_term_key(t) for t in fit.matched_terms if _term_key(t) and _term_key(t).isascii() == ev_ascii}
                clean_title = (title or "").strip().casefold()
                in_title = bool(clean_title and any(_match(form, clean_title) for form in _term_forms(ev_term)))
                full = (
                    len(all_same) <= 1
                    or (len(matched_same) >= 2 and (len(matched_same) / len(all_same)) >= 0.45)
                    or (not _is_plain_single_word(ev_term) and in_title and len(all_same) <= 4)
                )
                scale = 1.0 if full else 0.4
            return True, f"命中方向依据「{ev_term}」", ev_sent, scale
        unlinked = [t for t in non_metric if not _links_to_direction_task(t, fit.direction_terms, title, excerpt)]
        if unlinked and len(unlinked) == len(non_metric):
            return False, f"方向词「{'、'.join(unlinked[:3])}」未与当前方向的具体任务关联", "", 0.0
        return False, f"方向词「{'、'.join(non_metric[:3])}」仅在背景或基线中顺带提及", "", 0.0
    if evidence_direction_id:
        return True, "命中方向正样本复现短语", (title or "").strip(), 1.0
    if allow_domain_scope:
        return True, "领域/专题证据准入", (title or "").strip(), 1.0
    return False, "未命中规则方向", "", 0.0


def sleep_evidence_admission(
    fit: DirectionFit,
    *,
    title: str = "",
    excerpt: str = "",
    quotes: Sequence[str] = (),
    metrics: Sequence[str] = (),
    evidence_direction_id: str = "",
) -> tuple[bool, str, str]:
    """方向门：返回 (是否通过方向门, 简明原因, 凭哪句判对口)。零词表硬编码、零批次耦合、不改基础分。"""
    return evaluate_sleep_evidence(
        fit, title=title, excerpt=excerpt, quotes=quotes, metrics=metrics, evidence_direction_id=evidence_direction_id
    )[:3]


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
        match_terms = _direction_match_terms(direction)
        primary_keys = {_term_key(t) for t in (direction.get("terms") or ())}
        alias_keys = {_term_key(t) for t in (direction.get("aliases") or ()) if _term_key(t) not in primary_keys}
        hits = _strong_hits(match_terms, text, alias_keys=alias_keys)
        raw_matched = tuple(
            term for term in match_terms
            if not _is_short_alnum_code(_term_key(term))
            and any(_match(form, text) for form in _term_forms(term))
        )
        if (example and example["vote"] == "wanted") or hits:
            eligible.append((len(hits) + (20 if example else 0), direction, hits, raw_matched, bool(example and example["vote"] == "wanted")))
    if not eligible:
        title_raw, excerpt_raw = str(row["title"] or ""), str(row["excerpt"] or "")
        weak_hits = [(d, reason) for d in directions if (reason := _related_reason(d, title_raw, excerpt_raw))]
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
    _, direction, hits, raw_matched, via_example = eligible[0]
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
    return DirectionFit("priority", ident, name, reason, 1.35, matched_terms=raw_matched, via_example=via_example, direction_terms=tuple(_direction_match_terms(direction)))
