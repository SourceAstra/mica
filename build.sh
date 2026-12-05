#!/usr/bin/env bash
set -euo pipefail

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
FRONTEND_DIR="$MICA_ROOT/frontend"
FRONTEND_DIST="$FRONTEND_DIR/build"
BACKEND_DIR="$MICA_ROOT/backend"
DIST_DIR="$MICA_ROOT/dist"

# ./build.sh vX.Y.Z [target ...] —— 首参为版本号时先统一升级版本信息（三处副本+脚手架）再构建。
if [[ "${1:-}" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+([-._a-zA-Z0-9]*)$ ]]; then
    "$MICA_ROOT/release_bump.sh" "$1"
    shift
fi

TARGET="all"
SKIP_FRONTEND=false
OFFLINE=false
NATIVE=false
PROTECT=false
if [[ "${MICA_PROTECT:-}" == "1" || "${MICA_PROTECT:-}" == "true" ]]; then
    PROTECT=true
fi
CYTHON_JOBS="${MICA_CYTHON_JOBS:-}"

usage() {
    cat <<'EOF'
用法: ./build.sh [all|linux|win32] [--skip-frontend] [--offline] [--native] [--protect]

参数说明:
  all              生成 linux / win32 两个平台的安装程序（默认）
  linux            仅生成 Linux 安装包 (.deb；Ubuntu/Deepin/UOS 等 deb 系发行版，
                   内嵌 Python 运行时免装免网；数据目录 ~/.local/share/mica/.data 卸载保留)
  win32            仅生成 Windows 安装程序 (Setup.exe，NSIS/LZMA；内嵌 Python 运行时免装免网，
                   需本机 makensis，无则自动跳过安装器；随附发行资产形态的 Setup.zip + sha256)
  --skip-frontend  跳过前端构建，直接复用现有的 frontend/build
  --offline        仅 win32：不构建内嵌运行时（回退目标机 Python 3.12+ 模式）
  --native         若当前环境已安装 PyInstaller，额外构建当前宿主 OS 原生免 Python 应用
                   （PyInstaller 不支持交叉编译：Windows .exe 必须在 Windows 上
                    用 Git Bash 运行 ./build.sh --native 构建）
  --protect        使用 Cython 3+ 将后端核心 .py 编译为宿主平台原生二进制扩展（Windows .pyd /
                   Linux .so）并移除对应 .py 源码；不支持跨 OS 编译（Windows .pyd
                   需在 Windows 本机或 GitHub Actions windows-latest 上构建）；失败时中止构建，
                   绝不静默回退明文；也可通过 MICA_PROTECT=1 开启，MICA_CYTHON_JOBS 指定并行度
  -h, --help       显示本帮助信息

macOS 不再受支持（如需恢复请回退历史版本）。
EOF
}

for arg in "$@"; do
    case "$arg" in
        all|linux|win32) TARGET="$arg" ;;
        --skip-frontend) SKIP_FRONTEND=true ;;
        --offline) OFFLINE=true ;;
        --native) NATIVE=true ;;
        --protect) PROTECT=true ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            printf '未知参数: %s\n' "$arg" >&2
            usage >&2
            exit 1
            ;;
    esac
done

PYTHON_BIN="${MICA_PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
    for cand in python3 python; do
        if command -v "$cand" >/dev/null 2>&1 \
            && "$cand" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1; then
            PYTHON_BIN="$(command -v "$cand")"
            break
        fi
    done
fi
if [[ -z "$PYTHON_BIN" ]]; then
    for cand in python3 python; do
        if command -v "$cand" >/dev/null 2>&1 \
            && "$cand" -c 'import sys' >/dev/null 2>&1; then
            PYTHON_BIN="$(command -v "$cand")"
            break
        fi
    done
fi
if [[ -z "$PYTHON_BIN" ]]; then
    printf '错误: 未找到可用的 python3 / python（建议使用 Python 3.12+）。\n' >&2
    exit 1
fi

# pip 预装走独立引导 venv：宿主环境里的 semgrep / notebooklm-py 等包会被 pip 的
# 装后冲突扫描误判成「target 新包破坏了宿主依赖」（--ignore-installed 也压不住，
# 该扫描按解释器 sys.path 找已装发行版）。干净解释器下 pip 只校验 target 自身，
# 日志不再刷 ERROR；venv 缓存在 dist/.cache 复用。
ensure_build_pip() {
    local venv_dir="$DIST_DIR/.cache/pip-bootstrap-venv"
    if [[ ! -x "$venv_dir/bin/python" && ! -x "$venv_dir/Scripts/python.exe" ]]; then
        mkdir -p "$venv_dir"
        if ! "$PYTHON_BIN" -m venv "$venv_dir"; then
            printf '  [提示] 引导 venv 创建失败，回退宿主 Python（日志可能刷依赖冲突误报）。\n' >&2
            PIP_BIN="$PYTHON_BIN"
            return
        fi
        "$venv_dir/bin/python" -m pip install --quiet --upgrade pip >/dev/null 2>&1 \
            || "$venv_dir/Scripts/python.exe" -m pip install --quiet --upgrade pip >/dev/null 2>&1 || true
    fi
    if [[ -x "$venv_dir/bin/python" ]]; then
        PIP_BIN="$venv_dir/bin/python"
    elif [[ -x "$venv_dir/Scripts/python.exe" ]]; then
        PIP_BIN="$venv_dir/Scripts/python.exe"
    else
        PIP_BIN="$PYTHON_BIN"
    fi
}

VERSION="$("$PYTHON_BIN" - "$BACKEND_DIR/mica/__init__.py" <<'PY'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text("utf-8")
m = re.search(r"""__version__\s*=\s*["\x27]([^"\x27]+)["\x27]""", text)
print(m.group(1) if m else "0.1.2")
PY
)"

build_frontend() {
    if [[ "$SKIP_FRONTEND" == true ]]; then
        if [[ ! -s "$FRONTEND_DIST/index.html" ]]; then
            printf '错误: 指定了 --skip-frontend，但找不到 %s\n' "$FRONTEND_DIST/index.html" >&2
            exit 1
        fi
        printf '==> 跳过前端构建，复用 %s\n' "$FRONTEND_DIST"
        return
    fi
    if ! command -v npm >/dev/null 2>&1; then
        printf '错误: 构建前端需要 npm（Node.js 20+），或使用 --skip-frontend 复用已有产物。\n' >&2
        exit 1
    fi
    printf '==> 构建前端静态资源...\n'
    (
        cd "$FRONTEND_DIR"
        if [[ ! -d node_modules ]]; then
            npm ci
        fi
        npm run build
    )
    if [[ ! -s "$FRONTEND_DIST/index.html" ]]; then
        printf '错误: 前端构建未生成 %s\n' "$FRONTEND_DIST/index.html" >&2
        exit 1
    fi
}

detect_host_os() {
    local raw
    raw="$(uname -s | tr '[:upper:]' '[:lower:]')"
    case "$raw" in
        mingw*|msys*|cygwin*) printf 'win32\n' ;;
        darwin*) printf 'macos\n' ;;
        linux*) printf 'linux\n' ;;
        *) printf '%s\n' "$raw" ;;
    esac
}

to_native_path() {
    local p="$1"
    if command -v cygpath >/dev/null 2>&1; then
        cygpath -w "$p"
    else
        printf '%s\n' "$p"
    fi
}

