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

    def __init__(self, *, include_headings: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.include_headings = include_headings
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
        if not self.include_headings:
            ignored += ("h1", "h2", "h3", "h4", "h5", "h6")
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


def _candidate_paragraphs(value: str, title: str, requested_url: str, final_url: str, *, include_headings: bool) -> list[str]:
    from urllib.parse import urljoin, urlsplit

    generic_paths = {"", "/", "/blog", "/blogs", "/news", "/posts", "/articles"}
    requested, final = urlsplit(requested_url), urlsplit(final_url)
    if not final.query and final.path.rstrip("/").lower() in generic_paths:
        reason = "候选链接跳转至主页或栏目页" if requested.path != final.path else "候选链接指向主页或栏目页"
        raise ValueError(reason + "，未取得对应文章正文")
    parser = _ArticleText(include_headings=include_headings)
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
    if not parts and include_headings:
        parts = parser.body
    paragraphs = [line for part in "".join(parts).splitlines() if (line := " ".join(part.split()))]
    substantial = [line for line in paragraphs if len(line) >= 40 and specific_excerpt(line, title)]
    if sum(map(len, substantial)) < 120:
        raise ValueError("页面没有足够的对应文章正文，未使用站点介绍代替摘要")
    if not include_headings:
        return substantial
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
    return "\n\n".join(_candidate_paragraphs(value, title, requested_url, final_url, include_headings=True))


def candidate_page_excerpt(value: str, title: str, requested_url: str, final_url: str) -> str:
    """只为匹配到候选标题的具体文章取正文；证据不足交回补抓失败状态。"""
    paragraphs = _candidate_paragraphs(value, title, requested_url, final_url, include_headings=False)
    selected: list[str] = []
    for paragraph in paragraphs:
        remaining = MAX_EXCERPT_CHARS - sum(map(len, selected)) - len(selected)
        if len(paragraph) <= remaining:
            selected.append(paragraph)
            continue
        if not selected:
            import re
            boundaries = [hit for hit in re.finditer(r"[。！？!?][\"'”’）)]*|\.[\"'”’）)]*(?=\s|$)", paragraph[:remaining]) if hit.end() >= 80]
            if boundaries:
                selected.append(paragraph[:boundaries[-1].end()])
        break
    if not selected:
        raise ValueError("正文首段超过短摘上限且无完整句，未保存截断模板")
    return "\n".join(selected).rstrip()
