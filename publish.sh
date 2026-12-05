#!/usr/bin/env bash
# 一键发布（也是唯一会触发云构建的动作）：自动打 tag 上云 → 等 CI → 取产物 → 快照 → 双仓 → 双 Release。
#
#   ./publish.sh v0.1.3        # 发布指定版本（推荐）
#   ./publish.sh               # 发布当前版本（自动读 backend/mica/__init__.py）
#
# 机制：tag 未推私有仓时自动创建并推送——只有这一下会触发云上受保护构建；
# 工作区有未提交改动会拒绝发版（云上只编已提交代码）。
# 少用到的可选项：--dry-run 只验快照不上云；--repush-only 只重推双仓；--win32-zip <包> 跳过云构建
# 手动给包；--assets-dir <目录>；--skip-release 不发 Release。Gitee 令牌读 ~/.config/gitee/token。

set -euo pipefail

# 下载统一走本机 Clash（7890）：GitHub 直连路由实测仅 ~22KB/s，Clash 实测 ~1.67MB/s。
# Gitee 是国内站，显式绕开代理（no_proxy）。已有环境变量时尊重用户设置。
export HTTPS_PROXY="${HTTPS_PROXY:-http://127.0.0.1:7890}"
export HTTP_PROXY="${HTTP_PROXY:-http://127.0.0.1:7890}"
export NO_PROXY="${NO_PROXY:-gitee.com,.gitee.com,localhost,127.0.0.1}"

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PUBLIC_REMOTE_NAME="${PUBLIC_REMOTE_NAME:-public}"          # GitHub：SourceAstra/mica（ssh URL）
GITEE_REMOTE_NAME="${GITEE_REMOTE_NAME:-gitee}"             # Gitee：git@gitee.com:chris_huo/mica.git
GITEE_URL="git@gitee.com:chris_huo/mica.git"
GITEE_OWNER_REPO="chris_huo/mica"
CI_REPO="SourceAstra/mica-dev"
WORKTREE="${MICA_PUBLIC_WORKTREE:-$HOME/mica-public}"
BACKUP_META="${MICA_RELEASE_BACKUP:-$HOME/mica-release-backup}/meta"

DRY_RUN=false
DO_RELEASE=true
REPUSH_ONLY=false
SKIP_RELEASE=false
USE_CI=true
WIN32_ZIP=""
TAG=""
ASSET_DIR=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --repush-only) REPUSH_ONLY=true ;;
        --skip-release) SKIP_RELEASE=true; DO_RELEASE=false ;;
        --win32-zip) WIN32_ZIP="${2:?}"; USE_CI=false; shift ;;
        --assets-dir) ASSET_DIR="${2:?}"; shift ;;
        v[0-9]*|[0-9]*) TAG="$1" ;;
        *) printf '未知参数: %s\n用法: ./publish.sh [vX.Y.Z]\n' "$1" >&2; exit 1 ;;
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

# 未给版本号 → 读当前版本（__version__ 是唯一事实源）
if [[ -z "$TAG" ]]; then
    TAG="v$(python3 -c "import re,pathlib; t=pathlib.Path('$MICA_ROOT/backend/mica/__init__.py').read_text(); print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', t).group(1))")"
fi
VERSION="${TAG#v}"
ASSET_DIR="${ASSET_DIR:-$HOME/mica-release-backup/ci-artifacts/$TAG}"

# ---- 发布说明文件：优先仓库 docs/releases/<TAG>.md（随版入库），回退备份目录 ----
notes_file() {
    for cand in "$MICA_ROOT/docs/releases/${TAG}.md" \
                "${MICA_RELEASE_BACKUP:-$HOME/mica-release-backup}/meta/release-body-${TAG}.md"; do
        [[ -f "$cand" ]] && { printf '%s' "$cand"; return 0; }
    done
    return 1
}

