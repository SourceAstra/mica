"""统一文档媒体类型映射与纯 Python PDF/DOCX 文本提取（原倒挂于 api/workspace.py）。"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile

from mica.core.primitives import WorkspaceError

MAX_TEXT_BYTES = 2 * 1024 * 1024

MEDIA_TYPES: dict[str, str] = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".rst": "text/plain",
    ".adoc": "text/plain",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".html": "text/html",
    ".htm": "text/html",
}


def extract_pdf_text(source: bytes, *, max_text_bytes: int = MAX_TEXT_BYTES) -> str:
    """无外部 pdftotext（如 Windows/精简 macOS 环境）时的纯 Python PDF 文本提取兜底。"""
    if not source:
        return ""
    pages: list[str] = []
    try:
        import fitz  # type: ignore[import-not-found]
    except ImportError:
        fitz = None
    if fitz is not None:
        try:
            with fitz.open(stream=source, filetype="pdf") as doc:
                total = 0
                for page in doc:
                    txt = page.get_text("text") or ""
                    pages.append(txt)
                    total += len(txt.encode("utf-8", errors="ignore"))
                    if total > max_text_bytes:
                        return ""
            return "\f".join(pages)
        except Exception:
            return ""
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            reader = mod.PdfReader(io.BytesIO(source))
            total = 0
            for page in reader.pages:
                txt = page.extract_text() or ""
                pages.append(txt)
                total += len(txt.encode("utf-8", errors="ignore"))
                if total > max_text_bytes:
                    return ""
            return "\f".join(pages)
        except Exception:
            continue
    return ""


def extract_docx_text(source: bytes, *, max_text_bytes: int = MAX_TEXT_BYTES) -> str:
    """安全提取 Word .docx 正文（防 XXE 实体注入与超大解压炸弹）。"""
    if not source.startswith(b"PK"):
        raise WorkspaceError("文件内容不是有效的 Word .docx 文档", 422)
    try:
        with zipfile.ZipFile(io.BytesIO(source)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > max_text_bytes or len(archive.infolist()) > 10000:
                raise WorkspaceError("Word 文档正文超过提取上限", 413)
            xml = archive.read(info)
    except WorkspaceError:
        raise
    except (KeyError, OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise WorkspaceError("无法读取 Word .docx 文档", 422) from exc
    if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
        raise WorkspaceError("Word 文档含不支持的 XML 声明", 422)
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise WorkspaceError("Word 文档正文结构无效", 422) from exc
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    size = 0
    for paragraph in root.iter(f"{ns}p"):
        parts: list[str] = []
        for node in paragraph.iter():
            if node.tag == f"{ns}t":
                parts.append(node.text or "")
            elif node.tag == f"{ns}tab":
                parts.append("\t")
            elif node.tag == f"{ns}br":
                parts.append("\n")
        text = "".join(parts)
        if text:
            size += len(text.encode("utf-8", errors="ignore")) + 1
            if size > max_text_bytes:
                raise WorkspaceError("提取的 Word 正文超过 2 MiB", 413)
            paragraphs.append(text)
    return "\n".join(paragraphs)
