"""将 backend/mica 编译为宿主平台原生 Cython 扩展（.pyd / .so），去除明文源码。

用法:
    python build_cython.py --src /path/to/backend --dst /path/to/app/backend [--jobs 4]
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

SKIP_DIRS = frozenset({"__pycache__", ".pytest_cache", "tests", ".venv"})
SKIP_SOURCE_EXTS = frozenset({".py", ".c", ".h", ".pyc", ".pyo", ".exp", ".lib", ".pdb"})
REQUIRED_NATIVE_STEMS = (
    "main",
    "knowledge/taste",
    "knowledge/studio",
    "knowledge/briefing",
    "knowledge/deep_intel",
)


def _is_whitelisted_py(rel_posix: str) -> bool:
    """仅保留包标记文件与顶层入口脚本为明文 .py，确保 import 与 -m mica.__main__ 正常解析。"""
    return Path(rel_posix).name == "__init__.py" or rel_posix == "__main__.py"


def _native_ext() -> str:
    return "pyd" if sys.platform == "win32" else "so"


def _ensure_prereqs() -> None:
    try:
        import Cython  # type: ignore[import-not-found]
        from Cython.Build import cythonize  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SystemExit(
            '错误: 未安装 Cython。请先执行: pip install --upgrade "cython>=3.0.11" setuptools wheel'
        ) from exc
    _ = cythonize

    major = int(str(getattr(Cython, "__version__", "0")).split(".", 1)[0] or 0)
    if major < 3:
        raise SystemExit(
            f"错误: 需要 Cython 3+ 版本，当前版本为 {getattr(Cython, '__version__', 'unknown')}。"
        )

    try:
        import setuptools  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            '错误: 未安装 setuptools。请先执行: pip install --upgrade "cython>=3.0.11" setuptools wheel'
        ) from exc


def _copy_clean_pkg(src_pkg: Path, work_pkg: Path) -> None:
    for root, dirs, files in os.walk(src_pkg):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        rel_root = Path(root).relative_to(src_pkg)
        for fname in files:
            ext = Path(fname).suffix.lower()
            if ext in {".pyc", ".pyo", ".c", ".pyd", ".so"}:
                continue
            src_file = Path(root) / fname
            dst_file = work_pkg / rel_root / fname
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)


def _compile_in_sandbox(work_dir: Path, jobs: int) -> list[str]:
    from Cython.Build import cythonize  # type: ignore[import-not-found]
    from setuptools import Distribution, Extension
    from setuptools.command.build_ext import build_ext

    work_pkg = work_dir / "mica"
    extensions: list[Extension] = []
    compiled_rel_stems: list[str] = []

    for py_file in sorted(work_pkg.rglob("*.py")):
        rel_posix = py_file.relative_to(work_pkg).as_posix()
        if _is_whitelisted_py(rel_posix):
            continue
        rel_no_ext = rel_posix[:-3]
        mod_name = "mica." + rel_no_ext.replace("/", ".")
        extensions.append(Extension(mod_name, [f"mica/{rel_posix}"]))
        compiled_rel_stems.append(rel_no_ext)

    if not extensions:
        raise SystemExit(f"错误: 在 {work_pkg} 中未发现可编译的 Python 模块。")

    old_cwd = Path.cwd()
    try:
        os.chdir(work_dir)
        # docstrings 剥离是 Cython.Compiler.Options 模块选项而非编译指令，
        # 放进 compiler_directives 会在 Cython 3 抛 ValueError: unknown compiler directive
        try:
            from Cython.Compiler import Options as _cy_options

            _cy_options.docstrings = False
        except (ImportError, AttributeError):
            pass
        ext_modules = cythonize(
            extensions,
            nthreads=jobs,
            compiler_directives={
                "language_level": "3",
                "always_allow_keywords": True,
                "binding": True,
                "annotation_typing": False,
                "embedsignature": False,
                "linetrace": False,
            },
        )
        dist = Distribution({"name": "mica-ext", "ext_modules": ext_modules})
        cmd = build_ext(dist)
        cmd.inplace = True
        cmd.parallel = jobs
        cmd.build_temp = str(work_dir / "_build_temp")
        cmd.ensure_finalized()
        cmd.run()
    finally:
        os.chdir(old_cwd)

    return compiled_rel_stems


def _assemble_and_verify(
    src_dir: Path,
    work_pkg: Path,
    dst_dir: Path,
    compiled_rel_stems: list[str],
) -> None:
    native_ext = _native_ext()
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_pkg = dst_dir / "mica"
    dst_pkg.mkdir(parents=True, exist_ok=True)

    pyproject = src_dir / "pyproject.toml"
    if pyproject.is_file():
        shutil.copy2(pyproject, dst_dir / "pyproject.toml")

    for root, dirs, files in os.walk(work_pkg):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        rel_root = Path(root).relative_to(work_pkg)
        for fname in files:
            src_file = Path(root) / fname
            rel_posix = (rel_root / fname).as_posix()
            suffix = src_file.suffix.lower()

            keep = False
            if suffix == ".py":
                keep = _is_whitelisted_py(rel_posix)
            elif suffix == f".{native_ext}":
                keep = True
            elif suffix not in SKIP_SOURCE_EXTS:
                keep = True

            if keep:
                dst_file = dst_pkg / rel_root / fname
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)

    # 确定性产物防呆校验
    c_files = list(dst_pkg.rglob("*.c"))
    assert not c_files, f"校验失败，产物目录残留 C 源码文件: {c_files[:5]}"

    stray_py = [
        p.relative_to(dst_pkg).as_posix()
        for p in dst_pkg.rglob("*.py")
        if not _is_whitelisted_py(p.relative_to(dst_pkg).as_posix())
    ]
    assert not stray_py, f"校验失败，存在未移除的非白名单明文源码: {stray_py[:5]}"

    def _has_native_binary(rel_stem: str) -> bool:
        rel_path = Path(rel_stem)
        parent = dst_pkg / rel_path.parent
        stem = rel_path.name
        return any(parent.glob(f"{stem}.*.{native_ext}")) or (parent / f"{stem}.{native_ext}").is_file()

    for rel_stem in compiled_rel_stems:
        assert not (dst_pkg / f"{rel_stem}.py").exists(), f"校验失败，明文源码未移除: {rel_stem}.py"
        assert _has_native_binary(rel_stem), f"校验失败，缺少编译产物 (*.{native_ext}): {rel_stem}"

    for required in REQUIRED_NATIVE_STEMS:
        assert _has_native_binary(required), f"校验失败，缺少核心模块原生二进制: {required}"

    catalog_dir = dst_pkg / "knowledge" / "catalog.d"
    assert catalog_dir.is_dir() and any(catalog_dir.glob("*.toml")), f"缺少静态资产目录: {catalog_dir}"

    # 提示词与检索式随代码编译分发，不得以明文资产落进产物（catalog.d 是源目录配置，随包分发）。
    stray_toml = [
        p.relative_to(dst_pkg).as_posix()
        for p in dst_pkg.rglob("*.toml")
        if p.parent != catalog_dir
    ]
    assert not stray_toml, f"校验失败，产物含不应分发的明文资产: {stray_toml[:5]}"


def _harden_streams() -> None:
    """Windows 管道/CI 下 stdout 是 cp1252，中文消息会抛 UnicodeEncodeError 让成功的构建以非零退出。

    统一降级为替换符：日志编码问题绝不能改变构建结果。
    """
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")


def main(argv: list[str] | None = None) -> int:
    _harden_streams()
    parser = argparse.ArgumentParser(description="使用 Cython 编译保护 Mica 后端模块")
    parser.add_argument("--src", required=True, help="源 backend 目录（含 pyproject.toml 与 mica/）")
    parser.add_argument("--dst", required=True, help="输出目标 app/backend 目录")
    parser.add_argument("--jobs", type=int, default=(os.cpu_count() or 2), help="并行编译任务数")
    args = parser.parse_args(argv)

    _ensure_prereqs()

    src_dir = Path(args.src).resolve()
    src_pkg = src_dir / "mica"
    if not src_pkg.is_dir():
        raise SystemExit(f"错误: 找不到源码包目录: {src_pkg}")
    dst_dir = Path(args.dst).resolve()
    jobs = max(1, int(args.jobs))

    with tempfile.TemporaryDirectory(prefix="mica-cython-") as tmp:
        work_dir = Path(tmp)
        work_pkg = work_dir / "mica"
        _copy_clean_pkg(src_pkg, work_pkg)
        compiled_stems = _compile_in_sandbox(work_dir, jobs=jobs)
        _assemble_and_verify(src_dir, work_pkg, dst_dir, compiled_stems)
        print(
            f"Cython 编译与产物校验完成：共生成 {len(compiled_stems)} 个 *.{_native_ext()} 原生模块 -> {dst_dir}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