check_cython_prereqs() {
    local host_os
    host_os="$(detect_host_os)"

    if [[ "$TARGET" == "all" ]]; then
        cat >&2 <<EOF
错误: --protect（Cython 原生扩展编译）不支持一次性跨 OS 构建 all。
当前宿主平台为: ${host_os}
请显式指定当前宿主平台目标，例如:
  ./build.sh ${host_os} --protect
如需构建受保护的 Windows (.pyd) 安装包，请使用 GitHub Actions (.github/workflows/build-win32.yml)
或在 Windows Git Bash 下运行 ./build.sh win32 --protect。
EOF
        exit 1
    fi

    if [[ "$TARGET" != "$host_os" ]]; then
        cat >&2 <<EOF
错误: --protect（Cython 原生扩展编译）生成的二进制与操作系统及 ABI 严格绑定，不支持交叉编译。
当前宿主平台为 ${host_os}，无法构建受保护的 ${TARGET} 安装包。
解决方式:
  - 构建 Windows (.pyd) 保护包：触发 GitHub Actions 工作流 (.github/workflows/build-win32.yml)，
    或在 Windows 机器安装 Visual C++ Build Tools 后用 Git Bash 执行 ./build.sh win32 --protect；
  - 构建当前宿主平台 (${host_os}) 保护包：执行 ./build.sh ${host_os} --protect。
EOF
        exit 1
    fi

    if [[ "$TARGET" == "win32" ]]; then
        local expected_mm="${PY_EMBED_VERSION%.*}"
        if ! "$PYTHON_BIN" - "$expected_mm" <<'PY'
import sys
expected = sys.argv[1]
actual = f"{sys.version_info.major}.{sys.version_info.minor}"
if actual != expected:
    sys.stderr.write(
        f"错误: Cython 编译出的 .pyd 扩展与 Python 主次版本严格绑定；win32 内嵌运行时为 {expected}，"
        f"当前构建机 Python 为 {actual}，请切换至 Python {expected} 后再执行 --protect。\n"
    )
    sys.exit(1)
PY
        then
            exit 1
        fi
    fi

    if ! "$PYTHON_BIN" - <<'PY'
import sys
try:
    import Cython
except ImportError:
    sys.stderr.write('错误: 未安装 Cython。请先执行: pip install --upgrade "cython>=3.0.11" setuptools wheel\n')
    sys.exit(1)
major = int(str(getattr(Cython, "__version__", "0")).split(".", 1)[0] or 0)
if major < 3:
    sys.stderr.write(f"错误: 需要 Cython 3+ 版本，当前为 {getattr(Cython, '__version__', 'unknown')}。\n")
    sys.exit(1)
try:
    import setuptools  # noqa: F401
except ImportError:
    sys.stderr.write('错误: 未安装 setuptools。请先执行: pip install --upgrade "cython>=3.0.11" setuptools wheel\n')
    sys.exit(1)
PY
    then
        exit 1
    fi
}

protect_backend_cython() {
    local dest_backend="$1"
    local -a cmd=("$PYTHON_BIN" "$BACKEND_DIR/build_cython.py" --src "$BACKEND_DIR" --dst "$dest_backend")
    if [[ -n "$CYTHON_JOBS" ]]; then
        cmd+=(--jobs "$CYTHON_JOBS")
    fi
    # CI 编译缓存：backend 源码未变时复用预编译产物（MICA_BACKEND_PREBUILT 由工作流的
    # actions/cache 按 backend/*.py 内容哈希注入），本次结果回写 MICA_BACKEND_CACHE_OUT 供下次复用。
    if [[ -n "${MICA_BACKEND_PREBUILT:-}" && -d "$MICA_BACKEND_PREBUILT" ]]; then
        cmd+=(--prebuilt "$MICA_BACKEND_PREBUILT")
    fi
    if [[ -n "${MICA_BACKEND_CACHE_OUT:-}" ]]; then
        mkdir -p "$MICA_BACKEND_CACHE_OUT"
        cmd+=(--cache-out "$MICA_BACKEND_CACHE_OUT")
    fi
    printf '  -> 使用 Cython 编译保护后端核心模块（宿主=%s）...\n' "$(detect_host_os)"
    if ! "${cmd[@]}"; then
        cat >&2 <<'EOF'
错误: Cython 编译保护失败，已中止构建（拒绝静默回退明文源码）。
排查建议:
  1. Windows 下确认已安装 Microsoft C++ Build Tools (MSVC) 与 Python 3.12；
  2. Linux 下确认已安装 gcc / python3-dev；
  3. 确认已安装依赖: pip install --upgrade "cython>=3.0.11" setuptools wheel。
EOF
        exit 1
    fi
}

copy_app_payload() {
    local dest="$1"
    local platform_key="${2:-}"
    mkdir -p "$dest/app/backend" "$dest/app/frontend"
    if [[ "$PROTECT" == true ]]; then
        protect_backend_cython "$dest/app/backend"
    else
        printf '  [提示] 未启用 --protect，当前打包包含明文 Python 源码（仅适合开发调试；正式发版请加 --protect）。\n'
        "$PYTHON_BIN" - "$BACKEND_DIR" "$dest/app/backend" <<'PY'
import shutil, sys
from pathlib import Path

src = Path(sys.argv[1])
dst = Path(sys.argv[2])
ignore = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".pytest_cache", "*.egg-info", "tests", ".venv"
)
shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)
PY
    fi
    cp -R "$FRONTEND_DIST" "$dest/app/frontend/build"
    [[ -f "$MICA_ROOT/LICENSE" ]] && cp "$MICA_ROOT/LICENSE" "$dest/LICENSE"
    [[ -f "$MICA_ROOT/README.md" ]] && cp "$MICA_ROOT/README.md" "$dest/README.md"
}

download_wheels() {
    local platform_key="$1"
    local wheel_dir="$2"
    if [[ "$OFFLINE" == true ]]; then
        return
    fi
    if ! "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
        printf '  [提示] 当前 Python 无 pip 模块，跳过预下载 %s wheels（安装脚本将在线安装）。\n' "$platform_key"
        return
    fi
    mkdir -p "$wheel_dir"
    local -a pkgs=("starlette" "uvicorn" "python-multipart" "httpx" "beautifulsoup4[html5lib]" "soupsieve" "lark-oapi")
    local -a plat_args=()
    case "$platform_key" in
        win32)
            pkgs+=("tzdata" "PyMuPDF<2")
            plat_args=(--platform win_amd64 --python-version 3.12 --only-binary=:all:)
            ;;
    esac
    printf '  -> 尝试预下载 %s wheels（失败将自动降级为目标机在线安装）...\n' "$platform_key"
    if ! "$PYTHON_BIN" -m pip download --quiet --dest "$wheel_dir" --find-links "$wheel_dir" "${plat_args[@]}" "${pkgs[@]}" 2>/dev/null; then
        rm -rf "$wheel_dir"
        printf '  [提示] %s 预下载未完全成功，已转为安装时联网获取依赖。\n' "$platform_key"
    fi
}

