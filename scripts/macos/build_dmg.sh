#!/bin/bash
# 构建 macOS 版 Mica：Mica.app → 依赖自检 → Mica-<版本>-macos-<架构>.dmg（附 .sha256）
# 由 ./build.sh macos 调用，约定环境变量：PYTHON_BIN、VERSION、FRONTEND_DIST、DIST_DIR
# 项目依赖与 PyInstaller 取自 PYTHON_BIN 所在环境（同 --native），请在只装了它们的干净环境里构建
# PyInstaller 不能交叉编译，只能在同架构的 Mac 上构建
set -euo pipefail

: "${DIST_DIR:?请通过 ./build.sh macos 调用本脚本}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ROOT="$(cd "$SRC/../.." && pwd -P)"
WORK="$DIST_DIR/macos"
ARCH="$(uname -m)"
COMMIT="$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
NAME="Mica-$VERSION-macos-$ARCH"
MANIFEST="$WORK/mica-build-manifest.json"

rm -rf "$WORK"
mkdir -p "$WORK"
printf '==> Mica %s (%s) → %s\n' "$VERSION" "$COMMIT" "$NAME.dmg"

printf '==> 1/7 应用图标\n'
"$PYTHON_BIN" "$SRC/make_icon.py" "$ROOT/frontend/public/icon.svg" "$WORK"

printf '==> 2/7 PyInstaller 打包\n'
# 依赖参数与自检清单由 build_inputs.py 按构建环境里实际安装的包推导，每行一个参数。
ARGS=()
while IFS= read -r line; do ARGS+=("$line"); done < <("$PYTHON_BIN" "$SRC/build_inputs.py" "$ROOT/backend" "$MANIFEST" "$VERSION" "$COMMIT")
"$PYTHON_BIN" -m PyInstaller --noconfirm --clean --windowed --log-level WARN \
    --name Mica \
    --distpath "$WORK/dist" --workpath "$WORK/pyinstaller" --specpath "$WORK" \
    --paths "$ROOT/backend" --paths "$SRC" \
    --add-data "$FRONTEND_DIST:frontend/build" \
    --add-data "$MANIFEST:." \
    --collect-data mica --collect-data tzdata \
    --icon "$WORK/Mica.icns" \
    --osx-bundle-identifier io.sourceastra.mica \
    "${ARGS[@]}" \
    "$SRC/macos_app.py" >"$WORK/pyinstaller.log" 2>&1 || { tail -n 30 "$WORK/pyinstaller.log"; exit 1; }
APP="$WORK/dist/Mica.app"
[[ -x "$APP/Contents/MacOS/Mica" ]] || { tail -n 30 "$WORK/pyinstaller.log"; exit 1; }

printf '==> 3/7 应用元数据与随包文档\n'
"$PYTHON_BIN" "$SRC/finalize_bundle.py" "$APP" "$ROOT" "$VERSION" "$COMMIT" "$ARCH" "$MANIFEST"

printf '==> 4/7 临时签名（ad-hoc，未公证）\n'
codesign --force --deep --sign - "$APP" 2>"$WORK/codesign.log" || { cat "$WORK/codesign.log"; exit 1; }
codesign --verify --deep --strict "$APP" 2>"$WORK/codesign.log" || { cat "$WORK/codesign.log"; exit 1; }

printf '==> 5/7 依赖自检（逐个导入全部模块）\n'
"$APP/Contents/MacOS/Mica" --self-check --report "$WORK/self-check.txt" 2>/dev/null \
    || { cat "$WORK/self-check.txt"; exit 1; }
sed 's/^/  /' "$WORK/self-check.txt"

printf '==> 6/7 组装镜像\n'
STAGE="$WORK/dmg"
mkdir -p "$STAGE"
ditto "$APP" "$STAGE/Mica.app"
ln -s /Applications "$STAGE/Applications"
cp "$SRC/README.txt" "$STAGE/"
OUT="$DIST_DIR/$NAME.dmg"
rm -f "$OUT" "$OUT.sha256"
hdiutil create -volname Mica -srcfolder "$STAGE" -ov -format UDZO -imagekey zlib-level=9 "$OUT" >/dev/null
rm -rf "$STAGE" "$WORK/pyinstaller"

printf '==> 7/7 校验和\n'
printf '%s  %s\n' "$(shasum -a 256 "$OUT" | cut -d' ' -f1)" "$NAME.dmg" >"$OUT.sha256"
ls -la "$OUT" "$OUT.sha256" | awk '{printf "  %s  %.1f MB  %s\n", $1, $5 / 1048576, $9}'
