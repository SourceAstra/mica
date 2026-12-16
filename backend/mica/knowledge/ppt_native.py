"""内置大模型原生 PPTX 生成引擎：LLM 结构化规划 + python-pptx 原生可编辑渲染。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from mica.core.primitives import WorkspaceError
from mica.knowledge import runlog
from mica.knowledge.ppt_template import _convert_pptx_to_pdf, _fill_cover_slide, _find_layout, clear_presentation_slides
from mica.knowledge.source_recommendations import parse_model_object
from mica.knowledge.studio_ppt import is_slide_deck
from mica.skills.spec import SkillSpec

_SLIDE_W_IN = 13.333333
_SLIDE_H_IN = 7.5
_VALID_LAYOUTS = (
    "kpi_cards",
    "two_column",
    "three_columns",
    "comparison_table",
    "architecture_layers",
    "timeline",
    "summary_action",
)


@dataclass(frozen=True, slots=True)
class NativeTheme:
    name: str
    font_name: str
    bg_hex: str
    card_bg_hex: str
    card_alt_hex: str
    border_hex: str
    primary_hex: str
    secondary_hex: str
    accent_hex: str
    text_hex: str
    muted_hex: str
    takeaway_bg_hex: str
    rounded: bool
    allow_dark_slides: bool
    dark_bg_hex: str = "000000"
    dark_card_hex: str = "161616"
    dark_text_hex: str = "FFFFFF"
    dark_muted_hex: str = "B8B8B8"


_THEME_PRESETS: dict[str, NativeTheme] = {
    "centec_corporate": NativeTheme(
        name="centec_corporate",
        font_name="微软雅黑",
        bg_hex="FFFFFF",
        card_bg_hex="F4F8FC",
        card_alt_hex="EAF2FA",
        border_hex="D2E2F1",
        primary_hex="005CA1",
        secondary_hex="0070C0",
        accent_hex="EB891B",
        text_hex="1F2328",
        muted_hex="57606A",
        takeaway_bg_hex="EBF3FA",
        rounded=True,
        allow_dark_slides=False,
    ),
    "sharp_minimal": NativeTheme(
        name="sharp_minimal",
        font_name="微软雅黑",
        bg_hex="F5F5F5",
        card_bg_hex="FFFFFF",
        card_alt_hex="EAEAEA",
        border_hex="1A1A1A",
        primary_hex="000000",
        secondary_hex="333333",
        accent_hex="000000",
        text_hex="111111",
        muted_hex="555555",
        takeaway_bg_hex="EAEAEA",
        rounded=False,
        allow_dark_slides=True,
    ),
    "modern_newspaper": NativeTheme(
        name="modern_newspaper",
        font_name="微软雅黑",
        bg_hex="FFFFFF",
        card_bg_hex="F5F5F5",
        card_alt_hex="FFF4C2",
        border_hex="111111",
        primary_hex="111111",
        secondary_hex="FFCC00",
        accent_hex="FF3333",
        text_hex="111111",
        muted_hex="4A4A4A",
        takeaway_bg_hex="FFCC00",
        rounded=False,
        allow_dark_slides=False,
    ),
    "default_deck": NativeTheme(
        name="default_deck",
        font_name="微软雅黑",
        bg_hex="F8FAFC",
        card_bg_hex="FFFFFF",
        card_alt_hex="EFF6FF",
        border_hex="CBD5E1",
        primary_hex="1E3A5F",
        secondary_hex="2563EB",
        accent_hex="D97706",
        text_hex="0F172A",
        muted_hex="475569",
        takeaway_bg_hex="EFF6FF",
        rounded=True,
        allow_dark_slides=False,
    ),
}


def _rgb(hex_str: str):
    from pptx.dml.color import RGBColor

    return RGBColor.from_string(hex_str.lstrip("#").upper())


def _clean_text(val: Any, max_len: int = 160) -> str:
    if val is None:
        return ""
    text = " ".join(str(val).replace("\r", " ").split())
    for token in ("**", "__", "`"):
        text = text.replace(token, "")
    text = text.lstrip("#> ").strip()
    return text[:max_len]


def _normalize_slide(item: dict[str, Any], idx: int) -> dict[str, Any] | None:
    title = _clean_text(item.get("title"), 64)
    if not title:
        return None
    layout = _clean_text(item.get("layout"), 32).lower()
    section = _clean_text(item.get("section"), 28) or f"{idx + 1:02d}"
    takeaway = _clean_text(item.get("takeaway"), 120)
    dark = bool(item.get("dark"))

    kpis = []
    for k in (item.get("kpis") or [])[:4]:
        if isinstance(k, dict):
            val = _clean_text(k.get("value"), 24)
            lbl = _clean_text(k.get("label"), 36)
            note = _clean_text(k.get("note"), 72)
            if val and lbl:
                kpis.append({"value": val, "label": lbl, "note": note})

    columns = []
    for c in (item.get("columns") or [])[:3]:
        if isinstance(c, dict):
            heading = _clean_text(c.get("heading"), 40)
            badge = _clean_text(c.get("badge"), 24)
            pts = [_clean_text(p, 96) for p in (c.get("points") or []) if _clean_text(p, 96)][:5]
            if heading or pts:
                columns.append({"badge": badge, "heading": heading or "核心维度", "points": pts})

    table = None
    raw_tbl = item.get("table")
    if isinstance(raw_tbl, dict):
        headers = [_clean_text(h, 32) for h in (raw_tbl.get("headers") or []) if _clean_text(h, 32)][:6]
        rows = []
        for r in (raw_tbl.get("rows") or [])[:7]:
            if isinstance(r, list):
                cells = [_clean_text(cell, 72) for cell in r[: len(headers)]]
                if len(cells) < len(headers):
                    cells.extend([""] * (len(headers) - len(cells)))
                if any(cells):
                    rows.append(cells)
        if len(headers) >= 2 and rows:
            table = {"headers": headers, "rows": rows}

    layers = []
    for lyr in (item.get("layers") or [])[:5]:
        if isinstance(lyr, dict):
            name = _clean_text(lyr.get("name"), 28)
            summary = _clean_text(lyr.get("summary"), 96)
            tags = [_clean_text(t, 24) for t in (lyr.get("tags") or []) if _clean_text(t, 24)][:4]
            if name and (summary or tags):
                layers.append({"name": name, "summary": summary, "tags": tags})

    steps = []
    for st in (item.get("steps") or [])[:5]:
        if isinstance(st, dict):
            phase = _clean_text(st.get("phase"), 22)
            st_title = _clean_text(st.get("title"), 34)
            detail = _clean_text(st.get("detail"), 90)
            if st_title or detail:
                steps.append({"phase": phase, "title": st_title or phase, "detail": detail})

    points = [_clean_text(p, 110) for p in (item.get("points") or []) if _clean_text(p, 110)][:6]
    headline = _clean_text(item.get("headline"), 90)

    if layout not in _VALID_LAYOUTS:
        if table:
            layout = "comparison_table"
        elif kpis:
            layout = "kpi_cards"
        elif layers:
            layout = "architecture_layers"
        elif steps:
            layout = "timeline"
        elif len(columns) >= 3:
            layout = "three_columns"
        elif len(columns) == 2:
            layout = "two_column"
        else:
            layout = "summary_action"

    # 若指定版式所需载荷为空，降级为有数据的安全版式
    if layout == "comparison_table" and not table:
        layout = "summary_action"
    elif layout == "kpi_cards" and not kpis:
        layout = "summary_action"
    elif layout == "architecture_layers" and not layers:
        layout = "summary_action"
    elif layout == "timeline" and not steps:
        layout = "summary_action"
    elif layout in ("two_column", "three_columns") and len(columns) < 2:
        layout = "summary_action"

    if layout == "summary_action" and not points and not headline:
        if takeaway:
            points = [takeaway]
        else:
            return None

    return {
        "section": section,
        "layout": layout,
        "title": title,
        "takeaway": takeaway,
        "dark": dark,
        "kpis": kpis,
        "columns": columns,
        "table": table,
        "layers": layers,
        "steps": steps,
        "headline": headline,
        "points": points,
    }


def _validate_deck_plan(raw: str) -> dict[str, Any]:
    obj = parse_model_object(raw, slides=list)
    raw_cover = obj.get("cover") if isinstance(obj.get("cover"), dict) else {}
    cover = {
        "title": _clean_text(raw_cover.get("title"), 48),
        "subtitle": _clean_text(raw_cover.get("subtitle"), 80),
    }
    slides: list[dict[str, Any]] = []
    for item in obj["slides"][:16]:
        if isinstance(item, dict):
            normalized = _normalize_slide(item, len(slides))
            if normalized is not None:
                slides.append(normalized)
    if not slides:
        raise WorkspaceError("模型未生成有效的幻灯片结构，请重试", 502)
    return {"cover": cover, "slides": slides}


def _build_native_prompts(
    *,
    title: str,
    body: str,
    style: str,
    skill_spec: SkillSpec | None,
    extra_prompt: str,
) -> tuple[str, list[dict[str, str]]]:
    page_range = "6 至 9 页" if style == "presenter" else "9 至 13 页"
    skill_title = skill_spec.title if skill_spec else "默认演讲 PPT"
    skill_body = skill_spec.body.strip() if skill_spec else ""
    dark_hint = (
        '\n- 若选风格为锐利建筑感极简风，可将 1 至 2 个关键转折页或总结页标记 `"dark": true`。'
        if (skill_spec and skill_spec.name == "sharp_minimal")
        else ""
    )

    system = (
        "你是资深技术与商业演示文稿架构师。请将给定文稿提炼为严格纯 JSON 结构化幻灯片规划，"
        "供原生 PowerPoint 引擎渲染。\n\n"
        "【硬性约束】\n"
        "1. 必须且只能输出一个合法 JSON 对象，严禁输出解释文字或额外包裹语。\n"
        "2. 所有文本（标题、要点、表头、指标标签、结论）必须使用简体中文（仅芯片型号、协议标准、代码符号与行业缩写保留英文）。\n"
        "3. 严禁在文本值中出现 Markdown 符号（#、**、*、>、`）。\n"
        "4. 严禁编造原文中不存在的数据、百分比或案例。\n"
        f"5. 正文页数控制在 {page_range}（不含封面和封底），每页聚焦一个明确结论型标题（Action Title），单条要点不超过 45 字。\n"
        "6. 版式必须多样化组合，严禁连续 3 页使用同一种 layout。{dark_hint}\n\n"
        "【JSON 结构定义】\n"
        "{\n"
        '  "cover": {"title": "主标题(≤24字)", "subtitle": "副标题/核心价值(≤40字)"},\n'
        '  "slides": [\n'
        "    {\n"
        '      "section": "01. 章节标签(≤10字)",\n'
        '      "layout": "kpi_cards | two_column | three_columns | comparison_table | architecture_layers | timeline | summary_action",\n'
        '      "title": "本页核心结论标题(≤26字)",\n'
        '      "takeaway": "一句话补充洞察或依据(≤55字)",\n'
        '      "dark": false,\n'
        '      "kpis": [{"value": "核心数值", "label": "指标名", "note": "简短说明"}],\n'
        '      "columns": [{"badge": "小标签", "heading": "栏标题", "points": ["要点1", "要点2"]}],\n'
        '      "table": {"headers": ["列1", "列2", "列3"], "rows": [["值1", "值2", "值3"]]},\n'
        '      "layers": [{"name": "层名", "summary": "职责说明", "tags": ["模块A", "模块B"]}],\n'
        '      "steps": [{"phase": "阶段1", "title": "阶段标题", "detail": "关键动作"}],\n'
        '      "headline": "压轴总论断(仅summary_action可选)",\n'
        '      "points": ["支撑要点或行动项"]\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        f"【目标风格定位：{skill_title}】\n{skill_body}"
    ).replace("{dark_hint}", dark_hint)

    if extra_prompt:
        system += f"\n\n【用户额外补充要求】\n{extra_prompt}"

    user_content = f"文稿标题：{title}\n\n文稿正文：\n{body[:28000]}"
    return system, [{"role": "user", "content": user_content}]


def _set_shape_style(shape: Any, fill_hex: str | None, line_hex: str | None = None, line_pt: float = 1.0) -> None:
    from pptx.util import Pt

    shape.shadow.inherit = False
    if fill_hex:
        shape.fill.solid()
        shape.fill.fore_color.rgb = _rgb(fill_hex)
    else:
        shape.fill.background()
    if line_hex:
        shape.line.color.rgb = _rgb(line_hex)
        shape.line.width = Pt(line_pt)
    else:
        shape.line.fill.background()


def _add_card(slide: Any, x_in: float, y_in: float, w_in: float, h_in: float, *, fill_hex: str | None, line_hex: str | None = None, line_pt: float = 1.0, rounded: bool = False):
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(shape_type, Inches(x_in), Inches(y_in), Inches(w_in), Inches(h_in))
    if rounded and shape.adjustments:
        shape.adjustments[0] = 0.04
    _set_shape_style(shape, fill_hex, line_hex, line_pt)
    return shape


def _add_textbox(
    slide: Any,
    x_in: float,
    y_in: float,
    w_in: float,
    h_in: float,
    text: str,
    *,
    font_name: str,
    size_pt: float,
    color_hex: str,
    bold: bool = False,
    align: str = "left",
    valign: str = "top",
):
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    box = slide.shapes.add_textbox(Inches(x_in), Inches(y_in), Inches(w_in), Inches(h_in))
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    tf.vertical_anchor = {
        "top": MSO_ANCHOR.TOP,
        "middle": MSO_ANCHOR.MIDDLE,
        "bottom": MSO_ANCHOR.BOTTOM,
    }.get(valign, MSO_ANCHOR.TOP)

    p = tf.paragraphs[0]
    p.alignment = {
        "left": PP_ALIGN.LEFT,
        "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT,
    }.get(align, PP_ALIGN.LEFT)
    run = p.add_run()
    run.text = text
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = _rgb(color_hex)
    return box


def _add_bullets(
    slide: Any,
    x_in: float,
    y_in: float,
    w_in: float,
    h_in: float,
    items: list[str],
    *,
    font_name: str,
    size_pt: float,
    color_hex: str,
    bullet_char: str = "• ",
    space_after_pt: float = 6.0,
) -> None:
    from pptx.util import Inches, Pt

    if not items:
        return
    box = slide.shapes.add_textbox(Inches(x_in), Inches(y_in), Inches(w_in), Inches(h_in))
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    for idx, item in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after_pt)
        p.line_spacing = 1.22
        run = p.add_run()
        run.text = f"{bullet_char}{item}"
        run.font.name = font_name
        run.font.size = Pt(size_pt)
        run.font.color.rgb = _rgb(color_hex)


def _palette_for_slide(theme: NativeTheme, is_dark: bool) -> dict[str, str]:
    if is_dark and theme.allow_dark_slides:
        return {
            "bg": theme.dark_bg_hex,
            "card": theme.dark_card_hex,
            "card_alt": "222222",
            "border": "4A4A4A",
            "primary": "FFFFFF",
            "secondary": "D4D4D4",
            "accent": "FFFFFF",
            "text": theme.dark_text_hex,
            "muted": theme.dark_muted_hex,
            "takeaway_bg": "1C1C1C",
            "header_text": "000000",
        }
    return {
        "bg": theme.bg_hex,
        "card": theme.card_bg_hex,
        "card_alt": theme.card_alt_hex,
        "border": theme.border_hex,
        "primary": theme.primary_hex,
        "secondary": theme.secondary_hex,
        "accent": theme.accent_hex,
        "text": theme.text_hex,
        "muted": theme.muted_hex,
        "takeaway_bg": theme.takeaway_bg_hex,
        "header_text": "FFFFFF",
    }


def _render_kpi_cards(slide: Any, spec: dict[str, Any], theme: NativeTheme, pal: dict[str, str], area: tuple[float, float, float, float]) -> None:
    x0, y0, w0, h0 = area
    kpis = spec["kpis"]
    points = spec["points"]
    n = len(kpis)
    gap = 0.24
    card_w = (w0 - gap * (n - 1)) / n
    card_h = 2.75 if points else min(3.75, h0 - 0.35)
    top_y = y0 + (0.05 if points else (h0 - card_h) * 0.35)

    for idx, kpi in enumerate(kpis):
        cx = x0 + idx * (card_w + gap)
        _add_card(slide, cx, top_y, card_w, card_h, fill_hex=pal["card"], line_hex=pal["border"], line_pt=1.0, rounded=theme.rounded)
        bar_hex = pal["accent"] if idx == 0 else pal["primary"]
        _add_card(slide, cx, top_y, card_w, 0.09, fill_hex=bar_hex, rounded=False)
        val_sz = 34 if len(kpi["value"]) <= 8 else (28 if len(kpi["value"]) <= 14 else 22)
        val_hex = pal["primary"] if theme.name != "modern_newspaper" else pal["accent"] if idx == 0 else pal["primary"]
        _add_textbox(slide, cx + 0.20, top_y + 0.30, card_w - 0.40, 0.90, kpi["value"], font_name=theme.font_name, size_pt=val_sz, color_hex=val_hex, bold=True, valign="middle")
        _add_textbox(slide, cx + 0.20, top_y + 1.24, card_w - 0.40, 0.48, kpi["label"], font_name=theme.font_name, size_pt=15, color_hex=pal["text"], bold=True)
        if kpi["note"]:
            _add_textbox(slide, cx + 0.20, top_y + 1.76, card_w - 0.40, card_h - 1.92, kpi["note"], font_name=theme.font_name, size_pt=12.5, color_hex=pal["muted"])

    if points:
        py = top_y + card_h + 0.24
        ph = max(1.2, y0 + h0 - py)
        _add_card(slide, x0, py, w0, ph, fill_hex=pal["card_alt"], line_hex=pal["border"], line_pt=0.8, rounded=theme.rounded)
        _add_bullets(slide, x0 + 0.24, py + 0.16, w0 - 0.48, ph - 0.28, points[:4], font_name=theme.font_name, size_pt=13.5, color_hex=pal["text"], space_after_pt=5.0)


def _render_columns(slide: Any, spec: dict[str, Any], theme: NativeTheme, pal: dict[str, str], area: tuple[float, float, float, float], cols_count: int) -> None:
    x0, y0, w0, h0 = area
    cols = spec["columns"][:cols_count]
    n = len(cols)
    gap = 0.34 if (n == 2 and theme.name == "sharp_minimal") else 0.24
    col_w = (w0 - gap * (n - 1)) / n

    for idx, col in enumerate(cols):
        cx = x0 + idx * (col_w + gap)
        if theme.name == "sharp_minimal" and n == 2 and idx == 1:
            _add_card(slide, cx - gap / 2 - 0.02, y0 + 0.10, 0.04, h0 - 0.20, fill_hex=pal["primary"], rounded=False)
        _add_card(slide, cx, y0, col_w, h0, fill_hex=pal["card"], line_hex=pal["border"], line_pt=1.0, rounded=theme.rounded)
        header_hex = pal["primary"] if idx == 0 else (pal["secondary"] if idx == 1 else pal["accent"])
        if theme.name == "modern_newspaper" and idx == 1:
            header_hex = pal["primary"]
        _add_card(slide, cx, y0, col_w, 0.08, fill_hex=header_hex, rounded=False)

        cur_y = y0 + 0.22
        if theme.name == "sharp_minimal" and n == 3:
            _add_textbox(slide, cx + 0.22, cur_y, col_w - 0.44, 0.62, f"{idx + 1:02d}", font_name=theme.font_name, size_pt=28, color_hex=pal["primary"], bold=True)
            cur_y += 0.62
        elif col["badge"]:
            badge_bg = pal["secondary"] if theme.name == "modern_newspaper" else header_hex
            badge_fg = pal["text"] if (theme.name == "modern_newspaper" and badge_bg == "FFCC00") else pal["header_text"]
            _add_card(slide, cx + 0.22, cur_y, min(2.4, col_w - 0.44), 0.32, fill_hex=badge_bg, rounded=theme.rounded)
            _add_textbox(slide, cx + 0.26, cur_y + 0.02, min(2.32, col_w - 0.52), 0.28, col["badge"], font_name=theme.font_name, size_pt=11, color_hex=badge_fg, bold=True, align="center", valign="middle")
            cur_y += 0.44

        _add_textbox(slide, cx + 0.22, cur_y, col_w - 0.44, 0.54, col["heading"], font_name=theme.font_name, size_pt=17, color_hex=pal["primary"], bold=True)
        cur_y += 0.56
        _add_card(slide, cx + 0.22, cur_y, col_w - 0.44, 0.02, fill_hex=pal["border"], rounded=False)
        cur_y += 0.14
        pts = col["points"]
        pt_size = 13.5 if len(pts) <= 4 else 12.5
        _add_bullets(slide, cx + 0.20, cur_y, col_w - 0.40, max(1.0, y0 + h0 - cur_y - 0.16), pts, font_name=theme.font_name, size_pt=pt_size, color_hex=pal["text"], space_after_pt=7.0)


def _render_table(slide: Any, spec: dict[str, Any], theme: NativeTheme, pal: dict[str, str], area: tuple[float, float, float, float]) -> None:
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Inches, Pt

    x0, y0, w0, h0 = area
    tbl_data = spec["table"]
    headers = tbl_data["headers"]
    rows = tbl_data["rows"]
    total_rows = 1 + len(rows)
    row_h = min(0.68, h0 / total_rows)
    table_h = row_h * total_rows

    graphic = slide.shapes.add_table(total_rows, len(headers), Inches(x0), Inches(y0), Inches(w0), Inches(table_h))
    tbl = graphic.table
    col_w = int(Inches(w0 / len(headers)))
    for c_idx in range(len(headers)):
        tbl.columns[c_idx].width = col_w

    head_bg = pal["primary"]
    head_fg = pal["header_text"]
    for c_idx, h_text in enumerate(headers):
        cell = tbl.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = _rgb(head_bg)
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = cell.text_frame.paragraphs[0]
        p.alignment = PP_ALIGN.LEFT
        r = p.add_run()
        r.text = h_text
        r.font.name = theme.font_name
        r.font.size = Pt(13.5)
        r.font.bold = True
        r.font.color.rgb = _rgb(head_fg)

    body_sz = 12.5 if len(rows) <= 5 else 11.5
    for r_idx, row in enumerate(rows, start=1):
        bg_hex = pal["card"] if r_idx % 2 == 1 else pal["card_alt"]
        for c_idx, val in enumerate(row):
            cell = tbl.cell(r_idx, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(bg_hex)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT
            r = p.add_run()
            r.text = val
            r.font.name = theme.font_name
            r.font.size = Pt(body_sz)
            r.font.bold = (c_idx == 0)
            r.font.color.rgb = _rgb(pal["primary"] if c_idx == 0 else pal["text"])


def _render_layers(slide: Any, spec: dict[str, Any], theme: NativeTheme, pal: dict[str, str], area: tuple[float, float, float, float]) -> None:
    x0, y0, w0, h0 = area
    layers = spec["layers"]
    n = len(layers)
    gap = 0.16
    row_h = min(1.18, (h0 - gap * (n - 1)) / n)
    left_w = min(2.85, w0 * 0.25)

    for idx, lyr in enumerate(layers):
        ry = y0 + idx * (row_h + gap)
        left_hex = pal["primary"] if idx == 0 else (pal["secondary"] if idx % 2 == 1 else pal["accent"])
        if theme.name == "modern_newspaper" and left_hex == "FFCC00":
            left_fg = "111111"
        else:
            left_fg = pal["header_text"]

        _add_card(slide, x0, ry, left_w, row_h, fill_hex=left_hex, rounded=theme.rounded)
        _add_textbox(slide, x0 + 0.14, ry + 0.10, left_w - 0.28, row_h - 0.20, lyr["name"], font_name=theme.font_name, size_pt=15, color_hex=left_fg, bold=True, align="center", valign="middle")

        rx = x0 + left_w + 0.16
        rw = w0 - left_w - 0.16
        _add_card(slide, rx, ry, rw, row_h, fill_hex=pal["card"], line_hex=pal["border"], line_pt=1.0, rounded=theme.rounded)
        tags = lyr["tags"]
        text_w = rw - (3.6 if tags else 0.36)
        _add_textbox(slide, rx + 0.22, ry + 0.12, max(2.5, text_w), row_h - 0.24, lyr["summary"], font_name=theme.font_name, size_pt=13.5, color_hex=pal["text"], valign="middle")

        if tags:
            tag_area_x = rx + rw - 3.32
            tag_w = 1.50
            for t_idx, tag in enumerate(tags[:4]):
                tx = tag_area_x + (t_idx % 2) * (tag_w + 0.10)
                ty = ry + 0.14 + (t_idx // 2) * 0.42
                th = 0.34 if len(tags) > 2 else min(0.46, row_h - 0.28)
                _add_card(slide, tx, ty, tag_w, th, fill_hex=pal["card_alt"], line_hex=pal["border"], line_pt=0.75, rounded=theme.rounded)
                _add_textbox(slide, tx + 0.04, ty + 0.02, tag_w - 0.08, th - 0.04, tag, font_name=theme.font_name, size_pt=10.5, color_hex=pal["primary"], bold=True, align="center", valign="middle")


def _render_timeline(slide: Any, spec: dict[str, Any], theme: NativeTheme, pal: dict[str, str], area: tuple[float, float, float, float]) -> None:
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches

    x0, y0, w0, h0 = area
    steps = spec["steps"]
    n = len(steps)
    gap = 0.32
    step_w = (w0 - gap * (n - 1)) / n
    top_band_h = 0.72
    body_h = min(3.95, h0 - top_band_h - 0.24)
    start_y = y0 + max(0.08, (h0 - top_band_h - body_h - 0.24) * 0.35)

    for idx, st in enumerate(steps):
        sx = x0 + idx * (step_w + gap)
        hdr_hex = pal["accent"] if idx == n - 1 else pal["primary"]
        hdr_fg = "111111" if (theme.name == "modern_newspaper" and hdr_hex == "FFCC00") else pal["header_text"]
        _add_card(slide, sx, start_y, step_w, top_band_h, fill_hex=hdr_hex, rounded=theme.rounded)
        phase_txt = st["phase"] or f"阶段 {idx + 1}"
        _add_textbox(slide, sx + 0.10, start_y + 0.08, step_w - 0.20, top_band_h - 0.16, phase_txt, font_name=theme.font_name, size_pt=15, color_hex=hdr_fg, bold=True, align="center", valign="middle")

        if idx < n - 1:
            arrow = slide.shapes.add_shape(
                MSO_SHAPE.RIGHT_ARROW,
                Inches(sx + step_w + 0.05),
                Inches(start_y + top_band_h / 2 - 0.12),
                Inches(gap - 0.10),
                Inches(0.24),
            )
            _set_shape_style(arrow, pal["secondary"] if theme.name != "modern_newspaper" else pal["primary"])

        cy = start_y + top_band_h + 0.18
        _add_card(slide, sx, cy, step_w, body_h, fill_hex=pal["card"], line_hex=pal["border"], line_pt=1.0, rounded=theme.rounded)
        _add_textbox(slide, sx + 0.18, cy + 0.22, step_w - 0.36, 0.68, st["title"], font_name=theme.font_name, size_pt=15.5, color_hex=pal["primary"], bold=True)
        _add_card(slide, sx + 0.18, cy + 0.94, step_w - 0.36, 0.02, fill_hex=pal["border"], rounded=False)
        _add_textbox(slide, sx + 0.18, cy + 1.08, step_w - 0.36, body_h - 1.24, st["detail"], font_name=theme.font_name, size_pt=13, color_hex=pal["text"])


def _render_summary(slide: Any, spec: dict[str, Any], theme: NativeTheme, pal: dict[str, str], area: tuple[float, float, float, float]) -> None:
    x0, y0, w0, h0 = area
    cur_y = y0
    if spec["headline"]:
        hh = 0.92
        hl_bg = pal["secondary"] if theme.name == "modern_newspaper" else pal["primary"]
        hl_fg = "111111" if (theme.name == "modern_newspaper" and hl_bg == "FFCC00") else pal["header_text"]
        _add_card(slide, x0, cur_y, w0, hh, fill_hex=hl_bg, rounded=theme.rounded)
        _add_textbox(slide, x0 + 0.28, cur_y + 0.10, w0 - 0.56, hh - 0.20, spec["headline"], font_name=theme.font_name, size_pt=18, color_hex=hl_fg, bold=True, align="center", valign="middle")
        cur_y += hh + 0.24

    points = spec["points"]
    if not points:
        return
    avail_h = y0 + h0 - cur_y
    n = len(points)
    gap = 0.16
    row_h = min(0.95, (avail_h - gap * (n - 1)) / n)
    for idx, pt in enumerate(points):
        ry = cur_y + idx * (row_h + gap)
        _add_card(slide, x0, ry, w0, row_h, fill_hex=pal["card"], line_hex=pal["border"], line_pt=1.0, rounded=theme.rounded)
        badge_hex = pal["accent"] if idx == 0 else pal["primary"]
        _add_card(slide, x0 + 0.18, ry + (row_h - 0.44) / 2, 0.44, 0.44, fill_hex=badge_hex, rounded=theme.rounded)
        _add_textbox(slide, x0 + 0.18, ry + (row_h - 0.44) / 2, 0.44, 0.44, f"{idx + 1}", font_name=theme.font_name, size_pt=14, color_hex=pal["header_text"], bold=True, align="center", valign="middle")
        _add_textbox(slide, x0 + 0.80, ry + 0.08, w0 - 1.00, row_h - 0.16, pt, font_name=theme.font_name, size_pt=14.5, color_hex=pal["text"], valign="middle")


def _render_standalone_cover(prs: Any, theme: NativeTheme, title: str, subtitle: str, date_str: str) -> None:
    slide = prs.slides.add_slide(_find_layout(prs, "空白", 6))
    if theme.name == "modern_newspaper":
        _add_card(slide, 0, 0, _SLIDE_W_IN, _SLIDE_H_IN, fill_hex="FFFFFF", rounded=False)
        _add_card(slide, 0.65, 1.35, 0.16, 4.85, fill_hex="111111", rounded=False)
        _add_card(slide, 1.05, 1.35, 2.60, 0.26, fill_hex="FFCC00", rounded=False)
        _add_textbox(slide, 1.05, 1.85, 10.8, 2.35, title, font_name=theme.font_name, size_pt=44 if len(title) <= 14 else 34, color_hex="111111", bold=True, valign="middle")
        if subtitle:
            _add_textbox(slide, 1.05, 4.45, 9.8, 0.90, subtitle, font_name=theme.font_name, size_pt=18, color_hex="FF3333", bold=True)
        _add_textbox(slide, 1.05, 5.75, 6.0, 0.45, date_str, font_name=theme.font_name, size_pt=14, color_hex="4A4A4A")
        return

    if theme.name == "sharp_minimal":
        _add_card(slide, 0, 0, _SLIDE_W_IN, _SLIDE_H_IN, fill_hex="FFFFFF", rounded=False)
        _add_textbox(slide, 0.95, 0.70, 5.0, 0.40, "00. OVERVIEW", font_name=theme.font_name, size_pt=12, color_hex="555555", bold=True)
        _add_card(slide, 0.95, 1.18, 11.43, 0.02, fill_hex="000000", rounded=False)
        _add_textbox(slide, 0.95, 2.45, 11.43, 1.85, title, font_name=theme.font_name, size_pt=40 if len(title) <= 16 else 32, color_hex="000000", bold=True, valign="middle")
        if subtitle:
            _add_textbox(slide, 0.95, 4.45, 10.5, 0.85, subtitle, font_name=theme.font_name, size_pt=17, color_hex="333333")
        _add_card(slide, 0.95, 6.45, 11.43, 0.02, fill_hex="CCCCCC", rounded=False)
        _add_textbox(slide, 0.95, 6.62, 6.0, 0.40, date_str, font_name=theme.font_name, size_pt=12, color_hex="555555")
        return

    # default_deck
    _add_card(slide, 0, 0, _SLIDE_W_IN, _SLIDE_H_IN, fill_hex=theme.primary_hex, rounded=False)
    _add_card(slide, 0, 6.95, _SLIDE_W_IN, 0.55, fill_hex=theme.secondary_hex, rounded=False)
    _add_card(slide, 0.95, 2.05, 1.10, 0.10, fill_hex=theme.accent_hex, rounded=False)
    _add_textbox(slide, 0.95, 2.35, 11.2, 1.85, title, font_name=theme.font_name, size_pt=38 if len(title) <= 16 else 30, color_hex="FFFFFF", bold=True, valign="middle")
    if subtitle:
        _add_textbox(slide, 0.95, 4.35, 10.5, 0.95, subtitle, font_name=theme.font_name, size_pt=18, color_hex="E2E8F0")
    _add_textbox(slide, 0.95, 6.15, 6.0, 0.45, date_str, font_name=theme.font_name, size_pt=14, color_hex="CBD5E1")


def _render_standalone_ending(prs: Any, theme: NativeTheme, title: str) -> None:
    slide = prs.slides.add_slide(_find_layout(prs, "空白", 6))
    dark_bg = theme.primary_hex if theme.name == "default_deck" else "111111" if theme.name == "modern_newspaper" else "000000"
    _add_card(slide, 0, 0, _SLIDE_W_IN, _SLIDE_H_IN, fill_hex=dark_bg, rounded=False)
    accent = theme.secondary_hex if theme.name == "modern_newspaper" else theme.accent_hex if theme.name == "default_deck" else "FFFFFF"
    _add_card(slide, 5.86, 2.55, 1.60, 0.06, fill_hex=accent, rounded=False)
    _add_textbox(slide, 1.5, 2.85, 10.33, 1.1, "感谢聆听", font_name=theme.font_name, size_pt=40, color_hex="FFFFFF", bold=True, align="center", valign="middle")
    _add_textbox(slide, 1.5, 4.10, 10.33, 0.65, title, font_name=theme.font_name, size_pt=16, color_hex="CBD5E1", align="center", valign="middle")


def _render_slide_chrome(
    slide: Any,
    spec: dict[str, Any],
    theme: NativeTheme,
    pal: dict[str, str],
    *,
    has_template: bool,
    page_num: int,
    doc_title: str,
) -> tuple[float, float, float, float]:
    if not has_template:
        _add_card(slide, 0, 0, _SLIDE_W_IN, _SLIDE_H_IN, fill_hex=pal["bg"], rounded=False)

    if has_template:
        # 盛科母版：主标题置于原生标题槽位 (x=1.19, w=9.90)，避开左上五色圆点与右上 centec Logo
        _add_textbox(slide, 1.19, 0.22, 9.90, 0.68, spec["title"], font_name=theme.font_name, size_pt=24 if len(spec["title"]) <= 22 else 20, color_hex=pal["primary"], bold=True, valign="middle")
        _add_card(slide, 0.55, 0.94, 12.23, 0.02, fill_hex=pal["border"], rounded=False)
        side_x, side_w = 0.55, 12.23
        bottom_limit = 7.04
    elif theme.name == "modern_newspaper":
        _add_card(slide, 0.60, 0.34, 0.14, 0.66, fill_hex="FFCC00", rounded=False)
        _add_textbox(slide, 0.86, 0.28, 11.80, 0.74, spec["title"], font_name=theme.font_name, size_pt=26 if len(spec["title"]) <= 20 else 22, color_hex="111111", bold=True, valign="middle")
        _add_card(slide, 0.60, 1.06, 12.13, 0.03, fill_hex="111111", rounded=False)
        _add_textbox(slide, 0.60, 7.06, 8.5, 0.30, doc_title[:36], font_name=theme.font_name, size_pt=10, color_hex=pal["muted"])
        _add_textbox(slide, 11.5, 7.06, 1.23, 0.30, f"{page_num:02d}", font_name=theme.font_name, size_pt=10, color_hex=pal["text"], bold=True, align="right")
        side_x, side_w = 0.60, 12.13
        bottom_limit = 6.94
    else:
        # sharp_minimal / default_deck
        _add_textbox(slide, 0.60, 0.20, 4.5, 0.26, spec["section"], font_name=theme.font_name, size_pt=10.5, color_hex=pal["muted"], bold=True)
        _add_textbox(slide, 0.60, 0.44, 12.13, 0.56, spec["title"], font_name=theme.font_name, size_pt=24 if len(spec["title"]) <= 22 else 20, color_hex=pal["primary"], bold=True, valign="middle")
        _add_card(slide, 0.60, 1.04, 12.13, 0.02, fill_hex=pal["border"], rounded=False)
        _add_textbox(slide, 0.60, 7.06, 8.5, 0.30, doc_title[:36], font_name=theme.font_name, size_pt=10, color_hex=pal["muted"])
        _add_textbox(slide, 11.5, 7.06, 1.23, 0.30, f"{page_num:02d}", font_name=theme.font_name, size_pt=10, color_hex=pal["muted"], bold=True, align="right")
        side_x, side_w = 0.60, 12.13
        bottom_limit = 6.94

    content_y = 1.16
    if spec["takeaway"]:
        th = 0.46
        _add_card(slide, side_x, content_y, side_w, th, fill_hex=pal["takeaway_bg"], rounded=theme.rounded)
        _add_card(slide, side_x, content_y, 0.08, th, fill_hex=pal["accent"], rounded=False)
        tk_color = "111111" if (theme.name == "modern_newspaper" and pal["takeaway_bg"] == "FFCC00") else pal["text"]
        _add_textbox(slide, side_x + 0.18, content_y + 0.04, side_w - 0.28, th - 0.08, spec["takeaway"], font_name=theme.font_name, size_pt=13, color_hex=tk_color, bold=(theme.name == "modern_newspaper"), valign="middle")
        content_y += th + 0.16

    return side_x, content_y, side_w, max(2.2, bottom_limit - content_y)


def generate_native_ppt(
    *,
    state: Any,
    body: str,
    title: str,
    output_path: Path,
    fmt: str,
    style: str,
    skill_spec: SkillSpec | None,
    extra_prompt: str,
    template_path: Path | None,
    template_options: dict[str, str],
    has_local_only: bool,
    allow_local: bool,
) -> Path:
    """调用内置对话模型池生成结构化大纲，并通过 python-pptx 渲染全页原生可编辑演示文稿。"""
    from pptx import Presentation
    from pptx.util import Inches

    pool = state.settings.get_model_pool()
    enabled = [
        m for m in pool.get("models", [])
        if m.get("enabled") and (m.get("api_key_configured") or m.get("protocol") == "ollama")
    ]
    if not enabled:
        raise WorkspaceError("请先在「设置 → 模型」配置并启用至少一个对话模型，再使用内置原生 PPTX 引擎", 409)

    system, messages = _build_native_prompts(
        title=title,
        body=body,
        style=style,
        skill_spec=skill_spec,
        extra_prompt=extra_prompt,
    )
    res = state.settings.invoke_pool_model(
        app="writing",
        usage_app="ppt",
        system=system,
        messages=messages,
        has_local_only=has_local_only,
        allow_local=allow_local,
        strict_model=False,
        validate_reply=_validate_deck_plan,
    )
    plan = res["validated"]
    skill_key = skill_spec.name if skill_spec is not None else "default_deck"
    theme = _THEME_PRESETS.get(skill_key, _THEME_PRESETS["default_deck"])

    has_template = template_path is not None
    if template_path is not None:
        prs = Presentation(str(template_path))
        clear_presentation_slides(prs)
    else:
        prs = Presentation()
        prs.slide_width = Inches(_SLIDE_W_IN)
        prs.slide_height = Inches(_SLIDE_H_IN)

    date_str = datetime.now().strftime("%Y.%m.%d")
    cover_title = plan["cover"].get("title") or title
    cover_sub = plan["cover"].get("subtitle") or ""
    cover_sub_line = f"{cover_sub}   {date_str}".strip() if cover_sub else date_str

    if has_template:
        cover_layout = (template_options.get("cover_layout") or "标题幻灯片").strip()
        cover_slide = prs.slides.add_slide(_find_layout(prs, cover_layout, 0))
        _fill_cover_slide(cover_slide, cover_title, cover_sub_line)
        body_layout = _find_layout(prs, (template_options.get("content_layout") or "空白").strip(), 0)
    else:
        _render_standalone_cover(prs, theme, cover_title, cover_sub, date_str)
        body_layout = _find_layout(prs, "空白", 6)

    for idx, slide_spec in enumerate(plan["slides"], start=1):
        slide = prs.slides.add_slide(body_layout)
        pal = _palette_for_slide(theme, bool(slide_spec.get("dark")))
        area = _render_slide_chrome(
            slide,
            slide_spec,
            theme,
            pal,
            has_template=has_template,
            page_num=idx,
            doc_title=cover_title,
        )
        layout_name = slide_spec["layout"]
        if layout_name == "kpi_cards":
            _render_kpi_cards(slide, slide_spec, theme, pal, area)
        elif layout_name == "two_column":
            _render_columns(slide, slide_spec, theme, pal, area, 2)
        elif layout_name == "three_columns":
            _render_columns(slide, slide_spec, theme, pal, area, 3)
        elif layout_name == "comparison_table":
            _render_table(slide, slide_spec, theme, pal, area)
        elif layout_name == "architecture_layers":
            _render_layers(slide, slide_spec, theme, pal, area)
        elif layout_name == "timeline":
            _render_timeline(slide, slide_spec, theme, pal, area)
        else:
            _render_summary(slide, slide_spec, theme, pal, area)

    if has_template:
        if (template_options.get("append_ending") or "true").strip().lower() == "true":
            ending_layout = (template_options.get("ending_layout") or "1_Default - Title Slide 03").strip()
            prs.slides.add_slide(_find_layout(prs, ending_layout, len(prs.slide_layouts) - 1))
    else:
        _render_standalone_ending(prs, theme, cover_title)

    if fmt.lower() == "pdf":
        tmp_pptx = output_path.with_suffix(".native_tmp.pptx")
        try:
            prs.save(str(tmp_pptx))
            if not _convert_pptx_to_pdf(tmp_pptx, output_path):
                raise WorkspaceError(
                    "内置原生引擎导出 PDF 需要本机安装 LibreOffice（soffice），请先安装或将输出格式切换为 PPTX",
                    422,
                )
        finally:
            tmp_pptx.unlink(missing_ok=True)
    else:
        prs.save(str(output_path))

    if not is_slide_deck(output_path):
        raise WorkspaceError("内置原生引擎生成的演示文稿无效", 502)
    runlog.log(
        "STUDIO",
        "PPT",
        "native_ok",
        skill=skill_key,
        model=res.get("model_uid", ""),
        slides=len(plan["slides"]),
    )
    return output_path