# ---- CI 产物获取：等 tag 触发的受保护构建成功 → 下载 → 解包 → 包装 Setup.zip ----
fetch_linux_debs() {
    # GitHub Release 附带 Linux 双架构 .deb；Gitee 仅 win32（用户拍板），deb 不上 Gitee。
    local wf="build-linux.yml" run_id head_sha
    head_sha="$(git -C "$MICA_ROOT" rev-parse HEAD)"
    printf '==> 等待 Linux 双架构 CI（%s）...\n' "$wf"
    for _ in $(seq 1 60); do
        run_id="$(gh run list -R "$CI_REPO" -L 30 --workflow "$wf" --json databaseId,headBranch,headSha \
            --jq ".[] | select(.headBranch==\"$TAG\" and .headSha==\"$head_sha\") | .databaseId" 2>/dev/null | head -n1 || true)"
        [[ -n "$run_id" ]] && break
        sleep 15
    done
    [[ -n "$run_id" ]] || { printf '[提示] 没找到 Linux CI run，跳过 deb 附件\n'; return 0; }
    while true; do
        st="$(gh run view "$run_id" -R "$CI_REPO" --json status,conclusion -q '.status + ":" + (.conclusion // "pending")')"
        if [ "$st" = "completed:success" ]; then break; fi
        case "$st" in
            completed:*) printf '[提示] Linux CI 未成功: %s，deb 附件跳过\n' "$st"; return 0 ;;
        esac
        sleep 20
    done
    gh run download "$run_id" -R "$CI_REPO" -D "$ASSET_DIR/linux-raw" >/dev/null 2>&1 || { printf '[提示] deb 下载失败，跳过\n'; return 0; }
    find "$ASSET_DIR/linux-raw" -type f \( -name "*.deb" -o -name "*.sha256" \) -exec mv {} "$ASSET_DIR/" \;
    rm -rf "$ASSET_DIR/linux-raw"
    printf '    Linux deb 附件就绪: %s\n' "$(ls "$ASSET_DIR"/mica_*_"${VERSION}"_*.deb "$ASSET_DIR"/mica_*_*.deb 2>/dev/null | sort -u | xargs -n1 basename 2>/dev/null | tr '\n' ' ')"
}

ensure_tag_pushed() {
    # 上云开关：tag 未推私有仓则自动创建并推送（唯一会触发云构建的动作）。
    # 重发同版本（覆盖旧 image）：远端 tag 指向旧提交时强制重指到当前 HEAD，重新触发构建。
    [[ -n "$TAG" ]] || return 0
    local local_head remote_peeled
    local_head="$(git -C "$MICA_ROOT" rev-parse HEAD)"
    remote_peeled="$(git -C "$MICA_ROOT" ls-remote origin "refs/tags/$TAG^{}" 2>/dev/null | awk '{print $1}')"
    if [[ -z "$remote_peeled" ]]; then
        remote_peeled="$(git -C "$MICA_ROOT" ls-remote origin "refs/tags/$TAG" 2>/dev/null | awk '{print $1}')"
    fi
    if [[ -n "$remote_peeled" && "$remote_peeled" == "$local_head" ]]; then
        printf 'tag %s 已在私有仓且指向当前代码，等待其 CI...\n' "$TAG"
        return 0
    fi
    # 云上构建用的是「已提交的代码」：工作区有未提交改动直接拒绝，防止发布出旧逻辑。
    if ! git -C "$MICA_ROOT" diff --quiet || ! git -C "$MICA_ROOT" diff --cached --quiet; then
        printf '错误: 工作区有未提交改动——云上构建只编已提交代码，先提交再发布。\n' >&2
        git -C "$MICA_ROOT" status --short | head -8 >&2
        exit 1
    fi
    local remote_master
    remote_master="$(git -C "$MICA_ROOT" rev-parse origin/master 2>/dev/null || true)"
    if [[ "$local_head" != "$remote_master" ]]; then
        printf '==> 本地领先私有仓，先推送 master...\n'
        git -C "$MICA_ROOT" push origin master 2>&1 | tail -1
        git -C "$MICA_ROOT" fetch origin master -q 2>/dev/null || true
        remote_master="$(git -C "$MICA_ROOT" rev-parse origin/master 2>/dev/null || true)"
        [[ "$local_head" == "$remote_master" ]] || { printf '错误: master 推送后仍不一致，取消发版\n' >&2; exit 1; }
    fi
    if [[ -n "$remote_peeled" ]]; then
        printf '==> 重发同版本：tag %s 从 %s 重指到 %s（旧 CI 产物将被新构建覆盖）...\n' \
            "$TAG" "${remote_peeled:0:8}" "${local_head:0:8}"
    fi
    # 本地 -f 对齐 HEAD 是私有仓语义（该 tag 若指向更早位置，说明上次发版中断）；公有仓 tag 不走这里，无泄露风险。
    git -C "$MICA_ROOT" tag -f "$TAG" -m "Mica $TAG"
    git -C "$MICA_ROOT" push -f origin "refs/tags/$TAG" 2>&1 | tail -1
    printf '==> tag %s 已推送——云上受保护构建已触发（win32 + linux 双架构）。\n' "$TAG"
}