# Windows cmd 按系统 OEM 代码页（简体中文系统为 GBK/cp936）解码批处理文件，
# UTF-8 中文必然乱码：bat/说明文件统一转 CRLF 后按 GBK 落盘。
to_windows_text() {
    local file="$1"
    "$PYTHON_BIN" - "$file" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text("utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
p.write_bytes(text.encode("gbk"))
PY
}

PY_EMBED_VERSION="3.12.10"

# 内嵌 Windows Python 运行时：下载 embeddable 包并预装全部依赖，
# 让 win32 包免装系统 Python、安装与运行全程免联网。
# Windows NSIS 安装器（makensis 在 Linux 上即可交叉编译，无需 Windows 机器）：
# 向导式安装到 %LOCALAPPDATA%\Mica（免 UAC）、开始菜单/桌面快捷方式、卸载器保留 .data。
# 与 zip 便携版并存；无签名证书，SmartScreen 会提示「仍要运行」，与 HopMio 等未签名安装器一致。
build_win_installer() {
    local stage_root="$1" pkg_name="$2"
    local makensis_bin=""
    if command -v makensis >/dev/null 2>&1; then
        makensis_bin="$(command -v makensis)"
    elif [[ -x "/c/Program Files (x86)/NSIS/makensis.exe" ]]; then
        makensis_bin="/c/Program Files (x86)/NSIS/makensis.exe"
    elif [[ -x "/c/Program Files/NSIS/makensis.exe" ]]; then
        makensis_bin="/c/Program Files/NSIS/makensis.exe"
    else
        printf '  [提示] 未安装 makensis（apt install nsis 或 Windows NSIS），跳过 Setup.exe，仅产出 zip 便携版。\n'
        return 0
    fi
    local out_exe="$DIST_DIR/Mica-Setup-${VERSION}-x64.exe"
    local nsi="$stage_root/mica-setup.nsi"
    local icon="$MICA_ROOT/docs/assets/mica.ico"
    local nsi_icon nsi_out_exe nsi_pkg_dir nsi_stage_dir nsi_path nsi_stop_script
    nsi_icon="$(to_native_path "$icon")"
    nsi_out_exe="$(to_native_path "$out_exe")"
    nsi_pkg_dir="$(to_native_path "$stage_root/$pkg_name")"
    nsi_stage_dir="$(to_native_path "$stage_root")"
    nsi_path="$(to_native_path "$nsi")"
    nsi_stop_script="$(to_native_path "$stage_root/$pkg_name/Stop-Mica.ps1")"
    cat >"$nsi" <<NSI
Unicode true
!include "MUI2.nsh"

; 图标必须用 MUI_ICON/MUI_UNICON 定义：裸 Icon 指令会在 MUI_LANGUAGE 插入时
; 被 MUI2 的默认图标（MUI_ICON 未定义时回退 modern-install.ico）覆盖。
!define MUI_ICON "$nsi_icon"
!define MUI_UNICON "$nsi_icon"
Name "Mica"
OutFile "$nsi_out_exe"
InstallDir "\$LOCALAPPDATA\\Mica"
InstallDirRegKey HKCU "Software\\Mica" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
ManifestDPIAware true
SpaceTexts none
ShowInstDetails nevershow
ShowUninstDetails nevershow
AllowSkipFiles off

Var MicaLauncher
Var MicaLaunchArgs
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchMica
!define MUI_FINISHPAGE_RUN_TEXT "安装完成后立即启动 Mica"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

!macro MicaStatus text
  SetDetailsPrint textonly
  DetailPrint "\${text}"
  SetDetailsPrint none
!macroend

!macro StopMica
  IfFileExists "\$INSTDIR\\runtime\\*.*" stop_mica
  IfFileExists "\$INSTDIR\\.venv\\*.*" stop_mica mica_stopped
stop_mica:
  InitPluginsDir
  File /oname=\$PLUGINSDIR\\Stop-Mica.ps1 "$nsi_stop_script"
  nsExec::Exec /TIMEOUT=30000 '"\$SYSDIR\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "\$PLUGINSDIR\\Stop-Mica.ps1" -InstallDir "\$INSTDIR"'
  Pop \$0
  StrCmp \$0 "0" mica_stopped
  MessageBox MB_OK|MB_ICONSTOP "无法停止此安装目录中的 Mica 后台服务。请关闭 Mica 后重新运行本程序。" /SD IDOK
  SetErrorLevel 1
  Abort
mica_stopped:
!macroend

!macro RemoveMicaDirectory name on_error
  IfFileExists "\$INSTDIR\\\${name}\\*.*" 0 +3
  RMDir /r "\$INSTDIR\\\${name}"
  IfErrors \${on_error}
!macroend

Function .onInit
  ReadRegStr \$R0 HKCU "Software\\Mica" "InstallDir"
  StrCmp \$R0 "" +2 0
    StrCpy \$INSTDIR \$R0
FunctionEnd

Function LaunchMica
  ExecShell "open" "\$SMPROGRAMS\\Mica\\Mica.lnk"
FunctionEnd

Section "Mica"
  !insertmacro MicaStatus "正在准备安装…"
  !insertmacro StopMica
  IfFileExists "\$INSTDIR\\app" 0 install_payload
  IfFileExists "\$INSTDIR\\app\\backend\\mica\\__init__.py" replace_old_app
  ReadRegStr \$0 HKCU "Software\\Mica" "InstallDir"
  StrCmp \$0 "\$INSTDIR" replace_old_app
  MessageBox MB_OK|MB_ICONSTOP "所选位置已有无法识别的 app 目录。请选择其他安装位置。" /SD IDOK
  SetErrorLevel 1
  Abort
replace_old_app:
  ; 整个替换程序目录，避免旧 .pyd 覆盖同名新 .py 的导入。
  ClearErrors
  !insertmacro RemoveMicaDirectory "app" install_cleanup_failed
  IfFileExists "\$INSTDIR\\app" install_cleanup_failed install_payload
install_cleanup_failed:
  MessageBox MB_OK|MB_ICONSTOP "无法移除旧版 Mica 程序文件。请关闭占用文件的程序后重试。" /SD IDOK
  SetErrorLevel 1
  Abort
install_payload:
  !insertmacro MicaStatus "正在安装 Mica…"
  SetOutPath "\$INSTDIR"
  ; .data 与 app 同级，安装包只写入程序文件。
  !cd "$nsi_pkg_dir"
  File /r *
  !cd "$nsi_stage_dir"
  !insertmacro MicaStatus "正在创建快捷方式…"
  WriteRegStr HKCU "Software\\Mica" "InstallDir" "\$INSTDIR"
  WriteUninstaller "\$INSTDIR\\Uninstall Mica.exe"
  SetOutPath "\$INSTDIR"
  StrCpy \$MicaLaunchArgs "-m mica.__main__ --port 8961 --open --data-dir .data --frontend-dir app\\frontend\\build"
  IfFileExists "\$INSTDIR\\runtime\\python\\Mica.exe" use_mica_exe use_mica_batch
use_mica_exe:
  StrCpy \$MicaLauncher "\$INSTDIR\\runtime\\python\\Mica.exe"
  Goto register_mica
use_mica_batch:
  StrCpy \$MicaLauncher "\$INSTDIR\\Mica.bat"
  StrCpy \$MicaLaunchArgs ""
register_mica:
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "DisplayName" "Mica"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "Publisher" "Mica"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "InstallLocation" "\$INSTDIR"
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "DisplayIcon" "$\"\$INSTDIR\\mica.ico$\""
  WriteRegStr HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "UninstallString" "$\"\$INSTDIR\\Uninstall Mica.exe$\""
  WriteRegDWORD HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "NoModify" 1
  WriteRegDWORD HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica" "NoRepair" 1
  CreateDirectory "\$SMPROGRAMS\\Mica"
  CreateShortCut "\$SMPROGRAMS\\Mica\\Mica.lnk" "\$MicaLauncher" "\$MicaLaunchArgs" "\$INSTDIR\\mica.ico"
  CreateShortCut "\$SMPROGRAMS\\Mica\\卸载 Mica.lnk" "\$INSTDIR\\Uninstall Mica.exe" "" "\$INSTDIR\\mica.ico"
  CreateShortCut "\$DESKTOP\\Mica.lnk" "\$MicaLauncher" "\$MicaLaunchArgs" "\$INSTDIR\\mica.ico"
SectionEnd

Section "Uninstall"
  !insertmacro MicaStatus "正在关闭 Mica…"
  !insertmacro StopMica
  !insertmacro MicaStatus "正在移除程序文件…"
  SetOutPath "\$TEMP"
  ClearErrors
  ; 仅移除程序目录和随包文件，.data 和运行日志留在原处。
  !insertmacro RemoveMicaDirectory "runtime" uninstall_failed
  !insertmacro RemoveMicaDirectory ".venv" uninstall_failed
  !insertmacro RemoveMicaDirectory "app" uninstall_failed
  !insertmacro RemoveMicaDirectory "wheels" uninstall_failed
  Delete "\$INSTDIR\\Mica.bat"
  Delete "\$INSTDIR\\Stop-Mica.bat"
  Delete "\$INSTDIR\\Stop-Mica.ps1"
  Delete "\$INSTDIR\\Uninstall-Mica.bat"
  Delete "\$INSTDIR\\install.bat"
  Delete "\$INSTDIR\\mica.ico"
  Delete "\$INSTDIR\\说明.txt"
  Delete "\$INSTDIR\\LICENSE"
  Delete "\$INSTDIR\\README.md"
  IfErrors uninstall_failed
  ReadRegStr \$0 HKCU "Software\\Mica" "InstallDir"
  StrCmp \$0 "\$INSTDIR" 0 remove_uninstaller
  Delete "\$DESKTOP\\Mica.lnk"
  Delete "\$SMPROGRAMS\\Mica\\Mica.lnk"
  Delete "\$SMPROGRAMS\\Mica\\卸载 Mica.lnk"
  IfErrors uninstall_failed
  RMDir "\$SMPROGRAMS\\Mica"
  ClearErrors
  DeleteRegValue HKCU "Software\\Mica" "InstallDir"
  IfErrors uninstall_failed
  DeleteRegKey HKCU "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Mica"
remove_uninstaller:
  ClearErrors
  Delete "\$INSTDIR\\Uninstall Mica.exe"
  IfErrors uninstall_failed
  RMDir "\$INSTDIR"
  ClearErrors
  Goto uninstall_done
uninstall_failed:
  MessageBox MB_OK|MB_ICONSTOP "部分 Mica 程序文件无法移除。请关闭占用文件的程序后重试。用户数据仍在原位置。" /SD IDOK
  SetErrorLevel 1
  Abort
uninstall_done:
SectionEnd
NSI
    # nsi 统一转 UTF-16LE + BOM + CRLF：NSIS 的规范 Unicode 输入。UTF-8 无 BOM 在
    # Windows makensis（按 ANSI/GBK 读）下中文必乱码——勾选框文案曾因此出乱码。
    "$PYTHON_BIN" - "$nsi_path" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
text = p.read_text("utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
p.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
PY
    printf '  -> 生成 Windows 安装器（NSIS/LZMA，约 1-3 分钟）...\n'
    if "$makensis_bin" "$nsi_path" >"$stage_root/makensis.log" 2>&1; then
        printf '  -> 已生成 %s\n' "$out_exe"
        sha256sum "$out_exe" >"$out_exe.sha256"   # 发行校验和（同 HopMio release 惯例）
        printf '  -> SHA256 已写入 %s.sha256\n' "$(basename "$out_exe")"
    else
        printf '  [警告] makensis 失败，仅产出 zip 便携版；日志：\n' >&2
        tail -20 "$stage_root/makensis.log" >&2
        return 0
    fi
}

prepare_win_runtime() {
    local stage="$1"
    local runtime_root="$stage/runtime/python"
    local cache_dir="$DIST_DIR/.cache"
    mkdir -p "$cache_dir"
    local zip_cache="$cache_dir/python-$PY_EMBED_VERSION-embed-amd64.zip"
    if [[ ! -s "$zip_cache" ]] || ! "$PYTHON_BIN" - "$zip_cache" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
assert "python.exe" in z.namelist()
PY
    then
        # 代理网络偶发返回损坏/截断内容：校验失败就重下，最多 3 次
        local attempt
        for attempt in 1 2 3; do
            printf '  -> 下载 Windows 内嵌 Python %s（第 %d 次）...\n' "$PY_EMBED_VERSION" "$attempt"
            # 代理慢（~34KB/s）且易断：断点续传 + 单次 900s + curl 自身重试
            if curl -fsSL --retry 3 --retry-all-errors --retry-delay 3 -C - -m 900 -o "$zip_cache" \
                "https://www.python.org/ftp/python/$PY_EMBED_VERSION/python-$PY_EMBED_VERSION-embed-amd64.zip" \
                && "$PYTHON_BIN" - "$zip_cache" <<'PY'
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1])
assert "python.exe" in z.namelist()
PY
            then
                break
            fi
            # 断点续传对"内容损坏的完整文件"无效：整体删掉重来
            rm -f "$zip_cache"
            sleep 3
        done
    fi
    if [[ ! -s "$zip_cache" ]]; then
        printf '  [提示] 内嵌 Python 下载失败，本包回退为「目标机需 Python 3.12+」模式。\n'
        return 1
    fi
    rm -rf "$stage/runtime"
    mkdir -p "$runtime_root"
    if ! "$PYTHON_BIN" - "$zip_cache" "$runtime_root" <<'PY'
import sys, traceback, zipfile
try:
    zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
except Exception:
    traceback.print_exc()
    sys.exit(1)
PY
    then
        rm -f "$zip_cache"
        rm -rf "$stage/runtime"
        printf '  [提示] 内嵌 Python 解压失败，回退为「目标机需 Python 3.12+」模式。\n'
        return 1
    fi
    if [[ ! -f "$runtime_root/python.exe" ]]; then
        ls -la "$runtime_root" 2>/dev/null | head -5 >&2
        rm -rf "$stage/runtime"
        printf '  [提示] 内嵌 Python 解压失败（缺 python.exe），回退为「目标机需 Python 3.12+」模式。\n'
        return 1
    fi
    # ._pth 生效时 PYTHONPATH 被忽略，直接登记包内后端和依赖的相对路径。
    # 注意 embed 包内文件为 CRLF 行尾，sed 的 $ 锚点会失配，改用字节级替换。
    "$PYTHON_BIN" - "$runtime_root/python312._pth" <<'PY'
import sys
path = sys.argv[1]
data = open(path, "rb").read()
patched = data.replace(b"#import site", b"import site")
for entry in (b"../../app/backend", b"Lib/site-packages"):
    if entry not in patched.splitlines():
        patched = patched.rstrip(b"\r\n") + b"\r\n" + entry + b"\r\n"
open(path, "wb").write(patched)
PY
    printf '  -> 预装依赖到内嵌运行时（win_amd64 wheels，约 30MB）...\n'
    ensure_build_pip
    local ok=false
    for attempt in 1 2 3; do
        if "$PIP_BIN" -m pip install --no-compile --target "$runtime_root/Lib/site-packages" \
            --timeout 60 --retries 5 \
            --platform win_amd64 --python-version 3.12 --only-binary=:all: \
            starlette uvicorn python-multipart httpx tzdata "beautifulsoup4[html5lib]" soupsieve lark-oapi "PyMuPDF<2"; then
            ok=true
            break
        fi
        printf '  [提示] 依赖预装第 %d 次失败，重试...\n' "$attempt"
        sleep 3
    done
    # 瘦身：清掉 wheels 自带的 tests/__pycache__ 与 PyMuPDF 的 C 头文件目录（运行时不需要）。
    find "$runtime_root/Lib/site-packages" -type d \( -name "__pycache__" -o -name "tests" \) -prune -exec rm -rf {} + 2>/dev/null || true
    rm -rf "$runtime_root/Lib/site-packages/pymupdf/mupdf-devel" "$runtime_root/Lib/site-packages/fitz/mupdf-devel" 2>/dev/null || true
    if [[ "$ok" != true ]]; then
        rm -rf "$stage/runtime"
        printf '  [提示] 依赖预装失败，本包回退为「目标机需 Python 3.12+」模式。\n'
        return 1
    fi
    printf '  -> 内嵌运行时就绪：目标机免装 Python、安装免联网。\n'
}

