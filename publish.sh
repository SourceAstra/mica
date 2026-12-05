#!/usr/bin/env bash
# 一键发布：构建公开快照 → GitHub（SourceAstra/mica）+ Gitee（chris_huo/mica）双仓同步 + 双仓 Release。
#
# 常规发布三步（详见仓库根 RELEASE.md）:
#   1. 写发布说明 docs/releases/vX.Y.Z.md，改版本号（release_bump.sh 可代劳 3 处），补 CHANGELOG/RELEASE_NOTES，提交并打 tag 推私有仓
#   2. 等 CI（tag push 自动触发受保护 win32 构建）
#   3. ./publish.sh --tag vX.Y.Z --ci --release     # 自动取 CI 产物→快照→双仓→双 Release
#
# 用法:
#   ./publish.sh --tag v0.1.3 --ci --release          # 全自动：取 CI 产物 + 推双仓 + 发双仓 Release
#   ./publish.sh --tag v0.1.3 --win32-zip <包>        # 手动给包（不 --release 则不发 Release）
#   ./publish.sh --repush-only                        # 重推现有快照
#   ./publish.sh --dry-run                            # 只构建+防呆
#
# 令牌: Gitee 用 ~/.config/gitee/token（跨项目共享）；GitHub 用 gh 登录态。

set -euo pipefail

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PUBLIC_REMOTE_NAME="${PUBLIC_REMOTE_NAME:-public}"          # GitHub：SourceAstra/mica（ssh URL）
GITEE_REMOTE_NAME="${GITEE_REMOTE_NAME:-gitee}"             # Gitee：git@gitee.com:chris_huo/mica.git
GITEE_URL="git@gitee.com:chris_huo/mica.git"
GITEE_OWNER_REPO="chris_huo/mica"
CI_REPO="SourceAstra/mica-dev"
WORKTREE="${MICA_PUBLIC_WORKTREE:-$HOME/mica-public}"
BACKUP_META="${MICA_RELEASE_BACKUP:-$HOME/mica-release-backup}/meta"

DRY_RUN=false
DO_RELEASE=false
REPUSH_ONLY=false
USE_CI=false
WIN32_ZIP=""
TAG=""
ASSET_DIR=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --release) DO_RELEASE=true ;;
        --repush-only) REPUSH_ONLY=true ;;
        --ci) USE_CI=true ;;
        --win32-zip) WIN32_ZIP="${2:?}"; shift ;;
        --assets-dir) ASSET_DIR="${2:?}"; shift ;;
        --tag) TAG="${2:?}"; shift ;;
        *) printf '未知参数: %s\n' "$1" >&2; exit 1 ;;
    esac
    shift
done

ensure_remotes() {
    local url
    url="$(git -C "$MICA_ROOT" remote get-url "$PUBLIC_REMOTE_NAME" 2>/dev/null || true)"
    [[ -n "$url" ]] || git -C "$MICA_ROOT" remote add "$PUBLIC_REMOTE_NAME" "ssh://git@ssh.github.com:443/SourceAstra/mica.git"
    url="$(git -C "$MICA_ROOT" remote get-url "$GITEE_REMOTE_NAME" 2>/dev/null || true)"
    [[ -n "$url" ]] || git -C "$MICA_ROOT" remote add "$GITEE_REMOTE_NAME" "$GITEE_URL"
}

VERSION="${TAG#v}"
[[ -n "$VERSION" ]] || VERSION="$(python3 -c "import re,pathlib; t=pathlib.Path('$MICA_ROOT/backend/mica/__init__.py').read_text(); print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', t).group(1))")"
[[ -n "$TAG" ]] && ASSET_DIR="${ASSET_DIR:-$HOME/mica-release-backup/ci-artifacts/$TAG}"

# ---- 发布说明文件：优先仓库 docs/releases/<TAG>.md（随版入库），回退备份目录 ----
notes_file() {
    for cand in "$MICA_ROOT/docs/releases/${TAG}.md" \
                "${MICA_RELEASE_BACKUP:-$HOME/mica-release-backup}/meta/release-body-${TAG}.md"; do
        [[ -f "$cand" ]] && { printf '%s' "$cand"; return 0; }
    done
    return 1
}

