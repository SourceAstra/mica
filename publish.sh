#!/usr/bin/env bash
# 一键发布：构建公开快照 → GitHub（SourceAstra/mica）+ Gitee（chris_huo/mica）双仓同步。
#
# 用法:
#   ./publish.sh --win32-zip dist/mica-0.1.2-win32.zip --tag v0.1.2            # 构建+双仓推送
#   ./publish.sh --win32-zip ... --tag v0.1.2 --release                        # 附带 GitHub Release（资产+正文）
#   ./publish.sh --win32-zip ... --dry-run                                     # 只构建+防呆不推送
#   ./publish.sh --repush-only                                                 # 跳过构建，把现有 public-dist 直接重推两仓
#
# 内部委托 publish_public.sh 完成「导出→剔除→注入二进制→防呆→public-dist 提交」，
# 本脚本在其后追加 latest.json（Gitee 优先更新检查的清单），然后把同一分支推两仓。
#
# Gitee 注意：无 API 令牌，Release 附件须网页手动上传（文件名与 download_url 一致即自动生效），
# 脚本结尾会打印待办清单。

set -euo pipefail

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PUBLIC_REMOTE_NAME="${PUBLIC_REMOTE_NAME:-public}"          # GitHub：SourceAstra/mica（ssh URL）
GITEE_REMOTE_NAME="${GITEE_REMOTE_NAME:-gitee}"             # Gitee：git@gitee.com:chris_huo/mica.git
GITEE_URL="git@gitee.com:chris_huo/mica.git"
WORKTREE="${MICA_PUBLIC_WORKTREE:-$HOME/mica-public}"
BACKUP_META="${MICA_RELEASE_BACKUP:-$HOME/mica-release-backup}/meta"

DRY_RUN=false
DO_RELEASE=false
REPUSH_ONLY=false
WIN32_ZIP=""
TAG=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --release) DO_RELEASE=true ;;
        --repush-only) REPUSH_ONLY=true ;;
        --win32-zip) WIN32_ZIP="${2:?}"; shift ;;
        --tag) TAG="${2:?}"; shift ;;
        *) printf '未知参数: %s\n' "$1" >&2; exit 1 ;;
    esac
    shift
done

ensure_remotes() {
    local url
    url="$(git -C "$MICA_ROOT" remote get-url "$PUBLIC_REMOTE_NAME" 2>/dev/null || true)"
    if [[ -z "$url" ]]; then
        git -C "$MICA_ROOT" remote add "$PUBLIC_REMOTE_NAME" "ssh://git@ssh.github.com:443/SourceAstra/mica.git"
    fi
    url="$(git -C "$MICA_ROOT" remote get-url "$GITEE_REMOTE_NAME" 2>/dev/null || true)"
    if [[ -z "$url" ]]; then
        git -C "$MICA_ROOT" remote add "$GITEE_REMOTE_NAME" "$GITEE_URL"
    fi
}

write_latest_json() {
    # 关于页「检查更新」Gitee 优先读 raw/master/latest.json：仅需 version + download_url。
    local version="$1"
    local download_url="https://gitee.com/chris_huo/mica/releases/download/${TAG:-v$version}/Mica-Setup-${version}-x64.zip"
    python3 - "$WORKTREE/latest.json" "$version" "$download_url" <<'PY'
import json, sys
from datetime import date
path, version, url = sys.argv[1], sys.argv[2], sys.argv[3]
payload = {
    "version": version,
    "date": date.today().isoformat(),
    "download_url": url,
}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY
}

push_branch() {
    # 快照时间线=可整体重建的独立根历史，两仓 master 由本脚本独家管理，用 --force 属预期操作。
    local remote="$1" refspec="${2:-public-dist:master}"
    git -C "$WORKTREE" push --force "$remote" "$refspec" 2>&1 | grep -vE "^remote:|To |new branch|up to date|Everything|forced-update|^ \* " || true
}