write_win32_scripts() {
    local stage="$1"
    cp "$MICA_ROOT/scripts/windows/Stop-Mica.ps1" "$stage/Stop-Mica.ps1"
    cat >"$stage/install.bat" <<'BAT'
@echo off
setlocal EnableExtensions EnableDelayedExpansion

set "SRC_DIR=%~dp0"
if "%SRC_DIR:~-1%"=="\" set "SRC_DIR=%SRC_DIR:~0,-1%"
set "INSTALL_DIR=%~1"
if "%INSTALL_DIR%"=="" set "INSTALL_DIR=%LOCALAPPDATA%\Mica"

echo ==================================================
echo   Mica 个人 AI 智库 - Windows 安装程序
echo ==================================================
echo 安装目录: "%INSTALL_DIR%"

if not exist "%INSTALL_DIR%\runtime" if not exist "%INSTALL_DIR%\.venv" goto prepare_install
echo 正在关闭 Mica 后台服务...
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%SRC_DIR%\Stop-Mica.ps1" -InstallDir "%INSTALL_DIR%" || goto install_failed

:prepare_install
if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%"
if not exist "%INSTALL_DIR%\.data" mkdir "%INSTALL_DIR%\.data"
if not exist "%INSTALL_DIR%\logs" mkdir "%INSTALL_DIR%\logs"
copy /Y "%SRC_DIR%\Stop-Mica.ps1" "%INSTALL_DIR%\Stop-Mica.ps1" >nul || goto install_failed

if not exist "%SRC_DIR%\runtime\python\python.exe" goto legacy_install

echo [1/3] 复制应用程序文件（保留已有 .data）...
if exist "%INSTALL_DIR%\app" (rmdir /s /q "%INSTALL_DIR%\app" || goto install_failed)
xcopy "%SRC_DIR%\app" "%INSTALL_DIR%\app\" /E /I /Y /Q >nul || goto install_failed
if exist "%SRC_DIR%\LICENSE" copy /Y "%SRC_DIR%\LICENSE" "%INSTALL_DIR%\LICENSE" >nul
if exist "%SRC_DIR%\README.md" copy /Y "%SRC_DIR%\README.md" "%INSTALL_DIR%\README.md" >nul
copy /Y "%SRC_DIR%\Mica.bat" "%INSTALL_DIR%\Mica.bat" >nul
copy /Y "%SRC_DIR%\Stop-Mica.bat" "%INSTALL_DIR%\Stop-Mica.bat" >nul
copy /Y "%SRC_DIR%\Uninstall-Mica.bat" "%INSTALL_DIR%\Uninstall-Mica.bat" >nul

echo [2/3] 复制内置 Python 运行时（目标机无需安装 Python）...
if exist "%INSTALL_DIR%\runtime" (rmdir /s /q "%INSTALL_DIR%\runtime" || goto install_failed)
xcopy "%SRC_DIR%\runtime" "%INSTALL_DIR%\runtime\" /E /I /Y /Q >nul || goto install_failed

echo [3/3] 创建桌面与开始菜单快捷方式...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = New-Object -ComObject WScript.Shell; " ^
  "$lnk1 = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Mica.lnk'; " ^
  "$sc1 = $s.CreateShortcut($lnk1); $sc1.TargetPath = '%INSTALL_DIR%\Mica.bat'; $sc1.WorkingDirectory = '%INSTALL_DIR%'; $sc1.Save(); " ^
  "$sm = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Mica'; " ^
  "New-Item -ItemType Directory -Force -Path $sm | Out-Null; " ^
  "$sc2 = $s.CreateShortcut((Join-Path $sm 'Mica.lnk')); $sc2.TargetPath = '%INSTALL_DIR%\Mica.bat'; $sc2.WorkingDirectory = '%INSTALL_DIR%'; $sc2.Save();"

echo.
echo 安装完成！可双击桌面「Mica」快捷方式启动，或直接运行：
goto finish

:legacy_install
echo [提示] 本包未内置 Python 运行时，将使用系统 Python（需 3.12+，安装过程需联网）。

set "PY_CMD="
where py >nul 2>nul
if not errorlevel 1 (
    py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
    if not errorlevel 1 set "PY_CMD=py -3.12"
)
if "%PY_CMD%"=="" (
    where python >nul 2>nul
    if not errorlevel 1 (
        python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>nul
        if not errorlevel 1 set "PY_CMD=python"
    )
)
if "%PY_CMD%"=="" (
    echo [错误] 未检测到 Python 3.12 及以上版本。请先从 https://www.python.org/downloads/ 安装 Python 3.12+ 并勾选 Add to PATH。
    pause
    exit /b 1
)

echo [1/4] 复制应用程序文件（保留已有 .data）...
if exist "%INSTALL_DIR%\app" (rmdir /s /q "%INSTALL_DIR%\app" || goto install_failed)
xcopy "%SRC_DIR%\app" "%INSTALL_DIR%\app\" /E /I /Y /Q >nul || goto install_failed
if exist "%SRC_DIR%\LICENSE" copy /Y "%SRC_DIR%\LICENSE" "%INSTALL_DIR%\LICENSE" >nul
if exist "%SRC_DIR%\README.md" copy /Y "%SRC_DIR%\README.md" "%INSTALL_DIR%\README.md" >nul
copy /Y "%SRC_DIR%\Mica.bat" "%INSTALL_DIR%\Mica.bat" >nul
copy /Y "%SRC_DIR%\Stop-Mica.bat" "%INSTALL_DIR%\Stop-Mica.bat" >nul
copy /Y "%SRC_DIR%\Uninstall-Mica.bat" "%INSTALL_DIR%\Uninstall-Mica.bat" >nul

echo [2/4] 准备 Python 独立虚拟环境...
if not exist "%INSTALL_DIR%\.venv\Scripts\python.exe" (
    %PY_CMD% -m venv "%INSTALL_DIR%\.venv"
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
)

set "VENV_PY=%INSTALL_DIR%\.venv\Scripts\python.exe"
echo [3/4] 安装后端运行依赖...
"%VENV_PY%" -m pip install --upgrade pip >nul 2>nul
if exist "%SRC_DIR%\wheels" (
    "%VENV_PY%" -m pip install --no-index --find-links "%SRC_DIR%\wheels" "%INSTALL_DIR%\app\backend"
    if errorlevel 1 (
        echo [提示] 离线 wheel 不完整，回退在线安装...
        "%VENV_PY%" -m pip install "%INSTALL_DIR%\app\backend"
    )
) else (
    "%VENV_PY%" -m pip install "%INSTALL_DIR%\app\backend"
)
if errorlevel 1 (
    echo [错误] 后端依赖安装失败，请检查网络连接或 Python 环境。
    pause
    exit /b 1
)

echo [4/4] 创建桌面与开始菜单快捷方式...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = New-Object -ComObject WScript.Shell; " ^
  "$lnk1 = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Mica.lnk'; " ^
  "$sc1 = $s.CreateShortcut($lnk1); $sc1.TargetPath = '%INSTALL_DIR%\Mica.bat'; $sc1.WorkingDirectory = '%INSTALL_DIR%'; $sc1.Save(); " ^
  "$sm = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Mica'; " ^
  "New-Item -ItemType Directory -Force -Path $sm | Out-Null; " ^
  "$sc2 = $s.CreateShortcut((Join-Path $sm 'Mica.lnk')); $sc2.TargetPath = '%INSTALL_DIR%\Mica.bat'; $sc2.WorkingDirectory = '%INSTALL_DIR%'; $sc2.Save();"

echo.
echo 安装完成！可双击桌面「Mica」快捷方式启动，或直接运行：

:finish
echo   "%INSTALL_DIR%\Mica.bat"
pause
exit /b 0

:install_failed
echo [错误] 未能关闭 Mica 或写入程序文件。请关闭占用程序并重试。
pause
exit /b 1
BAT

    cat >"$stage/Mica.bat" <<'BAT'
@echo off
setlocal EnableExtensions

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
set "PORT=%~1"
if "%PORT%"=="" set "PORT=8961"

set "VENV_PY=%APP_DIR%\.venv\Scripts\python.exe"
if exist "%APP_DIR%\runtime\python\python.exe" set "VENV_PY=%APP_DIR%\runtime\python\python.exe"
if exist "%APP_DIR%\runtime\python\Mica.exe" set "VENV_PY=%APP_DIR%\runtime\python\Mica.exe"
if not exist "%VENV_PY%" (
    echo [错误] 未找到 Python 运行环境，请先运行 install.bat 完成安装。
    pause
    exit /b 1
)

set "MICA_DATA_DIR=%APP_DIR%\.data"
set "MICA_FRONTEND_DIR=%APP_DIR%\app\frontend\build"
if not exist "%MICA_DATA_DIR%" mkdir "%MICA_DATA_DIR%"
if not exist "%APP_DIR%\logs" mkdir "%APP_DIR%\logs"

start "Mica Server" /B cmd /c ""%VENV_PY%" -m mica --port %PORT% --open >> "%APP_DIR%\logs\mica.log" 2>&1"
echo Mica 正在后台启动 (http://127.0.0.1:%PORT%/)，日志: "%APP_DIR%\logs\mica.log"
BAT

    cat >"$stage/Stop-Mica.bat" <<'BAT'
@echo off
setlocal EnableExtensions
set "PORT=%~1"
if "%PORT%"=="" set "PORT=0"

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%APP_DIR%\Stop-Mica.ps1" -InstallDir "%APP_DIR%" -Port "%PORT%"
if errorlevel 1 exit /b 1
echo 已停止此安装目录中的 Mica 后台服务。
BAT

    cat >"$stage/Uninstall-Mica.bat" <<'BAT'
@echo off
setlocal EnableExtensions

set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

call "%APP_DIR%\Stop-Mica.bat" || goto uninstall_failed
if exist "%APP_DIR%\runtime" (rmdir /s /q "%APP_DIR%\runtime" || goto uninstall_failed)
if exist "%APP_DIR%\.venv" (rmdir /s /q "%APP_DIR%\.venv" || goto uninstall_failed)
if exist "%APP_DIR%\app" (rmdir /s /q "%APP_DIR%\app" || goto uninstall_failed)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Mica.lnk'; if (Test-Path $d) { Remove-Item -Force $d }; " ^
  "$sm = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Mica'; if (Test-Path $sm) { Remove-Item -Recurse -Force $sm }"

if errorlevel 1 goto uninstall_failed
echo 已卸载 Mica 程序文件与快捷方式。你的智库数据保留在: "%APP_DIR%\.data"
pause
exit /b 0

:uninstall_failed
echo [错误] 未能关闭 Mica 或移除程序文件。请关闭占用程序并重试。
pause
exit /b 1
BAT

    cat >"$stage/说明.txt" <<'TXT'
Mica Windows 安装包
==================

安装：解压到任意目录后双击 install.bat。
内置 Python 运行时（runtime 目录）时：目标机无需安装 Python，全程免联网。
若无 runtime 目录：需要目标机已安装 Python 3.12+ 并联网安装依赖。

安装完成后桌面会出现「Mica」快捷方式，双击即可启动并打开浏览器。
数据保存在安装目录的 .data 下，重复安装或升级不会丢数据。

本包不含免 Python 的单文件 .exe。如需原生程序，请在 Windows 上安装
Git Bash 与 PyInstaller 后，于源码目录执行：
    ./build.sh win32 --native
（PyInstaller 不支持交叉编译，Windows .exe 只能在 Windows 上构建。）

卸载：运行 Uninstall-Mica.bat；你的智库数据保留在安装目录的 .data 下。
TXT

    for f in install.bat Mica.bat Stop-Mica.bat Uninstall-Mica.bat; do
        to_windows_text "$stage/$f"
    done
    to_windows_text "$stage/说明.txt"
}

LINUX_EMBED_VERSION="3.12.16"
LINUX_EMBED_TAG="20261201"
# Linux 架构自适应：构建机是什么架构就出什么包（Cython 与二进制不可交叉编译）。
# x86_64→amd64（deb 命名沿用 Debian 惯例；与 x64/x86_64 是同一架构，Intel 全兼容），aarch64→arm64（信创麒麟/UOS 常见）。
LINUX_UNAME="$(uname -m)"
case "$LINUX_UNAME" in
    x86_64)          LINUX_ARCH="amd64" ;;
    aarch64|arm64)   LINUX_UNAME="aarch64"; LINUX_ARCH="arm64" ;;
    *)               LINUX_ARCH="" ;;
