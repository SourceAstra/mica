#!/usr/bin/env bash
# 从当前 HEAD 构建公开发行快照（backend 仅二进制，无任何源码/提示词资产）并推送。
#
# 用法:
#   ./publish_public.sh --dry-run                     # 只导出+防呆+打印清单，不写工作树不推送
#   ./publish_public.sh --win32-zip dist/mica-0.1.2-win32.zip              # 构建快照并提交到 public-dist
#   ./publish_public.sh --win32-zip ... --push --tag v0.1.2                # 推送 master 与 Release tag
#
# 快照内容:
#   保留: frontend/ docs/(已入库公开文件) README*.md CHANGELOG.md LICENSE build.sh .gitignore
#         backend/pyproject.toml
#   剔除: backend 源码(.py)/tests/build_cython.py、knowledge/*.toml（catalog.d 亦不出仓）、
#         .github/、deploy.sh、本脚本自身
#   注入: --win32-zip 指定的受保护包里的 app/backend/*（含 __init__/__main__.py 与 .pyd）
#
# 公开仓形态: 本地孤儿分支 public-dist（独立根，历史=发布快照时间线），推送为 public 仓 master。

set -euo pipefail

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PUBLIC_REMOTE="${PUBLIC_REMOTE:-public}"
PUBLIC_BRANCH="public-dist"
WORKTREE="${MICA_PUBLIC_WORKTREE:-$HOME/mica-public}"

DRY_RUN=false
DO_PUSH=false
WIN32_ZIP=""
TAG=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --push) DO_PUSH=true ;;
        --win32-zip) WIN32_ZIP="${2:?}"; shift ;;
        --tag) TAG="${2:?}"; shift ;;
        *) printf '未知参数: %s\n' "$1" >&2; exit 1 ;;
    esac
    shift
done

if [[ -z "$WIN32_ZIP" ]] && [[ "$DRY_RUN" == false ]]; then
    cat >&2 <<'EOF'
错误: 需要 --win32-zip 指定受保护 win32 包（CI artifact 里的 dist/mica-*-win32.zip）。
win32 包来源: SourceAstra/mica-dev 的 Actions 产物（受保护构建），或本机 Windows 构建。
Linux/macOS 发行时同理扩展 --linux-tar / --macos-tar 注入对应平台二进制。
EOF
    exit 1
fi

EXPORT_DIR="$(mktemp -d "${TMPDIR:-/tmp}/mica-public-export.XXXXXX")"
trap 'rm -rf "$EXPORT_DIR"' EXIT

# ---- 1. 导出 HEAD 的 tracked 文件 ----
git -C "$MICA_ROOT" archive HEAD | tar -x -C "$EXPORT_DIR"

# ---- 2. 剔除不入公开仓的内容 ----
rm -rf \
    "$EXPORT_DIR/.github" \
    "$EXPORT_DIR/deploy.sh" \
    "$EXPORT_DIR/publish_public.sh" \
    "$EXPORT_DIR/publish.sh" \
    "$EXPORT_DIR/release_bump.sh" \
    "$EXPORT_DIR/RELEASE.md" \
    "$EXPORT_DIR/backend/tests" \
    "$EXPORT_DIR/backend/build_cython.py" \
    "$EXPORT_DIR/backend/mica"
# backend/mica 整目录先剔除（源码），只留 pyproject.toml；注入步骤再放回二进制树。
find "$EXPORT_DIR" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true

# 开发仓 .gitignore 忽略编译产物（*.pyd/*.so/*.c）——公开发行仓恰恰要提交这些二进制，剥掉这几条。
if [[ -f "$EXPORT_DIR/.gitignore" ]]; then
    grep -vE '^backend/mica/\*\*/\*\.(pyd|so|c)$' "$EXPORT_DIR/.gitignore" > "$EXPORT_DIR/.gitignore.tmp" \
        && mv "$EXPORT_DIR/.gitignore.tmp" "$EXPORT_DIR/.gitignore"
fi

# ---- 3. 注入受保护 win32 二进制树 ----
if [[ -n "$WIN32_ZIP" ]]; then
    [[ -s "$WIN32_ZIP" ]] || { printf '错误: win32 包不存在: %s\n' "$WIN32_ZIP" >&2; exit 1; }
    STAGE_ZIP="$(mktemp -d "${TMPDIR:-/tmp}/mica-win32-stage.XXXXXX")"
    python3 - "$WIN32_ZIP" "$STAGE_ZIP" <<'PY'
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
PY
    PKG_DIR="$(find "$STAGE_ZIP" -mindepth 1 -maxdepth 1 -type d | head -n1)"
    [[ -d "$PKG_DIR/app/backend/mica" ]] || { printf '错误: 包内找不到 app/backend/mica: %s\n' "$PKG_DIR" >&2; exit 1; }
    mkdir -p "$EXPORT_DIR/backend"
    cp -R "$PKG_DIR/app/backend/mica" "$EXPORT_DIR/backend/mica"
    # catalog.d 随发行包分发（内置知识源目录），但不进公开仓（用户拍板）。
    rm -rf "$EXPORT_DIR/backend/mica/knowledge/catalog.d"
    find "$EXPORT_DIR/backend/mica" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true
    rm -rf "$STAGE_ZIP"
fi