ci_fetch_artifact() {
    command -v gh >/dev/null || { printf '错误: --ci 需要 gh CLI\n' >&2; return 1; }
    mkdir -p "$ASSET_DIR"
    local run_id head_sha
    head_sha="$(git -C "$MICA_ROOT" rev-parse HEAD)"
    printf '==> 等待 CI（%s @ %s = %s）...\n' "build-win32.yml" "$TAG" "${head_sha:0:8}"
    for _ in $(seq 1 60); do   # 最多等 15 分钟
        # 按 commit sha 精确匹配本次发版的 run——同 tag 的历史 run（旧代码）绝不误取
        run_id="$(gh run list -R "$CI_REPO" -L 30 --json databaseId,headBranch,headSha \
            --jq ".[] | select(.headBranch==\"$TAG\" and .headSha==\"$head_sha\") | .databaseId" 2>/dev/null | head -n1 || true)"
        [[ -n "$run_id" ]] && break
        sleep 15
    done
    [[ -n "$run_id" ]] || { printf '错误: 没找到 %s（%s）触发的 CI run（tag 推了吗？）\n' "$TAG" "${head_sha:0:8}" >&2; return 1; }
    # 只认「完成且成功」；完成但失败/取消才报错。不在 until 条件里二次查询——那次查询
    # 与循环体之间存在竞态（查询瞬间运行中、循环体瞬间完成成功会被误判失败）。
    while true; do
        st="$(gh run view "$run_id" -R "$CI_REPO" --json status,conclusion -q '.status + ":" + (.conclusion // "pending")')"
        if [ "$st" = "completed:success" ]; then break; fi
        case "$st" in
            completed:*) printf 'CI 未成功: %s\n' "$st" >&2; return 1 ;;
        esac
        sleep 20
    done
    printf 'CI 成功（run %s），下载产物...\n' "$run_id"
    gh run download "$run_id" -R "$CI_REPO" -D "$ASSET_DIR/raw"
    # artifact 里：mica-<v>-win32.zip / Mica-Setup-<v>-x64.exe（裸 exe，需包装）+ 各自 sha256
    find "$ASSET_DIR/raw" -type f \( -name "*.zip" -o -name "*.exe" -o -name "*.sha256" \) -exec mv {} "$ASSET_DIR/" \;
    rm -rf "$ASSET_DIR/raw"
    fetch_linux_debs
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
    git -C "$MICA_ROOT" push --force "$remote" "$refspec" 2>&1 | grep -vE "^remote:|To |new branch|up to date|Everything|forced-update|^ \* " || true
}

