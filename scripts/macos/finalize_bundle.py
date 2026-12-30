"""给 PyInstaller 产出的 Mica.app 补齐 macOS 应用该有的元数据与随包文档。

用法: finalize_bundle.py <Mica.app> <仓库根目录> <版本号> <提交号> <架构> <构建清单>
"""

from __future__ import annotations

import json
import plistlib
import shutil
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

from macholib import mach_o
from macholib.MachO import MachO

FLOOR = (12, 0, 0)  # 低于此版本的 macOS 不声明支持


def binary_floor(app: Path) -> tuple[int, int, int]:
    """包里要求最高的那个二进制的最低系统版本——应用不可能在比它更老的系统上跑。"""
    lowest = (0, 0, 0)
    for path in app.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            binary = MachO(str(path))
        except (ValueError, OSError, struct.error):
            continue  # 非 Mach-O 文件，或空文件
        for header in binary.headers:
            for load, command, _data in header.commands:
                version = None
                if load.cmd == mach_o.LC_BUILD_VERSION:
                    version = command.minos
                elif load.cmd == mach_o.LC_VERSION_MIN_MACOSX:
                    version = command.version
                if version is not None:
                    lowest = max(lowest, (version >> 16, (version >> 8) & 0xFF, version & 0xFF))
    return lowest


def main() -> int:
    app, root, version, commit, arch, manifest = sys.argv[1:7]
    contents = Path(app) / "Contents"
    resources = contents / "Resources"
    if not (contents / "MacOS" / "Mica").is_file():
        sys.exit(f"不是预期的应用包结构：{app}")

    major, minor = max(binary_floor(Path(app)), FLOOR)[:2]
    license_text = (Path(root) / "LICENSE").read_text(encoding="utf-8")
    copyright_line = next((line for line in license_text.splitlines() if "Copyright" in line), "")
    plist_path = contents / "Info.plist"
    info = plistlib.loads(plist_path.read_bytes())
    icon = resources / info.get("CFBundleIconFile", "")
    if not icon.is_file():
        sys.exit(f"应用图标缺失：{icon}")
    info.update({
        "CFBundleName": "Mica",
        "CFBundleDisplayName": "Mica",
        "CFBundleIdentifier": "io.sourceastra.mica",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "CFBundleDevelopmentRegion": "zh_CN",
        "LSMinimumSystemVersion": f"{major}.{minor}",
        "LSUIElement": True,  # 菜单栏应用：不进程序坞
        "LSAppNapIsDisabled": True,  # 后台服务不能被系统打盹限速
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.productivity",
        "NSHumanReadableCopyright": f"{copyright_line} MIT License.",
    })
    plist_path.write_bytes(plistlib.dumps(info, sort_keys=True))

    for name in ("LICENSE", "README.md"):
        if (Path(root) / name).is_file():
            shutil.copy2(Path(root) / name, resources / name)
    (resources / "VERSION.txt").write_text(
        f"Mica {version} for macOS ({arch})\n"
        "Upstream: https://github.com/SourceAstra/mica\n"
        f"Commit: {commit}\n"
        f"Built: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}\n"
        "Built with PyInstaller; ad-hoc signed, not notarized.\n",
        encoding="utf-8",
    )
    bundled = json.loads(Path(manifest).read_text(encoding="utf-8"))["included"]
    notices = [
        "Mica 随附的第三方组件",
        "====================",
        "",
        "Mica 本体按 MIT 许可证发布，见同目录 LICENSE。",
        "下面是打包进本应用并随其分发的第三方 Python 组件（名称 版本 — 许可证），",
        "各组件的完整许可条款以其上游项目为准：",
        "",
        *(f"  {item['name']} {item['version']} — {item['license']}" for item in bundled),
        "",
        "另外：Python (PSF License-2.0)；PyInstaller 引导程序",
        "(GPL-2.0-or-later，附带允许随应用分发的特别例外)。",
        "",
    ]
    (resources / "THIRD-PARTY-NOTICES.txt").write_text("\n".join(notices), encoding="utf-8")
    print(f"  最低系统版本 {major}.{minor}（由包内二进制要求推出）｜图标 {icon.name}｜"
          f"第三方组件 {len(bundled)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
