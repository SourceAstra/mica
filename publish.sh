#!/usr/bin/env bash
# 一键发布（本地全量线 + 发布过滤架构）：本地 master 含私有 docs（/.private-paths 清单），
# 推 GitHub/Gitee 前一律滤除私有路径构造公共快照（父提交取远端公共尖，防本地私有历史混入血统）。
#
#   ./publish.sh v0.1.3        # 发布指定版本（推荐）
#   ./publish.sh               # 版本号自动读当前版本
#
# 前置：
#   1. 工作区已提交（发布内容=已提交代码）
#   2. dist/ 里有本机 ./build.sh 产出的安装包：
#      dist/Mica-Setup-<v>-x64.zip(+.sha256) 与 dist/mica_<v>_amd64.deb(+.sha256)
#      （缺失时先 ./build.sh —— 不在本脚本内代跑构建）
# GitHub 访问走本机代理；Gitee 国内站直连（no_proxy）。
# GitHub Release 附 win32 + linux 安装包；Gitee Release 仅 win32（国内下载）。
# Gitee 仓库不含源码（仅文档/前端浏览与下载入口），完整源码以 GitHub 主仓为准。
# ⚠️ 手动 git push origin/gitee 会被 pre-push hook 拦截——公开推送只准走本脚本。

set -euo pipefail

MICA_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
GITHUB_REMOTE="${GITHUB_REMOTE:-origin}"                    # SourceAstra/mica（ssh URL，全源码主仓）
GITEE_REMOTE="${GITEE_REMOTE_NAME:-gitee}"                  # chris_huo/mica（镜像：不含源码）
GITHUB_OWNER_REPO="SourceAstra/mica"
GITEE_OWNER_REPO="chris_huo/mica"
SNAPSHOT_BRANCH="gitee-dist"                                # Gitee 过滤快照分支（无后端源码 + 镜像说明）

SKIP_RELEASE=false
DRY_RUN=false
REPUSH_ONLY=false
TAG=""

# ── 发布守卫（2026-12-05 教训）───────────────────────────────
# publish 一律从 refs/heads/master 派生。首次 v0.1.0 发布即因 master 缺发布提交，
# 推出去一个旧代码的 tag，且输出 "Everything up-to-date" 极具误导性。
# 2026-12-06 起单线工作流：日常开发直接在 master 上，此守卫兜底防旧 tag：
ensure_release_is_on_master() {
    local fail=0
    # 1) 工作树必须干净（发布内容 = 已提交代码）
    if ! git -C "$MICA_ROOT" diff --quiet || ! git -C "$MICA_ROOT" diff --cached --quiet; then
        printf '✗ 拒发：工作区有未提交改动（发布内容必须先提交）\n' >&2
        git -C "$MICA_ROOT" status --short | head -10 >&2
        fail=1
    fi
    # 2) master 上必须是这个版本
    local master_version
    master_version="$(git -C "$MICA_ROOT" show "refs/heads/master:backend/mica/__init__.py" 2>/dev/null \
        | python3 -c "import re,sys; m=re.search(r'__version__\s*=\s*\"([^\"]+)\"', sys.stdin.read()); print(m.group(1) if m else '')")" || true
    if [[ "$master_version" != "$VERSION" ]]; then
        printf '✗ 拒发：master 上的版本是 %s，不是要发布的 %s。\n' "${master_version:-<读取失败>}" "$VERSION" >&2
        printf '  发布一律从 refs/heads/master 派生。单线工作流下请直接在 master 上提交发布内容。\n' >&2
        fail=1
    fi
    # 3) 发行说明必须在公开线上
    if ! git -C "$MICA_ROOT" cat-file -e "refs/heads/master:docs/releases/$TAG.md" 2>/dev/null; then
        printf '✗ 拒发：master 上没有 docs/releases/%s.md（发行说明也要在公开线）\n' "$TAG" >&2
        fail=1
    fi
    # 4) 分支提示（不拦，但让人知道派生源是 master）
    local branch
    branch="$(git -C "$MICA_ROOT" branch --show-current)"
    if [[ "$branch" != "master" ]]; then
        printf 'ℹ 当前分支 %s；tag 与 Gitee 快照将从 refs/heads/master 派生（版本一致性已校验通过）\n' "$branch" >&2
    fi
    [[ "$fail" -eq 0 ]] || exit 1
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) DRY_RUN=true ;;
        --skip-release) SKIP_RELEASE=true ;;
        --repush-only) REPUSH_ONLY=true ;;
        --snapshot) SNAPSHOT_ONLY=true ;;
        v[0-9]*|[0-9]*) TAG="$1" ;;
        *) printf '未知参数: %s\n用法: ./publish.sh [vX.Y.Z]\n' "$1" >&2; exit 1 ;;
    esac
    shift
