"""把项目的 SVG 图标渲染成 macOS .icns（图形占画布 80%，符合 Apple 图标网格）。"""
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf

source, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
size, art = 1024, 819  # 画布 1024，图形 819 居中（Apple macOS 图标网格）

page = pymupdf.open(source)[0]
zoom = art / page.rect.width
art = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True)
canvas = pymupdf.Pixmap(pymupdf.csRGB, size, size, bytes(size * size * 4), True)
art.set_origin((size - art.width) // 2, (size - art.height) // 2)
canvas.copy(art, art.irect)

with tempfile.TemporaryDirectory() as tmp:
    master, iconset = Path(tmp) / "icon_1024.png", Path(tmp) / "Mica.iconset"
    canvas.save(master)
    iconset.mkdir()
    for points in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            pixels = points * scale
            name = f"icon_{points}x{points}{'@2x' if scale == 2 else ''}.png"
            subprocess.run(["sips", "-z", str(pixels), str(pixels), str(master), "--out", str(iconset / name)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out_dir / "Mica.icns")], check=True)
