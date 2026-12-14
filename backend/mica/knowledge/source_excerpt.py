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
    r"\d+(?:\.\d+)?\s*(?:%|×(?!\s*\d)|倍|(?:个)?百分点|x(?![a-z0-9]|\s*\d)|"
    r"(?:[TGMK]?bps|ms|us|ns|khz|mhz|ghz|gb|tb|mb|mw|kw|db|mg|ml|nm)(?![a-z0-9])|"
    r"(?:times|-?fold|percent(?:age)?(?:\s+points?)?|orders?\s+of\s+magnitude)\b)",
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
_NUM_THRESHOLD = (
    r"(?:[~≈<>≤≥]\s*)?\d+(?:\.\d+)?\s*(?:%|×(?!\s*\d)|倍|(?:个)?百分点|x(?![a-z0-9]|\s*\d)|"
    r"(?:[TGMK]?bps|ms|us|ns|khz|mhz|ghz|gb|tb|mb|mw|kw|db|mg|ml|nm)(?![a-z0-9])|"
    r"(?:times|fold|percent|orders?\s+of\s+magnitude|percent(?:age)?\s+points?)\b|"
    r"秒|毫秒|微秒|纳秒|次|个|条|项|万|亿)"
)
_EN_QTY_UNIT_NOUN = (
    r"(?:percent(?:age)?(?:\s+points?)?|times|-?fold|orders?\s+of\s+magnitude|"
    r"hundred|thousand|million|billion|dozen|half|quarter|third|fourth|fifth|tenth|"
    r"seconds?|milliseconds?|microseconds?|nanoseconds?|minutes?|hours?|days?|weeks?|months?|years?|"
    r"bytes?|bits?|tokens?|samples?|steps?|epochs?|iterations?|layers?|parameters?|"
    r"[TGMK]?bps|ms|us|ns|khz|mhz|ghz|gb|tb|mb|kb|mw|kw|db|mg|ml|nm)\b"
)
_EN_CARDINAL_WORD = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|twenty|thirty|forty|fifty|hundred|thousand|million|billion)"
)
_EN_WORD_QTY = (
    r"(?:twice|double|triple|quadruple|half|quarter|zero|[a-z]+fold)\b|"
    r"(?:" + _EN_CARDINAL_WORD + r"\b(?=\s*(?:[,.;:!?)]|$|" + _EN_QTY_UNIT_NOUN + r")))|"
    r"(?:a|an)\s+(?:few|couple|dozen|hundred|thousand|million|billion|half|quarter|third|fourth|fifth|tenth|"
    r"second|millisecond|microsecond|nanosecond|minute|hour|day|byte|percent|orders?\s+of\s+magnitude)\b"
)
_EN_NULL_TARGET = r"(?:nothing|none|no\s+(?:baseline|comparison|control|prior\s+work|reference))\b"
_EN_NON_TARGET = (
    r"(?:\d|[~≈<>≤≥]\s*\d|"
    r"(?:about|approximately|nearly|around|roughly|at\s+(?:least|most)|over|under)\s+(?:\d|" + _EN_WORD_QTY + r")|"
    + _EN_WORD_QTY + r"|" + _EN_NULL_TARGET + r"|"
    r"(?:before|previously|ever|expected)\b|"
    r"(?:normal|usual|average|typical)(?=\s*(?:[,.;:!?)]|$)))"
)
_ZH_VAGUE_TARGET = (
    r"(?:之下|而言|来看|以往|之前|以前|过去|此前|去年|上[一]?年|上[一]?月|平时|预期|阈值|目标|"
    r"(?:一般|常规|普通)(?:情况|水平)|(?:一般|常规|普通)(?=[，。；,.;\s]|$|[^\u4e00-\u9fff]|[高低下快慢多少好差]))"
)
_NEGATED_BASELINE = re.compile(
    r"\b(?:no|without(?:\s+(?:a|any))?|lacks?|lacking|non-)\s*(?:[a-z-]+\s+){0,2}baselines?\b",
    re.I,
)
_TARGET_CHUNK = r"(?:[^,.;，。；]|\.(?=\w))"
_LIST_ITEM = r"(?!(?:and|or)\b)[A-Za-z0-9_./+-]{1,32}"
_EN_TARGET_SPAN = (
    _TARGET_CHUNK + r"{2,100}"
    r"(?:(?:\s*,\s*" + _LIST_ITEM + r"){1,4}\s*,?\s*(?:and|or)\s+" + _LIST_ITEM + r")?"
)
_EN_DOWN_V = (
    r"reduc(?:e[ds]?|ing|tions?)|lower(?:s|ed|ing)?|decreas(?:e[ds]?|ing)|"
    r"cut(?:s|ting)?|sav(?:e[ds]?|ing|ings)|drop(?:s|ped|ping)?|shrink(?:s|ing)?|"
    r"less|fewer|smaller|shorter|slower"
)
_EN_UP_V = (
    r"improv(?:e[ds]?|ing|ements?)|increas(?:e[ds]?|ing)|boost(?:s|ed|ing)?|"
    r"higher|faster|more|larger|better|gain(?:s|ed|ing)?|speedups?|"
    r"outperform(?:s|ed|ing)?|exceed(?:s|ed|ing)?|surpass(?:es|ed|ing)?|beats?"
)
_EN_ACT_V = r"achiev(?:e[ds]?|ing)|deliver(?:s|ed|ing)?|yield(?:s|ed|ing)?|offer(?:s|ed|ing)?|provid(?:e[ds]?|ing)|attain(?:s|ed|ing)?|supports?"
_ZH_DOWN_V = r"降低|下降|减少|节省|缩短|低于|小于|慢于"
_ZH_UP_V = r"提升|提高|增加|增强|加快|提速|优于|高于|快于"
_WORD_MULTIPLIER = re.compile(r"\b(?:twice|double|triple|quadruple)\b", re.I)
_COMPARISON_PREDICATE = re.compile(r"\b(?:" + _EN_UP_V + r"|" + _EN_DOWN_V + r"|" + _EN_ACT_V + r"|worse)\b", re.I)
_DIR_DOWN = re.compile(r"\b(?:" + _EN_DOWN_V + r")\b|(?:" + _ZH_DOWN_V + r")", re.I)
_DIR_UP = re.compile(r"\b(?:" + _EN_UP_V + r"|twice|double|triple|quadruple)\b|(?:" + _ZH_UP_V + r")", re.I)
_IMPROVEMENT_PREDICATE = re.compile(
    r"\b(?:improv(?:e[ds]?|ing|ements?)|reduc(?:e[ds]?|ing|tions?)|lower(?:s|ed|ing)?|faster|slower|better|worse|smaller|larger|"
    r"increas(?:e[ds]?|ing)|decreas(?:e[ds]?|ing)|boost(?:s|ed|ing)?|cut(?:s|ting)?|sav(?:e[ds]?|ing|ings)|gain(?:s|ed|ing)?|speedups?|"
    r"outperform(?:s|ed|ing)?|exceed(?:s|ed|ing)?|surpass(?:es|ed|ing)?|beats?|"
    r"higher\s+(?:throughput|bandwidth|performance|speed|accuracy|efficiency|utilization|scalability)|as\s+(?:many|much|fast)\b)|"
    r"\d+(?:\.\d+)?\s*(?:×(?!\s*\d)|x(?![a-z0-9]|\s*\d)|times\b|-?fold\b|倍)|(?:" + _ZH_DOWN_V + r"|" + _ZH_UP_V + r")",
    re.I,
)
_OVER_NON_TARGET = (
    r"(?:\d|[~≈<>≤≥]\s*\d|" + _NUM_THRESHOLD + r"|" + _EN_WORD_QTY + r"|" + _EN_NULL_TARGET + r"|"
    r"(?:more|less|greater|fewer)\s+than\s+|"
    r"(?:time|the\s+(?:past|last|next|course|period|duration|span|years?|months?|weeks?|days?|hours?|network|internet|wire|air|cloud|globe|world))\b|"
    r"(?:a\s+(?:wide\s+range|variety|range|period|span|set|series|number|collection|total)\s+of)\b|"
    r"(?:various|multiple|several|different|diverse|all|many|numerous|hundreds|thousands|millions)\b)"
)
_OVER_PREV_TRANSPORT = re.compile(
    r"\b(?:run(?:s|ning)?|operat(?:e[ds]?|ing)|deploy(?:s|ed|ing)?|transmi(?:t(?:s|ted|ting)?)|sen(?:d[s]?|t|ding)|"
    r"stream(?:s|ed|ing)?|communicat(?:e[ds]?|ing)|buil(?:t|d[s]?|ding)|layer(?:ed|ing)?|execut(?:e[ds]?|ing)|"
    r"work(?:s|ed|ing)?|train(?:s|ed|ing)?|evaluat(?:e[ds]?|ing)|test(?:s|ed|ing)?|measur(?:e[ds]?|ing)|"
    r"collect(?:s|ed|ing)?|observ(?:e[ds]?|ing)|iterat(?:e[ds]?|ing)|averag(?:e[ds]?|ing)|"
    r"distribut(?:e[ds]?|ing)|spread(?:s|ing)?|scal(?:e[ds]?|ing)|span(?:s|ned|ning)?)\s*$",
    re.I,
)
_OVER_TARGET_RE = re.compile(r"\bover\s+(?!\s*" + _OVER_NON_TARGET + r")" + _EN_TARGET_SPAN, re.I)
_CONDITION_PATTERNS = {
    "comparison_target": re.compile(
        r"\bvs\.?\s+(?!\s*" + _EN_NULL_TARGET + r")" + _EN_TARGET_SPAN + r"|"
        r"\b(?:compared (?:to|with|against)|relative to|against|outperform(?:s|ed)?|exceed(?:s|ed)?|surpass(?:es|ed)?|beats?)\s+"
        r"(?!\s*(?:" + _NUM_THRESHOLD + r"|" + _EN_WORD_QTY + r"|" + _EN_NULL_TARGET + r"|(?:more|less|greater|fewer)\s+than\s+))" + _EN_TARGET_SPAN + r"|"
        r"(?<=\bas\s)(?:many|much|fast|high|low|large|small)(?:\s+[A-Za-z0-9_-]{1,24}){0,5}\s+as\s+"
        r"(?!\s*" + _EN_NON_TARGET + r")" + _EN_TARGET_SPAN + r"|"
        r"\bthan\s+(?!\s*" + _EN_NON_TARGET + r")" + _EN_TARGET_SPAN + r"|"
        r"\b(?:[a-z-]+ ){0,3}baselines?\b|"
        r"(?:与|和|跟|同)\s*" + _TARGET_CHUNK + r"{1,40}?\s*(?:相比|比较|对比|而言)|"
        r"(?:相较于?|相比于?|相对于?|对比|优于|对照组为)(?!\s*(?:" + _NUM_THRESHOLD + r"|" + _ZH_VAGUE_TARGET + r"))\s*" + _TARGET_CHUNK + r"{1,45}|"
        r"(?:快于|慢于|高于|低于)(?!\s*(?:(?:[~≈<>≤≥]\s*)?\d|" + _ZH_VAGUE_TARGET + r"))\s*" + _TARGET_CHUNK + r"{1,45}|"
        r"(?:较(?![高低大小长短快慢多少好差强弱优劣新旧深浅宽窄轻重难易稳准远近早晚贵贱厚薄粗细冷热])|比(?![如例特重较]))"
        r"(?!\s*(?:(?:[~≈<>≤≥]\s*)?\d|" + _ZH_VAGUE_TARGET + r"))\s*" + _TARGET_CHUNK + r"{1,35}",
        re.I,
    ),
    "evaluation_scope": re.compile(
        r"\b(?:under|across|at (?:the same|equal)|limited to|only for|using a)\s+[^,.;，。；]{3,100}|"
        r"仅适用于[^，。；]{2,60}|在[^，。；]{2,45}?(?:下|上|中|内)(?=[，。；]|$)",
        re.I,
    ),
}

_FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９％．×✕✖∗", "0123456789%.xxxx")
_LATEX_TIMES = re.compile(r"\$?\s*\\(?:times|cdot)\s*\$?")
_LATEX_UNIT = re.compile(r"\\(?:text|mathrm|operatorname|mathit|mathbf)\s*\{\s*([x×%])\s*\}", re.I)
_LATEX_INLINE_NUM = re.compile(r"\$\s*([0-9][^$]{0,32}?)\s*\$")
_NUM_RANGE_DASH = re.compile(r"(?<=[\d%x×])\s*(?:--|[–—−])\s*(?=\d)")
_THOUSANDS_GROUPS = re.compile(r"(?<!\d)(?<!\d[.,])[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?(?!\d|[.,]\d)")


def normalize_grouped_numbers(text: str) -> str:
    return _THOUSANDS_GROUPS.sub(lambda match: match[0].replace(",", ""), text)


def _normalize_for_match(quote: str) -> str:
    """仅用于证据匹配层的轻量归一（LaTeX 倍数/百分号、全角数字与符号、连字符），绝不改动展示原句。"""
    text = (quote or "").translate(_FULLWIDTH_TRANS).replace(r"\%", "%")
    text = _LATEX_TIMES.sub("×", text)
    text = _LATEX_UNIT.sub(r"\1", text)
    text = _LATEX_INLINE_NUM.sub(r"\1", text)
    return _NUM_RANGE_DASH.sub("-", text)


