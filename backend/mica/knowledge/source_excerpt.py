"""从公开来源的载荷中保留有出处的短文本。"""

from __future__ import annotations

from html.parser import HTMLParser
import re

MAX_EXCERPT_CHARS = 1200
_BLOCKS = {"article", "blockquote", "br", "div", "h1", "h2", "h3", "li", "main", "p", "section", "td"}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_SKIP = {"script", "style", "noscript", "template", "nav", "footer", "header"}
_CONTENT_CONTAINER_CLASSES = frozenset({
    "prose", "article-body", "article-content", "post-content", "blog-content",
    "entry-content", "markdown-body",
})

SCREENING_CRITERIA = {
    "evaluated_mechanism": "优先有可核验验证方法、实验设置或原型的技术机制",
    "quantitative_comparison": "优先给出可核验的定量对照",
}
EVIDENCE_CONDITIONS = {"comparison_target": "明确对照对象", "evaluation_scope": "明确评估条件或适用边界"}
_METRIC = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|×|倍|(?:个)?百分点|x(?![a-z0-9])|(?:[TGMK]?bps|ms|us|ns|khz|mhz|ghz|gb|tb|mb|mw|kw|db|mg|ml|nm)(?![a-z0-9]))",
    re.I,
)
_COMPARISON = re.compile(
    r"\b(?:lower|higher|reduce|increase|improv|faster|slower|smaller|larger|better|worse|over |compared|baseline|outperform|exceed|surpass|vs\.)|"
    r"(?:相比|相较|对比|基线|降低|下降|减少|提升|提高|增加|优于|高于|低于|快于|慢于)",
    re.I,
)
_EVALUATION = re.compile(r"experiment|testbed|prototype|evaluat|benchmark|simulation|test suite|实测|实验|对照|原型|评测", re.I)
_PROSPECTIVE = re.compile(
    r"\b(?:will|may|might|could|aims? to|plans? to|promises? to|hopes? to|intends? to|seeks? to|"
    r"expect(?:s|ed)? to)\s+[a-z]{3,}|\bdesigned to\s+(?:evaluat|reduc|improv|lower|benchmark|increas)|"
    r"预计|有望|计划将|拟将|旨在将",
    re.I,
)
_CONDITION_PATTERNS = {
    "comparison_target": re.compile(
        r"\b(?:compared (?:to|with|against)|relative to|vs\.?|against|than|outperforms?|exceeds?|surpasses?|beats?|"
        r"(?:speedup|gain|improvement|reduction|faster|lower|higher|better)\s+over)\s+[^,.;，。；]{2,100}|"
        r"\b(?:[a-z-]+ ){0,3}baseline\b|"
        r"(?:与|和|跟|同)\s*[^，。；,.;]{1,40}?\s*(?:相比|比较|对比|而言)|"
        r"(?:相较于?|相比于?|对比|优于|快于|慢于|高于|低于|对照组为)\s*[^，。；,.;]{1,45}|"
        r"(?:较|比(?![如例特重较]))\s*[^，。；,.;]{1,35}",
        re.I,
    ),
    "evaluation_scope": re.compile(
        r"\b(?:under|across|at (?:the same|equal)|limited to|only for|using a)\s+[^,.;，。；]{3,100}|"
        r"仅适用于[^，。；]{2,60}|"
        r"在[^，。；]{2,45}?(?:下|上|中|内)(?=[，。；]|$)",
        re.I,
    ),
}


def evidence_conditions(quote: str) -> dict[str, str]:
    return {key: match.group().strip() for key, pattern in _CONDITION_PATTERNS.items() if (match := pattern.search(quote))}


def grounded_criterion_matches(name: str, quote: str, conditions: tuple[str, ...] = ()) -> bool:
    if _PROSPECTIVE.search(quote):
        return False
    conds = evidence_conditions(quote)
    if name == "quantitative_comparison":
        supported = bool(_METRIC.search(quote) and ("comparison_target" in conds or _COMPARISON.search(quote)))
    else:
        supported = name == "evaluated_mechanism" and bool(_EVALUATION.search(quote))
    return supported and (not conditions or set(conditions) <= conds.keys())


