"""创作台演讲 PPT 的本地成品与预览。"""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from mica.knowledge.workspace import WorkspaceError, WorkspaceStore
from mica.platform_compat import file_lock


PPT_EXTENSIONS = (".ppt", ".pptx", ".pdf")


def is_slide_deck(path: Path) -> bool:
    try:
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            with path.open("rb") as stream:
                if stream.read(5) != b"%PDF-":
                    return False
                size = stream.seek(0, 2)
                stream.seek(max(0, size - 1024))
                return b"%%EOF" in stream.read()
        if suffix == ".ppt":
            with path.open("rb") as stream:
                return stream.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        if suffix == ".pptx":
            with ZipFile(path) as archive:
                return archive.getinfo("ppt/presentation.xml").file_size > 0
    except (BadZipFile, FileNotFoundError, KeyError):
        return False
    return False


def find_slide_decks(workspace: WorkspaceStore, output_id: str) -> list[Path]:
    with workspace.connection() as db:
        workspace._output(db, output_id)
    folder = workspace._figure_dir(output_id, create=False)
    try:
        entries = list(folder.iterdir())
    except FileNotFoundError:
        return []
    candidates = []
    for deck in entries:
        if deck.name.startswith(".") or deck.suffix.lower() not in PPT_EXTENSIONS or deck.is_symlink():
            continue
        try:
            if deck.is_file():
                candidates.append((deck.stat().st_mtime_ns, deck.name, deck))
        except FileNotFoundError:
            continue
    return [deck for _, _, deck in sorted(candidates, reverse=True) if is_slide_deck(deck)]


def _libreoffice() -> str | None:
    hit = shutil.which("soffice") or shutil.which("libreoffice")
    if hit or sys.platform != "win32":
        return hit
    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key, "")
        if base:
            cand = Path(base) / "LibreOffice" / "program" / "soffice.exe"
            if cand.is_file():
                return str(cand)
    return None


def _preview_path(deck: Path) -> Path:
    stat = deck.stat()
    key = hashlib.sha256(f"{deck.name}\0{stat.st_size}\0{stat.st_mtime_ns}".encode()).hexdigest()
    return deck.parent / ".ppt-preview" / f"{key}.pdf"


def can_preview(deck: Path) -> bool:
    return deck.suffix.lower() == ".pdf" or _libreoffice() is not None or _preview_path(deck).is_file()


def preview_slide_deck(deck: Path) -> Path:
    if deck.suffix.lower() == ".pdf":
        return deck
    preview = _preview_path(deck)
    if is_slide_deck(preview):
        return preview
    office = _libreoffice()
    if not office:
        raise WorkspaceError("当前服务暂无法预览演示文稿，请下载原件打开", 503)
    cache = preview.parent
    with file_lock(cache / ".lock"):
        if is_slide_deck(preview):
            return preview
        with tempfile.TemporaryDirectory(prefix="render-", dir=cache) as pending:
            temp = Path(pending)
            try:
                kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if sys.platform == "win32" else {}
                proc = subprocess.run(
                    [office, f"-env:UserInstallation={(temp / 'profile').as_uri()}",
                     "--headless", "--convert-to", "pdf:impress_pdf_Export", "--outdir", pending, str(deck)],
                    capture_output=True, timeout=60, check=False, **kw,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise WorkspaceError("PPT 预览转换失败，请下载原件打开", 502) from exc
            rendered = temp / f"{deck.stem}.pdf"
            if proc.returncode or not is_slide_deck(rendered):
                raise WorkspaceError("PPT 预览转换失败，请下载原件打开", 502)
            rendered.replace(preview)
    return preview
