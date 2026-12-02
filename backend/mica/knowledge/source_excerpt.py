"""从公开来源的载荷中保留有出处的短文本。"""

from __future__ import annotations

from html import escape
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit

MAX_EXCERPT_CHARS = 1200
_BLOCKS = {"article", "blockquote", "br", "div", "h1", "h2", "h3", "li", "main", "p", "section", "td"}
_SKIP = {"script", "style", "noscript", "template", "nav", "footer", "header"}
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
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


_SNAP_DROP_TAGS = {
    "script", "style", "noscript", "template", "iframe", "object", "embed", "applet",
    "form", "input", "button", "select", "textarea", "nav", "footer", "aside", "dialog", "menu", "svg",
}
_SNAP_KEEP_TAGS = {
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "section", "span", "br", "hr",
    "a", "strong", "b", "em", "i", "u", "s", "del", "code", "pre", "blockquote",
    "ul", "ol", "li", "dl", "dt", "dd", "table", "thead", "tbody", "tfoot",
    "tr", "th", "td", "caption", "figure", "figcaption", "img", "picture", "source",
    "details", "summary", "sub", "sup", "mark", "time", "video", "audio", "kbd", "samp", "var",
}
_SNAP_ALLOWED_ATTRS = {
    "href", "src", "srcset", "alt", "title", "colspan", "rowspan", "width", "height",
    "start", "open", "controls", "poster", "loading", "datetime", "lang", "dir",
}


def _safe_snapshot_url(raw: str, base_url: str, *, allow_data_image: bool = False) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if val.startswith("#"):
        return val
    low = val.lower()
    if low.startswith(("javascript:", "vbscript:")):
        return ""
    if low.startswith("data:"):
        return val if allow_data_image and low.startswith("data:image/") else ""
    joined = urljoin(base_url, val)
    scheme = urlsplit(joined).scheme.lower()
    return joined if scheme in ("http", "https") else ""


def _safe_srcset(raw: str, base_url: str) -> str:
    items: list[str] = []
    for part in (raw or "").split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        safe = _safe_snapshot_url(tokens[0], base_url, allow_data_image=True)
        if safe:
            items.append(" ".join([safe, *tokens[1:]]))
    return ", ".join(items)


def _visible_text_len(html_fragment: str) -> int:
    return len(" ".join(re.sub(r"<[^>]+>", " ", html_fragment).split()))


def is_valid_snapshot_html(data: bytes) -> bool:
    """校验已落盘的网页快照确实包含有效正文，排除被导航标签截断的空壳快照。"""
    if not data or not data.lstrip()[:16].lower().startswith(b"<!doctype html"):
        return False
    text = data.decode("utf-8", errors="replace")
    match = re.search(r"<article\b[^>]*>(.*)</article>", text, re.IGNORECASE | re.DOTALL)
    if not match:
        match = re.search(r"<body\b[^>]*>(.*)</body>", text, re.IGNORECASE | re.DOTALL)
    body = match.group(1) if match else text
    return _visible_text_len(body) >= 80