_TARGET_LEAD_CORE = (
    r"vs\.?|compared\s+(?:to|with|against)|relative\s+to|against|over|than|"
    r"outperform(?:s|ed)?|exceed(?:s|ed)?|surpass(?:es|ed)?|beats?|"
    r"相较于?|相比于?|相对于?|对比|优于|对照组为|快于|慢于|高于|低于|较|比"
)
_EXPLICIT_TARGET_LEAD = re.compile(r"^(?:" + _TARGET_LEAD_CORE + r"|(?:many|much|fast|high|low|large|small)\b|与|和|跟|同)", re.I)
_TARGET_LEAD_STRIP = re.compile(
    r"^(?:" + _TARGET_LEAD_CORE + r"|(?:many|much|fast|high|low|large|small)(?:\s+[A-Za-z0-9_-]{1,24}){0,5}\s+as|as\s+(?:the|an?)|as)\s*",
    re.I,
)
_LEADING_ARTICLE = re.compile(r"^(?:the|an?)\s+", re.I)
_METRIC_SPAN = re.compile(
    r"(?:\d+(?:\.\d+)?(?:\s*(?:%|x(?![a-z0-9]|\s*\d)|×(?!\s*\d)))?(?:\s*,\s*(?:and\s+)?|\s*(?:-|to|and)\s*)){0,4}" + _METRIC.pattern
    + r"|\b(?:twice|double|triple|quadruple)\b",
    re.I,
)
_RESPECTIVELY = re.compile(r"\brespectively\b|分别", re.I)
_PARALLEL_SPLIT = re.compile(r"\s*(?:,\s*(?:and|or)\s+|,\s*|\s+(?:and|or)\s+|、|和|与)\s*", re.I)
_TRAIL_UNIT = re.compile(r"\s*(%|×|倍|(?:个)?百分点|x(?![a-z0-9])|(?:times|-?fold|percent(?:age)?(?:\s+points?)?)\b)$", re.I)
_METRIC_HEAD = r"(?:up\s+to\s+|more\s+than\s+|over\s+|nearly\s+|almost\s+|about\s+)?(?:\d+(?:\.\d+)?\s*(?:%|×(?!\s*\d)|x(?![a-z0-9]|\s*\d)|(?:times|-?fold|percent)\b)|(?:twice|double|triple|quadruple)\b)"
_CLAUSE_VERB = r"(?:" + _EN_UP_V + r"|" + _EN_DOWN_V + r"|" + _EN_ACT_V + r"|is|are|was|were)\b"
_CLAUSE_BREAK = re.compile(
    r"[;；]|,\s*(?=(?:and|while|whereas|but)\b)|，\s*(?=(?:且|而|并))|\s+(?=(?:and|while|whereas)\s+" + _CLAUSE_VERB + r")",
    re.I,
)
_TARGET_SEGMENT_BREAK = re.compile(
    r"\s+(?=(?:and|while|whereas)\s+(?:" + _METRIC_HEAD + r"|" + _CLAUSE_VERB + r")|by\s+" + _METRIC_HEAD + r")|"
    r"(?<=[\u4e00-\u9fffA-Za-z0-9])(?=(?:将|把|支持|实现|达到|" + _ZH_DOWN_V + r"|" + _ZH_UP_V + r"))",
    re.I,
)
_FAKE_BASELINE_FULL = re.compile(
    r"^(?:" + _EN_NON_TARGET + r"|" + _OVER_NON_TARGET + r"|" + _ZH_VAGUE_TARGET + r"|"
    r"较[高低大小长短快慢多少好差强弱优劣新旧深浅宽窄轻重难易稳准远近早晚贵贱厚薄粗细冷热].*|\d[\d.,%x×\s-]*)$",
    re.I,
)
_NEGATED_BASE_CTX = re.compile(r"(?:\b(?:no|without(?:\s+(?:a|any))?|lacks?|lacking|non-)\s*(?:[a-z-]+\s+){0,2}|(?:无|未|没有|缺少)\s*)$", re.I)
_SHARE_PROPORTION = re.compile(
    r"\b(?:account(?:s|ed|ing)?\s+for|make(?:s|ing)?\s+up|made\s+up|constitut(?:e[ds]?|ing)|compris(?:e[ds]?|ing)|"
    r"(?:share|portion|fraction|proportion|breakdown)\s+of)\b|(?:占比|占总|所占比例|占\s*\d)",
    re.I,
)
_QUAL_PATTERNS = {
    "mean": re.compile(r"\b(?:on\s+average|average(?:d|s)?|avg\.?|mean|geomean|geometric\s+mean)\b|平均|均值|几何平均", re.I),
    "median": re.compile(r"\b(?:median|p50|50th\s+percentile)\b|中位数|中位值", re.I),
    "max": re.compile(r"\b(?:up\s+to|at\s+most|max(?:imum)?|peak|as\s+(?:high|much|many|fast|low)\s+as)\b|最高|至多|高达|最多|峰值", re.I),
    "min": re.compile(r"\b(?:at\s+least|min(?:imum)?)\b|至少|最低|不少于", re.I),
}
_GENERIC_METRIC_ALIASES = frozenset({"performance", "speedup", "speed", "improvement", "gain", "efficiency", "overhead", "性能", "速度", "提速", "提升", "效率", "开销"})
_METRIC_STOPWORDS = frozenset({
    "of", "in", "on", "at", "to", "by", "for", "the", "and", "or", "with", "over", "than", "from", "up", "per",
    "as", "an", "is", "are", "was", "were", "be", "its", "our", "we", "this", "that", "these", "those", "it",
    "vs", "compared", "relative", "against", "respectively", "many", "much", "most", "total", "overall",
    "average", "mean", "median", "max", "maximum", "min", "minimum", "peak", "least", "system", "method",
    "approach", "model", "prototype", "framework", "design", "scheme", "using", "under", "across", "while",
    "whereas", "but", "when", "where", "which", "both", "also", "only", "still", "even", "shows", "show",
    "reaches", "times", "fold", "percent", "percentage", "twice", "double", "triple", "quadruple",
})
_ZH_CLAUSE_NOISE = re.compile(
    r"(?:相比于?|相较于?|相对于?|对比|" + _ZH_DOWN_V + r"|" + _ZH_UP_V + r"|分别|最高|至多|高达|最多|峰值|平均|均值|中位数|至少|最低|"
    r"超过|达到|实现|支持|带来|获得|保持|并且|同时|以及|将|把|对|在|于|比|较|的|了|与|和|及|并|而|且|倍|个百分点|百分点)"
)
_RESPECTIVELY_METRIC_TAIL = re.compile(r"\b(?:in|for|on|of)\s+([^,.;]+?)\s*(?:,\s*)?respectively\b", re.I)


def _extract_qualifiers(text: str) -> set[str]:
    return {k for k, pat in _QUAL_PATTERNS.items() if pat.search(text or "")}


def _qualifiers_compatible(claim_quals: set[str], quote_quals: set[str]) -> bool:
    """严防把「最高/up to」或无量词结论改写成「平均/中位数/至少」，以及把「平均/中位数」改写成「最高」。"""
    if not claim_quals:
        return True
    for strict_q in ("mean", "median", "min"):
        if strict_q in claim_quals and strict_q not in quote_quals:
            return False
    if "max" in claim_quals and (quote_quals & {"mean", "median"}) and "max" not in quote_quals:
        return False
    return True


def _is_share_only_clause(text: str) -> bool:
    return bool(_SHARE_PROPORTION.search(text) and not _IMPROVEMENT_PREDICATE.search(text))


_THAN_NON_COMP_PREV = re.compile(r"\b(?:rather|other)\s+$", re.I)
_THAN_COMPARATIVE_CUE = re.compile(
    r"\b(?:more|less|fewer|better|worse|higher|lower|faster|slower|larger|smaller|shorter|longer|"
    r"greater|cheaper|stronger|weaker|wider|narrower|deeper|closer|further|farther|earlier|later|"
    r"older|newer|heavier|lighter|simpler|easier|harder|safer|leaner|tighter|sooner|sharper|cleaner|"
    r"broader|richer|cooler|quieter|denser|sparser|steeper|smoother|quicker|speedier|superior|inferior|"
    r"twice|double|triple|quadruple)\b|"
    r"\d+(?:\.\d+)?\s*(?:×(?!\s*\d)|x(?![a-z0-9]|\s*\d)|times\b|-?fold\b)",
    re.I,
)
_CLAUSE_METRIC_BREAK = re.compile(
    r"(?:,\s*|\s+)(?=(?:and|while|whereas)\s+(?:by\s+)?" + _METRIC_HEAD + r")",
    re.I,
)
_COMP_PREP_CUE = re.compile(
    r"\b(?:over|than|vs\.?|compared\s+(?:to|with|against)|relative\s+to|against|"
    r"outperform(?:s|ed)?|exceed(?:s|ed)?|surpass(?:es|ed)?|beats?)\b|"
    r"(?:相比|相较|对比|优于|高于|低于|快于|慢于)",
    re.I,
)


def _match_all_comparison_targets(norm: str) -> list[tuple[int, int, str]]:
    """收集句中全部非重叠对照对象（显式比较介词与分句级 over），线性切段防止目标跨度吞并后继指标。"""
    seg_cuts = [0] + [m.start() for m in _TARGET_SEGMENT_BREAK.finditer(norm)] + [len(norm)]
    candidates: list[tuple[int, int, str, int]] = []
    has_pred = bool(_COMPARISON_PREDICATE.search(norm))
    for i in range(len(seg_cuts) - 1):
        seg_start, seg_end = seg_cuts[i], seg_cuts[i + 1]
        seg = norm[seg_start:seg_end]
        if not seg.strip():
            continue
        for match in _CONDITION_PATTERNS["comparison_target"].finditer(seg):
            text = match.group().strip()
            abs_start, abs_end = seg_start + match.start(), seg_start + match.end()
            if "baseline" in text.lower() and _NEGATED_BASELINE.search(norm[max(0, abs_start - 24):abs_end]):
                continue
            if re.match(r"^than\b", text, re.I):
                prev_win = norm[max(0, abs_start - 24):abs_start]
                if _THAN_NON_COMP_PREV.search(prev_win):
                    continue
                if not _THAN_COMPARATIVE_CUE.search(norm[seg_start:abs_start]):
                    continue
            candidates.append((abs_start, abs_end, text, 1 if _EXPLICIT_TARGET_LEAD.match(text) else 0))
        if has_pred:
            for match in _OVER_TARGET_RE.finditer(seg):
                abs_start, abs_end = seg_start + match.start(), seg_start + match.end()
                prefix = norm[:abs_start]
                if _OVER_PREV_TRANSPORT.search(prefix[-32:]):
                    continue
                if _COMPARISON_PREDICATE.search(prefix) or (
                    (not prefix.strip() or prefix.rstrip().endswith((";", "."))) and _COMPARISON_PREDICATE.search(norm[abs_end:])
                ):
                    candidates.append((abs_start, abs_end, match.group().strip(), 1))
    candidates.sort(key=lambda item: (-item[3], -(item[1] - item[0]), item[0]))
    chosen: list[tuple[int, int, str]] = []
    for start, end, text, _ in candidates:
        if not any(not (end <= cs or start >= ce) for cs, ce, _ in chosen):
            chosen.append((start, end, text))
    chosen.sort(key=lambda item: item[0])
    return chosen