esac
LINUX_EMBED_CACHE="$DIST_DIR/.cache/python-${LINUX_EMBED_VERSION}-standalone-linux-${LINUX_UNAME}.tar.gz"
LINUX_EMBED_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${LINUX_EMBED_TAG}/cpython-${LINUX_EMBED_VERSION}%2B${LINUX_EMBED_TAG}-${LINUX_UNAME}-unknown-linux-gnu-install_only.tar.gz"
LINUX_WHEEL_PLATFORM="manylinux2014_${LINUX_UNAME}"

prepare_linux_runtime() {
    # Linux 内嵌运行时：python-build-standalone + manylinux wheels 预装（对齐 prepare_win_runtime）。
    local stage="$1"
    local runtime_root="$stage/runtime"
    mkdir -p "$runtime_root" "$DIST_DIR/.cache"

    local ok=false attempt
    # ⚠️ 校验必须全列表（tar tzf >/dev/null）：不能 `tar|grep -q`——pipefail 下 tar 吃 SIGPIPE
    # 非零退出会把有效缓存误判为损坏（rm 掉后重走慢速直连）。截断包全列表也会失败，天然防截断。
    for attempt in 1 2 3; do
        if [[ -f "$LINUX_EMBED_CACHE" ]] && tar tzf "$LINUX_EMBED_CACHE" >/dev/null 2>&1; then
            ok=true
            break
        fi
        rm -f "$LINUX_EMBED_CACHE"
        printf '  -> 下载 python-build-standalone %s（约 65MB，走 gh-proxy 镜像，直连兜底）...\n' "$LINUX_EMBED_VERSION"
        curl -sSL -m 240 -C - -o "$LINUX_EMBED_CACHE" \
            "https://gh-proxy.com/${LINUX_EMBED_URL}" || \
            curl -sSL -m 900 --retry 3 --retry-all-errors --retry-delay 3 -C - \
            -o "$LINUX_EMBED_CACHE" "$LINUX_EMBED_URL" || true
        if [[ -f "$LINUX_EMBED_CACHE" ]] && tar tzf "$LINUX_EMBED_CACHE" >/dev/null 2>&1; then
            ok=true
            break
        fi
        [[ "$attempt" == 3 ]] || sleep 3
    done
    if [[ "$ok" != true ]]; then
        printf '  [错误] Linux 内嵌 Python 下载失败（连续 3 次）。\n' >&2
        return 1
    fi
    tar -xzf "$LINUX_EMBED_CACHE" -C "$runtime_root"

    printf '  -> 预装依赖到内嵌运行时（manylinux wheels）...\n'
    ensure_build_pip
    local sp="$runtime_root/python/lib/python3.12/site-packages"
    ok=false
    for attempt in 1 2 3; do
        if "$PIP_BIN" -m pip install --no-compile --target "$sp" \
            --timeout 60 --retries 5 \
            --platform "$LINUX_WHEEL_PLATFORM" --python-version 3.12 --only-binary=:all: \
            starlette uvicorn python-multipart httpx tzdata "beautifulsoup4[html5lib]" soupsieve lark-oapi "PyMuPDF<2"; then
            ok=true
            break
        fi
        printf '  [提示] 依赖预装第 %d 次失败，重试...\n' "$attempt"
        sleep 3
    done
    if [[ "$ok" != true ]]; then
        printf '  [错误] Linux 依赖预装失败。\n' >&2
        return 1
    fi
    find "$sp" -type d \( -name "__pycache__" -o -name "tests" \) -prune -exec rm -rf {} + 2>/dev/null || true

    # 瘦身：PBS 全量 CPython 裁成「只跑 mica」的最小集（对齐 win32 内嵌包的最小哲学）。
    # 实测未瘦身 352MB：python3.12 二进制 66MB + libpython3.12.so 114MB（都带调试符号未 strip）、
    # pip 及其 vendor、tkinter/tcl/tk 全家、idle/lib2to3/ensurepip/pydoc/unittest 等开发件。
    local py_root="$runtime_root/python"
    rm -rf "$py_root/lib/python3.12/site-packages/pip" \
           "$py_root/lib/python3.12/idlelib" "$py_root/lib/python3.12/tkinter" \
           "$py_root/lib/python3.12/turtledemo" "$py_root/lib/python3.12/lib2to3" \
           "$py_root/lib/python3.12/ensurepip" "$py_root/lib/python3.12/pydoc_data" \
           "$py_root/lib/python3.12/unittest" "$py_root/lib/python3.12"/config-* \
           "$py_root/lib/tcl9.0" "$py_root/lib/tk9.0" "$py_root/lib/tcl9" \
           "$py_root/lib"/libtcl* "$py_root/lib"/libtk* "$py_root/lib"/thread3* \
           "$py_root/lib"/pkgconfig "$py_root/lib"/libpython3.12.a \
           "$py_root/include" "$py_root/share" 2>/dev/null || true
    rm -f "$py_root/bin"/pip* "$py_root/bin"/idle* "$py_root/bin"/pydoc* \
          "$py_root/bin"/2to3* "$py_root/bin"/python3.12-config* 2>/dev/null || true
    if command -v strip >/dev/null 2>&1; then
        find "$py_root" -type f \( -name "python3.12" -o -name "*.so" -o -name "*.so.*" \) -print0 |
            xargs -0 -r strip --strip-unneeded 2>/dev/null || true
        printf '  -> 已剥离运行时二进制调试符号并剔除 GUI/开发组件。\n'
    fi
    printf '  -> Linux 内嵌运行时就绪（目标机免装 Python、安装免联网）。\n'
}