# ---- CI 产物获取：等 tag 触发的受保护构建成功 → 下载 → 解包 → 包装 Setup.zip ----
ci_fetch_artifact() {
    command -v gh >/dev/null || { printf '错误: --ci 需要 gh CLI\n' >&2; return 1; }
    mkdir -p "$ASSET_DIR"
    local run_id
    printf '==> 等待 CI（%s @ %s）...\n' "build-win32.yml" "$TAG"
    for _ in $(seq 1 60); do   # 最多等 15 分钟
        run_id="$(gh run list -R "$CI_REPO" -L 30 --json databaseId,headBranch,status,conclusion \
            --jq ".[] | select(.headBranch==\"$TAG\") | .databaseId" 2>/dev/null | head -n1 || true)"
        [[ -n "$run_id" ]] && break
        sleep 15
    done
    [[ -n "$run_id" ]] || { printf '错误: 没找到 %s 触发的 CI run（tag 推了吗？）\n' "$TAG" >&2; return 1; }
    until [ "$(gh run view "$run_id" -R "$CI_REPO" --json status,conclusion -q '.status + ":" + (.conclusion // "pending")')" = "completed:success" ]; do
        st="$(gh run view "$run_id" -R "$CI_REPO" --json status,conclusion -q '.status + ":" + (.conclusion // "pending")')"
        case "$st" in completed:*) printf 'CI 未成功: %s\n' "$st" >&2; return 1 ;; esac
        sleep 20
    done
    printf 'CI 成功（run %s），下载产物...\n' "$run_id"
    gh run download "$run_id" -R "$CI_REPO" -D "$ASSET_DIR/raw"
    # artifact 里：mica-<v>-win32.zip / Mica-Setup-<v>-x64.exe（裸 exe，需包装）+ 各自 sha256
    find "$ASSET_DIR/raw" -type f \( -name "*.zip" -o -name "*.exe" -o -name "*.sha256" \) -exec mv {} "$ASSET_DIR/" \;
    rm -rf "$ASSET_DIR/raw"
    local setup_exe="$ASSET_DIR/Mica-Setup-${VERSION}-x64.exe"
    if [[ -s "$setup_exe" && ! -s "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip" ]]; then
        # 发行资产形态：Setup.exe 外包一层 zip（裸 exe 勿直接发）
        python3 - "$ASSET_DIR" "$VERSION" <<'PY'
import hashlib, sys, zipfile
from pathlib import Path
src, version = Path(sys.argv[1]), sys.argv[2]
exe = src / f"Mica-Setup-{version}-x64.exe"
out = src / f"Mica-Setup-{version}-x64.zip"
with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as zf:
    zf.write(exe, arcname=exe.name)   # arcname 必须裸文件名，否则包内出现绝对路径
Path(str(out) + ".sha256").write_text(f"{hashlib.sha256(out.read_bytes()).hexdigest()}  {out.name}\n", encoding="utf-8")
print("wrapped:", out.name)
PY
    fi
}

gitee_token() {
    local t="${GITEE_TOKEN:-}"
    for _tf in "${MICA_GITEE_TOKEN_FILE:-$HOME/.config/mica/gitee_token}" "$HOME/.config/gitee/token"; do
        if [[ -z "$t" && -s "$_tf" ]]; then t="$(head -n1 "$_tf" | tr -d '[:space:]')"; fi
    done
    printf '%s' "$t"
}