def _split_parallel_values(metric_items: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for start, end, text in metric_items:
        parts = [pt.strip() for pt in re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b|、|和)\s*", text, flags=re.I) if pt.strip()]
        if len(parts) <= 1:
            out.append((start, end, text))
            continue
        unit_m = _TRAIL_UNIT.search(parts[-1])
        unit = unit_m.group(1) if unit_m else ""
        for pt in parts:
            out.append((start, end, f"{pt} {unit}".strip() if (unit and re.fullmatch(r"\d+(?:\.\d+)?", pt)) else pt))
    return out


def _split_parallel_targets(target_text: str) -> list[str]:
    body = re.sub(r",?\s*\brespectively\b\.?$", "", _TARGET_LEAD_STRIP.sub("", target_text).strip(), flags=re.I).strip(" ,.;，。；")
    return [pt.strip(" ,.;，。；") for pt in _PARALLEL_SPLIT.split(body) if pt.strip(" ,.;，。；")]


def _extract_respectively_metric_slots(clause_text: str, first_val_pos: int, c_start: int, n_vals: int) -> list[str]:
    tail_m = _RESPECTIVELY_METRIC_TAIL.search(clause_text)
    if tail_m:
        parts = [pt.strip(" ,.;，。；") for pt in _PARALLEL_SPLIT.split(tail_m.group(1)) if pt.strip(" ,.;，。；")]
        if len(parts) == n_vals:
            return parts
    prefix = re.sub(r"\s*\bby\s+(?:up\s+to\s+|more\s+than\s+|over\s+)?$", "", clause_text[:max(0, first_val_pos - c_start)].strip(), flags=re.I)
    for _, _, t_txt in _match_all_comparison_targets(prefix):
        prefix = prefix.replace(t_txt, "").strip(" ,;，；")
    if prefix:
        parts = [pt.strip(" ,.;，。；") for pt in re.split(r"\s*(?:,\s*(?:and\s+)?|\band\b|、|和|与)\s*", prefix, flags=re.I) if pt.strip(" ,.;，。；")]
        if len(parts) == n_vals:
            return parts
    return []


def _split_clauses(norm: str, targets: list[tuple[int, int, str]], metrics: list[tuple[int, int, str]], *, split_zh_comma: bool = False) -> list[tuple[int, int]]:
    pat = re.compile(_CLAUSE_BREAK.pattern + (r"|，" if split_zh_comma else ""), re.I)
    raw_breaks: list[tuple[int, int, bool]] = [(b.start(), b.end(), False) for b in pat.finditer(norm)]
    for b in _CLAUSE_METRIC_BREAK.finditer(norm):
        raw_breaks.append((b.start(), b.end(), True))
    raw_breaks.sort(key=lambda item: (item[0], item[2]))
    cuts = [0]
    for pos, end, is_metric_brk in raw_breaks:
        if pos < cuts[-1]:
            continue
        if any(ts < pos < te for ts, te, _ in targets):
            continue
        if is_metric_brk:
            if _RESPECTIVELY.search(norm[pos:]):
                continue
            prev_seg = norm[cuts[-1]:pos]
            if not (_COMP_PREP_CUE.search(prev_seg) and any(cuts[-1] <= ms < pos for ms, _, _ in metrics)):
                continue
        elif _RESPECTIVELY.search(norm[pos:]) and (
            not any(me <= pos for _, me, _ in metrics)
            or (norm[pos] in (",", "，") and not any(ts >= pos for ts, _, _ in targets))
        ):
            continue
        cuts.append(end)
    cuts.append(len(norm))
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1) if norm[cuts[i]:cuts[i + 1]].strip()]


def _extract_clause_relations(
    clause_text: str, c_start: int, c_metrics: list[tuple[int, int, str]], c_targets: list[tuple[int, int, str]],
) -> list[dict[str, object]]:
    """单分句位置与 respectively 关系绑定：区分「分别对应基线」与「分别对应指标共享单基线」。"""
    if not c_metrics or not c_targets or _is_share_only_clause(clause_text):
        return []
    if _RESPECTIVELY.search(clause_text) and len(c_targets) == 1:
        vals, tgts = _split_parallel_values(c_metrics), _split_parallel_targets(c_targets[0][2])
        t_s, t_e, _ = c_targets[0]
        if len(tgts) >= 2:
            if len(vals) != len(tgts):
                return []
            return [{"metric": vals[i][2], "target": tgts[i], "value_span": (vals[i][0], vals[i][1]), "target_span": (t_s, t_e), "clause": clause_text} for i in range(len(vals))]
        if len(tgts) == 1 and len(vals) >= 2:
            slots = _extract_respectively_metric_slots(clause_text, vals[0][0], c_start, len(vals))
            return [{"metric": vals[i][2], "target": tgts[0], "value_span": (vals[i][0], vals[i][1]), "target_span": (t_s, t_e), "clause": slots[i] if slots else clause_text} for i in range(len(vals))]

    if len(c_targets) >= 2:
        rels: list[dict[str, object]] = []
        used: set[int] = set()
        for ti, (ts, te, t_txt) in enumerate(c_targets):
            lb = c_targets[ti - 1][1] if ti > 0 else c_start
            rb = c_targets[ti + 1][0] if ti + 1 < len(c_targets) else (c_start + len(clause_text) + 1)
            local = [(mi, m) for mi, m in enumerate(c_metrics) if mi not in used and lb <= m[0] < ts]
            if not local:
                local = [(mi, m) for mi, m in enumerate(c_metrics) if mi not in used and te <= m[0] < rb]
            if local:
                used.update(mi for mi, _ in local)
                rels.append({"metric": ", ".join(dict.fromkeys(m[2] for _, m in local)), "target": t_txt, "value_span": (local[0][1][0], local[-1][1][1]), "target_span": (ts, te), "clause": clause_text})
        return rels

    ts, te, t_txt = c_targets[0]
    return [{"metric": ", ".join(dict.fromkeys(m[2] for m in c_metrics)), "target": t_txt, "value_span": (c_metrics[0][0], c_metrics[-1][1]), "target_span": (ts, te), "clause": clause_text}]


def _extract_comparison_relations(norm: str) -> list[dict[str, object]]:
    """统一关系抽取器：返回句内所有已绑定 (metric, target, value_span, target_span, clause)。"""
    targets = _match_all_comparison_targets(norm)
    metrics = [(m.start(), m.end(), m.group().strip()) for m in _METRIC_SPAN.finditer(norm)]
    if not targets or not metrics:
        return []
    rels: list[dict[str, object]] = []
    bound_t, bound_m = set(), set()
    for cs, ce in _split_clauses(norm, targets, metrics):
        c_t = [(i, t) for i, t in enumerate(targets) if cs <= t[0] < ce]
        c_m = [(i, m) for i, m in enumerate(metrics) if cs <= m[0] < ce]
        if c_t and c_m:
            rels.extend(_extract_clause_relations(norm[cs:ce].strip(" ,;，；"), cs, [m for _, m in c_m], [t for _, t in c_t]))
            bound_t.update(i for i, _ in c_t)
            bound_m.update(i for i, _ in c_m)
    unbound_t = [t for i, t in enumerate(targets) if i not in bound_t]
    unbound_m = [m for i, m in enumerate(metrics) if i not in bound_m]
    if not rels and len(unbound_t) == 1 and unbound_m:
        # 仅允许共享单基线回退：目标分句无独立指标，且指标分句本身含比较/改进谓词、且不自带其他对照介词
        # （防止将绝对测量值或自带未识别基线的指标借绑到下一分句的基线上）。
        clauses = _split_clauses(norm, targets, metrics)
        eligible_m = []
        for m in unbound_m:
            m_clause = next((norm[cs:ce].strip(" ,;，；") for cs, ce in clauses if cs <= m[0] < ce), "")
            if m_clause and _IMPROVEMENT_PREDICATE.search(m_clause) and not _COMP_PREP_CUE.search(m_clause):
                eligible_m.append(m)
        if eligible_m:
            rels.extend(_extract_clause_relations(norm.strip(), 0, eligible_m, unbound_t))
    return rels