done

# 版本号：位置参数优先，否则读唯一事实源
if [[ -z "$TAG" ]]; then
    TAG="v$(python3 -c "import re,pathlib; t=pathlib.Path('$MICA_ROOT/backend/mica/__init__.py').read_text(); print(re.search(r'__version__\s*=\s*\"([^\"]+)\"', t).group(1))")"
fi
VERSION="${TAG#v}"
ASSET_DIR="$MICA_ROOT/dist"

ensure_release_is_on_master

# --dry-run = 只跑守卫与预演，绝不做任何推送/发布（此前该开关只被赋值从未被读取，--dry-run 实际全量推送过）。
if [[ "$DRY_RUN" == true ]]; then
    printf '[dry-run] 守卫通过。将执行：构造公共快照（本地 master 滤除 /.private-paths）推 GitHub → tag %s 重指公共提交 → GitHub Release v%s（4 资产）→ Gitee 快照（同滤私有，无源码）+Release（win32）→ 更新 latest.json。\n[dry-run] 本次未做任何改动。\n' "$TAG" "$VERSION"
    exit 0
fi

# 本脚本内的推送都是过滤后的公共内容，放行 pre-push hook。
export MICA_ALLOW_PUBLIC_PUSH=1

ensure_remotes() {
    git -C "$MICA_ROOT" remote get-url "$GITHUB_REMOTE" >/dev/null 2>&1 || \
        git -C "$MICA_ROOT" remote add "$GITHUB_REMOTE" "ssh://git@ssh.github.com:443/$GITHUB_OWNER_REPO.git"
    git -C "$MICA_ROOT" remote get-url "$GITEE_REMOTE" >/dev/null 2>&1 || \
        git -C "$MICA_ROOT" remote add "$GITEE_REMOTE" "git@gitee.com:$GITEE_OWNER_REPO.git"
}

gitee_token() {
    local t="${GITEE_TOKEN:-}"
    for _tf in "$HOME/.config/gitee/token"; do
        if [[ -z "$t" && -s "$_tf" ]]; then t="$(head -n1 "$_tf" | tr -d '[:space:]')"; fi
    done
    printf '%s' "$t"
}

