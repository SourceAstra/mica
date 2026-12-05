#!/usr/bin/env bash
# 一键发布（全开源单仓架构）：推全源码到 GitHub + Gitee 镜像 + 覆盖双仓 Release。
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
# publish 一律从 refs/heads/master 派生（绝不碰 HEAD——HEAD 通常停在 private-main
# 工作分支）。首次 v0.1.0 发布即因 master 缺发布提交，推出去一个旧代码的 tag，
# 且输出 "Everything up-to-date" 极具误导性。此守卫在任何网络动作之前拒发：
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
        printf '  发布一律从 refs/heads/master 派生。请先把发布提交合入 master，例如：\n' >&2
        printf '    git checkout master && git cherry-pick <发布提交…> && git checkout private-main\n' >&2
        fail=1
    fi
    # 3) 发行说明必须在公开线上
    if ! git -C "$MICA_ROOT" cat-file -e "refs/heads/master:docs/releases/$TAG.md" 2>/dev/null; then
        printf '✗ 拒发：master 上没有 docs/releases/%s.md（发行说明也要在公开线）\n' "$TAG" >&2
        fail=1
    fi
    # 4) 分支提示（不拦：在 private-main 上工作是常态，但要让人知道派生源是 master）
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
    printf '[dry-run] 守卫通过。将执行：推 master 源码到 GitHub → 打 tag %s（master 直推）→ GitHub Release v%s（4 资产）→ Gitee 快照+Release（win32）→ 更新 latest.json。\n[dry-run] 本次未做任何改动。\n' "$TAG" "$VERSION"
    exit 0
fi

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
    # 关于页「检查更新」Gitee 优先读 raw/master/latest.json。
    local download_url="https://gitee.com/$GITEE_OWNER_REPO/releases/download/${TAG}/Mica-Setup-${VERSION}-x64.zip"
    python3 - "$MICA_ROOT/latest.json" "$VERSION" "$download_url" <<'PY'
import json, sys
from datetime import date
path, version, url = sys.argv[1], sys.argv[2], sys.argv[3]
payload = {"version": version, "date": date.today().isoformat(), "download_url": url}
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

push_github() {
    git -C "$MICA_ROOT" rev-parse -q --verify "refs/tags/$TAG" >/dev/null || git -C "$MICA_ROOT" tag -a "$TAG" -m "Mica ${TAG}"
    git -C "$MICA_ROOT" push --force origin master
    git -C "$MICA_ROOT" push --force origin "refs/tags/$TAG"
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

# ---- 前置守卫 ----
if [[ "$REPUSH_ONLY" == true ]]; then
    build_gitee_snapshot
    printf '==> 重推...\n'
    git -C "$MICA_ROOT" rev-parse -q --verify "refs/tags/$TAG" >/dev/null || git -C "$MICA_ROOT" tag -a "$TAG" -m "Mica ${TAG}"
    git -C "$MICA_ROOT" push --force origin master "refs/tags/$TAG"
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

# ---- 2. 推全源码到 GitHub（tag 一并推，Release 挂在它上面） ----
printf '==> 推送全源码到 GitHub...\n'
# ⚠️ tag 以远端 master 尖为准（refs/heads/master:refs/tags/...），绝不创建/推送本地 HEAD tag——
# HEAD 可能停在 private-main（含私有资料的分支），推它=把私有资料泄进公开仓。
git -C "$MICA_ROOT" push origin master
if git -C "$MICA_ROOT" ls-remote --tags origin "refs/tags/$TAG" | grep -q "refs/tags/$TAG"; then
    git -C "$MICA_ROOT" push --force origin "refs/heads/master:refs/tags/$TAG"
else
    git -C "$MICA_ROOT" push origin "refs/heads/master:refs/tags/$TAG"
fi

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