def comparison_pairs(quote: str) -> tuple[dict[str, str], ...]:
    """从单句中抽取逐组绑定的定量对照（metric / target / clause），不改动展示原句。"""
    return tuple({"metric": str(r["metric"]), "target": str(r["target"]), "clause": str(r["clause"])} for r in _extract_comparison_relations(_normalize_for_match(quote)))


def _norm_unit(unit: str) -> str:
    u = unit.casefold().strip()
    return "times" if u in {"x", "×", "倍", "times", "fold", "-fold"} else ("%" if u in {"%", "percent", "percentage"} else u)


def _value_matches_rel(n_val: str, rel_metric: str) -> bool:
    nv, rm = n_val.casefold().strip(), rel_metric.casefold().strip()
    if nv == rm:
        return True
    nv_u, rm_u = _TRAIL_UNIT.search(nv), _TRAIL_UNIT.search(rm)
    if nv_u and rm_u and _norm_unit(nv_u.group(1)) != _norm_unit(rm_u.group(1)):
        return False
    if nv in rm or rm in nv:
        return True
    nv_nums, rm_nums = re.findall(r"\d+(?:\.\d+)?", nv), re.findall(r"\d+(?:\.\d+)?", rm)
    return bool(nv_nums and nv_nums == rm_nums)


def _clean_target_core(text: str) -> str:
    return _LEADING_ARTICLE.sub("", _TARGET_LEAD_STRIP.sub("", text)).casefold().strip(" ,.;，。；")


def _target_matches_rel(n_base: str, rel_target: str) -> bool:
    nb, rt = _clean_target_core(n_base), _clean_target_core(rel_target)
    if len(nb) < 2 or len(rt) < 2:
        return False
    if nb == rt or nb in rt or rt in nb:
        return True
    if re.search(r"[\u4e00-\u9fff]", nb) or re.search(r"[\u4e00-\u9fff]", rt):
        nb_en = [t for t in re.findall(r"[a-z][a-z0-9._-]{1,}", nb) if t not in _METRIC_STOPWORDS]
        rt_en = [t for t in re.findall(r"[a-z][a-z0-9._-]{1,}", rt) if t not in _METRIC_STOPWORDS]
        if nb_en and rt_en and all(_token_in_ctx(t, rt) for t in nb_en):
            return True
    return False


def _token_in_ctx(token: str, ctx_low: str) -> bool:
    return token in ctx_low or (token.isascii() and len(token) >= 5 and token[:5] in ctx_low)


def _metric_clause_tokens(clause: str) -> tuple[set[str], set[str]]:
    stripped = _COMPARISON_PREDICATE.sub(" ", _METRIC_SPAN.sub(" ", clause))
    for _, _, t_txt in _match_all_comparison_targets(clause):
        stripped = stripped.replace(t_txt, " ")
    en = {t for t in re.findall(r"[a-z]{3,}", stripped.casefold()) if t not in _METRIC_STOPWORDS}
    zh = set(re.findall(r"[\u4e00-\u9fff]{2,}", _ZH_CLAUSE_NOISE.sub(" ", stripped)))
    return en, zh


def _metric_matches_context(metric: str, clause: str, quote: str = "") -> bool:
    """全词指标校验 + 量词（最高/平均/中位数）一致性校验，防止延迟换能耗或最高改平均。"""
    m = (metric or "").casefold().strip()
    if m and not _qualifiers_compatible(_extract_qualifiers(m), _extract_qualifiers(clause)):
        return False
    if not m or m in _GENERIC_METRIC_ALIASES:
        return True
    def _all_in(ctx: str) -> bool:
        c = (ctx or "").casefold()
        if m in c:
            return True
        en = [t for t in re.findall(r"[a-z0-9]{2,}", m) if t not in _METRIC_STOPWORDS]
        zh = re.findall(r"[\u4e00-\u9fff]{2,}", m)
        if en and not all(_token_in_ctx(t, c) for t in en):
            return False
        if zh and not all(t in c for t in zh):
            return False
        return bool(en or zh)
    if _all_in(clause):
        return True
    c_en, c_zh = _metric_clause_tokens(clause)
    return bool(quote and not c_en and not c_zh and not _COMPARISON_PREDICATE.search(clause) and _all_in(quote))


def _cross_sentence_unique_match(n_base: str, n_quote: str, source: str) -> bool:
    if _is_share_only_clause(n_quote) or _match_all_comparison_targets(n_quote) or not _COMPARISON_PREDICATE.search(n_quote):
        return False
    norm_sents = [_normalize_for_match(s) for s in split_sentences(source)]
    q_idx = next((i for i, ns in enumerate(norm_sents) if n_quote in ns or ns in n_quote), -1)
    if q_idx <= 0:
        return False
    prev_targets = _match_all_comparison_targets(norm_sents[q_idx - 1])
    return len(prev_targets) == 1 and _target_matches_rel(n_base, prev_targets[0][2])


def _validate_claim(item: object, source: str = "", norm_src: str = "") -> dict[str, str] | None:
    """单条结构化定量声明统一核验（供 verify_structured_claims 与 taste.py 消费门禁共用）。"""
    if not isinstance(item, dict):
        return None
    metric = " ".join(str(item.get("metric") or "").split())[:80]
    value = " ".join(str(item.get("value") or "").split())[:80]
    baseline = " ".join(str(item.get("baseline") or "").split())[:120]
    quote = " ".join(str(item.get("verbatim_quote") or "").split())[:600]
    if not (value and baseline and quote and is_complete_quote(quote)):
        return None
    n_val, n_base, n_quote = _normalize_for_match(value), _normalize_for_match(baseline), _normalize_for_match(quote)
    if not (_METRIC.search(n_val) or _WORD_MULTIPLIER.search(n_val)) or _PROSPECTIVE.search(n_quote):
        return None
    if len(n_base) < 2 or _FAKE_BASELINE_FULL.match(n_base):
        return None
    if norm_src:
        if n_quote not in norm_src:
            return None
        pos = norm_src.find(n_base)
        if pos < 0 or (any(k in n_base.lower() for k in ("baseline", "基线", "对照")) and _NEGATED_BASE_CTX.search(norm_src[max(0, pos - 24):pos])):
            return None
    claim_quals = _extract_qualifiers(f"{metric} {value}")
    if n_base in n_quote:
        rels = _extract_comparison_relations(n_quote)
        if not any(
            _value_matches_rel(n_val, str(r["metric"]))
            and _target_matches_rel(n_base, str(r["target"]))
            and _metric_matches_context(metric, str(r["clause"]), n_quote)
            and _qualifiers_compatible(claim_quals, _extract_qualifiers(str(r["clause"])))
            for r in rels
        ):
            return None
    elif norm_src:
        if not (n_val in n_quote and _metric_matches_context(metric, n_quote) and _qualifiers_compatible(claim_quals, _extract_qualifiers(n_quote)) and _cross_sentence_unique_match(n_base, n_quote, source)):
            return None
    elif not (not _is_share_only_clause(n_quote) and n_val in n_quote and _COMPARISON_PREDICATE.search(n_quote) and _metric_matches_context(metric, n_quote) and _qualifiers_compatible(claim_quals, _extract_qualifiers(n_quote))):
        return None
    return {"metric": metric, "value": value, "baseline": baseline, "verbatim_quote": quote}