# Gitee 专用分支：public-dist + 一层「国内镜像说明」README 提交（GitHub 的 README 保持原样）。
# 用 plumbing 组树，不动工作树、不切分支；树无变化时复用已有分支提交（幂等）。
build_gitee_branch() {
    local tmp_index tmp_readme base_tree readme_blob new_tree new_commit
    tmp_index="$(mktemp "${TMPDIR:-/tmp}/mica-gitee-index.XXXXXX")"
    tmp_readme="$(mktemp "${TMPDIR:-/tmp}/mica-gitee-readme.XXXXXX")"
    {
        cat <<'EOF'
> **🇨🇳 Gitee 国内镜像**：本仓库是 Mica 的国内镜像仓，主要用于**安装包直连下载**（页面右侧 Releases）。
> 项目主页与开源代码（前端等）在 GitHub 主仓：**https://github.com/SourceAstra/mica**，Issues / 源码浏览请移步主仓。
> 后端以编译形态随安装包分发（GitHub 与 Gitee 两端一致），许可详见下方「许可协议」。

---

EOF
        cat "$WORKTREE/README.md"
    } >"$tmp_readme"
    base_tree="$(git -C "$MICA_ROOT" rev-parse "public-dist^{tree}")"
    readme_blob="$(GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" hash-object -w "$tmp_readme")"
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" read-tree "$base_tree"
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" update-index --cacheinfo 100644,"$readme_blob",README.md
    new_tree="$(GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" write-tree)"
    rm -f "$tmp_index" "$tmp_readme"
    if [[ "$(git -C "$MICA_ROOT" rev-parse --verify -q gitee-dist^{tree} 2>/dev/null || true)" == "$new_tree" ]]; then
        printf 'Gitee 分支已是最新（镜像说明就绪）。\n'
        return 0
    fi
    new_commit="$(git -C "$MICA_ROOT" commit-tree "$new_tree" -p "$(git -C "$MICA_ROOT" rev-parse public-dist)" -m "docs: gitee mirror notice — project home and sources on GitHub")"
    git -C "$MICA_ROOT" update-ref refs/heads/gitee-dist "$new_commit"
    printf '已构建 Gitee 分支（镜像说明 README）: %s\n' "${new_commit:0:8}"
}

push_tag() {
    # ⚠️ 绝不推送本地 refs/tags/$tag：本地 tag 与私有开发仓共享（worktree 同 refs），
    # 指向的是含全部后端源码的私有历史——推上公开仓等于泄露源码。
    # Gitee 侧把 gitee-dist 分支尖推成远端轻量 tag；GitHub 侧由 gh release --target master 管理，勿在此推。
    local remote="$1" tag="$2"
    [[ "$remote" == "$GITEE_REMOTE_NAME" ]] || { printf '（跳过 %s 的 tag 推送：GitHub tag 由 gh release 管理）\n' "$remote"; return 0; }
    git -C "$MICA_ROOT" push "$remote" ":refs/tags/$tag" 2>/dev/null || true
    git -C "$MICA_ROOT" push "$remote" "refs/heads/gitee-dist:refs/tags/$tag" 2>&1 | tail -1
}

github_release() {
    local notes; notes="$(notes_file || true)"
    printf '==> GitHub Release %s（资产: %s）...\n' "$TAG" "$ASSET_DIR"
    # Gitee 仅 win32；GitHub 额外附带 Linux 双架构 .deb（如有）
    local -a assets=("$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip" "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip.sha256")
    local d
    for d in "$ASSET_DIR"/mica_*_*.deb; do
        [[ -e "$d" ]] || continue
        assets+=("$d" "$d.sha256")
    done
    if gh release view "$TAG" -R SourceAstra/mica >/dev/null 2>&1; then
        # 重发覆盖：更新正文 + --clobber 覆盖同名资产
        gh release edit "$TAG" -R SourceAstra/mica ${notes:+--notes-file "$notes"} >/dev/null 2>&1 || true
        gh release upload "$TAG" -R SourceAstra/mica --clobber "${assets[@]}" && \
            printf '    已覆盖上传 %s 个资产\n' "${#assets[@]}"
        return 0
    fi
    gh release create "$TAG" -R SourceAstra/mica --target master \
        --title "Mica ${TAG}" ${notes:+--notes-file "$notes"} \
        "${assets[@]}" \
        || printf '[提示] Release 可能已存在，跳过创建。\n'
}