write_latest_json() {
    # 「检查更新」与右下角更新弹窗读 raw/master/latest.json：分平台安装包直链 + 本次更新说明。
    local download_url="https://gitee.com/$GITEE_OWNER_REPO/releases/download/${TAG}/Mica-Setup-${VERSION}-x64.zip"
    python3 - "$MICA_ROOT/latest.json" "$VERSION" "$download_url" \
        "https://github.com/$GITHUB_OWNER_REPO/releases/download/${TAG}" "$(notes_file || true)" \
        "$ASSET_DIR"/mica_${VERSION}_*.deb <<'PY'
import json, sys
from datetime import date
from pathlib import Path
path, version, win_url, github_base, notes, *debs = sys.argv[1:]
assets = {"win32-x64": win_url}
for deb in debs:
    if Path(deb).is_file():  # 按 dist 实际产物登记，没出的架构不给直链
        assets[f"linux-{Path(deb).stem.rsplit('_', 1)[1]}"] = f"{github_base}/{Path(deb).name}"
notes_path = Path(notes) if notes else None
payload = {
    "version": version, "date": date.today().isoformat(), "download_url": win_url,
    "assets": assets, "notes": notes_path.read_text(encoding="utf-8") if notes_path and notes_path.is_file() else "",
}
with open(path, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
PY
}

notes_file() {
    for cand in "$MICA_ROOT/docs/releases/${TAG}.md" \
                "${MICA_RELEASE_BACKUP:-$HOME/mica-release-backup}/meta/release-body-${TAG}.md"; do
        [[ -f "$cand" ]] && { printf '%s' "$cand"; return 0; }
    done
    return 1
}

github_release() {
    local notes; notes="$(notes_file || true)"
    local -a assets=(
        "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip"
        "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip.sha256"
    )
    local d
    for d in "$ASSET_DIR"/mica_${VERSION}_*.deb; do
        [[ -e "$d" ]] || continue
        assets+=("$d" "$d.sha256")
    done
    printf '==> GitHub Release %s（%s 个资产）...\n' "$TAG" "${#assets[@]}"
    if gh release view "$TAG" -R "$GITHUB_OWNER_REPO" >/dev/null 2>&1; then
        gh release edit "$TAG" -R "$GITHUB_OWNER_REPO" ${notes:+--notes-file "$notes"} --latest >/dev/null 2>&1 || true
        gh release upload "$TAG" -R "$GITHUB_OWNER_REPO" --clobber "${assets[@]}" && \
            printf '    已覆盖上传 %s 个资产\n' "${#assets[@]}"
    else
        gh release create "$TAG" -R "$GITHUB_OWNER_REPO" --target master --latest \
            --title "Mica ${TAG}" ${notes:+--notes-file "$notes"} "${assets[@]}"
    fi
}

gitee_release_api() {
    local notes; notes="$(notes_file || echo '')"
    local token; token="$(gitee_token)"
    if [[ -z "$token" ]]; then return 1; fi
    printf '==> Gitee 发行版 %s（覆盖：删旧重建，仅 win32）...\n' "$TAG"
    local old_id
    old_id="$(curl --noproxy '*' -sS -m 20 "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/tags/${TAG}?access_token=${token}" \
        | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["id"])
except Exception: print("")' 2>/dev/null)" || old_id=""
    if [[ -n "$old_id" ]]; then
        curl --noproxy '*' -sS -m 30 -X DELETE \
            "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/${old_id}?access_token=${token}" >/dev/null 2>&1 || true
    fi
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
    [[ -n "$release_id" ]] || { printf '[gitee] 创建未成功: %s\n' "$(printf '%s' "$resp" | head -c 200)"; return 1; }
    local ok=true asset
    for asset in "Mica-Setup-${VERSION}-x64.zip" "Mica-Setup-${VERSION}-x64.zip.sha256"; do
        local f="$ASSET_DIR/$asset"
        if [[ -s "$f" ]] && curl --noproxy '*' -sS -m 900 -X POST \
            "https://gitee.com/api/v5/repos/$GITEE_OWNER_REPO/releases/${release_id}/attach_files?access_token=${token}" \
            -H "Content-Type: multipart/form-data" -F "file=@${f}" >/dev/null 2>&1; then
            printf '    已上传 %s\n' "$asset"
        else
            printf '    [失败] %s\n' "$asset"; ok=false
        fi
    done
    $ok
}

private_specs() {
    # 剔除用 pathspec：跳过注释/空行/白名单(!)行，去前导 /
    grep -vE '^\s*(#|$|!)' "$MICA_ROOT/.private-paths" | sed 's#^/##'
}

apply_private_filter() {
    # 用法: apply_private_filter <index文件>——在该临时索引里剔除 .private-paths 全部路径
    local idx="$1" spec
    # 逐条剔除并隔离失败：git rm 对整批 pathspec 全有全无，清单里单行失配（已删文件）不得拖垮整批
    while IFS= read -r spec; do
        [[ -n "$spec" ]] && GIT_INDEX_FILE="$idx" git -C "$MICA_ROOT" rm -r --cached --quiet -- "$spec" >/dev/null 2>&1 || true
    done < <(private_specs)
    # docs/assets 按目录整剔，公开三件（README 引用横幅与构建图标）从 master 树原样补回
    local f sha
    for f in docs/assets/mica-banner.png docs/assets/mica-banner-zh-CN.png docs/assets/mica.ico; do
        sha="$(git -C "$MICA_ROOT" ls-tree "refs/heads/master" -- "$f" | awk '{print $3}')"
        [[ -n "$sha" ]] && GIT_INDEX_FILE="$idx" git -C "$MICA_ROOT" update-index --add --cacheinfo "100644,$sha,$f"
    done
}

assert_no_private_leak() {
    # 泄漏断言：过滤后的索引不允许再有任何清单内路径（docs/assets 公开三件除外）
    local idx="$1" leak
    leak="$(GIT_INDEX_FILE="$idx" git -C "$MICA_ROOT" ls-files -- $(private_specs) \
        | grep -vxE 'docs/assets/(mica-banner\.png|mica-banner-zh-CN\.png|mica\.ico)' | head -5 || true)"
    [[ -z "$leak" ]] || { printf '✗ 拒发：公共快照泄漏断言失败，仍含私有路径：\n%s\n' "$leak" >&2; exit 1; }
}

build_public_snapshot() {
    # 公共快照 = 本地 master 全树滤除私有路径；父提交强制取远端公共尖（已公开历史），
    # 杜绝含私有 docs 的本地提交混进公开血统。输出公共提交 SHA。
    local tmp_index pub_tip new_tree new_commit
    pub_tip="$(git -C "$MICA_ROOT" ls-remote "$GITHUB_REMOTE" refs/heads/master 2>/dev/null | awk '{print $1}')"
    [[ -n "$pub_tip" ]] || { printf '✗ 拒发：拿不到远端公共尖（%s），公共快照必须以已公开历史为父\n' "$GITHUB_REMOTE" >&2; exit 1; }
    tmp_index="$(mktemp "${TMPDIR:-/tmp}/mica-public-index.XXXXXX")"
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" read-tree "refs/heads/master^{tree}"
    apply_private_filter "$tmp_index"
    assert_no_private_leak "$tmp_index"
    new_tree="$(GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" write-tree)"
    rm -f "$tmp_index"
    new_commit="$(git -C "$MICA_ROOT" commit-tree "$new_tree" -p "$pub_tip" \
        -m "public: filtered snapshot of $(git -C "$MICA_ROOT" rev-parse --short refs/heads/master) (private docs excluded)")"
    printf '%s' "$new_commit"
}