class _ArticleHtmlSanitizer(HTMLParser):
    """抽取文章主体并按白名单净化 HTML（去脚本/表单/导航，绝对化资源地址）。"""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.stack: list[str] = []
        self.body_parts: list[str] = []
        self.article_parts: list[str] = []
        self.main_parts: list[str] = []
        self.content_containers: list[tuple[int, list[str], int]] = []
        self.completed_contents: list[tuple[int, list[str]]] = []
        self.nodes = 0

    def _in_dropped(self) -> bool:
        return any(tag in _SNAP_DROP_TAGS for tag in self.stack)

    def _emit(self, chunk: str, text_len: int = 0) -> None:
        if "body" in self.stack and "header" not in self.stack:
            self.body_parts.append(chunk)
        if "article" in self.stack:
            self.article_parts.append(chunk)
        if "main" in self.stack:
            self.main_parts.append(chunk)
        for idx, (depth, parts, tlen) in enumerate(self.content_containers):
            parts.append(chunk)
            if text_len:
                self.content_containers[idx] = (depth, parts, tlen + text_len)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower().rsplit(":", 1)[-1]
        self.nodes += 1
        if self.nodes > 80000 or len(self.stack) >= 256:
            return
        if tag not in _VOID_TAGS:
            self.stack.append(tag)
        if tag in _SNAP_DROP_TAGS or self._in_dropped():
            return

        fields = dict(attrs)
        tokens = set((fields.get("class") or "").split()) | {fields.get("id") or ""}
        if tag in ("article", "section", "div") and (
            tokens & _CONTENT_CONTAINER_CLASSES
            or fields.get("itemprop") == "articleBody"
            or fields.get("role") == "article"
        ):
            self.content_containers.append((len(self.stack), [], 0))

        if tag not in _SNAP_KEEP_TAGS:
            return

        safe_attrs: list[str] = []
        for raw_k, raw_v in attrs:
            k = raw_k.lower()
            if k not in _SNAP_ALLOWED_ATTRS or raw_v is None:
                continue
            if k in ("href", "src", "poster"):
                resolved = _safe_snapshot_url(
                    raw_v,
                    self.base_url,
                    allow_data_image=(k == "src" and tag in ("img", "source")),
                )
                if not resolved:
                    continue
                v = resolved
            elif k == "srcset":
                v = _safe_srcset(raw_v, self.base_url)
                if not v:
                    continue
            else:
                v = raw_v
            safe_attrs.append(f'{k}="{escape(v, quote=True)}"')
        if tag == "a":
            safe_attrs.extend(['target="_blank"', 'rel="noreferrer noopener"'])
        attr_str = (" " + " ".join(safe_attrs)) if safe_attrs else ""
        self._emit(f"<{tag}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_low = tag.lower().rsplit(":", 1)[-1]
        self.handle_starttag(tag_low, attrs)
        if tag_low not in _VOID_TAGS and self.stack and self.stack[-1] == tag_low:
            self.handle_endtag(tag_low)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower().rsplit(":", 1)[-1]
        if tag in _VOID_TAGS:
            return
        was_dropped = self._in_dropped()
        if not was_dropped and tag in _SNAP_KEEP_TAGS:
            self._emit(f"</{tag}>")
        if tag in self.stack:
            del self.stack[len(self.stack) - 1 - self.stack[::-1].index(tag):]
        still_open: list[tuple[int, list[str], int]] = []
        for depth, parts, tlen in self.content_containers:
            if depth <= len(self.stack):
                still_open.append((depth, parts, tlen))
            else:
                self.completed_contents.append((tlen, parts))
        self.content_containers = still_open

    def handle_data(self, data: str) -> None:
        if not data or self._in_dropped():
            return
        self._emit(escape(data, quote=False), len(data.strip()))


def build_article_snapshot_html(raw_html: str, base_url: str, title: str = "") -> str:
    """将网页正文清洗为同源安全的独立可读 HTML 快照。"""
    if not raw_html or not raw_html.strip():
        return ""
    parser = _ArticleHtmlSanitizer(base_url)
    try:
        parser.feed(raw_html)
        parser.close()
    except Exception:
        return ""
    all_contents = [
        *parser.completed_contents,
        *((tlen, parts) for _, parts, tlen in parser.content_containers),
    ]
    candidates = [(tlen, parts) for tlen, parts in all_contents if tlen >= 120]
    article_html = "".join(parser.article_parts)
    main_html = "".join(parser.main_parts)
    fragment = (
        "".join(max(candidates, key=lambda item: item[0])[1])
        if candidates
        else (
            article_html
            if _visible_text_len(article_html) >= 120
            else (
                main_html
                if _visible_text_len(main_html) >= 120
                else "".join(parser.body_parts)
            )
        )
    ).strip()
    if _visible_text_len(fragment) < 80:
        return ""
    safe_base = escape(_safe_snapshot_url(base_url, base_url) or base_url, quote=True)
    safe_title = escape(title or "网页原件", quote=False)
    heading = f"<h1>{safe_title}</h1>\n" if title.strip() and "<h1" not in fragment.lower() else ""
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n<head>\n'
        '  <meta charset="utf-8" />\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1" />\n'
        f'  <base href="{safe_base}" target="_blank" />\n'
        f"  <title>{safe_title}</title>\n"
        "  <style>\n"
        "    :root { color-scheme: light dark; }\n"
        "    * { box-sizing: border-box; }\n"
        "    body { margin: 0; padding: 22px 26px 40px; font: 15px/1.75 -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC', 'Microsoft YaHei', sans-serif; color: #18231e; background: #ffffff; overflow-wrap: anywhere; }\n"
        "    @media (prefers-color-scheme: dark) {\n"
        "      body { color: #e7efe9; background: #131b17; }\n"
        "      a { color: #6cd4a0; }\n"
        "      pre, code { background: #1c2822; border-color: #2c3d35; }\n"
        "      blockquote { border-color: #3b8d68; background: #18231e; color: #b9cabf; }\n"
        "      th, td { border-color: #2c3d35; }\n"
        "      th { background: #1a2520; }\n"
        "      hr { border-top-color: #2c3d35; }\n"
        "    }\n"
        "    article { max-width: 780px; margin: 0 auto; }\n"
        "    h1, h2, h3, h4 { line-height: 1.35; margin: 1.35em 0 0.55em; }\n"
        "    p, ul, ol, blockquote, pre, table, figure { margin: 0 0 1em; }\n"
        "    img, video, picture { max-width: 100%; height: auto; border-radius: 8px; }\n"
        "    a { color: #1f6f4a; text-decoration: underline; text-underline-offset: 2px; }\n"
        "    pre { padding: 12px 14px; border-radius: 8px; border: 1px solid #e1e8e4; background: #f5f8f6; overflow-x: auto; font-size: 13px; line-height: 1.55; }\n"
        "    code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.9em; padding: 1px 4px; border-radius: 4px; background: #f2f6f4; }\n"
        "    pre code { padding: 0; background: transparent; }\n"
        "    blockquote { padding: 8px 14px; border-left: 3px solid #2d6a4f; background: #f6faf8; color: #41524a; border-radius: 0 8px 8px 0; }\n"
        "    table { width: 100%; border-collapse: collapse; display: block; overflow-x: auto; font-size: 13.5px; }\n"
        "    th, td { padding: 7px 10px; border: 1px solid #dce5e0; text-align: left; }\n"
        "    th { background: #f3f7f5; font-weight: 600; }\n"
        "    hr { border: 0; border-top: 1px solid #dce5e0; margin: 1.6em 0; }\n"
        "  </style>\n"
        "</head>\n<body>\n<article>\n"
        f"{heading}"
        f"{fragment}\n"
        "</article>\n</body>\n</html>\n"
    )