def verify_structured_claims(raw_claims: object, source: str) -> tuple[dict[str, str], ...]:
    """统一关系接地核验：校验 (metric, value, baseline, verbatim_quote) 属原文同一对照关系。"""
    if not isinstance(raw_claims, (list, tuple)) or not source:
        return ()
    norm_src = _normalize_for_match(" ".join(source.split()))
    verified: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_claims[:8]:
        rec = _validate_claim(item, source=source, norm_src=norm_src)
        if not rec:
            continue
        key = (_normalize_for_match(rec["value"]).casefold(), _normalize_for_match(rec["baseline"]).casefold())
        if key not in seen:
            seen.add(key)
            verified.append(rec)
    return tuple(verified)


def is_verified_claim_record(claim: object) -> bool:
    return _validate_claim(claim) is not None


def _change_direction(clause: str) -> str:
    down, up = bool(_DIR_DOWN.search(clause)), bool(_DIR_UP.search(clause))
    return "down" if (down and not up) else ("up" if (up and not down) else "")


def _extract_value_clauses(norm: str) -> list[dict[str, object]]:
    targets = _match_all_comparison_targets(norm)
    metrics = [(m.start(), m.end(), m.group().strip()) for m in _METRIC_SPAN.finditer(norm)]
    out: list[dict[str, object]] = []
    for cs, ce in _split_clauses(norm, targets, metrics, split_zh_comma=True):
        seg = norm[cs:ce].strip(" ,;，；")
        ms = [(m.start(), m.end(), m.group().strip()) for m in _METRIC_SPAN.finditer(seg)]
        if not ms:
            continue
        vals = _split_parallel_values(ms)
        slots = _extract_respectively_metric_slots(seg, vals[0][0], 0, len(vals)) if (_RESPECTIVELY.search(seg) and len(vals) >= 2) else []
        for idx, (vs, ve, v_txt) in enumerate(vals):
            if slots:
                sub = slots[idx]
                q_scope = sub
            elif len(vals) >= 2 and not _RESPECTIVELY.search(seg):
                lb = vals[idx - 1][1] if idx > 0 else 0
                if idx > 0:
                    m_sep = re.search(r"(?:,|\b(?:and|while|whereas)\b)", seg[lb:vs], re.I)
                    if m_sep:
                        lb += m_sep.end()
                rb = vals[idx + 1][0] if idx + 1 < len(vals) else len(seg)
                if idx + 1 < len(vals):
                    m_sep = re.search(r"(?:,|\b(?:and|while|whereas)\b)", seg[ve:rb], re.I)
                    if m_sep:
                        rb = ve + m_sep.start()
                q_scope = seg[lb:rb].strip(" ,;，；")
                sub = q_scope
            else:
                sub = seg
                q_scope = seg
            en_t, zh_t = _metric_clause_tokens(sub)
            out.append({
                "val": v_txt, "clause": sub, "dir": _change_direction(sub) or _change_direction(seg),
                "quals": _extract_qualifiers(q_scope), "en": en_t, "zh": zh_t,
            })
    return out