_NON_TERMINAL_ABBREV = re.compile(
    r"(?:\b(?:vs|v\.s|e\.g|i\.e|w\.r\.t|s\.t|et\s+al|resp|fig|figs|eq|eqs|sec|tab|no|ref|dr|prof|approx|ca|cf|etc))\.$",
    re.IGNORECASE,
)
_DANGLING_TAIL = re.compile(
    r"(?:\.\.\.|…|[,;:—–-]|\b(?:and|or|but|while|with|without|for|to|of|in|into|on|over|under|within|across|through|"
    r"between|against|via|using|including|where|when|the|a|an|that|which|as|by|from|than|vs|compared))$",
    re.IGNORECASE,
)
_CLOSING_PUNCT = frozenset(")\"'”’」』]")


def split_sentences(text: str) -> list[str]:
    """按完整句切分中英文文本，不把 vs./e.g./i.e. 等非句末缩写或未闭合括号内的句点当成断句边界。"""
    normalized = " ".join((text or "").split())
    if not normalized:
        return []
    out: list[str] = []
    start = 0
    paren_depth = 0
    n = len(normalized)
    for i, ch in enumerate(normalized):
        if ch in "(（":
            paren_depth += 1
        elif ch in ")）":
            paren_depth = max(0, paren_depth - 1)
        elif ch in "。！？":
            if paren_depth == 0:
                seg = normalized[start:i + 1].strip()
                if seg:
                    out.append(seg)
                start = i + 1
        elif ch in ".!?" and paren_depth == 0:
            end_pos = i + 1
            while end_pos < n and normalized[end_pos] in _CLOSING_PUNCT:
                end_pos += 1
            if end_pos < n and normalized[end_pos].isspace():
                if ch == "." and _NON_TERMINAL_ABBREV.search(normalized[start:i + 1]):
                    continue
                candidate = normalized[start:end_pos].strip()
                if candidate:
                    out.append(candidate)
                start = end_pos + 1
    tail = normalized[start:].strip()
    if tail:
        out.append(tail)
    return out


def is_complete_quote(sentence: str) -> bool:
    s = (sentence or "").strip()
    if not s:
        return False
    if (
        s.count("(") != s.count(")")
        or s.count("（") != s.count("）")
        or s.count("[") != s.count("]")
        or s.count("“") != s.count("”")
        or s.count('"') % 2 != 0
    ):
        return False
    if _NON_TERMINAL_ABBREV.search(s) or _DANGLING_TAIL.search(s):
        return False
    return True


def source_ranking_quotes(excerpt: str, *, max_sentence_chars: int | None = 480, all_matches: bool = False) -> tuple[str, ...]:
    sentences = [s for s in split_sentences(excerpt or "") if is_complete_quote(s)]
    valid = [s for s in sentences if max_sentence_chars is None or 24 <= len(s) <= max_sentence_chars]
    if all_matches:
        return tuple(dict.fromkeys(
            s for s in valid if any(grounded_criterion_matches(criterion, s) for criterion in SCREENING_CRITERIA)
        ))
    selected = (
        max((s for s in valid if grounded_criterion_matches(criterion, s)),
            key=lambda s: len(evidence_conditions(s)), default="")
        for criterion in SCREENING_CRITERIA
    )
    return tuple(dict.fromkeys(s for s in selected if s))


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.main: list[str] = []
        self.description = ""
        self._hidden: list[str] = []
        self._primary = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.rsplit(":", 1)[-1]
        if tag in _SKIP:
            self._hidden.append(tag)
        if tag in ("main", "article"):
            self._primary += 1
        if tag == "meta" and not self.description:
            fields = dict(attrs)
            name = (fields.get("name") or fields.get("property") or "").lower()
            if name in ("description", "og:description"):
                self.description = fields.get("content") or ""
        if tag in _BLOCKS:
            self.handle_data(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.rsplit(":", 1)[-1]
        if self._hidden and self._hidden[-1] == tag:
            self._hidden.pop()
        if tag in _BLOCKS:
            self.handle_data(" ")
        if tag in ("main", "article"):
            self._primary = max(0, self._primary - 1)

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)
            if self._primary:
                self.main.append(data)


