"""为 PyInstaller 收集必须随包的依赖，并产出供自检对照的构建清单。

用法: build_inputs.py <backend 目录> <manifest 输出路径> <版本> <提交号>
输出: 每行一个 PyInstaller 参数（由 build_dmg.sh 读入数组后传给 PyInstaller）

打包器只沿静态 import 追踪。Mica 有两类它看不见的东西：
- 渠道插件按字符串路径动态加载（mica.channels.registry），所以 mica 要整包收集；
- 第三方库内部大量延迟导入，只给顶层入口会让子模块漏掉，所以这类库也整包收集。
其余依赖逐个登记为隐藏导入，作为分析的起点。
"""

from __future__ import annotations

import importlib.metadata as metadata
import json
import pkgutil
import sys
from pathlib import Path

# 运行时动态加载，或内部大量延迟导入——整包收集。
COLLECT = ("mica", "lark_oapi", "Crypto", "cryptography")
# PyMuPDF 自带的版面分析附属件：Mica 只用打开/取文字/渲染/列图片（cover_extract.py、api/workspace.py），打进去白多几十 MB。
SKIP = {"pymupdf4llm", "pymupdf_layout", "onnxruntime", "numpy", "networkx", "flatbuffers", "protobuf", "psutil"}
# pymupdf4llm 的包目录挂在 pymupdf 发行包名下，要按模块名单独挡掉。
SKIP_MODULES = {"pymupdf4llm"}
BUILD_TOOLS = {"pyinstaller", "pyinstaller_hooks_contrib", "altgraph", "macholib", "setuptools", "pip"}
# 启动器直接 import AppKit / Foundation，静态分析已经覆盖；整包收 pyobjc 反而会拖进没装的框架。
EXPLICIT_ONLY = {"pyobjc_core", "pyobjc_framework_cocoa"}
# 应用在函数体里按子模块路径延迟导入的条目，自检时逐个验证。
LAZY_IMPORTS = (
    "cryptography.hazmat.primitives.ciphers",
    "lark_oapi.api.im.v1",
    "lark_oapi.ws.client",
    "lark_oapi.event.callback.model.p2_card_action_trigger",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "websockets.sync.client",
)
UI_IMPORTS = ("AppKit", "Foundation", "objc")


def top_level_names(dist: metadata.Distribution) -> set[str]:
    names: set[str] = set()
    for item in dist.files or []:
        parts = str(item).split("/")
        head = parts[0]
        if head.startswith(("..", "bin", "__pycache__", "tests")) or head.endswith((".dist-info", ".egg-info")):
            continue
        if head.endswith((".so", ".dylib")):
            names.add(head.split(".")[0])
        elif head.endswith(".py"):
            if len(parts) == 1:
                names.add(head[:-3])
        elif len(parts) > 1:
            names.add(head)
    return {name for name in names if name.isidentifier()}


def license_of(dist: metadata.Distribution) -> str:
    data = dist.metadata
    first_line = next((line.strip() for line in (data.get("License") or "").splitlines() if line.strip()), "")
    classifier = next(
        (line.split("::")[-1].strip() for line in data.get_all("Classifier") or [] if line.startswith("License ::")),
        "",
    )
    text = data.get("License-Expression") or first_line or classifier
    return text if len(text) <= 120 else text[:117] + "..."


def main() -> int:
    backend, manifest_path, version, commit = (Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    sys.path.insert(0, str(backend))
    import mica

    modules = sorted(info.name for info in pkgutil.walk_packages(mica.__path__, "mica."))
    imports: set[str] = set(LAZY_IMPORTS) | set(UI_IMPORTS)
    arguments = [f"--collect-submodules={name}" for name in COLLECT]
    included, skipped = [], []
    for dist in sorted(metadata.distributions(), key=lambda item: (item.metadata["Name"] or "").lower()):
        name = dist.metadata["Name"] or ""
        key = name.lower().replace("-", "_")
        if key in SKIP:
            skipped.append(f"{name} {dist.version}")
            continue
        if key in BUILD_TOOLS or key == "mica":  # 构建工具与项目自身不进组件清单（mica 已整包收集）
            continue
        if key not in EXPLICIT_ONLY:
            for module in sorted(top_level_names(dist) - SKIP_MODULES):
                arguments.append(f"--hidden-import={module}")
                imports.add(module)
        included.append({"name": name, "version": dist.version, "license": license_of(dist)})

    manifest_path.write_text(json.dumps({
        "version": version,
        "commit": commit,
        "mica_modules": modules,
        "imports": sorted(imports),
        "included": included,
        "skipped": skipped,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print("\n".join(arguments))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