def check_text_relations_against_quote(text: str, quote: str) -> str:
    """简报 core_result 三态关系门禁：返回 'ok' | 'contradiction' | 'unverifiable_cross_lang'。"""
    n_text, n_quote = _normalize_for_match(" ".join((text or "").split())), _normalize_for_match(" ".join((quote or "").split()))
    if not n_text or not n_quote:
        return "contradiction"
    q_has_en, q_has_zh = bool(re.search(r"[a-z]{3,}", n_quote, re.I)), bool(re.search(r"[\u4e00-\u9fff]{2,}", n_quote))
    t_has_zh = bool(re.search(r"[\u4e00-\u9fff]{2,}", n_text))
    cross_lang = t_has_zh and q_has_en and not q_has_zh
    unverifiable = False

    # 1. 基线关系校验（防交换基线；英文原文的纯中文译名基线标记为跨语种不可核验而非放水）
    quote_rels, text_rels = _extract_comparison_relations(n_quote), _extract_comparison_relations(n_text)
    if text_rels:
        if not quote_rels:
            return "contradiction"
        for tr in text_rels:
            if any(_value_matches_rel(str(tr["metric"]), str(qr["metric"])) and _target_matches_rel(str(tr["target"]), str(qr["target"])) for qr in quote_rels):
                continue
            t_core = _clean_target_core(str(tr["target"]))
            if cross_lang and not re.search(r"[a-z]{2,}", t_core) and any(_value_matches_rel(str(tr["metric"]), str(qr["metric"])) for qr in quote_rels):
                unverifiable = True
                continue
            return "contradiction"
    elif len(quote_rels) >= 2:
        t_low = n_text.casefold()
        t_vals = [m.group().strip() for m in _METRIC_SPAN.finditer(n_text)]
        mv = {i for i, qr in enumerate(quote_rels) if any(_value_matches_rel(tv, str(qr["metric"])) for tv in t_vals)}
        mt = {i for i, qr in enumerate(quote_rels) if _clean_target_core(str(qr["target"])) in t_low}
        if mv and mt and not (mv & mt):
            return "contradiction"
    # 1b. 显式对照基线实体接地校验（覆盖 BLEU 等非 %/x 指标，防凭空替换/编造未出现基线）
    if not text_rels:
        _generic_base_words = frozenset({
            "baseline", "baselines", "existing", "previous", "previously", "reported", "best",
            "prior", "other", "state", "art", "sota", "model", "models", "method", "methods",
            "system", "systems", "result", "results", "ensemble", "ensembles", "literature",
            "current", "standard", "traditional", "conventional", "published", "strong", "single",
        })
        q_low = n_quote.casefold()
        for _, _, raw_t in _match_all_comparison_targets(n_text):
            t_head = re.split(r"\s+(?:by|on|in|for|with|at|of)\b|[，,。；;]", _clean_target_core(raw_t), maxsplit=1)[0]
            t_ids = [
                tok for tok in re.findall(r"[a-z][a-z0-9_-]{1,}", t_head)
                if tok not in _METRIC_STOPWORDS and tok not in _generic_base_words
            ]
            if t_ids and not all(_token_in_ctx(tok, q_low) for tok in t_ids):
                return "contradiction"

    # 2. 数值—指标—方向—量词（最高/平均/中位数）绑定校验
    t_vcs, q_vcs = _extract_value_clauses(n_text), _extract_value_clauses(n_quote)
    if t_vcs and q_vcs:
        subj_m = re.match(r"^\s*([A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,6})\b", n_text)
        subj_tok = subj_m.group(1).casefold() if subj_m else ""
        for tc in t_vcs:
            matched_qcs = [qc for qc in q_vcs if _value_matches_rel(str(tc["val"]), str(qc["val"]))]
            if not matched_qcs:
                continue
            if tc["dir"] and all(qc["dir"] and qc["dir"] != tc["dir"] for qc in matched_qcs):
                return "contradiction"
            if tc["quals"] and not any(_qualifiers_compatible(tc["quals"], qc["quals"]) for qc in matched_qcs):
                return "contradiction"
            t_en = {t for t in tc["en"] if t != subj_tok}
            t_zh = {t for t in tc["zh"] if t != subj_tok}
            if t_en and q_has_en and not any(
                all(_token_in_ctx(tok, str(qc["clause"]).casefold()) for tok in t_en)
                or (not qc["en"] and not _COMPARISON_PREDICATE.search(str(qc["clause"])) and all(_token_in_ctx(tok, n_quote.casefold()) for tok in t_en))
                for qc in matched_qcs
            ):
                return "contradiction"
            if t_zh and q_has_zh and not any(
                all(tok in str(qc["clause"]) for tok in t_zh)
                or (not qc["zh"] and not _COMPARISON_PREDICATE.search(str(qc["clause"])) and all(tok in n_quote for tok in t_zh))
                for qc in matched_qcs
            ):
                return "contradiction"

    # 3. 通用数值—实体/任务条件子句归属校验（防跨句互换数值或张冠李戴任务条件，覆盖无单位纯数值与 BLEU 等指标）
    _sent_split = re.compile(r"\.(?!\d)|[。!！?？;；\n]+")
    _clause_split = re.compile(r"\.(?!\d)|[;。；\n/／、|]+|,\s+(?=(?:and|while|whereas|but|for|on)\b)|\s+and\s+(?=[a-z0-9])|，", re.I)
    _q_clause_split = re.compile(r"\.(?!\d)|[;。；\n/／、|]+|,\s+(?=(?:and|while|whereas|but|for|on)\b)|\s+and\s+(?=\d)|，", re.I)
    _num_re = re.compile(r"(?<![a-z0-9])\d+(?:,\d{3})*(?:\.\d+)?(?![a-z0-9])", re.I)
    _bilingual_hints = (
        ("英德", "german"), ("德英", "german"), ("德语", "german"), ("德文", "german"),
        ("英法", "french"), ("法英", "french"), ("法语", "french"), ("法文", "french"),
        ("中英", "chinese"), ("英中", "chinese"), ("中文", "chinese"), ("汉语", "chinese"),
        ("日英", "japanese"), ("英日", "japanese"), ("日语", "japanese"), ("日文", "japanese"),
    )
    _lang_code_hints = (
        (re.compile(r"\b(?:en[-–—→>]de|de[-–—→>]en)\b", re.I), "german"),
        (re.compile(r"\b(?:en[-–—→>]fr|fr[-–—→>]en)\b", re.I), "french"),
        (re.compile(r"\b(?:en[-–—→>]zh|zh[-–—→>]en)\b", re.I), "chinese"),
        (re.compile(r"\b(?:en[-–—→>]ja|ja[-–—→>]en)\b", re.I), "japanese"),
    )

    def _sig_nums(s: str) -> set[str]:
        out_n: set[str] = set()
        for m in _num_re.finditer(s):
            raw = m.group().replace(",", "")
            try:
                val = float(raw)
            except ValueError:
                continue
            if "." not in raw and (val < 10 or 1900 <= val <= 2099):
                continue
            out_n.add(raw)
        return out_n

    _generic_clause_words = frozenset({
        "use", "uses", "used", "using", "achieve", "achieves", "achieved", "score", "scores", "scored",
        "model", "models", "method", "methods", "system", "systems", "result", "results",
        "value", "values", "data", "dataset", "datasets", "task", "tasks", "number", "total",
        "about", "around", "into", "over", "under", "than", "with", "from", "that", "this",
        "our", "its", "their", "new", "best", "also", "more", "after", "before", "during",
        "while", "where", "when", "both", "each", "same", "other", "first", "second", "well",
        "high", "higher", "low", "lower", "large", "small", "big", "single", "outperforms",
        "outperform", "establishes", "establish", "establishing", "reaches", "reach",
        "attains", "attain", "obtains", "obtain", "reports", "report", "reported", "shows",
        "show", "improves", "improve", "beats", "beat", "trained", "training", "previously",
        "including", "fraction", "costs", "literature", "days", "hours", "state", "art",
    })
    _anaphora_self_ref = re.compile(
        r"\b(?:our|this|the\s+proposed|the\s+same)\s+(?:model|method|system|approach|architecture|framework|network)\b",
        re.I,
    )
    _continuing_subject = re.compile(
        r"^(?:[Tt]he\s+)?([A-Za-z]{4,})\s+(?:is|are|was|were)\b"
        r"(?!.*\b(?:for|on|under|against|whereas|instead|[A-Z][A-Za-z0-9-]*)\b)"
    )
    _subject_near_noun = re.compile(
        r"(?:([a-z][a-z0-9_-]{2,})\s+){1,3}(?:model|method|system|approach|architecture|framework|network)\b"
        r"|\b(?:model|method|system|approach|architecture|framework|network)\s*\(([a-z][a-z0-9_-]{2,})",
        re.I,
    )

    _glued_suffixes = frozenset({
        "s", "es", "ed", "ing", "to", "of", "in", "on", "for", "by", "and", "or", "vs", "from", "with",
    })

    def _ent_in_scope(tok: str, scope: set[str]) -> bool:
        if tok in scope:
            return True
        if len(tok) < 4:
            return False
        return any(
            (q.startswith(tok) and q[len(tok):] in _glued_suffixes)
            or (len(q) >= 4 and tok.startswith(q) and tok[len(q):] in _glued_suffixes)
            for q in scope
        )

    def _clause_entities(s: str) -> set[str]:
        # 归一 PDF 软连字符与各类 Unicode 破折号，避免断行粘连（如 Englishto-German）干扰实体匹配。
        low = re.sub(r"[\u2010-\u2015\u2212]", "-", s.replace("\u00ad", "")).casefold()
        toks = {
            t for t in re.findall(r"[a-z]{3,}", low)
            if t not in _METRIC_STOPWORDS and t not in _generic_clause_words and not _COMPARISON_PREDICATE.fullmatch(t)
        }
        for zh_k, en_v in _bilingual_hints:
            if zh_k in s:
                toks.add(en_v)
        for pat, en_v in _lang_code_hints:
            if pat.search(low):
                toks.add(en_v)
        return toks

    t_nums, q_nums = _sig_nums(n_text), _sig_nums(n_quote)
    shared_nums = t_nums & q_nums
    if shared_nums:
        q_sents = [s.strip() for s in _sent_split.split(n_quote) if s.strip()]
        if len(q_sents) < 2 and "respectively" in n_quote.casefold():
            q_units = []
        else:
            q_units = q_sents if len(q_sents) >= 2 else [c.strip() for c in _q_clause_split.split(n_quote) if c.strip()]
        t_clauses = [c.strip() for c in _clause_split.split(n_text) if c.strip()]
        if len(q_units) >= 2:
            sent_ents = [_clause_entities(s) for s in q_units]
            sent_nums = [_sig_nums(s) for s in q_units]
            q_all_ents = set().union(*sent_ents)
            num_t_clauses = [tc for tc in t_clauses if _sig_nums(tc) & shared_nums]
            shared_subj_ents = (
                set.intersection(*(_clause_entities(tc) for tc in num_t_clauses))
                if len(num_t_clauses) >= 2 else set()
            )
            for num in shared_nums:
                q_scope_ents: set[str] = set()
                for idx_s, s_nums in enumerate(sent_nums):
                    if num in s_nums:
                        q_scope_ents |= sent_ents[idx_s]
                        if idx_s > 0:
                            lead = _continuing_subject.match(q_units[idx_s]) if len(q_sents) > 1 else None
                            if not sent_nums[idx_s - 1] or (
                                lead
                                and not _q_clause_split.search(q_units[idx_s - 1])
                                and _ent_in_scope(lead[1].casefold(), sent_ents[idx_s - 1])
                            ):
                                q_scope_ents |= sent_ents[idx_s - 1]
                            if _anaphora_self_ref.search(q_units[idx_s]):
                                # 回指代称（如 Our model）可能与主体词相隔多句：无数值背景句可继承全词，有数值句仅继承主体名词修饰词
                                for prev_i in range(idx_s):
                                    if not sent_nums[prev_i]:
                                        q_scope_ents |= sent_ents[prev_i]
                                    else:
                                        for sm in _subject_near_noun.finditer(q_units[prev_i]):
                                            q_scope_ents |= _clause_entities(sm.group(0))
                for tc in num_t_clauses:
                    if num not in _sig_nums(tc):
                        continue
                    tc_ents = (_clause_entities(tc) - shared_subj_ents) & q_all_ents
                    if any(not _ent_in_scope(tok, q_scope_ents) for tok in tc_ents):
                        return "contradiction"
    return "unverifiable_cross_lang" if unverifiable else "ok"


def verify_text_relations_against_quote(text: str, quote: str) -> bool:
    return check_text_relations_against_quote(text, quote) == "ok"


def _match_condition(key: str, pattern: re.Pattern[str], norm: str) -> str:
    if key == "comparison_target":
        return " | ".join(dict.fromkeys(t[2] for t in _match_all_comparison_targets(norm)))
    match = pattern.search(norm)
    return match.group().strip() if match else ""