push_github() {
    local public_commit
    public_commit="$(build_public_snapshot)"
    # tag 一律重指公共提交（本地 master 是全量线，绝不能做公开 tag 的目标）
    git -C "$MICA_ROOT" tag -fa "$TAG" -m "Mica ${TAG}" "$public_commit"
    git -C "$MICA_ROOT" push --force origin "$public_commit:refs/heads/master" "refs/tags/$TAG"
}

# Gitee 快照分支：全源码 master 里剔除后端源码（Gitee 不存源码，完整源码以 GitHub 主仓为准），
# README 顶部注入镜像提示。用 plumbing 组树，不动工作树。
build_gitee_snapshot() {
    local tmp_index tmp_readme base_tree readme_blob new_tree new_commit
    tmp_index="$(mktemp "${TMPDIR:-/tmp}/mica-gitee-index.XXXXXX")"
    tmp_readme="$(mktemp "${TMPDIR:-/tmp}/mica-gitee-readme.XXXXXX")"
    {
        cat <<'EOF'
> **🇨🇳 Gitee 国内镜像**：本仓库是 Mica 的国内镜像，主要用于**安装包直连下载**（页面右侧 Releases）。
> Mica 100% 开源（MIT）。**完整源码（含后端）在 GitHub 主仓**：**https://github.com/SourceAstra/mica**，Issues / PR / 源码浏览请移步主仓。

---

EOF
        cat "$MICA_ROOT/README.md"
    } >"$tmp_readme"
    # ⚠️ 从公开线 refs/heads/master 派生（绝不碰 HEAD——HEAD 可能停在含私有资料的 private-main）
    base_tree="$(git -C "$MICA_ROOT" rev-parse "refs/heads/master^{tree}")"
    readme_blob="$(GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" hash-object -w "$tmp_readme")"
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" read-tree "$base_tree"
    # 本地 master 含私有 docs，Gitee 快照同样必须滤除（防泄漏）
    apply_private_filter "$tmp_index"
    assert_no_private_leak "$tmp_index"
    # 剔除后端源码（backend/mica/**.py、backend/tests、构建器），保留 pyproject 与文档。
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" rm -r --cached --quiet backend/mica backend/tests >/dev/null 2>&1 || true
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" rm --cached --quiet backend/build_cython.py >/dev/null 2>&1 || true
    GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" update-index --cacheinfo 100644,"$readme_blob",README.md
    # latest.json 直注（检查更新 Gitee 优先读 raw/master/latest.json，与提交所在分支无关）
    if [[ -s "$MICA_ROOT/latest.json" ]]; then
        local lj_blob
        lj_blob="$(GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" hash-object -w "$MICA_ROOT/latest.json")"
        GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" update-index --cacheinfo 100644,"$lj_blob",latest.json
    fi
    new_tree="$(GIT_INDEX_FILE="$tmp_index" git -C "$MICA_ROOT" write-tree)"
    rm -f "$tmp_index" "$tmp_readme"
    if [[ "$(git -C "$MICA_ROOT" rev-parse --verify -q gitee-dist^{tree} 2>/dev/null || true)" == "$new_tree" ]]; then
        printf 'Gitee 快照已是最新。\n'
        return 0
    fi
    local pub_tip
    pub_tip="$(git -C "$MICA_ROOT" ls-remote "$GITHUB_REMOTE" refs/heads/master 2>/dev/null | awk '{print $1}')"
    pub_tip="${pub_tip:-$(git -C "$MICA_ROOT" rev-parse refs/heads/master)}"
    new_commit="$(git -C "$MICA_ROOT" commit-tree "$new_tree" -p "$pub_tip" -m "dist: gitee mirror snapshot of ${TAG} (no backend source — see GitHub)")"
    git -C "$MICA_ROOT" update-ref refs/heads/gitee-dist "$new_commit"
}