# ---- 4. 防呆校验：公开树里绝不允许出现的东西 ----
FAIL=0
STRAY_PY="$(find "$EXPORT_DIR/backend" -name '*.py' | grep -Ev '/__init__\.py$' | grep -Ev '/mica/__main__\.py$' || true)"
if [[ -n "$STRAY_PY" ]]; then
    printf '防呆失败: backend 下出现非白名单 .py（仅允许各层 __init__.py 包标记与 mica/__main__.py 启动壳）:\n%s\n' "$STRAY_PY" >&2; FAIL=1
fi
STRAY_TOML="$(find "$EXPORT_DIR/backend/mica" -name '*.toml' 2>/dev/null || true)"
if [[ -n "$STRAY_TOML" ]]; then
    printf '防呆失败: backend/mica 下出现 .toml（提示词/目录资产不得出仓，pyproject.toml 除外）:\n%s\n' "$STRAY_TOML" >&2; FAIL=1
fi
for banned in build_cython.py tests .github deploy.sh publish_public.sh publish.sh release_bump.sh RELEASE.md; do
    if [[ -e "$EXPORT_DIR/$banned" ]]; then
        printf '防呆失败: 公开树不应包含 %s\n' "$banned" >&2; FAIL=1
    fi
done
if [[ -n "$WIN32_ZIP" ]]; then
    NATIVE_COUNT="$(find "$EXPORT_DIR/backend" \( -name '*.pyd' -o -name '*.so' \) | wc -l)"
    if [[ "$NATIVE_COUNT" -lt 50 ]]; then
        printf '防呆失败: 注入的原生二进制数量异常 (%s < 50)\n' "$NATIVE_COUNT" >&2; FAIL=1
    fi
else
    NATIVE_COUNT=0
    if [[ "$DRY_RUN" == true ]]; then
        printf '（dry-run 未注入二进制，原生文件计数校验跳过）\n'
    else
        printf '防呆失败: 非 dry-run 必须注入 win32 二进制包\n' >&2; FAIL=1
    fi
fi
[[ "$FAIL" == 0 ]] || exit 1

# ---- 5. 清单/推进 ----
FILE_COUNT="$(find "$EXPORT_DIR" -type f | wc -l)"
BACKEND_COUNT="$(find "$EXPORT_DIR/backend" -type f | wc -l)"
printf '快照导出完成: 总文件 %s 个（backend %s 个，含 %s 个原生二进制）\n' "$FILE_COUNT" "$BACKEND_COUNT" "$NATIVE_COUNT"

if [[ "$DRY_RUN" == true ]]; then
    printf '\n-- 导出清单（前 40 条）--\n'
    (cd "$EXPORT_DIR" && find . -type f | sort | head -40)
    printf '...（--dry-run 到此为止，未写入工作树、未提交、未推送）\n'
    exit 0
fi

# ---- 6. 同步到 public-dist 孤儿分支工作树 ----
if [[ ! -e "$WORKTREE/.git" ]]; then   # worktree 的 .git 是文件（指针），不能用 -d 判
    git -C "$MICA_ROOT" worktree add --orphan -b "$PUBLIC_BRANCH" "$WORKTREE"
    (cd "$WORKTREE" && rm -rf -- * .gitignore 2>/dev/null || true)
fi
# 排除不带斜杠：worktree 的 .git 是文件（指针），带斜杠的模式保护不了它。
rsync -a --delete --exclude '.git' "$EXPORT_DIR"/ "$WORKTREE"/
git -C "$WORKTREE" add -A

if git -C "$WORKTREE" diff --cached --quiet; then
    printf '快照与上次发布无差异，无需提交。\n'
else
    # 防呆：快照必须真的包含原生二进制（曾因继承开发仓的 *.pyd 忽略规则而全部漏交）。
    # 查「已跟踪」而非「本次新暂存」——增量快照里二进制早已在库，暂存区只有元数据小改。
    TRACKED_NATIVE="$(git -C "$WORKTREE" ls-files backend | grep -cE '\.(pyd|so)$' || true)"
    TOTAL_NATIVE="$(find "$EXPORT_DIR/backend" \( -name '*.pyd' -o -name '*.so' \) | wc -l)"
    if [[ "$TOTAL_NATIVE" -gt 0 && "$TRACKED_NATIVE" -lt "$TOTAL_NATIVE" ]]; then
        printf '防呆失败: 快照只跟踪 %s/%s 个原生二进制（多半是忽略规则又把产物挡了）\n' "$TRACKED_NATIVE" "$TOTAL_NATIVE" >&2
        exit 1
    fi
    SNAP_MSG="dist: public snapshot of ${TAG:-$(git -C "$MICA_ROOT" describe --tags --always HEAD)}"
    git -C "$WORKTREE" commit -q -m "$SNAP_MSG"
    printf '已提交快照: %s（含 %s 个原生二进制）\n' "$SNAP_MSG" "$TOTAL_NATIVE"
fi

if [[ "$DO_PUSH" == true ]]; then
    git -C "$WORKTREE" push "$PUBLIC_REMOTE" "$PUBLIC_BRANCH:master"
    if [[ -n "$TAG" ]]; then
        # 同名 tag 重建须分两条命令（同条 push 删+建会报「超过一个源」）。
        git -C "$WORKTREE" push "$PUBLIC_REMOTE" ":refs/tags/$TAG" 2>/dev/null || true
        git -C "$WORKTREE" tag -f "$TAG" -m "Mica $TAG (rebuilt, closed backend)"
        git -C "$WORKTREE" push "$PUBLIC_REMOTE" "refs/tags/$TAG"
    fi
    printf '已推送 %s (%s:master%s)\n' "$PUBLIC_REMOTE" "$PUBLIC_BRANCH" "${TAG:+ + $TAG}"
fi