def _evidence_conditions_norm(norm: str) -> dict[str, str]:
    return {k: m for k, pat in _CONDITION_PATTERNS.items() if (m := _match_condition(k, pat, norm))}


def evidence_conditions(quote: str) -> dict[str, str]:
    return _evidence_conditions_norm(_normalize_for_match(quote))


def grounded_criterion_matches(name: str, quote: str, conditions: tuple[str, ...] = ()) -> bool:
    norm = _normalize_for_match(quote)
    if _PROSPECTIVE.search(norm):
        return False
    conds = _evidence_conditions_norm(norm)
    if name == "quantitative_comparison":
        if _is_share_only_clause(norm):
            return False
        if "comparison_target" in conditions:
            if not _extract_comparison_relations(norm):
                return False
            extra = set(conditions) - {"comparison_target"}
            return not extra or extra <= conds.keys()
        supported = bool((_METRIC.search(norm) or _WORD_MULTIPLIER.search(norm)) and ("comparison_target" in conds or _COMPARISON.search(norm)))
    else:
        supported = name == "evaluated_mechanism" and bool(_EVALUATION.search(norm))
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

    def __init__(self, *, preserve_markdown: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.preserve_markdown = preserve_markdown
        self.in_table_row = False
        self.table_row_cells: list[str] = []
        self.table_header_emitted = False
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
        if self.preserve_markdown:
            if tag == "table":
                self.table_header_emitted = False
            elif tag == "tr":
                self.in_table_row = True
                self.table_row_cells = []
            elif tag in ("th", "td") and self.in_table_row:
                self.table_row_cells.append("")
            elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                self._body("\n" + "#" * int(tag[1]) + " ")
        if tag in _BLOCKS and not (self.preserve_markdown and tag in ("td", "th", "h1", "h2", "h3", "h4", "h5", "h6")):
            self._body("\n")
        if tag not in _VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.preserve_markdown and tag == "tr" and self.in_table_row:
            cells = [" ".join(c.split()).replace("|", "\\|") for c in self.table_row_cells]
            if any(cells):
                self._body("\n| " + " | ".join(cells) + " |\n")
                if not self.table_header_emitted:
                    self._body("| " + " | ".join("---" for _ in cells) + " |\n")
                    self.table_header_emitted = True
            self.in_table_row = False
            self.table_row_cells = []
        elif tag in _BLOCKS and not (self.preserve_markdown and tag in ("td", "th")):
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
        if self.preserve_markdown and self.in_table_row and self.table_row_cells:
            self.table_row_cells[-1] += data
            return
        self._body(data)


_HEAVY_HTML_RE = re.compile(
    r"<(script|style|svg|noscript|template)\b[^>]*>.*?</\1\s*>",
    re.IGNORECASE | re.DOTALL,
)


def extract_article_markdown(raw_html: str) -> str:
    """复用 _ArticleText 抽取网页快照正文：先剥巨型 SVG/CSS 防超限，保留标题与表格 Markdown 结构。"""
    if not raw_html or not raw_html.strip():
        return ""
    cleaned = _HEAVY_HTML_RE.sub(" ", raw_html)
    parser = _ArticleText(preserve_markdown=True)
    try:
        parser.feed(cleaned)
        parser.close()
    except ValueError:
        pass
    parts = (
        max(parser.content, key=lambda v: len("".join(v)), default=[])
        or parser.article
        or parser.main
        or parser.body
    )
    lines = [ln for seg in "".join(parts).splitlines() if (ln := " ".join(seg.split()))]
    return _markdown_paragraphs(lines)


def _markdown_paragraphs(lines: list[str]) -> str:
    out: list[str] = []
    for ln in lines:
        if ln.startswith("|") and out and out[-1].startswith("|"):
            out[-1] = out[-1] + "\n" + ln
        else:
            out.append(ln)
    return "\n\n".join(out).strip()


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


def _candidate_paragraphs(value: str, title: str, requested_url: str, final_url: str, *, markdown: bool = False) -> list[str]:
    from urllib.parse import urljoin, urlsplit

    generic_paths = {"", "/", "/blog", "/blogs", "/news", "/posts", "/articles"}
    requested, final = urlsplit(requested_url), urlsplit(final_url)
    if not final.query and final.path.rstrip("/").lower() in generic_paths:
        reason = "候选链接跳转至主页或栏目页" if requested.path != final.path else "候选链接指向主页或栏目页"
        raise ValueError(reason + "，未取得对应文章正文")
    parser = _ArticleText(preserve_markdown=markdown)
    parser.feed(_HEAVY_HTML_RE.sub(" ", value) if markdown else value)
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
        if idx < first_body and not _matching_title(title, line) and not (markdown and line.startswith(("#", "|"))):
            continue
        cleaned.append(line)
    return cleaned or substantial


def candidate_article_text(value: str, title: str, requested_url: str, final_url: str, *, markdown: bool = False) -> str:
    lines = _candidate_paragraphs(value, title, requested_url, final_url, markdown=markdown)
    return _markdown_paragraphs(lines) if markdown else "\n\n".join(lines)


_METHOD_HINT = re.compile(
    r"\b(?:propose[ds]?|introduc(?:e[ds]?|ing)|present(?:s|ed)?|design(?:s|ed)?|mechanism|framework|method|approach|architecture|limitations?|trade[-\s]?offs?|however)\b|"
    r"提出|设计|构建|机制|框架|方法|局限|权衡",
    re.I,
)


def select_evidence_preserving_excerpt(text: str, limit: int = MAX_EXCERPT_CHARS) -> str:
    """在字数预算内按完整句保留短摘，优先保留带明确对照对象的定量对照句与验证句。"""
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    sentences = split_sentences(clean)
    if not sentences:
        return clean[:limit].rstrip()

    def priority(sentence: str) -> tuple[int, int]:
        if is_complete_quote(sentence):
            if grounded_criterion_matches("quantitative_comparison", sentence, ("comparison_target",)):
                return (0, -len(evidence_conditions(sentence)))
            if grounded_criterion_matches("quantitative_comparison", sentence) or grounded_criterion_matches("evaluated_mechanism", sentence):
                return (1, 0)
            if _METHOD_HINT.search(sentence):
                return (2, 0)
            return (3, 0)
        return (4, 0)

    selected: list[int] = []
    used = 0
    for idx in sorted(range(len(sentences)), key=lambda n: (*priority(sentences[n]), n)):
        size = len(sentences[idx]) + bool(selected)
        if used + size <= limit:
            selected.append(idx)
            used += size
    return " ".join(sentences[n] for n in sorted(selected)) or clean[:limit].rstrip()


def clip_excerpt(text: str, title: str = "", limit: int = MAX_EXCERPT_CHARS) -> str:
    """从已取得的全文截出短摘：只取成段正文，按句收尾；若前段截断丢失完整定量对照句则按证据优先保句。"""
    paragraphs = [p for p in text.split("\n") if len(p) >= 40 and specific_excerpt(p, title)]
    if not paragraphs:
        return ""
    selected: list[str] = []
    truncated = False
    for paragraph in paragraphs:
        remaining = limit - sum(map(len, selected)) - len(selected)
        if len(paragraph) <= remaining:
            selected.append(paragraph)
            continue
        truncated = True
        boundaries = [hit for hit in re.finditer(r"[。！？!?][\"'”’）)]*|\.[\"'”’）)]*(?=\s|$)", paragraph[:remaining]) if hit.end() >= 80]
        if not selected and boundaries:
            selected.append(paragraph[:boundaries[-1].end()])
        break
    clipped = "\n".join(selected).rstrip()
    if truncated and not any(
        grounded_criterion_matches("quantitative_comparison", q, ("comparison_target",))
        for q in source_ranking_quotes(clipped, all_matches=True)
    ):
        full_body = " ".join(paragraphs)
        if any(
            grounded_criterion_matches("quantitative_comparison", q, ("comparison_target",))
            for q in source_ranking_quotes(full_body, all_matches=True)
        ):
            return select_evidence_preserving_excerpt(full_body, limit)
    return clipped