gitee_release_api() {
    [[ -n "$TAG" ]] || { printf '[gitee] 未指定 --tag，跳过 API 发行版\n'; return 1; }
    local notes; notes="$(notes_file || echo '')"
    local token; token="$(gitee_token)"
    if [[ -z "$token" ]]; then return 1; fi
    printf '==> Gitee API 创建发行版 %s ...\n' "$TAG"
    # 重发覆盖：旧发行版（含旧附件）整体删除后重建
    local old_id
    old_id="$(curl --noproxy '*' -sS -m 20 "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/tags/${TAG}?access_token=${token}" \
        | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["id"])
except Exception: print("")' 2>/dev/null)" || old_id=""
    if [[ -n "$old_id" ]]; then
        printf '    旧发行版 id=%s 存在，删除后重建（覆盖旧 image）...\n' "$old_id"
        curl --noproxy '*' -sS -m 30 -X DELETE \
            "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/${old_id}?access_token=${token}" >/dev/null 2>&1 || true
    fi
    # ⚠️ 令牌必须走 query 参数：放 JSON 体里 Gitee 会报误导性的 40001「登录失效」。
    local resp release_id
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
    build_gitee_branch
    printf '==> 重推现有快照到两仓...\n'
    push_branch "$PUBLIC_REMOTE_NAME"
    push_branch "$GITEE_REMOTE_NAME" "gitee-dist:master"
    [[ -z "$TAG" ]] || push_tag "$GITEE_REMOTE_NAME" "$TAG"
    printf '重推完成。\n'
    exit 0
fi

# ---- 1. 上云开关与产物获取 ----
if [[ "$DRY_RUN" == true ]]; then
    # dry-run 只验快照，绝不打 tag、绝不触发云构建。
    "$MICA_ROOT/publish_public.sh" --dry-run ${WIN32_ZIP:+--win32-zip "$WIN32_ZIP"}
    exit 0
fi
if [[ "$USE_CI" == true && -z "$WIN32_ZIP" ]]; then
    ensure_tag_pushed
    ci_fetch_artifact
    WIN32_ZIP="$ASSET_DIR/mica-${VERSION}-win32.zip"
fi
[[ -n "$WIN32_ZIP" && -s "$WIN32_ZIP" ]] || { printf '错误: 未找到受保护 win32 包: %s\n' "${WIN32_ZIP:-<空>}" >&2; exit 1; }

# ---- 2. 构建快照（导出/剔除/注入/防呆/提交）并推 GitHub ----
"$MICA_ROOT/publish_public.sh" --win32-zip "$WIN32_ZIP" ${TAG:+--tag "$TAG"}

# ---- 3. latest.json（Gitee 更新清单；GitHub master 同步携带，无害） ----
write_latest_json
git -C "$WORKTREE" add latest.json
if ! git -C "$WORKTREE" diff --cached --quiet; then
    git -C "$WORKTREE" commit -q -m "dist: latest.json update manifest for $TAG"
    printf '已写入 latest.json（version=%s）\n' "$VERSION"
fi

# ---- 4. 推送双仓（Gitee 走带镜像说明的专用分支） ----
printf '==> 推送 GitHub（%s）...\n' "$PUBLIC_REMOTE_NAME"
push_branch "$PUBLIC_REMOTE_NAME"
build_gitee_branch
printf '==> 推送 Gitee（%s）...\n' "$GITEE_REMOTE_NAME"
push_branch "$GITEE_REMOTE_NAME" "gitee-dist:master"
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

printf '\n发布完成：%s\n  GitHub: https://github.com/SourceAstra/mica\n  Gitee:  https://gitee.com/%s\n' "$TAG" "$GITEE_OWNER_REPO"
