#!/usr/bin/env bash
# 版本号统一升级入口：./release_bump.sh vX.Y.Z（或 ./build.sh vX.Y.Z ... 的内部钩子）。
#
# 单一事实源 = backend/mica/__init__.py 的 __version__；本脚本同步写齐全部版本副本：
#   1. backend/mica/__init__.py          __version__（唯一事实源）
#   2. backend/pyproject.toml            version
#   3. frontend/package.json             version（package-lock 不动，npm ci 不校验 version）
#   4. backend/mica/api/settings.py      RELEASE_NOTES 的 version + date（关于页更新说明卡；
#                                        sections 内容须人工与 CHANGELOG 同步改）
#   5. CHANGELOG.md                      脚手架 `## vX.Y.Z（日期）` 节（内容人工补）
#   6. docs/releases/vX.Y.Z.md           Release 正文模板（publish.sh 自动读取，双仓共用）
#
# 幂等：重复执行同版本不产生变化。内容性工作（CHANGELOG 正文、RELEASE_NOTES items、
# 发布说明）本脚本只搭架子不代写。

set -euo pipefail

MICA_ROOT="${MICA_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)}"
VERSION_RAW="${1:-}"
TODAY="$(date +%F)"

[[ "$VERSION_RAW" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+([-._a-zA-Z0-9]*)$ ]] || {
    printf '用法: %s vX.Y.Z\n' "${BASH_SOURCE[0]}" >&2
    exit 1
}
VERSION="${VERSION_RAW#v}"

changed=0
set_ver() {   # set_ver <file> <sed表达式描述用途后不再使用，直接传替换函数名> — 简化：直接内联
    :
}

# ---- 1. 单一事实源：__init__.py ----
f="$MICA_ROOT/backend/mica/__init__.py"
if ! grep -q "^__version__ = \"$VERSION\"$" "$f"; then
    python3 - "$f" "$VERSION" <<'PY'
import re, sys
path, version = sys.argv[1], sys.argv[2]
s = open(path, encoding="utf-8").read()
s2 = re.sub(r'__version__\s*=\s*"[^"]+"', f'__version__ = "{version}"', s, count=1)
assert s2 != s, "未找到 __version__ 行"
open(path, "w", encoding="utf-8").write(s2)
PY
    printf '  ✔ __init__.py __version__ → %s\n' "$VERSION"
    changed=$((changed+1))
fi

# ---- 2. pyproject.toml ----
f="$MICA_ROOT/backend/pyproject.toml"
if ! grep -q '^version = "'"$VERSION"'"$' "$f"; then
    python3 - "$f" "$VERSION" <<'PY'
import re, sys
path, version = sys.argv[1], sys.argv[2]
s = open(path, encoding="utf-8").read()
s2 = re.sub(r'(?m)^version\s*=\s*"[^"]+"\s*$', f'version = "{version}"', s, count=1)
assert s2 != s, "未找到 pyproject version 行"
open(path, "w", encoding="utf-8").write(s2)
PY
    printf '  ✔ pyproject.toml version → %s\n' "$VERSION"
    changed=$((changed+1))
fi

# ---- 3. frontend/package.json（仅顶层首个 "version" 键） ----
f="$MICA_ROOT/frontend/package.json"
if ! grep -q '"version": "'"$VERSION"'"' "$f"; then
    python3 - "$f" "$VERSION" <<'PY'
import re, sys
path, version = sys.argv[1], sys.argv[2]
s = open(path, encoding="utf-8").read()
s2 = re.sub(r'(?m)^(\s*)"version":\s*"[^"]+",\s*$', rf'\1"version": "{version}",', s, count=1)
assert s2 != s, "未找到 package.json version 行"
open(path, "w", encoding="utf-8").write(s2)
PY
    printf '  ✔ package.json version → %s\n' "$VERSION"
    changed=$((changed+1))
fi

# ---- 4. settings.py RELEASE_NOTES version + date ----
f="$MICA_ROOT/backend/mica/api/settings.py"
if ! grep -q '"version": "'"$VERSION"'"' "$f"; then
    python3 - "$f" "$VERSION" "$TODAY" <<'PY'
import re, sys
path, version, today = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(path, encoding="utf-8").read()
s2 = re.sub(r'("version"\s*:\s*")[^"]+(")', rf'\g<1>{version}\g<2>', s, count=1)
s3 = re.sub(r'("date"\s*:\s*")[^"]+(")', rf'\g<1>{today}\g<2>', s2, count=1)
assert s3 != s2 or s2 != s, "未找到 RELEASE_NOTES version/date"
open(path, "w", encoding="utf-8").write(s3)
PY
    printf '  ✔ settings.py RELEASE_NOTES version/date → %s / %s\n' "$VERSION" "$TODAY"
    changed=$((changed+1))
fi

# ---- 5. CHANGELOG.md 脚手架 ----
f="$MICA_ROOT/CHANGELOG.md"
if ! grep -q "^## ${VERSION_RAW//#/\\#}（" "$f" && ! grep -q "^## ${VERSION}（" "$f"; then
    python3 - "$f" "$VERSION_RAW" "$TODAY" <<'PY'
import sys
path, version, today = sys.argv[1], sys.argv[2], sys.argv[3]
lines = open(path, encoding="utf-8").read().split("\n")
header = 0
for i, line in enumerate(lines):
    if line.startswith("# "):
        header = i
        break
block = ["", f"## {version}（{today}）", "", "（待补充）"]
lines[header+1:header+1] = block
open(path, "w", encoding="utf-8").write("\n".join(lines))
PY
    printf '  ✔ CHANGELOG.md 已插入 `## %s（%s）` 脚手架（内容待补）\n' "$VERSION_RAW" "$TODAY"
    changed=$((changed+1))
fi

# ---- 6. docs/releases/<vX.Y.Z>.md 发布说明模板 ----
f="$MICA_ROOT/docs/releases/${VERSION_RAW}.md"
if [[ ! -f "$f" ]]; then
    mkdir -p "$MICA_ROOT/docs/releases"
    cat >"$f" <<EOF
# Mica ${VERSION_RAW} 发布说明

> 发布日期：${TODAY}　|　本文件是 GitHub / Gitee Release 正文（publish.sh 自动读取）

## 亮点

- 

## 新增

- 

## 修复

- 

## 下载

- **GitHub**：https://github.com/SourceAstra/mica/releases/tag/${VERSION_RAW}
- **国内（Gitee）**：https://gitee.com/chris_huo/mica/releases/download/${VERSION_RAW}/Mica-Setup-${VERSION}-x64.zip（解压运行 Setup.exe；升级/卸载不影响 .data）
EOF
    printf '  ✔ docs/releases/%s.md 模板已生成\n' "$VERSION_RAW"
    changed=$((changed+1))
fi

cat <<EOF

版本信息已就绪（本次实际改动 ${changed} 处）。发版前仍须人工完成的内容性工作：
  □ CHANGELOG.md「${VERSION_RAW}」节正文（关于页更新说明卡与之双处同步）
  □ backend/mica/api/settings.py RELEASE_NOTES sections（与 CHANGELOG 同步）
  □ docs/releases/${VERSION_RAW}.md 正文（GitHub/Gitee Release 共用）
之后：git commit → push 私有仓 → git tag ${VERSION_RAW} + push tag（触发 CI 受保护构建）
      → ./publish.sh --tag ${VERSION_RAW} --ci --release
EOF
