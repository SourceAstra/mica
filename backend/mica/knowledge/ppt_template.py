"""声明式 PPT 企业母版后处理引擎：按 SkillSpec.template 合成官方封面、正文底版与封底。"""

from __future__ import annotations

import hashlib
import io
import json
import posixpath
import shutil
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from mica.core.primitives import WorkspaceError
from mica.knowledge import runlog
from mica.knowledge.studio_ppt import _libreoffice, is_slide_deck
from mica.skills.spec import SkillSpec

_NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
_R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


def _resolve_asset_with_fallback(registry: Any, spec: SkillSpec, rel_path: str) -> Path:
    try:
        return spec.resolve_asset(rel_path)
    except WorkspaceError as exc:
        if exc.status != 404 or spec.source == "builtin":
            raise
        builtin = registry.get_builtin_skill(spec.slot, spec.name)
        if builtin is None:
            raise
        return builtin.resolve_asset(rel_path)


def resolve_skill_template(registry: Any, spec: SkillSpec | None) -> tuple[Path, dict[str, str]] | None:
    """从技能目录 assets/template.json 解析母版路径与合成参数；未配置时返回 None。"""
    if spec is None:
        return None
    try:
        cfg_path = _resolve_asset_with_fallback(registry, spec, "assets/template.json")
    except WorkspaceError as exc:
        if exc.status == 404:
            return None
        raise
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkspaceError("技能底版配置 template.json 格式无效", 422) from exc
    if not isinstance(cfg, dict):
        raise WorkspaceError("技能底版配置 template.json 必须为 JSON 对象", 422)
    rel_pptx = str(cfg.get("pptx") or "").strip()
    if not rel_pptx:
        return None
    pptx_path = _resolve_asset_with_fallback(registry, spec, rel_pptx)
    opts: dict[str, str] = {}
    for k, v in cfg.items():
        key = str(k).strip().lower()
        if not key or v is None:
            continue
        opts[key] = ("true" if v else "false") if isinstance(v, bool) else str(v).strip()
    return pptx_path, opts


def template_fingerprint_token(template_path: Path, options: dict[str, str]) -> str:
    """生成与母版文件版本及排版选项绑定的稳定指纹片段。"""
    st = template_path.stat()
    parts = [str(st.st_size), str(st.st_mtime_ns)]
    parts.extend(f"{k}={v}" for k, v in sorted(options.items()))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _resolve_zip_part(base_part: str, target: str) -> str:
    clean = (target or "").strip()
    if clean.startswith("/"):
        return clean.lstrip("/")
    base_dir = posixpath.dirname(base_part)
    return posixpath.normpath(posixpath.join(base_dir, clean))


def _extract_pptx_images(source_path: Path) -> list[bytes]:
    """按播放顺序从源 PPTX 提取每页主视觉图字节流。"""
    images: list[bytes] = []
    with zipfile.ZipFile(source_path, "r") as archive:
        names = set(archive.namelist())
        if "ppt/presentation.xml" not in names or "ppt/_rels/presentation.xml.rels" not in names:
            return []
        pres_root = ET.fromstring(archive.read("ppt/presentation.xml"))
        pres_rels_root = ET.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))
        pres_rels = {
            rel.attrib["Id"]: rel.attrib["Target"]
            for rel in pres_rels_root
            if "Id" in rel.attrib and "Target" in rel.attrib
        }

        slide_parts: list[str] = []
        for sld_id in pres_root.findall("p:sldIdLst/p:sldId", _NS):
            rid = sld_id.attrib.get(_R_ID, "")
            target = pres_rels.get(rid, "")
            if target:
                part = _resolve_zip_part("ppt/presentation.xml", target)
                if part in names:
                    slide_parts.append(part)

        for slide_part in slide_parts:
            rels_part = posixpath.join(
                posixpath.dirname(slide_part),
                "_rels",
                f"{posixpath.basename(slide_part)}.rels",
            )
            if rels_part not in names:
                continue
            slide_rels = {
                rel.attrib["Id"]: rel.attrib["Target"]
                for rel in ET.fromstring(archive.read(rels_part))
                if "Id" in rel.attrib and "Target" in rel.attrib
            }
            slide_root = ET.fromstring(archive.read(slide_part))
            candidates: list[tuple[int, bytes]] = []
            for pic in slide_root.findall(".//p:pic", _NS):
                blip = pic.find(".//a:blip", _NS)
                if blip is None:
                    continue
                embed_rid = blip.attrib.get(_R_EMBED, "")
                img_target = slide_rels.get(embed_rid, "")
                if not img_target:
                    continue
                img_part = _resolve_zip_part(slide_part, img_target)
                if img_part not in names:
                    continue
                area = 0
                ext = pic.find(".//a:xfrm/a:ext", _NS)
                if ext is not None:
                    try:
                        area = int(ext.attrib.get("cx", "0")) * int(ext.attrib.get("cy", "0"))
                    except ValueError:
                        area = 0
                raw_bytes = archive.read(img_part)
                candidates.append((area or len(raw_bytes), raw_bytes))
            if not candidates:
                return []
            candidates.sort(key=lambda item: item[0], reverse=True)
            images.append(candidates[0][1])
    return images


