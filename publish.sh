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

# ---- 5. Gitee Release（有令牌全自动，无令牌打印手动待办） ----
# 令牌来源（按序）：环境变量 GITEE_TOKEN → ~/.config/gitee/token（跨项目共享，600 权限）
# → ~/.config/mica/gitee_token（mica 专用）。网页生成：设置 → 安全设置 → 私人令牌，勾 projects + releases。
GITEE_TOKEN="${GITEE_TOKEN:-}"
for _tf in "${MICA_GITEE_TOKEN_FILE:-$HOME/.config/mica/gitee_token}" "$HOME/.config/gitee/token"; do
    if [[ -z "$GITEE_TOKEN" && -s "$_tf" ]]; then
        GITEE_TOKEN="$(head -n1 "$_tf" | tr -d '[:space:]')"
    fi
done
VERSION="${VERSION:-${TAG#v}}"

gitee_release_api() {
    [[ -n "$TAG" ]] || { printf '[gitee] 未指定 --tag，跳过 API 发行版\n'; return 1; }
    local notes="$BACKUP_META/release-body-${TAG}.md"
    [[ -f "$notes" ]] || notes="/dev/null"
    printf '==> Gitee API 创建发行版 %s ...\n' "$TAG"
    local resp release_id
    # ⚠️ 令牌必须走 query 参数：放 JSON 体里 Gitee 会报误导性的 40001「登录失效」。
    resp="$(curl --noproxy '*' -sS -m 60 -X POST "https://gitee.com/api/v5/repos/chris_huo/mica/releases?access_token=${GITEE_TOKEN}" \
        -H "Content-Type: application/json" \
        -d "$(python3 - "$TAG" "$notes" <<'PY'
import json, sys
tag, notes_path = sys.argv[1], sys.argv[2]
try:
    body = open(notes_path, encoding="utf-8").read()
except OSError:
    body = ""
print(json.dumps({"tag_name": tag, "name": f"Mica {tag}", "body": body,
                  "prerelease": False, "target_commitish": "master"}))
PY
)" 2>&1)" || { printf '[gitee] 创建请求失败: %s\n' "$resp" | cut -c1-200; return 1; }
    release_id="$(printf '%s' "$resp" | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["id"])
except Exception: print("")' 2>/dev/null)" || release_id=""
    if [[ -z "$release_id" ]]; then
        printf '[gitee] 发行版创建未成功（可能已存在或令牌权限不足）: %s\n' "$(printf '%s' "$resp" | head -c 200)"
        return 1
    fi
    printf '    发行版 id=%s，上传附件...\n' "$release_id"
    local ok=true
    for asset in "Mica-Setup-${VERSION}-x64.zip" "Mica-Setup-${VERSION}-x64.zip.sha256"; do
        local f="${MICA_RELEASE_ASSETS:-$HOME/mica-release-backup/ci-artifact-v0.1.2}/$asset"
        if [[ -s "$f" ]] && curl --noproxy '*' -sS -m 900 -X POST \
            "https://gitee.com/api/v5/repos/chris_huo/mica/releases/${release_id}/attach_files?access_token=${GITEE_TOKEN}" \
            -H "Content-Type: multipart/form-data" \
            -F "file=@${f}" >/dev/null 2>&1; then
            printf '    已上传 %s\n' "$asset"
        else
            printf '    [失败] %s 上传失败（大小/网络/权限），走手动兜底\n' "$asset"; ok=false
        fi
    done
    curl --noproxy '*' -fsS -m 20 "https://gitee.com/api/v5/repos/chris_huo/mica/releases/tags/${TAG}" >/dev/null 2>&1 \
        && printf '    校验通过: https://gitee.com/chris_huo/mica/releases/tag/%s\n' "$TAG" \
        || { [[ "$ok" == true ]] && printf '    [提示] 校验读取失败，请网页确认附件\n'; }
    $ok
}

if gitee_release_api; then
    printf 'Gitee 发行版全自动完成。\n'
else
    cat <<EOF

[Gitee 手动兜底] 无令牌或 API 失败，网页操作（约 1 分钟）：
  1. https://gitee.com/chris_huo/mica/releases → 新建发行版 $TAG
  2. 上传 ~/mica-release-backup/ci-artifact-v0.1.2/ 下的
     Mica-Setup-${VERSION}-x64.zip 与 Mica-Setup-${VERSION}-x64.zip.sha256
  3. 想全自动：Gitee 网页生成私人令牌（勾选 projects + releases），
     存到 ~/.config/mica/gitee_token（chmod 600）或 export GITEE_TOKEN=...
     校验: https://gitee.com/chris_huo/mica/raw/master/latest.json
EOF
fi