push_tag() {
    # ⚠️ 绝不推送本地 refs/tags/$tag：本地 tag 与私有开发仓共享（worktree 同 refs），
    # 指向的是含全部后端源码的私有历史——推上公开仓等于泄露源码。
    # 只把快照分支 HEAD 推成远端轻量 tag；GitHub 侧的 Release tag 由 gh release --target master 管理，勿在此推。
    local remote="$1" tag="$2"
    [[ "$remote" == "$GITEE_REMOTE_NAME" ]] || { printf '（跳过 %s 的 tag 推送：GitHub tag 由 gh release 管理）\n' "$remote"; return 0; }
    git -C "$WORKTREE" push "$remote" ":refs/tags/$tag" 2>/dev/null || true
    git -C "$WORKTREE" push "$remote" "HEAD:refs/tags/$tag" 2>&1 | tail -1
}

ensure_remotes

if [[ "$REPUSH_ONLY" == true ]]; then
    [[ -e "$WORKTREE/.git" ]] || { printf '错误: 快照工作树不存在（先跑一次完整发布）\n' >&2; exit 1; }
    printf '==> 重推现有快照到两仓...\n'
    push_branch "$PUBLIC_REMOTE_NAME"
    push_branch "$GITEE_REMOTE_NAME"
    [[ -z "$TAG" ]] || push_tag "$GITEE_REMOTE_NAME" "$TAG"
    printf '重推完成。\n'
    exit 0
fi

# ---- 1. 构建快照（导出/剔除/注入/防呆/提交），按需推送 GitHub ----
PUBLISH_ARGS=("--win32-zip" "$WIN32_ZIP")
[[ -z "$TAG" ]] || PUBLISH_ARGS+=("--tag" "$TAG")
if [[ "$DRY_RUN" == true ]]; then
    "$MICA_ROOT/publish_public.sh" --dry-run
    exit 0
fi
"$MICA_ROOT/publish_public.sh" "${PUBLISH_ARGS[@]}"

# ---- 2. latest.json（Gitee 更新清单；GitHub master 同步携带，无害） ----
VERSION="${TAG#v}"
[[ -n "$VERSION" ]] || VERSION="$(python3 -c "import re,pathlib; t=pathlib.Path('$MICA_ROOT/backend/mica/__init__.py').read_text(); print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', t).group(1))")"
write_latest_json "$VERSION"
git -C "$WORKTREE" add latest.json
if ! git -C "$WORKTREE" diff --cached --quiet; then
    git -C "$WORKTREE" commit -q -m "dist: latest.json update manifest for $TAG"
    printf '已写入 latest.json（version=%s）\n' "$VERSION"
fi

# ---- 3. 推送双仓 ----
printf '==> 推送 GitHub（%s）...\n' "$PUBLIC_REMOTE_NAME"
push_branch "$PUBLIC_REMOTE_NAME"
printf '==> 推送 Gitee（%s）...\n' "$GITEE_REMOTE_NAME"
push_branch "$GITEE_REMOTE_NAME"
if [[ -n "$TAG" ]]; then
    push_tag "$GITEE_REMOTE_NAME" "$TAG"   # GitHub 的 tag/Release 由 gh release --target master 负责
fi

# ---- 4. GitHub Release（可选） ----
if [[ "$DO_RELEASE" == true && -n "$TAG" ]]; then
    ASSET_DIR="${MICA_RELEASE_ASSETS:-$HOME/mica-release-backup/ci-artifact-v0.1.2}"
    printf '==> 创建 GitHub Release %s（资产：%s）...\n' "$TAG" "$ASSET_DIR"
    gh release create "$TAG" -R SourceAstra/mica --target master \
        --title "Mica ${TAG}" \
        --notes-file "$BACKUP_META/release-body-${TAG}.md" \
        "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip" \
        "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip.sha256" \
        || printf '[提示] Release 可能已存在，跳过创建。\n'
fi

# ---- 5. Gitee 手动待办提示 ----
cat <<EOF

发布完成。Gitee 尚需网页手动操作（无 API 令牌）：
  1. 打开 https://gitee.com/chris_huo/mica/releases → 新建发行版 $TAG
  2. 上传附件：Mica-Setup-${VERSION}-x64.zip 与 .sha256
     （文件名一致后 latest.json 的 download_url 即自动生效）
  3. 校验: https://gitee.com/chris_huo/mica/raw/master/latest.json
EOF