def _extract_pdf_images(source_path: Path) -> list[bytes]:
    """将源 PDF 逐页渲染为高分辨率 PNG 字节流。"""
    import fitz

    images: list[bytes] = []
    matrix = fitz.Matrix(200 / 72, 200 / 72)
    with fitz.open(str(source_path)) as doc:
        for page in doc:
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            images.append(pix.tobytes("png"))
    return images


def _extract_slide_images(source_path: Path) -> list[bytes]:
    suffix = source_path.suffix.lower()
    if suffix == ".pptx":
        return _extract_pptx_images(source_path)
    if suffix == ".pdf":
        return _extract_pdf_images(source_path)
    return []


def _crop_bottom_pct(img_bytes: bytes, pct: float) -> tuple[bytes, int, int]:
    """按比例裁剪底边区域（用于去除生成工具底角水印），返回处理后图像与像素尺寸。"""
    from PIL import Image

    with Image.open(io.BytesIO(img_bytes)) as im:
        w, h = im.size
        if 0.0 < pct <= 15.0:
            cut = int(h * pct / 100.0)
            if 0 < cut < h:
                cropped = im.crop((0, 0, w, h - cut))
                if cropped.mode not in ("RGB", "RGBA"):
                    cropped = cropped.convert("RGBA")
                buf = io.BytesIO()
                cropped.save(buf, format="PNG")
                return buf.getvalue(), w, h - cut
        return img_bytes, w, h


def clear_presentation_slides(prs: Any) -> None:
    """移除母版文件中用于预览展示的样板页，完整保留 SlideMaster 与全部 SlideLayout。"""
    sld_id_lst = prs.slides._sldIdLst
    for sld_id in list(sld_id_lst):
        r_id = sld_id.rId
        prs.part.drop_rel(r_id)
        sld_id_lst.remove(sld_id)


def _find_layout(prs: Any, layout_name: str, fallback_idx: int = 0) -> Any:
    target = (layout_name or "").strip()
    if target:
        for layout in prs.slide_layouts:
            if layout.name == target:
                return layout
        for layout in prs.slide_layouts:
            if layout.name.strip() == target:
                return layout
    idx = min(max(fallback_idx, 0), len(prs.slide_layouts) - 1)
    return prs.slide_layouts[idx]


def _fill_cover_slide(slide: Any, title: str, subtitle: str) -> None:
    """向母版封面原生占位符写入标题与日期，保持与官方封面一致的白色排版风格。"""
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import PP_PLACEHOLDER
    from pptx.util import Pt

    title_text = (title or "").strip() or "演示文稿"
    sub_text = (subtitle or "").strip()
    title_size = Pt(40) if len(title_text) <= 14 else (Pt(32) if len(title_text) <= 24 else Pt(26))

    for ph in slide.placeholders:
        ph_type = ph.placeholder_format.type
        if ph_type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE):
            tf = ph.text_frame
            tf.clear()
            p = tf.paragraphs[0]
            run = p.add_run()
            run.text = title_text
            run.font.size = title_size
            run.font.bold = True
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        elif ph_type == PP_PLACEHOLDER.SUBTITLE or ph.placeholder_format.idx == 1:
            tf = ph.text_frame
            tf.clear()
            if sub_text:
                p = tf.paragraphs[0]
                run = p.add_run()
                run.text = sub_text
                run.font.size = Pt(22)
                run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
        elif ph.has_text_frame:
            ph.text_frame.clear()


def _parse_float(raw: str | None, default: float) -> float:
    try:
        return float(raw) if raw is not None and str(raw).strip() else default
    except ValueError:
        return default


