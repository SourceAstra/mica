#!/usr/bin/env bash
# 发版说明单一事实源同步：docs/releases/<vX.Y.Z>.md → CHANGELOG.md + 关于页 RELEASE_NOTES。
#
#   ./release_sync.sh vX.Y.Z
#
# 解析规则（发布说明文件）：
#   `## 节名` + 其下的 `- 条目`（`## 下载` 之前的所有节）；发布日期取 `> 发布日期：…`。
# 派生目标：
#   1. CHANGELOG.md  中该版本节整体重写为 `## vX.Y.Z（日期）` + `### 节名` + 条目
#   2. backend/mica/api/settings.py  RELEASE_NOTES 的 "sections": [...] 整体重写
# 幂等：同内容重复执行不产生变化。先跑 release_bump.sh（建版本脚手架），再润色发布说明，最后跑本脚本。

set -euo pipefail

MICA_ROOT="${MICA_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)}"
RAW="${1:-}"
[[ "$RAW" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+([-._a-zA-Z0-9]*)$ ]] || { printf '用法: %s vX.Y.Z\n' "${BASH_SOURCE[0]}" >&2; exit 1; }
TAG="${RAW#v}"; VERSION="${RAW#v}"
NOTES="$MICA_ROOT/docs/releases/${RAW}.md"
[[ -f "$NOTES" ]] || { printf '错误: 找不到 %s\n' "$NOTES" >&2; exit 1; }

export NOTES MICA_ROOT RAW VERSION

python3 <<'PY'
import json, os, re, sys
from pathlib import Path

root = Path(os.environ["MICA_ROOT"])
raw = os.environ["RAW"]
version = os.environ["VERSION"]
notes = Path(os.environ["NOTES"]).read_text(encoding="utf-8")

# ---- 解析发布说明：`## 节` + `- 条目`，跳过 `## 下载` 与 `## 历史版本`（历史只上 Release 正文） ----
date_m = re.search(r"^>\s*发布日期：([0-9-]+)", notes, re.M)
date = date_m.group(1) if date_m else ""
sections: list[tuple[str, list[str]]] = []
cur: tuple[str, list[str]] | None = None
for line in notes.split("\n"):
    if line.startswith("## "):
        title = line[3:].strip()
        cur = None if title in ("下载", "历史版本") else (title, [])
        if cur:
            sections.append(cur)
    elif line.startswith("- ") and cur is not None:
        cur[1].append(line[2:].strip())
sections = [(t, items) for t, items in sections if items]
assert sections, "发布说明里没有任何可同步的章节条目"

# ---- 派生 1：CHANGELOG.md 该版本节整体重写 ----
cl_path = root / "CHANGELOG.md"
cl = cl_path.read_text(encoding="utf-8")
head_re = re.compile(rf"(?m)^## {re.escape(raw)}（.*$")
m = head_re.search(cl)
if not m:
    print(f"[跳过] CHANGELOG.md 没有「## {raw}」节（先跑 release_bump.sh）")
else:
    start = m.start()
    nxt = re.search(r"(?m)^## ", cl[m.end():])
    end = m.end() + nxt.start() if nxt else len(cl)
    block = [f"## {raw}（{date}）"]
    for title, items in sections:
        block += ["", f"### {title}"] + [f"- {it}" for it in items]
    new_cl = cl[:start] + "\n".join(block).rstrip() + "\n\n" + cl[end:].lstrip("\n")
    if new_cl != cl:
        cl_path.write_text(new_cl, encoding="utf-8")
        print(f"✔ CHANGELOG.md「{raw}」节已重写（{sum(len(i) for _, i in sections)} 条）")
    else:
        print("= CHANGELOG.md 已是最新，无变化")

# ---- 派生 2：settings.py RELEASE_NOTES sections 整体重写 ----
sp_path = root / "backend" / "mica" / "api" / "settings.py"
sp = sp_path.read_text(encoding="utf-8")
sec_re = re.compile(r'("sections": \[)(.*?)(\n    \],)', re.S)
m2 = sec_re.search(sp)
assert m2, "settings.py 里没找到 RELEASE_NOTES sections 块"
body = "\n".join(
    "        {\n"
    f'            "title": {json.dumps(title, ensure_ascii=False)},\n'
    '            "items": [\n' +
    "".join(f"                {json.dumps(it, ensure_ascii=False)},\n" for it in items) +
    "            ],\n"
    "        }," for title, items in sections
)
new_sp = sp[:m2.start()] + m2.group(1) + "\n" + body + m2.group(3) + sp[m2.end():]
if new_sp != sp:
    sp_path.write_text(new_sp, encoding="utf-8")
    compile(new_sp, str(sp_path), "exec")   # 改完必须仍可编译
    print(f"✔ settings.py RELEASE_NOTES sections 已重写（编译校验通过）")
else:
    print("= settings.py 已是最新，无变化")
PY