write_linux_deb_payload() {
    # .deb 载荷：/opt/mica（app + 内嵌运行时）+ /usr/bin/mica + 桌面入口。
    local stage="$1"
    local debroot="$stage/debroot"
    mkdir -p "$debroot/DEBIAN" "$debroot/opt/mica" "$debroot/usr/bin" "$debroot/usr/share/applications"

    # app 与 runtime 归位到 /opt/mica
    cp -R "$stage/app" "$debroot/opt/mica/app"
    cp -R "$stage/opt/mica/runtime" "$debroot/opt/mica/runtime"
    cp "$MICA_ROOT/scripts/linux/run_mica.py" "$debroot/opt/mica/run_mica.py"
    [[ -f "$MICA_ROOT/LICENSE" ]] && cp "$MICA_ROOT/LICENSE" "$debroot/opt/mica/LICENSE"
    [[ -f "$MICA_ROOT/README.md" ]] && cp "$MICA_ROOT/README.md" "$debroot/opt/mica/README.md"

    cat >"$debroot/opt/mica/mica.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
APP_HOME="${MICA_HOME:-/opt/mica}"
DATA_DIR="${MICA_DATA_DIR:-$HOME/.local/share/mica/.data}"
LEGACY_DATA_DIR="$APP_HOME/app/.data"
if [[ -z "${MICA_DATA_DIR:-}" && ! -e "$DATA_DIR" && -O "$LEGACY_DATA_DIR/runtime.sqlite" ]]; then
    # 旧包未导出数据路径。仅首次查找时沿用当前用户已有的工作区。
    DATA_DIR="$LEGACY_DATA_DIR"
fi
export MICA_DATA_DIR="$DATA_DIR"
export PYTHONPATH="$APP_HOME/app/backend${PYTHONPATH:+:$PYTHONPATH}"
PY="$APP_HOME/runtime/python/bin/python3.12"
if [[ ! -x "$PY" ]]; then
    PY="$(command -v python3 || command -v python)"
fi
exec "$PY" "$APP_HOME/run_mica.py" "$@"
EOF
    chmod +x "$debroot/opt/mica/mica.sh"

    cat >"$debroot/usr/bin/mica" <<'EOF'
#!/usr/bin/env bash
export MICA_HOME="/opt/mica"
exec /opt/mica/mica.sh "$@"
EOF
    chmod +x "$debroot/usr/bin/mica"

    cat >"$debroot/usr/share/applications/mica.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Mica
Comment=Personal AI Knowledge Workspace
Exec=/usr/bin/mica --open
Terminal=false
Categories=Utility;Office;
EOF

    cat >"$debroot/DEBIAN/control" <<EOF
Package: mica
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${LINUX_ARCH}
Maintainer: chris_huo <chris_huo@noreply.gitee.com>
Homepage: https://github.com/SourceAstra/mica
Description: 让知识主动到来，让知识创造价值——装在自己电脑上的个人 AI 智库
 全流程本地闭环：人设配源、降噪精读、证据创作、PPT 配图、公众号发布、睡梦巩固。
 内嵌 Python 运行时，免系统依赖、安装免联网；适用 Ubuntu/Deepin/UOS 等 deb 系发行版。
 数据目录在 ~/.local/share/mica/.data，卸载或升级均保留。
 微信交流：KeyholeView
EOF

    cat >"$debroot/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
chmod +x /opt/mica/mica.sh /opt/mica/runtime/python/bin/python3.12 2>/dev/null || true
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications 2>/dev/null || true
fi
echo "mica 安装完成：命令 mica（如 mica --open 启动并打开界面）；数据目录 ~/.local/share/mica/.data"
EOF

    # 既要覆盖当前包卸载，也要覆盖没有停止逻辑的旧包升级。
    cat >"$debroot/DEBIAN/preinst" <<'EOF'
#!/bin/sh
set -e
case "${1:-}" in
    install|upgrade|remove) ;;
    *) exit 0 ;;