def _extract(value: str) -> _VisibleText:
    parser = _VisibleText()
    parser.feed(value)
    parser.close()
    return parser


def _plain(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


def source_text(value: str | None, limit: int = MAX_EXCERPT_CHARS) -> str:
    if not value:
        return ""
    return _plain(_extract(value).parts)[:limit].rstrip()


def page_text(value: str) -> tuple[str, str]:
    parser = _extract(value)
    full = _plain(parser.parts)
    excerpt = source_text(parser.description) or _plain(parser.main) or full
    return full, excerpt[:MAX_EXCERPT_CHARS].rstrip()


def specific_excerpt(excerpt: str, title: str) -> str:
    return excerpt if excerpt.rstrip("。.!？?").casefold() != title.rstrip("。.!？?").casefold() else ""


class _ArticleText(HTMLParser):
    """补抓专用：正文与标题分开收集，不把站点 metadata 当逐篇正文。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.article: list[str] = []
        self.main: list[str] = []
        self.headings: list[list[str]] = []
        self.titles: list[str] = []
        self.page_title: list[str] = []
        self.canonical = ""
        self.nodes = 0
        self.content: list[list[str]] = []
        self.content_roots: list[tuple[int, list[str]]] = []
        self.body: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 60000 or len(self.stack) >= 256:
            raise ValueError("公开页面结构超过正文抽取上限")
        fields = dict(attrs)
        tokens = set((fields.get("class") or "").split()) | {fields.get("id") or ""}
        if (tag in ("article", "section", "div") and (
                tokens & _CONTENT_CONTAINER_CLASSES
                or fields.get("itemprop") == "articleBody" or fields.get("role") == "article")):
            parts: list[str] = []
            self.content.append(parts)
            self.content_roots.append((len(self.stack) + 1, parts))
        if tag == "meta" and (fields.get("property") or fields.get("name") or "").lower() == "og:title":
            self.titles.append(fields.get("content") or "")
        if tag == "link" and "canonical" in (fields.get("rel") or "").lower().split():
            self.canonical = fields.get("href") or ""
        if tag == "h1":
            self.headings.append([])
        if tag in _BLOCKS:
            self._body("\n")
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in _BLOCKS:
            self._body("\n")
        if tag in self.stack:
            del self.stack[len(self.stack) - 1 - self.stack[::-1].index(tag):]
            self.content_roots = [(depth, parts) for depth, parts in self.content_roots if depth <= len(self.stack)]

    def _body(self, data):
        ignored = (*_SKIP, "aside", "form", "button", "select")
        if not any(tag in self.stack for tag in ignored):
            for _, parts in self.content_roots:
                parts.append(data)
            if "article" in self.stack:
                self.article.append(data)
            if "main" in self.stack:
                self.main.append(data)
            if "body" in self.stack:
                self.body.append(data)

    def handle_data(self, data):
        if not any(tag in self.stack for tag in ("script", "style", "noscript", "template")):
            if "title" in self.stack:
                self.page_title.append(data)
            if "h1" in self.stack and self.headings:
                self.headings[-1].append(data)
        self._body(data)


def _matching_title(candidate: str, heading: str) -> bool:
    import re

    def normalized(value):
        return " ".join(re.findall(r"[\w]+", value.casefold()))

    left, right = normalized(candidate), normalized(heading)
    if len(left) >= 12 and (left in right or right in left and len(right) >= 12):
        return True

    def terms(value):
        words = set(re.findall(r"[a-z0-9][a-z0-9+.-]{1,}", value.casefold()))
        for run in re.findall(r"[\u3400-\u9fff]+", value):
            words.update(run[index:index + 2] for index in range(len(run) - 1))
        return words

    expected, actual = terms(candidate), terms(heading)
    return len(expected & actual) >= 2 and len(expected & actual) / max(len(expected), 1) >= 0.75


def _candidate_paragraphs(value: str, title: str, requested_url: str, final_url: str) -> list[str]:
    from urllib.parse import urljoin, urlsplit

    generic_paths = {"", "/", "/blog", "/blogs", "/news", "/posts", "/articles"}
    requested, final = urlsplit(requested_url), urlsplit(final_url)
    if not final.query and final.path.rstrip("/").lower() in generic_paths:
        reason = "候选链接跳转至主页或栏目页" if requested.path != final.path else "候选链接指向主页或栏目页"
        raise ValueError(reason + "，未取得对应文章正文")
    parser = _ArticleText()
    parser.feed(value)
    parser.close()
    titles = ["".join(parts) for parts in parser.headings] + parser.titles + ["".join(parser.page_title)]
    if not any(_matching_title(title, heading) for heading in titles):
        raise ValueError("页面标题与候选文章不匹配，未保存通用页面文案")
    if parser.canonical:
        canonical = urlsplit(urljoin(final_url, parser.canonical))
        if not canonical.query and canonical.path.rstrip("/").lower() in generic_paths:
            raise ValueError("页面 canonical 指向主页或栏目页，未取得对应文章正文")
    # 通用 SSR 正文语义容器（含 Tailwind prose）优先；不依赖站点或文章标题硬编码。
    # 标题与导航不进入正文片段，保留段落边界，避免从模板中间或半句话起读。
    parts = max(parser.content, key=lambda value: len("".join(value)), default=[]) or parser.article or parser.main
    if not parts:
        parts = parser.body

    paragraphs = [line for part in "".join(parts).splitlines() if (line := " ".join(part.split()))]
    substantial = [line for line in paragraphs if len(line) >= 40 and specific_excerpt(line, title)]
    if sum(map(len, substantial)) < 120:
        raise ValueError("页面没有足够的对应文章正文，未使用站点介绍代替摘要")
    ui_noise = {
        "back to articles", "update on github", "upvote", "published", "share",
        "copy", "copy link", "subscribe", "sign in", "log in", "table of contents", "contents",
    }
    first_body = next(
        (idx for idx, line in enumerate(paragraphs) if len(line) >= 40 and specific_excerpt(line, title)),
        0,
    )
    cleaned: list[str] = []
    for idx, line in enumerate(paragraphs):
        if line.casefold() in ui_noise or re.fullmatch(r"\d{1,5}", line):
            continue
        if idx < first_body and not _matching_title(title, line):
            continue
        cleaned.append(line)
    return cleaned or substantial


def candidate_article_text(value: str, title: str, requested_url: str, final_url: str) -> str:
    return "\n\n".join(_candidate_paragraphs(value, title, requested_url, final_url))


def clip_excerpt(text: str, title: str = "", limit: int = MAX_EXCERPT_CHARS) -> str:
    """从已取得的全文截出短摘：只取成段正文，按句收尾，装不下的尾段丢弃。"""
    selected: list[str] = []
    for paragraph in text.split("\n"):
        if len(paragraph) < 40 or not specific_excerpt(paragraph, title):
            continue
        remaining = limit - sum(map(len, selected)) - len(selected)
        if len(paragraph) <= remaining:
            selected.append(paragraph)
            continue
        boundaries = [hit for hit in re.finditer(r"[。！？!?][\"'”’）)]*|\.[\"'”’）)]*(?=\s|$)", paragraph[:remaining]) if hit.end() >= 80]
        if not selected and boundaries:
            selected.append(paragraph[:boundaries[-1].end()])
        break
    return "\n".join(selected).rstrip()
