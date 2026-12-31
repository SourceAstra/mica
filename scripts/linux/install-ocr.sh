#!/usr/bin/env bash
set -euo pipefail

APP_HOME="${MICA_HOME:-/opt/mica}"
PKG="${1:-rapidocr-onnxruntime>=1.4.4,<2}"
PY="$APP_HOME/runtime/python/bin/python3.12"
[[ -x "$PY" ]] || PY="$(command -v python3 || command -v python)"

if [[ "$(id -u)" == "0" ]]; then
    TARGET="$APP_HOME/extras"
else
    DATA_DIR="${MICA_DATA_DIR:-$HOME/.local/share/mica/.data}"
    TARGET="$(dirname "$DATA_DIR")/extras"
fi

cat <<'EOF'
==================================================
  Mica 可选组件：图片型 PPT 本地 OCR 识别
==================================================
好处：本地离线识别图片型/扫描版 PPT 页面文字，提升创作台自动配图准确度，且私有内容全程不上传。
说明：默认装入用户目录免 sudo（root 运行则装入 /opt/mica/extras），升级 Mica 后保留。
EOF

if PYTHONPATH="$TARGET:$APP_HOME/extras${PYTHONPATH:+:$PYTHONPATH}" "$PY" -c "import rapidocr_onnxruntime" >/dev/null 2>&1; then
    printf 'studio-ocr 已安装，无需重复下载。\n'
    exit 0
fi

mkdir -p "$TARGET"
tmp_pip="$(mktemp "${TMPDIR:-/tmp}/mica-pip.XXXXXX.pyz")"
trap 'rm -f "$tmp_pip"' EXIT

printf '正在下载 pip 引导包并安装 %s 至 %s ...\n' "$PKG" "$TARGET"
if command -v curl >/dev/null 2>&1; then
    curl -fsSL --retry 3 --retry-delay 2 -m 120 -o "$tmp_pip" "https://bootstrap.pypa.io/pip/pip.pyz"
else
    "$PY" -c "import sys, urllib.request; urllib.request.urlretrieve('https://bootstrap.pypa.io/pip/pip.pyz', sys.argv[1])" "$tmp_pip"
fi

"$PY" "$tmp_pip" install --no-compile --target "$TARGET" --upgrade --only-binary=:all: --timeout 60 --retries 3 "$PKG"
PYTHONPATH="$TARGET${PYTHONPATH:+:$PYTHONPATH}" "$PY" -c "import rapidocr_onnxruntime"
find "$TARGET" -type d -name "__pycache__" -prune -exec rm -rf {} + 2>/dev/null || true
printf '本地 OCR 组件安装完成！重启 Mica 或重新执行配图任务即可生效。\n'