esac

[ -z "${DPKG_ROOT:-}" ] || exit 0
MICA_PY=/opt/mica/runtime/python/bin/python3.12

mica_processes() {
    for proc in /proc/[0-9]*; do
        [ "$proc/root" -ef / ] || continue
        exe=$(readlink "$proc/exe" 2>/dev/null) || continue
        case "$exe" in
            "$MICA_PY"|"$MICA_PY (deleted)") ;;
            */python|*/python3|*/python3.*)
                # 旧启动器可回退到系统 Python，必须同时匹配包内模块路径和启动参数。
                grep -zqsE '^PYTHONPATH=/opt/mica/app/backend(:|$)' "$proc/environ" || continue
                if ! grep -zqsF /opt/mica/run_mica.py "$proc/cmdline"; then
                    args=$(tr '\000' '\n' < "$proc/cmdline" | sed -n '2,3p;3q')
                    [ "$args" = "$(printf '%s\n' -m mica)" ] || continue
                fi
                ;;
            *) continue ;;
        esac
        printf '%s\n' "${proc##*/}"
    done
}

pids=$(mica_processes)
[ -n "$pids" ] || exit 0
printf '%s\n' '正在停止 Mica 后台服务…'
for pid in $pids; do
    kill -TERM "$pid" 2>/dev/null || true