write_latest_json() {
    # 关于页「检查更新」Gitee 优先读 raw/master/latest.json：仅需 version + download_url。
    local download_url="https://gitee.com/$GITEE_OWNER_REPO/releases/download/${TAG}/Mica-Setup-${VERSION}-x64.zip"
    python3 - "$WORKTREE/latest.json" "$VERSION" "$download_url" <<'PY'
import json, sys
from datetime import date
path, version, url = sys.argv[1], sys.argv[2], sys.argv[3]
payload = {"version": version, "date": date.today().isoformat(), "download_url": url}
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

github_release() {
    local notes; notes="$(notes_file || true)"
    [[ -n "$notes" ]] || { printf '未找到 %s 发布说明（GitHub Release 用简洁标题）\n' "$TAG"; }
    printf '==> GitHub Release %s（资产: %s）...\n' "$TAG" "$ASSET_DIR"
    gh release create "$TAG" -R SourceAstra/mica --target master \
        --title "Mica ${TAG}" ${notes:+--notes-file "$notes"} \
        "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip" \
        "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip.sha256" \
        || printf '[提示] Release 可能已存在，跳过创建。\n'
}

gitee_release_api() {
    local notes; notes="$(notes_file || echo '')"
    local token; token="$(gitee_token)"
    if [[ -z "$token" ]]; then return 1; fi
    [[ -n "$TAG" ]] || { printf '[gitee] 未指定 --tag，跳过 API 发行版\n'; return 1; }
    printf '==> Gitee API 创建发行版 %s ...\n' "$TAG"
    local resp release_id
    # ⚠️ 令牌必须走 query 参数：放 JSON 体里 Gitee 会报误导性的 40001「登录失效」。
    resp="$(curl --noproxy '*' -sS -m 60 -X POST "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases?access_token=${token}" \
        -H "Content-Type: application/json" \
        -d "$(NOTES="$notes" python3 - "$TAG" <<'PY'
import json, os, sys
tag = sys.argv[1]
try:
    body = open(os.environ["NOTES"], encoding="utf-8").read()
except (OSError, KeyError):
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
        local f="$ASSET_DIR/$asset"
        if [[ -s "$f" ]] && curl --noproxy '*' -sS -m 900 -X POST \
            "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/${release_id}/attach_files?access_token=${token}" \
            -H "Content-Type: multipart/form-data" \
            -F "file=@${f}" >/dev/null 2>&1; then
            printf '    已上传 %s\n' "$asset"
        else
            printf '    [失败] %s 上传失败（大小/网络/权限），走手动兜底\n' "$asset"; ok=false
        fi
    done
    curl --noproxy '*' -fsS -m 20 "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/tags/${TAG}" >/dev/null 2>&1 \
        && printf '    校验通过: https://gitee.com/%s/releases/tag/%s\n' "$GITEE_OWNER_REPO" "$TAG" \
        || { [[ "$ok" == true ]] && printf '    [提示] 校验读取失败，请网页确认附件\n'; }
    $ok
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

# ---- 1. 准备 win32 受保护包 ----
if [[ "$USE_CI" == true ]]; then
    ci_fetch_artifact
    [[ -z "$WIN32_ZIP" ]] && WIN32_ZIP="$ASSET_DIR/mica-${VERSION}-win32.zip"
fi
if [[ "$DRY_RUN" == true ]]; then
    "$MICA_ROOT/publish_public.sh" --dry-run ${WIN32_ZIP:+--win32-zip "$WIN32_ZIP"}
    exit 0
fi
[[ -n "$WIN32_ZIP" ]] || { printf '错误: 需要 --ci 或 --win32-zip 指定受保护 win32 包\n' >&2; exit 1; }
[[ -s "$WIN32_ZIP" ]] || { printf '错误: 包不存在: %s\n' "$WIN32_ZIP" >&2; exit 1; }

# ---- 2. 构建快照（导出/剔除/注入/防呆/提交）并推 GitHub ----
"$MICA_ROOT/publish_public.sh" --win32-zip "$WIN32_ZIP" ${TAG:+--tag "$TAG"}

# ---- 3. latest.json（Gitee 更新清单；GitHub master 同步携带，无害） ----
write_latest_json
git -C "$WORKTREE" add latest.json
if ! git -C "$WORKTREE" diff --cached --quiet; then
    git -C "$WORKTREE" commit -q -m "dist: latest.json update manifest for $TAG"
    printf '已写入 latest.json（version=%s）\n' "$VERSION"
fi

# ---- 4. 推送双仓 ----
printf '==> 推送 GitHub（%s）...\n' "$PUBLIC_REMOTE_NAME"
push_branch "$PUBLIC_REMOTE_NAME"
printf '==> 推送 Gitee（%s）...\n' "$GITEE_REMOTE_NAME"
push_branch "$GITEE_REMOTE_NAME"
if [[ -n "$TAG" ]]; then
    push_tag "$GITEE_REMOTE_NAME" "$TAG"   # GitHub 的 tag/Release 由 gh release --target master 负责
fi

# ---- 5. 双仓 Release（可选） ----
if [[ "$DO_RELEASE" == true && -n "$TAG" ]]; then
    github_release
    if ! gitee_release_api; then
        cat <<EOF

[Gitee 手动兜底] 无令牌或 API 失败，网页操作（约 1 分钟）：
  1. https://gitee.com/$GITEE_OWNER_REPO/releases → 新建发行版 $TAG
  2. 上传 $ASSET_DIR 下的 Mica-Setup-${VERSION}-x64.zip 与 .sha256
EOF
    fi
fi

printf '\n发布完成：%s\n  GitHub: https://github.com/SourceAstra/mica (Release %s)\n  Gitee:  https://gitee.com/%s (Release %s)\n' \
    "$TAG" "${DO_RELEASE:+$TAG}" "$GITEE_OWNER_REPO" "${DO_RELEASE:+$TAG}"