def _convert_pptx_to_pdf(pptx_path: Path, pdf_output: Path) -> bool:
    office = _libreoffice()
    if not office:
        return False
    with tempfile.TemporaryDirectory(prefix="tpl-pdf-", dir=pdf_output.parent) as pending:
        temp = Path(pending)
        try:
            kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if sys.platform == "win32" else {}
            proc = subprocess.run(
                [
                    office,
                    f"-env:UserInstallation={(temp / 'profile').as_uri()}",
                    "--headless",
                    "--convert-to",
                    "pdf:impress_pdf_Export",
                    "--outdir",
                    pending,
                    str(pptx_path),
                ],
                capture_output=True,
                timeout=90,
                check=False,
                **kw,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        rendered = temp / f"{pptx_path.stem}.pdf"
        if proc.returncode != 0 or not is_slide_deck(rendered):
            return False
        rendered.replace(pdf_output)
        return True


def apply_ppt_template(
    *,
    raw_path: Path,
    output_path: Path,
    template_path: Path,
    options: dict[str, str],
    title: str,
    subtitle: str = "",
    target_format: str = "pptx",
) -> Path:
    """将 NotebookLM 生成的逐页视觉稿嵌入企业官方 PPTX 母版并导出目标格式。"""
    from pptx import Presentation
    from pptx.util import Inches

    images = _extract_slide_images(raw_path)
    if not images:
        runlog.log("STUDIO", "PPT", "template_skip_no_images", path=raw_path.name)
        if raw_path != output_path:
            shutil.copy2(raw_path, output_path)
        return output_path

    prs = Presentation(str(template_path))
    clear_presentation_slides(prs)
    cover_layout = (options.get("cover_layout") or "").strip()
    content_layout = (options.get("content_layout") or "").strip()
    ending_layout = (options.get("ending_layout") or "").strip()
    replace_cover = (options.get("replace_cover") or "false").strip().lower() == "true"
    append_ending = (options.get("append_ending") or "false").strip().lower() == "true"
    top_in = max(0.0, _parse_float(options.get("top_in"), 0.84))
    bottom_in = max(0.0, _parse_float(options.get("bottom_in"), 0.28))
    side_margin_in = max(0.0, _parse_float(options.get("side_margin_in"), 0.35))
    crop_bottom_pct = max(0.0, _parse_float(options.get("crop_bottom_pct"), 0.0))

    if cover_layout:
        cover = prs.slides.add_slide(_find_layout(prs, cover_layout, 0))
        _fill_cover_slide(cover, title, subtitle)
        if replace_cover and len(images) > 1:
            images = images[1:]

    slide_w = int(prs.slide_width)
    slide_h = int(prs.slide_height)
    margin_x = int(Inches(side_margin_in))
    margin_top = int(Inches(top_in))
    margin_bottom = int(Inches(bottom_in))
    avail_w = max(slide_w - 2 * margin_x, int(Inches(1.0)))
    avail_h = max(slide_h - margin_top - margin_bottom, int(Inches(1.0)))
    body_layout = _find_layout(prs, content_layout, 0)

    for raw_img in images:
        img_bytes, img_w, img_h = _crop_bottom_pct(raw_img, crop_bottom_pct)
        if img_w <= 0 or img_h <= 0:
            continue
        slide = prs.slides.add_slide(body_layout)
        scale = min(avail_w / img_w, avail_h / img_h)
        draw_w = int(img_w * scale)
        draw_h = int(img_h * scale)
        left = int((slide_w - draw_w) / 2)
        top_pos = int(margin_top + (avail_h - draw_h) / 2)
        slide.shapes.add_picture(io.BytesIO(img_bytes), left, top_pos, width=draw_w, height=draw_h)

    if append_ending and ending_layout:
        prs.slides.add_slide(_find_layout(prs, ending_layout, len(prs.slide_layouts) - 1))

    if target_format.lower() == "pdf":
        tmp_pptx = output_path.with_suffix(".tmp_template.pptx")
        try:
            prs.save(str(tmp_pptx))
            if _convert_pptx_to_pdf(tmp_pptx, output_path):
                return output_path
        finally:
            tmp_pptx.unlink(missing_ok=True)
        runlog.log("STUDIO", "PPT", "template_pdf_fallback", path=raw_path.name)
        if raw_path != output_path:
            shutil.copy2(raw_path, output_path)
        return output_path

    prs.save(str(output_path))
    return output_path