done

remaining=15
while [ "$remaining" -gt 0 ]; do
    [ -n "$(mica_processes)" ] || exit 0
    sleep 1
    remaining=$((remaining - 1))
done
[ -n "$(mica_processes)" ] || exit 0
printf '%s\n' 'Mica 后台服务仍在运行，请关闭后重试。' >&2
exit 1
EOF
    cp "$debroot/DEBIAN/preinst" "$debroot/DEBIAN/prerm"
    # dpkg-deb 要求维护者脚本权限位在 0555-0775
    chmod 0755 "$debroot/DEBIAN/preinst" "$debroot/DEBIAN/postinst" "$debroot/DEBIAN/prerm"
}

build_linux_deb() {
    local stage="$1"
    if [[ -z "$LINUX_ARCH" ]]; then
        printf '错误: 不支持的 Linux 架构: %s（仅支持 x86_64/amd64 与 aarch64/arm64）\n' "$LINUX_UNAME" >&2
        return 1
    fi
    local out_deb="$DIST_DIR/mica_${VERSION}_${LINUX_ARCH}.deb"
    dpkg-deb --build --root-owner-group "$stage/debroot" "$out_deb" >/dev/null
    sha256sum "$out_deb" >"$out_deb.sha256"
    printf '  -> 已生成 %s（%s）\n' "$out_deb" "$(du -h "$out_deb" | cut -f1)"
}

package_platform() {
    local platform_key="$1"
    local pkg_name="mica-${VERSION}-${platform_key}"
    local stage_root
    stage_root="$(mktemp -d "$DIST_DIR/.stage-${platform_key}.XXXXXX")"
    local stage="$stage_root/$pkg_name"
    mkdir -p "$stage"

    printf '==> 打包 %s (%s)...\n' "$platform_key" "$pkg_name"
    copy_app_payload "$stage" "$platform_key"

    case "$platform_key" in
        win32)
            if [[ "$OFFLINE" == true ]]; then
                printf '  [提示] --offline 模式不构建内嵌运行时，包回退为「目标机需 Python 3.12+」模式。\n'
                download_wheels "$platform_key" "$stage/wheels"
            elif prepare_win_runtime "$stage"; then
                if [[ -f "$stage/runtime/python/pythonw.exe" ]]; then
                    cp "$stage/runtime/python/pythonw.exe" "$stage/runtime/python/Mica.exe"
                fi
                # 内嵌运行时已预装全部依赖，无需 wheels 目录
            else
                download_wheels "$platform_key" "$stage/wheels"
            fi
            write_win32_scripts "$stage"
            cp "$MICA_ROOT/docs/assets/mica.ico" "$stage/mica.ico"
            local out_zip="$DIST_DIR/${pkg_name}.zip"
            rm -f "$out_zip"
            "$PYTHON_BIN" - "$stage_root" "$pkg_name" "$out_zip" <<'PY'
import pathlib, sys, zipfile
root = pathlib.Path(sys.argv[1])
pkg = pathlib.Path(sys.argv[2])
out = pathlib.Path(sys.argv[3])
base = root / pkg
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for item in sorted(base.rglob("*")):
        if item.is_file():
            zf.write(item, str(pathlib.Path(pkg) / item.relative_to(base)))
PY
            printf '  -> 已生成 %s\n' "$out_zip"
            sha256sum "$out_zip" >"$out_zip.sha256"
            build_win_installer "$stage_root" "$pkg_name"
            # 发行资产形态：Setup.exe 外包一层 zip（含同名 sha256）
            local setup_exe="$DIST_DIR/Mica-Setup-${VERSION}-x64.exe"
            if [[ -f "$setup_exe" ]]; then
                "$PYTHON_BIN" - "$setup_exe" <<'PY'
import hashlib
import sys
import zipfile
from pathlib import Path

exe = Path(sys.argv[1])
out = exe.with_suffix(".zip")
with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
    zf.write(exe)
Path(str(out) + ".sha256").write_text(f"{hashlib.sha256(out.read_bytes()).hexdigest()}  {out.name}\n")
print(f"  -> 已生成 {out}（发行资产形态）")
PY
            fi
            ;;
        linux)
            if [[ "$OFFLINE" == true ]]; then
                printf '  [错误] linux .deb 为内嵌运行时形态，不支持 --offline。\n' >&2
                rm -rf "$stage_root"
                return 1
            fi
            if ! prepare_linux_runtime "$stage/opt/mica"; then
                rm -rf "$stage_root"
                return 1
            fi
            write_linux_deb_payload "$stage"
            build_linux_deb "$stage"
            ;;
    esac

    rm -rf "$stage_root"
}

build_native() {
    if [[ "$PROTECT" == true ]]; then
        printf '  [提示] --protect 仅作用于发行安装包（zip / Setup.exe / tar.gz）；--native（PyInstaller）仍直接打包源码。\n'
    fi
    if ! "$PYTHON_BIN" -m PyInstaller --version >/dev/null 2>&1; then
        printf '[提示] 当前环境未安装 PyInstaller，跳过 --native 原生二进制打包（可执行 pip install pyinstaller 后重试）。\n'
        return
    fi
    local host_os
    host_os="$(detect_host_os)"
    local native_dir="$DIST_DIR/native"
    local work_dir="$native_dir/.work"
    mkdir -p "$native_dir" "$work_dir"
    local sep=":"
    [[ "$host_os" == "win32" ]] && sep=";"

    printf '==> 使用 PyInstaller 构建当前宿主 (%s) 原生可执行包...\n' "$host_os"
    if [[ "$host_os" != "win32" ]]; then
        printf '  [提示] PyInstaller 不支持交叉编译，Windows .exe 请在 Windows 上用 Git Bash 运行 ./build.sh --native 构建。\n'
    fi
    "$PYTHON_BIN" -m PyInstaller \
        --noconfirm \
        --clean \
        --name "mica-${VERSION}-${host_os}" \
        --distpath "$native_dir" \
        --workpath "$work_dir" \
        --specpath "$work_dir" \
        --paths "$BACKEND_DIR" \
        --add-data "${FRONTEND_DIST}${sep}frontend/build" \
        --collect-data tzdata \
        --hidden-import uvicorn.logging \
        --hidden-import uvicorn.loops.auto \
        --hidden-import uvicorn.protocols.http.auto \
        "$BACKEND_DIR/mica/__main__.py"
    rm -rf "$work_dir"
    printf '  -> 已生成原生目录应用: %s/mica-%s-%s\n' "$native_dir" "$VERSION" "$host_os"
}

mkdir -p "$DIST_DIR"
if [[ "$PROTECT" == true ]]; then
    check_cython_prereqs
fi
build_frontend

case "$TARGET" in
    all)
        package_platform linux
        package_platform win32
        ;;
    linux|win32)
        package_platform "$TARGET"
        ;;
esac

if [[ "$NATIVE" == true ]]; then
    build_native
fi

printf '构建完成，产物位于 %s\n' "$DIST_DIR"
