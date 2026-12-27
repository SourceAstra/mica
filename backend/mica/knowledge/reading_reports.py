"""按不可变来源修订与输出语言复用的、带原文定位的技术精读。"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Iterator

from mica.config import runtime_config
from mica.core.schema import track_search_changes
from .cancellation import LeaseHeartbeat
from .output_language import read_value
from . import runlog
from .reader_prompts import DOC_KINDS, prompts_for, reader_skill_name, render_markdown_prompt, resolve_reader_skill_prompt
from .source_excerpt import check_text_relations_against_quote
from .source_recommendations import parse_model_object
from .taste import extract_concepts, normalize_concept
from .workspace import WorkspaceError, _id, _json, _now

PROCESSOR_VERSION = 1
SECTIONS = ("mechanism", "findings", "limits")
_NUMBERS = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:[.,]\d+)*(?:%|％)?")
_CLAIM_NUMBERS = re.compile(
    r"(?<![A-Za-z0-9_])[-+]?\d+(?:[.,]\d+)*"
    r"(?:[ \t]*(?:[%％‰×]|[xX](?![A-Za-z0-9_])|"
    r"(?:[TGMK]bps|ns|us|µs|μs|ms|Hz|kHz|MHz|GHz|KB|MB|GB|TB|KiB|MiB|GiB|GB/s|TB/s|MB/s|dB|mW|kW|kJ|FLOPS|TFLOPS|TOPS|tokens/s)(?![A-Za-z0-9_])|"
    r"毫秒|微秒|纳秒|秒|分钟|小时|倍|亿|万))"
    r"|(?<![A-Za-z0-9_])[-+]?\d+\.\d+(?![A-Za-z0-9_.])",
    re.I,
)
_METRICS = re.compile(r"[-+]?\d+(?:[.,]\d+)*(?:[ \t]*(?:[%％‰]|(?:ns|us|µs|μs|ms|s|Hz|kHz|MHz|GHz|B|KB|MB|GB|TB|KiB|MiB|GiB|W|kW|J|kJ|FLOPS|TFLOPS|tokens/s)\b|毫秒|微秒|纳秒|秒|分钟|小时|倍|亿|万))?")
_PRIORITY = re.compile(r"method|result|limitation|evaluation|experiment|discussion|conclusion|方法|结果|限制|实验|评估|结论", re.I)
# 伴读证据协议版本：逐字引文用于事实核验，内置报告原稿仅提供语义上下文。
CLAIM_VERIFICATION_VERSION = 6

_MARKDOWN_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+([^\r\n]+)\r?$", re.M)
_REPORT_TITLE_LINE = re.compile(
    r"^[ \t]*(?:[-+*•][ \t]+)?(?:\*{1,2}|__)?(?:标题|標題|原文标题|文章标题|论文标题|title)"
    r"(?:[（(][^）)\n]{0,40}[）)])?(?:\*{1,2}|__)?[ \t]*[：:](?:\*{1,2}|__)?[ \t]*(.+)$",
    re.M | re.I,
)
_GENERIC_REPORT_HEADINGS = frozenset({
    "文档元信息头", "文档元信息", "元信息", "技术伴读报告", "深度伴读", "伴读报告", "核心论点",
    "document metadata", "metadata", "reading report",
})
_MISSING_REPORT_TITLES = frozenset({
    "原文未提供", "未提供", "未知", "无", "无标题", "n/a", "none", "unknown",
    "手机投喂", "微信公众号文章", "微信公众平台", "飞书投喂", "微信投喂",
})
_PASSAGE_REFS = re.compile(r"\[p\d+(?:\s*[,，]\s*p\d+)*\](?:\s*[-–—~]\s*\[p\d+\])?", re.I)
_INLINE_QUOTE = re.compile(r'“([^”]+)”|"([^"]+)"|「([^」]+)」')
_PREFERRED_THESIS_HEADINGS = {"核心论点", "核心論點", "core thesis"}
_THESIS_HEADINGS = {
    "痛点与实质增量", "核心事实与量化基线",
    "核心观点", "核心结论", "核心事实", "核心定位", "核心觀點", "核心結論",
    "central thesis", "core conclusion", "main argument",
}
_RESULT_HEADINGS = {"核心结果", "核心結果", "关键发现与量化指标", "關鍵發現與量化指標",
                    "core results", "key findings", "key quantitative results"}
_PAPER_RESULTS_HEADINGS = {"证据、基线与归因分析", "證據、基線與歸因分析"}
_WEB_FACT_HEADINGS = _PREFERRED_THESIS_HEADINGS | {"核心事实与量化基线", "核心事實與量化基線"}
_WEB_DATA_HEADINGS = {"关键量化数据", "關鍵量化數據", "key quantitative data"}
_RESULT_BULLET = re.compile(
    r"^( {0,3})[-+*][ \t]+\*{0,2}(?:关键量化数据|關鍵量化數據|key quantitative data)"
    r"[ \t]*\*{0,2}(?:[：:][^\n]*|[ \t]*\r?$)",
    re.M | re.I,
)


def _report_section(markdown: str, names: set[str], *, include_heading: bool = False) -> str:
    headings = list(_MARKDOWN_HEADING.finditer(markdown))
    for index, heading in enumerate(headings):
        title = re.sub(r"^[\d一二三四五六七八九十]+\s*[.．、)）]\s*", "", heading[2].strip("*# ")).casefold()
        title = re.split(r"[:：]", title, maxsplit=1)[0].strip()
        if title in names:
            end = next((h.start() for h in headings[index + 1:] if len(h[1]) <= len(heading[1])), len(markdown))
            return markdown[heading.start() if include_heading else heading.end():end].strip()
    return ""


def _thesis_section(markdown: str) -> str:
    return _report_section(markdown, _PREFERRED_THESIS_HEADINGS) or _report_section(markdown, _THESIS_HEADINGS)


def _report_thesis(report: dict[str, Any]) -> str:
    thesis = report.get("thesis")
    markdown = report.get("edited_markdown") or report.get("markdown") or ""
    if not markdown and isinstance(thesis, dict) and isinstance(thesis.get("text"), str):
        section = thesis["text"]
    else:
        section = _thesis_section(markdown)
        if not section and report.get("format") == "markdown":
            section = next(iter(_level_two_sections(markdown)), "")
        if not section and (markdown.startswith(("**导语：**", "**导语**")) or not _MARKDOWN_HEADING.search(markdown)):
            section = markdown.split("\n\n", 1)[0]
    return section


def is_placeholder_title(title: str) -> bool:
    t = (title or "").strip()
    return not t or t.lower().startswith(("http://", "https://")) or t.casefold() in _MISSING_REPORT_TITLES


def report_card_title(report: dict[str, Any] | str) -> str:
    """从伴读报告（文档元信息头或顶部一级标题）中提取有效文章标题。"""
    markdown = report if isinstance(report, str) else (report.get("edited_markdown") or report.get("markdown") or "")
    if not markdown:
        return ""
    # 仅在首个二级标题（##）之前的头部区域查找，避免误抓正文小节内容。
    h2 = re.search(r"^ {0,3}##[ \t]+", markdown, re.M)
    header = markdown[:h2.start()] if h2 else markdown[:1200]

    def _clean(raw: str) -> str:
        t = _PASSAGE_REFS.sub("", raw)
        t = re.sub(r"\*\*|__|\x60", "", t)
        t = " ".join(t.split()).strip(" -—:：")[:300]
        if is_placeholder_title(t):
            return ""
        return t

    if m := _REPORT_TITLE_LINE.search(header):
        if title := _clean(m.group(1)):
            return title
    for h in _MARKDOWN_HEADING.finditer(header):
        if h.group(1) == "#":
            cand = _clean(h.group(2))
            if cand and cand.casefold() not in _GENERIC_REPORT_HEADINGS:
                return cand
    return ""


def report_card_thesis(report: dict[str, Any], *, formatted: bool = False) -> str:
    section = _report_thesis(report)
    if formatted:
        if len(section) <= 4096:
            return section
        if (end := section.rfind("\n", 0, 4096)) > 0:
            return section[:end].rstrip() + "\n\n…"
    text = re.sub(r"^\s*(?:>\s*)+(?=\S)|^\s*[-+]\s+", "", _PASSAGE_REFS.sub("", section), flags=re.M)
    text = re.sub(r"\*\*|__|\x60", "", text)
    text = " ".join(text.split())
    return text


def _level_two_sections(markdown: str) -> list[str]:
    headings = [heading for heading in _MARKDOWN_HEADING.finditer(markdown) if heading[1] == "##"]
    return [markdown[heading.end():headings[i + 1].start() if i + 1 < len(headings) else len(markdown)].strip()
            for i, heading in enumerate(headings)]


def report_core_result(report: dict[str, Any], *, doc_kind: str) -> str:
    markdown = report.get("edited_markdown") or report.get("markdown") or ""
    if not markdown:
        return "\n".join(item["text"] for item in report.get("findings") or []
                         if isinstance(item, dict) and isinstance(item.get("text"), str))
    sections = _level_two_sections(markdown)
    if doc_kind == "paper":
        return (_report_section(markdown, _PAPER_RESULTS_HEADINGS)
                or _report_section(markdown, _RESULT_HEADINGS)
                or (sections[2] if len(sections) == 5 else ""))
    if section := _report_section(markdown, _RESULT_HEADINGS, include_heading=True):
        return section
    facts = _report_section(markdown, _WEB_FACT_HEADINGS) or (sections[0] if len(sections) == 5 else "")
    if section := _report_section(facts, _WEB_DATA_HEADINGS, include_heading=True):
        return section
    if match := _RESULT_BULLET.search(facts):
        tail = facts[match.end():]
        sibling = re.search(rf"^ {{0,{len(match[1])}}}(?:[-+*]|#{{1,6}})[ \t]+", tail, re.M)
        return facts[match.start():match.end() + (sibling.start() if sibling else len(tail))].strip()
    return ""


def report_review_sections(report: dict[str, Any], *, doc_kind: str) -> tuple[str, str]:
    claim, result = _report_thesis(report), report_core_result(report, doc_kind=doc_kind)
    if doc_kind == "web" and result and (report.get("markdown") or report.get("edited_markdown")):
        claim = claim.replace(result, "", 1).strip()
    return claim, result


def _cited_ids(text: str) -> list[str]:
    """文本里引用的段落号；`[p7]-[p12]` 这类区间写法展开为逐段。"""
    ids: list[str] = []
    for group in _PASSAGE_REFS.findall(text):
        ends = [int(ref[1:]) for ref in re.findall(r"p\d+", group, re.I)]
        ids += [f"p{n}" for n in (range(min(ends), max(ends) + 1) if "]-[" in group else ends)]
    return ids


def _quote_body(body: str) -> str:
    """引文块正文：先剥模型照抄提示词样例的「原文逐字引文」标签，再做逐字比对。"""
    return " ".join(re.sub(r"^<?原文逐字引文>?\s*[:：]?", "", body.lstrip(" >")).strip(" *\"“”「」").split())


def _markdown_section_evidence(markdown: str, passages: list[dict[str, str]], section: str) -> list[dict[str, str]]:
    refs = set(_cited_ids(section))
    by_id = {p["id"]: p for p in passages if p["id"] in refs}
    if not by_id:
        return []
    evidence = []
    for line in section.splitlines():
        body = _PASSAGE_REFS.sub("", line).strip()
        quoted = ([_quote_body(body)] if body.startswith(">")
                  else [q for match in _INLINE_QUOTE.finditer(body)
                        if (q := next((part for part in match.groups() if part), "")) and len(q.strip()) >= 12])
        ids = _cited_ids(line)
        for ident in ids:
            passage = by_id.get(ident)
            if not passage:
                continue
            original = " ".join(passage["quote"].split())
            for quote in map(lambda value: " ".join(value.split()), quoted):
                if quote and quote in original and all(item["quote"] != quote for item in evidence):
                    evidence.append({**passage, "quote": quote})
                    if len(evidence) == 6:
                        return evidence
    return evidence


def _markdown_review_evidence(markdown: str, passages: list[dict[str, str]], *, doc_kind: str) -> list[dict[str, str]]:
    sections = report_review_sections({"markdown": markdown, "format": "markdown"}, doc_kind=doc_kind)
    return [item for section in sections for item in _markdown_section_evidence(markdown, passages, section)]


def _norm_nums(text: str, pattern: re.Pattern[str] = _NUMBERS) -> set[str]:
    out = set()
    for raw in pattern.findall(text):
        if not (num := _NUMBERS.search(raw)):
            continue
        token = num.group().strip("+%％").replace(",", "")
        if token.count(".") == 1:
            token = token.rstrip("0").rstrip(".")
        out.add(token)
    return out


def _verify_markdown_evidence(
    markdown: str, passages: list[dict[str, str]], *, doc_kind: str, had_verified: bool,
) -> list[dict[str, str]]:
    by_id = {p["id"]: " ".join(p["quote"].split()) for p in passages}
    for section in (_level_two_sections(markdown) or list(report_review_sections({"markdown": markdown, "format": "markdown"}, doc_kind=doc_kind))):
        # 基线关系只约束核心论点与核心结果：检视节点评的是原文缺什么对照，提到的基线不是断言
        guarded = any(part and part in section for part in report_review_sections({"markdown": markdown, "format": "markdown"}, doc_kind=doc_kind))
        prev_claim = ""
        for line in section.splitlines():
            ids = _cited_ids(line)
            body = _PASSAGE_REFS.sub("", line).strip()
            clean = re.sub(r"^(?:\s*(?:>+|#{1,6}|[-+*]|\*{0,2}\d+(?:\.\d+)*[.)、]?\*{0,2})\s+)+", "", body)
            claim = "" if clean.startswith("|") else clean  # 表格行不是其后续引文块的论点
            if not ids:
                if claim and not body.startswith(">") and not body.startswith("#"):
                    prev_claim = claim
                continue
            if any(ident not in by_id for ident in ids):
                raise WorkspaceError("伴读报告引用了不存在的原文段落，结果未保存", 502)
            cited = [by_id[ident] for ident in ids]
            cited_text = "\n".join(cited)
            if body.startswith(">"):
                quote = _quote_body(body)
                if not quote or not any(quote in orig for orig in cited):
                    raise WorkspaceError("伴读引文与所指原文段落不一致，结果未保存", 502)
                if guarded and prev_claim and check_text_relations_against_quote(prev_claim, cited_text) == "contradiction":
                    raise WorkspaceError("伴读论点与对应引文的数值、条件或基线关系不符，结果未保存", 502)
                prev_claim = ""
            else:
                if (nums := _norm_nums(clean, _CLAIM_NUMBERS)) and not (nums <= _norm_nums(cited_text)):
                    raise WorkspaceError("伴读核心结论或结果中的数值与对应原文不一致，结果未保存", 502)
                if guarded and clean and check_text_relations_against_quote(clean, cited_text) == "contradiction":
                    raise WorkspaceError("伴读论点与对应引文的数值、条件或基线关系不符，结果未保存", 502)
                prev_claim = claim
    evidence = _markdown_review_evidence(markdown, passages, doc_kind=doc_kind)
    if had_verified and not evidence:
        raise WorkspaceError("重生成的伴读缺少可核验原文证据，已保留原报告", 502)
    return evidence


def report_review_quotes(report: dict[str, Any], text: str = "", *, doc_kind: str) -> list[str]:
    thesis = report.get("thesis")
    if isinstance(thesis, dict):
        claim_refs = set(thesis.get("evidence") or [])
        result_refs = {ref for finding in report.get("findings") or [] if isinstance(finding, dict)
                       for ref in finding.get("evidence") or []}
        evidence = {item.get("id"): item["quote"] for item in report.get("evidence") or []
                    if isinstance(item.get("quote"), str) and item["quote"].strip()}
        groups = ([quote for ref, quote in evidence.items() if ref in refs][:2] for refs in (claim_refs, result_refs))
        return list(dict.fromkeys(quote for group in groups for quote in group))
    evidence = report.get("review_evidence")
    if evidence is None:
        evidence = (_markdown_review_evidence(report.get("markdown") or "", all_passages(text), doc_kind=doc_kind)
                    if text else report.get("thesis_evidence"))
    return list(dict.fromkeys(item["quote"] for item in evidence or []))


@dataclass(frozen=True)
class ReadingSource:
    id: str
    title: str
    url: str
    coverage: str
    text_hash: str
    visibility: str
    source_hash: str = ""  # 原件哈希；旧数据里存的是文本哈希，故须不相等才算带原件（PDF 或网页快照）

    extraction: dict[str, Any] | None = field(default=None, compare=False)

    def for_reading(self) -> ReadingSource:
        # 仅有原件不能证明已解析全部页面。
        if self.coverage == "full_text" and (self.extraction or {}).get("status") in {"failed", "truncated", "needs_ocr"}:
            return replace(self, coverage="excerpt")
        return self

    @property
    def has_original(self) -> bool:
        return bool(self.source_hash) and self.source_hash != self.text_hash


def all_passages(text: str) -> list[dict[str, str]]:
    """把原文拆分为带连续编号 p1..pN 与定位信息的段落列表，供 AI 引用与前端左栏高亮共享。"""
    passages: list[dict[str, str]] = []
    for paragraph, match in enumerate(re.finditer(r"\S[\s\S]*?(?=\n\s*\n|\Z)", text), 1):
        body = match.group()
        for offset in range(0, len(body), 1800):
            chunk = body[offset:offset + 1800]
            quote = chunk.strip()
            if not quote:
                continue
            start = match.start() + offset + len(chunk) - len(chunk.lstrip())
            line = text.count("\n", 0, start) + 1
            passages.append({
                "id": f"p{len(passages) + 1}",
                "locator": f"第 {paragraph} 段 · 行 {line}-{line + quote.count(chr(10))}",
                "quote": quote,
            })
    return passages


def _passages(text: str, *, char_budget: int = 40000) -> tuple[list[dict[str, str]], int]:
    passages = all_passages(text)
    total = len(passages)
    budget = max(4000, min(int(char_budget or 40000), 120000))
    if sum(len(p["quote"]) for p in passages) <= budget:
        return passages, total
    # 先读取方法、结果与限制附近，再在全文范围均匀补足；绝不冒充全文已读。
    priority = set()
    for index, passage in enumerate(passages):
        if _PRIORITY.search(passage["quote"][:250]):
            priority.update(range(max(0, index - 1), min(total, index + 3)))
    uniform = list(dict.fromkeys(round(i * (total - 1) / 19) for i in range(20)))
    priority_order = sorted(priority)
    # 限定优先段落预算，并覆盖优先段落的首尾，给全文均匀取样留出空间。
    ranked = [priority_order[round(i * (len(priority_order) - 1) / 11)] for i in range(12)] if priority_order else []
    order = list(dict.fromkeys(ranked + uniform))
    selected, used = [], 0
    for index in order:
        size = len(passages[index]["quote"])
        if used + size <= budget:
            selected.append(index)
            used += size
    return [passages[i] for i in sorted(selected)], total


def report_to_markdown(report: dict[str, Any] | None) -> str:
    """将新版 Markdown 伴读报告或旧版结构化 JSON 精读统一渲染为 Markdown 文本。"""
    if not isinstance(report, dict):
        return ""
    md = report.get("edited_markdown") or report.get("markdown")
    if isinstance(md, str) and md.strip():
        return md.strip()
    lines: list[str] = []
    thesis = report.get("thesis")
    if isinstance(thesis, dict) and thesis.get("text"):
        ev = f"（依据：{', '.join(thesis.get('evidence') or [])}）" if thesis.get("evidence") else ""
        lines.append("## 核心结论")
        lines.append(f"> {thesis['text']}{ev}")
        lines.append("")
    titles = (("mechanism", "## 核心机制与拆解"), ("findings", "## 关键发现与量化指标"), ("limits", "## 局限与适用边界"))
    for key, heading in titles:
        items = report.get(key)
        if isinstance(items, list) and items:
            lines.append(heading)
            for item in items:
                if isinstance(item, dict) and item.get("text"):
                    ev = f"（{', '.join(item.get('evidence') or [])}）" if item.get("evidence") else ""
                    lines.append(f"- {item['text']}{ev}")
            lines.append("")
    evidence = report.get("evidence")
    if isinstance(evidence, list) and evidence:
        lines.append("## 关键原文摘录")
        for ev in evidence:
            if isinstance(ev, dict) and ev.get("quote"):
                lines.append(f"> **{ev.get('id', '')}** · {ev.get('locator', '')}\n>\n> {ev['quote']}")
                lines.append("")
    if report.get("coverage_note"):
        lines.append(f"*{report['coverage_note']}*")
    return "\n".join(lines).strip()


def _claims(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [report["thesis"]] + [claim for section in SECTIONS for claim in report[section]]


def _validate(payload: Any, passages: list[dict[str, str]], language: str) -> dict[str, Any]:
    if not isinstance(payload, dict) or payload.get("language") != language:
        raise WorkspaceError("精读输出语言或结构无效，未保存结果", 502)
    if not isinstance(payload.get("thesis"), dict) or any(not isinstance(payload.get(k), list) or len(payload[k]) > 20 for k in SECTIONS):
        raise WorkspaceError("精读章节结构无效，未保存结果", 502)
    evidence = payload.get("evidence")
    if not isinstance(evidence, list) or not evidence or len(evidence) > 80:
        raise WorkspaceError("精读缺少可核对的原文证据", 502)
    originals = {p["id"]: p for p in passages}
    verified = {}
    for item in evidence:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or item["id"] in verified:
            raise WorkspaceError("精读证据标识无效或重复", 502)
        passage_id = item.get("passage_id")
        original = originals.get(passage_id) if isinstance(passage_id, str) else None
        quote = item.get("quote")
        if original is None or not isinstance(quote, str) or not quote.strip() or quote not in original["quote"]:
            raise WorkspaceError("精读引文不属于对应原文片段，未保存结果", 502)
        verified[item["id"]] = {"id": item["id"], "locator": original["locator"], "quote": quote}
    result = {"thesis": payload["thesis"], **{k: payload[k] for k in SECTIONS}}
    for claim in _claims(result):
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str) or not claim["text"].strip():
            raise WorkspaceError("精读论点无效", 502)
        refs = claim.get("evidence")
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in verified for ref in refs):
            raise WorkspaceError("精读论点未绑定有效原文证据", 502)
        supporting = "\n".join(verified[ref]["quote"] for ref in refs)
        if set(_NUMBERS.findall(claim["text"])) - set(_NUMBERS.findall(supporting)) or set(_METRICS.findall(claim["text"])) - set(_METRICS.findall(supporting)):
            raise WorkspaceError("精读指标不在对应引文中，未保存结果", 502)
        if check_text_relations_against_quote(claim["text"], supporting) == "contradiction":
            raise WorkspaceError("精读论点与对应引文的数值、条件或基线关系不符，未保存结果", 502)
        claim_keys = set(claim)
        for key in claim_keys - {"text", "evidence"}:
            del claim[key]
    result["evidence"] = list(verified.values())
    note = payload.get("coverage_note")
    if not isinstance(note, str) or not note.strip() or len(note) > 2000:
        raise WorkspaceError("精读未说明实际读取范围", 502)
    result["coverage_note"] = note
    raw_concepts = payload.get("concepts")
    if isinstance(raw_concepts, list):
        concepts: list[str] = []
        seen: set[str] = set()
        for item in raw_concepts:
            if not isinstance(item, str):
                continue
            term = normalize_concept(item)
            if not term:
                low = item.strip().lower()
                term = low if 2 <= len(low) <= 40 and not low.isdigit() else ""
            if term and term not in seen:
                seen.add(term)
                concepts.append(term)
            if len(concepts) == 6:
                break
        if concepts:
            result["concepts"] = concepts
    return result


class ReadingReports:
    def __init__(self, workspace: Any, settings: Any):
        self.workspace = workspace
        self.settings = settings

    def _sync_search_for_source(self, source_id: str) -> None:
        """伴读报告就绪后同步刷新关联原文的检索索引，使英文原文立即可用中文伴读词搜到。"""
        try:
            with self.workspace.connection() as db:
                rows = db.execute(
                    """SELECT DISTINCT item_id FROM (
                           SELECT item_id FROM reading_item_sources WHERE source_id=?
                           UNION
                           SELECT i.id AS item_id FROM items i
                           JOIN item_revisions ir ON ir.revision_id = i.revision_id
                           JOIN reading_source_revisions r ON r.source_hash = i.source_hash AND r.text_hash = ir.text_hash
                           WHERE r.id = ?
                       )""",
                    (source_id, source_id),
                ).fetchall()
            if not rows:
                return
            for r in rows:
                self.workspace.sync_search(item_id=str(r["item_id"]), sync_relations=False)
        except Exception as exc:
            runlog.log("SEARCH", "report", "deferred", source=source_id, error=type(exc).__name__)

    def open(self) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS reading_reports (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES reading_source_revisions(id) ON DELETE CASCADE,
                language TEXT NOT NULL,
                processor_version INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('generating','ready')),
                lease_token TEXT NOT NULL,
                lease_until REAL NOT NULL,
                report_json TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(source_id,language,processor_version)
            )""")
            track_search_changes(db, "reading_reports")

    @staticmethod
    def _key(source: ReadingSource, language: str) -> tuple[Any, ...]:
        return source.id, language, PROCESSOR_VERSION

    def _view(self, source: ReadingSource, language: str, row: Any) -> dict[str, Any]:
        ready = row is not None and bool(row["report_json"])
        active = row is not None and row["status"] == "generating" and row["lease_until"] > time.time()
        parsed = json.loads(row["report_json"]) if ready else None
        return {"status": "ready" if ready else "generating" if active else "not_generated",
                "source": {"id": source.id, "title": source.title, "url": source.url, "coverage": source.for_reading().coverage,
                           **({"extraction": source.extraction} if source.extraction else {})},
                "language": language, "saved_language": row["language"] if ready else None,
                "report": parsed, "markdown": report_to_markdown(parsed)}

    @staticmethod
    def cached_row(db: Any, source: ReadingSource, language: str, *, saved_fallback: bool = False) -> Any:
        key = ReadingReports._key(source, language)
        row = db.execute("SELECT * FROM reading_reports WHERE source_id=? AND language=? AND processor_version=?", key).fetchone()
        if saved_fallback and (row is None or not row["report_json"]):
            saved = db.execute(
                """SELECT * FROM reading_reports WHERE source_id=? AND processor_version=? AND report_json IS NOT NULL
                   ORDER BY COALESCE(json_extract(report_json,'$.created_at'),created_at) DESC,id DESC LIMIT 1""",
                (source.id, PROCESSOR_VERSION),
            ).fetchone()
            return saved if saved is not None else row
        return row

    def get(self, source: ReadingSource, *, saved_fallback: bool = False) -> dict[str, Any]:
        with self.workspace.connection() as db:
            language = read_value(db)["language"]
            row = self.cached_row(db, source, language, saved_fallback=saved_fallback)
        return self._view(source, language, row)

    @staticmethod
    def edit_cached(db: Any, source: ReadingSource, version: str, markdown: str) -> None:
        row = ReadingReports.cached_row(db, source, read_value(db)["language"], saved_fallback=True)
        if row is None or not row["report_json"]:
            raise WorkspaceError("当前原文暂无可编辑的内置伴读", 409)
        report = json.loads(row["report_json"])
        if report.get("id") != version or (row["status"] == "generating" and row["lease_until"] > time.time()):
            raise WorkspaceError("伴读版本已变化，请重新打开后编辑", 409)
        report.update(id=_id(), edited_markdown=markdown, edited_at=_now())
        db.execute("UPDATE reading_reports SET report_json=? WHERE id=?", (_json(report), row["id"]))

    @staticmethod
    def _claim_report(db: Any, key: tuple[Any, ...], token: str) -> None:
        db.execute(
            """INSERT INTO reading_reports VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(source_id,language,processor_version) DO UPDATE SET
               status='generating',lease_token=excluded.lease_token,lease_until=excluded.lease_until""",
            (_id(), *key, "generating", token, time.time() + int(runtime_config.get("reading", "report_lease_seconds")), None, _now()),
        )

    def _restore_report(self, key: tuple[Any, ...], token: str) -> None:
        with self.workspace.connection(write=True) as db:
            db.execute(
                """UPDATE reading_reports SET status='ready',lease_until=0
                   WHERE source_id=? AND language=? AND processor_version=? AND lease_token=?
                     AND status='generating' AND report_json IS NOT NULL""",
                (*key, token),
            )
            db.execute(
                """DELETE FROM reading_reports WHERE source_id=? AND language=? AND processor_version=? AND lease_token=?
                     AND status='generating' AND report_json IS NULL""",
                (*key, token),
            )

    def _heartbeat(self, key: tuple[Any, ...], token: str) -> LeaseHeartbeat:
        seconds = int(runtime_config.get("reading", "report_lease_seconds"))

        def renew() -> bool:
            with self.workspace.connection(write=True) as db:
                return bool(db.execute(
                    """UPDATE reading_reports SET lease_until=? WHERE source_id=? AND language=?
                       AND processor_version=? AND lease_token=? AND status='generating' AND lease_until>?""",
                    (time.time() + seconds, *key, token, time.time()),
                ).rowcount)

        return LeaseHeartbeat(renew, max(1, seconds / 3))

    def generate(self, source: ReadingSource, *, model_uid: str = "") -> dict[str, Any]:
        source = source.for_reading()
        if source.coverage not in {"full_text", "excerpt"}:
            raise WorkspaceError("精读来源正文覆盖范围无效", 422)
        token = _id()
        t0 = 0.0
        with self.workspace.connection(write=True) as db:
            policy = read_value(db)
            language = policy["language"]
            key = self._key(source, language)
            row = db.execute("SELECT * FROM reading_reports WHERE source_id=? AND language=? AND processor_version=?", key).fetchone()
            if row is not None and (row["report_json"] or row["lease_until"] > time.time()):
                return self._view(source, language, row)
            previous = db.execute("SELECT report_json FROM reading_reports WHERE source_id=? AND processor_version=? AND status='ready' ORDER BY created_at DESC LIMIT 1", (source.id, PROCESSOR_VERSION)).fetchone()
            self._claim_report(db, key, token)
        heartbeat = self._heartbeat(key, token)
        heartbeat.start()
        try:
            t0 = time.monotonic()
            mode = "translate" if previous else "read"
            runlog.log("READ", "REPORT", "started", mode=mode, coverage=source.coverage,
                       lang=language, title=source.title[:60])
            report = self._produce(source, language, policy, model_uid, previous)
            with self.workspace.connection(write=True) as db:
                if read_value(db)["language"] != language:
                    raise WorkspaceError("精读期间输出语言已变化，结果未保存", 409)
                updated = db.execute("""UPDATE reading_reports SET status='ready',report_json=?,lease_until=0
                    WHERE source_id=? AND language=? AND processor_version=? AND lease_token=? AND lease_until>?""",
                    (_json(report), *key, token, time.time()))
                if updated.rowcount != 1:
                    raise WorkspaceError("精读生成租约已失效，请重新读取结果", 409)
            self._sync_search_for_source(source.id)
            runlog.log("READ", "REPORT", "ok", mode=mode, model=report.get("model_uid", "?"),
                       claims=1 + sum(len(report.get(k) or []) for k in SECTIONS),
                       evidence=len(report.get("evidence") or []),
                       dur=f"{time.monotonic() - t0:.1f}s")
            return self.get(source)
        except BaseException as exc:
            runlog.log("READ", "REPORT", "✗", title=source.title[:60],
                       error=f"{type(exc).__name__}: {exc}"[:140],
                       dur=f"{time.monotonic() - t0:.1f}s" if t0 else None)
            self._restore_report(key, token)
            raise
        finally:
            heartbeat.stop()

    def _reading_char_budget(self) -> int:
        try:
            reading_cfg = (self.settings.get_model_pool().get("app_configs") or {}).get("reading") or {}
            return int(reading_cfg.get("max_item_chars") or 40000)
        except (WorkspaceError, TypeError, ValueError, AttributeError):
            return 40000

    def _produce(self, source: ReadingSource, language: str, policy: dict[str, Any], model_uid: str, previous: Any) -> dict[str, Any]:
        local_only = source.visibility != "public_source"
        chosen = model_uid or (policy.get("private_model_uid", "") if local_only else "")
        report_prompts = prompts_for(self.workspace)["report"]
        if previous:
            old = json.loads(previous["report_json"])
            content = {"report": old, "target_language": language}
            system = report_prompts["translate"]
        else:
            try:
                text = self.workspace.read_object(source.text_hash).decode("utf-8")
            except UnicodeError as exc:
                raise WorkspaceError("精读正文不是有效UTF-8文本", 422) from exc
            passages, total = _passages(text, char_budget=self._reading_char_budget())
            if not passages:
                raise WorkspaceError("来源缺少可定位正文，无法生成精读", 409)
            content = {"title": source.title, "target_language": language, "coverage": source.coverage,
                       "selected_passage_count": len(passages), "total_passage_count": total, "passages": passages}
            system = report_prompts["read"]

        def validate_reply(raw: str) -> dict[str, Any]:
            payload = parse_model_object(raw)
            if not previous:
                result = _validate(payload, passages, language)
                result["coverage_note"] += f" [coverage={source.coverage}; passages={len(passages)}/{total}; locators=" + ",".join(p["id"] for p in passages) + "]"
                return result
            if payload.get("language") != language or any(not isinstance(payload.get(k), list) or len(payload[k]) != len(old[k]) for k in SECTIONS) or not isinstance(payload.get("thesis"), dict):
                raise WorkspaceError("语言转写改变了精读结构", 502)
            for new, original in zip(_claims(payload), _claims(old)):
                if not isinstance(new, dict) or not isinstance(new.get("text"), str) or not new["text"].strip() or new.get("evidence") != original["evidence"] or _METRICS.findall(new["text"]) != _METRICS.findall(original["text"]):
                    raise WorkspaceError("语言转写改变了证据或指标", 502)
            if not isinstance(payload.get("coverage_note"), str) or not payload["coverage_note"].strip():
                raise WorkspaceError("语言转写缺少读取范围", 502)
            result = {"thesis": {"text": payload["thesis"]["text"], "evidence": old["thesis"]["evidence"]},
                      **{k: [{"text": n["text"], "evidence": o["evidence"]} for n, o in zip(payload[k], old[k])] for k in SECTIONS},
                      "evidence": old["evidence"], "coverage_note": payload["coverage_note"]}
            if isinstance(old.get("concepts"), list) and old["concepts"]:
                result["concepts"] = old["concepts"]
            return result

        response = self.settings.invoke_pool_model(model_uid=chosen, app="reading", strict_model=bool(chosen), has_local_only=local_only,
            system=system, messages=[{"role": "user", "content": _json(content)}], validate_reply=validate_reply)
        if response.get("output_language") != language:
            raise WorkspaceError("模型调用输出语言与精读目标不一致", 409)
        result = response.get("validated") or validate_reply(response["reply"])
        return {"id": _id(), "model_uid": response["model_uid"], "created_at": _now(), **result}

    def stream_markdown(
        self,
        source: ReadingSource,
        *,
        model_uid: str = "",
        force: bool = False,
        doc_kind: str,
        skill_name: str = "",
    ) -> Iterator[dict[str, Any]]:
        """以 SSE 结构化 Markdown 流式生成并持久化技术伴读报告（命中缓存时 0 Token 瞬开）。"""
        if doc_kind not in DOC_KINDS:
            raise WorkspaceError("伴读文档类型无效", 422)
        skill_name = (skill_name or "").strip()
        source = source.for_reading()
        if source.coverage not in {"full_text", "excerpt"}:
            raise WorkspaceError("精读来源正文覆盖范围无效", 422)

        token = _id()
        saved = False
        had_verified = False
        with self.workspace.connection(write=True) as db:
            policy = read_value(db)
            language = policy["language"]
            key = self._key(source, language)
            existing = db.execute(
                "SELECT * FROM reading_reports WHERE source_id=? AND language=? AND processor_version=?",
                key,
            ).fetchone()
            saved_report = json.loads(existing["report_json"]) if existing and existing["report_json"] else {}
            saved_skill = reader_skill_name(doc_kind, str(saved_report.get("skill_name") or ""))
            chosen_skill = reader_skill_name(doc_kind, skill_name or saved_skill)
            if skill_name:
                resolve_reader_skill_prompt(self.workspace, skill_name=chosen_skill)
            if saved_report and chosen_skill != saved_skill and not force:
                raise WorkspaceError("当前原文已保存其他技能的伴读，请设置 force=true 强制重新生成", 409)
            had_verified = bool(existing and existing["report_json"] and json.loads(existing["report_json"]).get("review_evidence"))
            cached_json = existing["report_json"] if existing is not None and not force else None
            if not cached_json:
                if existing is not None and existing["status"] == "generating" and existing["lease_until"] > time.time():
                    raise WorkspaceError("伴读正在生成，请稍后读取结果", 409)
                self._claim_report(db, key, token)

        if cached_json:
            parsed = json.loads(cached_json)
            yield {
                "type": "cached",
                "skill_name": chosen_skill,
                "markdown": report_to_markdown(parsed),
                "model_uid": parsed.get("model_uid", ""),
                "created_at": parsed.get("created_at", ""),
                "coverage": source.coverage,
                "language": language,
            }
            return

        heartbeat = self._heartbeat(key, token)
        heartbeat.start()
        try:
            try:
                text = self.workspace.read_object(source.text_hash).decode("utf-8")
            except UnicodeError as exc:
                raise WorkspaceError("精读正文不是有效 UTF-8 文本", 422) from exc
            passages, total = _passages(text, char_budget=self._reading_char_budget())
            if not passages:
                raise WorkspaceError("来源缺少可定位正文，无法生成精读", 409)
            local_only = source.visibility != "public_source"
            chosen = model_uid or (policy.get("private_model_uid", "") if local_only else "")
            passages_block = "\n\n".join(
                f"[{p['id']}] ({p['locator']})\n{p['quote']}" for p in passages
            )
            coverage_hint = (
                f"本次已读取全部 {total} 段原文"
                if source.coverage == "full_text" and len(passages) == total
                else (
                    f"本次仅读取核心抽样片段（{len(passages)}/{total} 段），未读取完整全文"
                    if source.coverage == "full_text"
                    else f"本次仅基于摘要/摘录片段（{len(passages)} 段），尚未读取原文全文"
                )
            )
            system = render_markdown_prompt(
                self.workspace, doc_kind=doc_kind, source_reference="提供的原文片段", coverage_hint=coverage_hint, skill_name=chosen_skill,
            )
            system += (
                "\n报告须包含五个非空的二级标题章节。"
                "在「核心论点」和结果所在章节引用对应原文段落 ID（如 [p3]，连续多段写 [p7]-[p12]），并另起一行用 Markdown 引用"
                "按 `> <原文逐字引文> [p3]` 的格式各附至多两条可核验引文，保留完整适用条件。\n"
                "事实忠实要求（严格遵守）：\n"
                "1. 指标名与统计口径必须与原文完全一致，严禁替换或混淆（例如不得把尾延迟写成能耗、把 p50/中位数写成 p99/尾延迟、把带宽利用率写成吞吐量、把容量差距写成延迟差距，也不得凭空引入原文未出现的指标）。\n"
                "2. 数值、单位、增减方向及范围表述必须忠于原文，严禁把区间或上限夸大为全称（例如不得把 30%–67% 或「最高 67%」改写为「每个负载都降 67%」）。\n"
                "3. 多组结果或「分别」对应的数值、对照组（基线系统）与适用条件（如冷/热缓存、负载、数据集）必须逐条绑定，严禁跨句拼接或互换对照组。\n"
                "4. 每条核心定量结论后紧跟对应的 `> <原文逐字引文> [pN]` 逐字摘录，以便读者直接对照原文核验。"
            )
            user_msg = (
                f"标题：{source.title}\n"
                f"覆盖范围：{coverage_hint}\n\n"
                f"=== 分段原文 ===\n{passages_block}"
            )
            active_model = chosen
            full_reply = ""
            for ev in self.settings.stream_pool_model(
                model_uid=chosen,
                app="reading",
                strict_model=bool(chosen),
                has_local_only=local_only,
                require_complete=True,
                system=system,
                messages=[{"role": "user", "content": user_msg}],
            ):
                if ev["type"] == "start":
                    active_model = ev["model_uid"]
                    yield {
                        "type": "meta",
                        "model_uid": active_model,
                        "coverage": source.coverage,
                        "selected_passages": len(passages),
                        "total_passages": total,
                        "language": ev.get("output_language", language),
                    }
                elif ev["type"] == "delta":
                    yield {"type": "delta", "text": ev["text"]}
                elif ev["type"] == "done":
                    full_reply = ev["reply"]
                    active_model = ev["model_uid"]

            try:
                sections = _level_two_sections(full_reply)
                if len(sections) != 5 or not all(re.search(r"[^\W_]", _MARKDOWN_HEADING.sub("", section)) for section in sections):
                    raise WorkspaceError("伴读报告缺少核心结论或五节正文，结果未保存", 502)
                review_evidence = _verify_markdown_evidence(
                    full_reply, passages, doc_kind=doc_kind, had_verified=had_verified,
                )
            except WorkspaceError as exc:  # 流已成功收尾却被拒收：必须留痕，否则日志里只有 stream ✓
                runlog.log("READ", "REPORT", "✗", model=active_model, title=source.title[:60],
                           error=f"{type(exc).__name__}: {exc}"[:140])
                raise
            created_at = _now()
            stored = {
                "id": _id(),
                "format": "markdown",
                "skill_name": chosen_skill,
                "markdown": full_reply.strip(),
                "review_evidence": review_evidence,
                "evidence_status": "verified" if review_evidence else "unverified",
                "claim_verification_version": CLAIM_VERIFICATION_VERSION,
                "model_uid": active_model,
                "created_at": created_at,
                "selected_passages": len(passages),
                "total_passages": total,
                "coverage": source.coverage,
                "concepts": extract_concepts(f"{source.title} {full_reply[:600]}", limit=6),
            }
            with self.workspace.connection(write=True) as db:
                if read_value(db)["language"] != language:
                    raise WorkspaceError("伴读期间输出语言已变化，结果未保存", 409)
                updated = db.execute(
                    """UPDATE reading_reports SET status='ready',report_json=?,lease_until=0
                       WHERE source_id=? AND language=? AND processor_version=? AND lease_token=? AND lease_until>?""",
                    (_json(stored), *key, token, time.time()),
                )
                if updated.rowcount != 1:
                    raise WorkspaceError("伴读生成租约已失效，请重新生成", 409)
            saved = True
            self._sync_search_for_source(source.id)
            yield {
                "type": "done",
                "markdown": stored["markdown"],
                "skill_name": chosen_skill,
                "model_uid": active_model,
                "created_at": created_at,
                "coverage": source.coverage,
                "language": language,
            }
        finally:
            heartbeat.stop()
            if not saved:
                self._restore_report(key, token)