ensure_remotes

# ---- 快照同步：本地 master 过滤快照推上 GitHub master（不打 tag/不发版/不产资产/Gitee 不动） ----
if [[ "${SNAPSHOT_ONLY:-false}" == true ]]; then
    git -C "$MICA_ROOT" diff --quiet && git -C "$MICA_ROOT" diff --cached --quiet \
        || { printf '✗ 拒同步：工作区有未提交改动，快照源=已提交内容，请先提交\n' >&2; exit 1; }
    printf '==> 构造公共快照（滤私有 + 泄漏断言）...\n'
    snap="$(build_public_snapshot)"
    printf '==> 推送 GitHub master（未发版）：%s\n' "$(git -C "$MICA_ROOT" rev-parse --short "$snap")"
    MICA_ALLOW_PUBLIC_PUSH=1 git -C "$MICA_ROOT" push origin "$snap:refs/heads/master"
    printf '完成：GitHub master 已前移至过滤快照；latest.json/tag/Release/Gitee 均未动。\n'
    exit 0
fi

# ---- 前置守卫 ----
if [[ "$REPUSH_ONLY" == true ]]; then
    build_gitee_snapshot
    printf '==> 重推（公共快照通道）...\n'
    push_github
    git -C "$MICA_ROOT" push --force "$GITEE_REMOTE" "gitee-dist:master" "refs/heads/gitee-dist:refs/tags/$TAG"
    printf '重推完成。\n'
    exit 0
fi

# ---- 前置守卫 ----
if ! git -C "$MICA_ROOT" diff --quiet || ! git -C "$MICA_ROOT" diff --cached --quiet; then
    printf '错误: 工作区有未提交改动——发布内容=已提交代码，先提交再发布。\n' >&2
    git -C "$MICA_ROOT" status --short | head -8 >&2
    exit 1
fi
[[ -s "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip" ]] || {
    printf '错误: 缺少 %s——先 ./build.sh v%s 出包再发布。\n' "$ASSET_DIR/Mica-Setup-${VERSION}-x64.zip" "$VERSION" >&2
    exit 1
}
[[ -s "$ASSET_DIR/mica_${VERSION}_amd64.deb" ]] || {
    printf '提示: 缺少 Linux .deb（%s）——GitHub Release 将只含 win32。\n' "$ASSET_DIR/mica_${VERSION}_amd64.deb"
}

ensure_remotes

# ---- 1. latest.json ----
write_latest_json
git -C "$MICA_ROOT" add latest.json
if ! git -C "$MICA_ROOT" diff --cached --quiet; then
    git -C "$MICA_ROOT" commit -q -m "dist: latest.json update manifest for ${TAG}"
    printf '已更新 latest.json（version=%s）\n' "$VERSION"
fi

# ---- 2. 推公共快照到 GitHub（滤私有；tag 一并重指公共提交，Release 挂在它上面） ----
printf '==> 构造公共快照并推送 GitHub...\n'
push_github

# ---- 3. GitHub Release ----
if [[ "$SKIP_RELEASE" != true ]]; then
    github_release
fi

# ---- 4. Gitee 快照 + 推送 ----
build_gitee_snapshot
printf '==> 推送 Gitee 镜像（无源码）...\n'
git -C "$MICA_ROOT" push --force "$GITEE_REMOTE" "gitee-dist:master"
if [[ -n "$TAG" ]]; then
    git -C "$MICA_ROOT" push --force "$GITEE_REMOTE" "refs/heads/gitee-dist:refs/tags/$TAG"
fi

# ---- 5. Gitee Release（覆盖：删旧重建，仅 win32） ----
if [[ "$SKIP_RELEASE" != true ]]; then
    if ! gitee_release_api; then
        cat <<EOF

[Gitee 手动兜底] 网页操作：
  1. https://gitee.com/$GITEE_OWNER_REPO/releases → 新建发行版 $TAG
  2. 上传 $ASSET_DIR 下 Mica-Setup-${VERSION}-x64.zip 与 .sha256
EOF
    fi
fi

printf '\n发布完成：%s\n  GitHub: https://github.com/%s（全源码 + Release）\n  Gitee:  https://gitee.com/%s（镜像 + win32 Release）\n' \
    "$TAG" "$GITHUB_OWNER_REPO" "$GITEE_OWNER_REPO"
