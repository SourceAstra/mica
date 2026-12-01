"""版本对比引擎：按内容相似度给章节配对，节内做段落对齐与字符级差异（纯标准库）。

稿件改版时章节常被改名、重排或合并，逐行 diff 会把全文标成删除加新增。
这里先用章节正文的二元字符与术语数字重合度给新旧章节配对，再在配对的章节内部对齐段落，
允许一段拆成多段或多段并成一段，最后只对改动不大的段落做字符级高亮。
"""

from __future__ import annotations

import difflib
import re
from typing import Any

PAIR_MIN = 0.3       # 章节配对的最低相似度
LINE_PAIR_MIN = 0.35
EDITED_MIN = 0.9     # 小改阈值
REWRITTEN_MIN = 0.6  # 改写阈值；更低算重写
CHAR_MIN = 0.5       # 段落相似度达到它才做字符级高亮
GROUP_MAX = 3        # 段落对齐时每侧最多合并几行
MIN_EQUAL = 3        # 字符级差异里短于它的相同片段并入两侧改动

META = re.compile(
    r"^(?:>\s*)*(?:[-*]\s+)?`?(?:生成|英文题眼|系列|topic_id|topic_question|topic_claim|(?:v\d+)?打磨说明)`?\s*[:：]"
)
SERIES = re.compile(r"^(?:>\s*)*\*{0,2}《[^》]+》系列")
COLOPHON = re.compile(r"^\*{0,2}[（(]全文完")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
LIST_ITEM = re.compile(r"^(?:[-*+]|\d+[.、)])\s+")
TABLE = re.compile(r"^\|")
RULE = re.compile(r"(?:^-{3,}$)|(?:^\*{3,}$)|(?:^_{3,}$)")
QUOTE = re.compile(r"^(?:>\s?)+")
IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9.\-+/]*|\d+(?:\.\d+)?")
SPACE = re.compile(r"\s+")
SEPARATOR = re.compile(r"^\|[\s:|-]+\|$")


def parse(text: str) -> list[dict[str, Any]]:
    """拆成行单元。空行、分隔线和稿件头部的元信息不参与对比；公式块与代码块并为一个单元。"""
    lines = re.sub(r"\r\n?", "\n", text or "").split("\n")
    units: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if not s or META.match(s) or SERIES.match(s) or COLOPHON.match(s) or RULE.match(s):
            i += 1
            continue
        n, kind, level, body = i + 1, "para", 0, s
        if s.startswith("$$"):
            kind = "formula"
            buf = [s]
            if not (len(s) > 2 and s.endswith("$$")):
                i += 1
                while i < len(lines) and "$$" not in lines[i]:
                    buf.append(lines[i].strip())
                    i += 1
                if i < len(lines):
                    buf.append(lines[i].strip())
            body = " ".join(buf)
        elif s.startswith("```"):
            kind = "code"
            buf = [s[3:]]
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            body = "\n".join(buf).strip("\n")
        else:
            m = HEADING.match(s)
            if m:
                kind, level, body = "h", len(m[1]), m[2]
            elif s.startswith(">"):
                kind, body = "quote", QUOTE.sub("", s)
            elif TABLE.match(s):
                kind = "table"
            elif LIST_ITEM.match(s):
                kind = "list"
        shown = IMAGE.sub("[图：\\1]", body).replace("**", "")
        if shown.strip():
            units.append({"n": n, "k": kind, "lvl": level, "s": shown})
        i += 1
    return units


def _norm(s: str) -> str:
    return SPACE.sub("", s)


def _grams(s: str) -> set[str]:
    return {s[i : i + 2] for i in range(len(s) - 1)}


def _dice(a: set[str], b: set[str]) -> float:
    return 2 * len(a & b) / (len(a) + len(b)) if a and b else 0.0


def _size(text: str) -> int:
    return len(_norm(text))


def _sections(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按标题切章节。一级标题自成一节；正文里级别最小的标题是章节边界。"""
    levels = [u["lvl"] for u in units if u["k"] == "h" and u["lvl"] > 1]
    edge = min(levels) if levels else 2
    out: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    titled = False
    for ix, u in enumerate(units):
        if u["k"] == "h" and u["lvl"] == 1 and not titled:
            titled, cur = True, None
            out.append({"kind": "title", "title": u["s"], "idx": [ix]})
        elif u["k"] == "h" and u["lvl"] <= edge:
            cur = {"kind": "sec", "title": u["s"], "idx": [ix]}
            out.append(cur)
        else:
            if cur is None:
                cur = {"kind": "lead", "title": "导语", "idx": []}
                out.append(cur)
            cur["idx"].append(ix)
    for sec in out:
        sec["body"] = "".join(_norm(units[ix]["s"]) for ix in sec["idx"] if units[ix]["k"] != "h")
        sec["g"] = _grams(sec["body"])
        sec["t"] = set(TOKEN.findall(sec["body"]))
    return [sec for sec in out if sec["kind"] != "lead" or sec["idx"]]


def _similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
    g = _dice(a["g"], b["g"])
    return max(g, 0.5 * (g + _dice(a["t"], b["t"])))


def _pair_sections(
    old: list[dict[str, Any]], new: list[dict[str, Any]]
) -> tuple[dict[int, int], list[list[float]]]:
    """新旧章节一对一配对。标题按位置配对，其余按相似度从高到低贪心配对。"""
    back: dict[int, int] = {}
    taken: set[int] = set()
    for j, b in enumerate(new):
        if b["kind"] == "title":
            for i, a in enumerate(old):
                if a["kind"] == "title":
                    back[j] = i
                    taken.add(i)
                    break
    score = [[_similarity(a, b) for b in new] for a in old]
    cells = sorted(
        (
            (score[i][j], i, j)
            for i in range(len(old))
            for j in range(len(new))
            if i not in taken and j not in back
        ),
        reverse=True,
    )
    for s, i, j in cells:
        if s < PAIR_MIN:
            break
        if i not in taken and j not in back:
            back[j] = i
            taken.add(i)
    return back, score


def _refine(old: list[str], new: list[str], i0: int, j0: int) -> list[tuple[Any, ...]]:
    """替换块内的段落对齐：允许每侧最多 GROUP_MAX 行并成一组再配对，覆盖一段拆成多段的改写。"""
    n, m, cap = len(old), len(new), GROUP_MAX

    def table(lines: list[str]) -> list[list[tuple[set[str], int] | None]]:
        return [
            [
                (_grams("\n".join(lines[i : i + p])), sum(len(x) for x in lines[i : i + p]))
                if i + p <= len(lines)
                else None
                for p in range(1, cap + 1)
            ]
            for i in range(len(lines))
        ]

    ta, tb = table(old), table(new)
    low = float("-inf")
    best = [[0.0] * (m + 1) for _ in range(n + 1)]
    pick: list[list[tuple[str, int, int, float] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    for i in range(n, -1, -1):
        for j in range(m, -1, -1):
            if i == n and j == m:
                continue
            top, choice = low, None
            if i < n and best[i + 1][j] > top:
                top, choice = best[i + 1][j], ("del", 1, 0, 0.0)
            if j < m and best[i][j + 1] > top:
                top, choice = best[i][j + 1], ("ins", 0, 1, 0.0)
            for p in range(1, cap + 1):
                if i + p > n:
                    break
                for q in range(1, cap + 1):
                    if j + q > m:
                        break
                    cell_a, cell_b = ta[i][p - 1], tb[j][q - 1]
                    if cell_a is None or cell_b is None:
                        continue
                    ga, la = cell_a
                    gb, lb = cell_b
                    s = _dice(ga, gb)
                    if s >= LINE_PAIR_MIN:
                        value = (s - LINE_PAIR_MIN) * min(la, lb) + best[i + p][j + q]
                        if value > top:
                            top, choice = value, ("mod", p, q, s)
            best[i][j], pick[i][j] = top, choice

    out: list[tuple[Any, ...]] = []
    i, j = 0, 0
    while i < n or j < m:
        step = pick[i][j]
        if step is None:
            break
        kind, p, q, s = step
        if kind == "del":
            out.append(("del", list(range(i0 + i, i0 + i + p)), []))
        elif kind == "ins":
            out.append(("ins", [], list(range(j0 + j, j0 + j + q))))
        else:
            out.append(("mod", list(range(i0 + i, i0 + i + p)), list(range(j0 + j, j0 + j + q)), s))
        i, j = i + p, j + q
    return out


def _char_segments(a: str, b: str) -> list[list[str]]:
    """字符级差异，输出 [类型, 文本] 序列：eq 相同、del 旧有新无、ins 新有旧无、ws 仅空白不同。"""
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    raw: list[tuple[str, str]] = []
    for k, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            if i2 - i1 < MIN_EQUAL and 0 < k < len(ops) - 1:
                raw += [("del", a[i1:i2]), ("ins", b[j1:j2])]
            else:
                raw.append(("eq", a[i1:i2]))
        elif tag == "delete":
            raw.append(("del", a[i1:i2]))
        elif tag == "insert":
            raw.append(("ins", b[j1:j2]))
        else:
            raw += [("del", a[i1:i2]), ("ins", b[j1:j2])]
    out: list[list[str]] = []
    for tag, text in raw:
        if not text:
            continue
        if tag != "eq" and not text.strip():
            tag = "ws"
        if out and out[-1][0] == tag:
            out[-1][1] += text
        else:
            out.append([tag, text])
    return out


def _section_ops(
    a_sec: dict[str, Any], b_sec: dict[str, Any], units_a: list[dict[str, Any]], units_b: list[dict[str, Any]]
) -> list[tuple[Any, ...]]:
    na = [_norm(units_a[ix]["s"]) for ix in a_sec["idx"]]
    nb = [_norm(units_b[ix]["s"]) for ix in b_sec["idx"]]
    out: list[tuple[Any, ...]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, na, nb, autojunk=False).get_opcodes():
        if tag == "equal":
            out.append(("eq", [a_sec["idx"][k] for k in range(i1, i2)], [b_sec["idx"][k] for k in range(j1, j2)]))
        elif tag == "delete":
            out.append(("del", [a_sec["idx"][k] for k in range(i1, i2)], []))
        elif tag == "insert":
            out.append(("ins", [], [b_sec["idx"][k] for k in range(j1, j2)]))
        else:
            for item in _refine(na[i1:i2], nb[j1:j2], i1, j1):
                if item[0] == "mod":
                    _, ia, ib, s = item
                    out.append(("mod", [a_sec["idx"][k] for k in ia], [b_sec["idx"][k] for k in ib], s))
                else:
                    kind, ia, ib = item
                    out.append((kind, [a_sec["idx"][k] for k in ia], [b_sec["idx"][k] for k in ib]))
    return out


def _status_of(a: dict[str, Any] | None, b: dict[str, Any] | None, sim: float | None) -> str:
    if a is None:
        return "added"
    if b is None:
        return "removed"
    if a["kind"] == "title":
        return "same" if _norm(a["title"]) == _norm(b["title"]) else "edited"
    if a["body"] == b["body"]:
        return "same"
    s = sim or 0.0
    if s >= EDITED_MIN:
        return "edited"
    return "rewritten" if s >= REWRITTEN_MIN else "heavy"


def _side(sec: dict[str, Any] | None, units: list[dict[str, Any]]) -> dict[str, Any] | None:
    if sec is None:
        return None
    body = [units[ix] for ix in sec["idx"] if units[ix]["k"] != "h"]
    head = next((units[ix] for ix in sec["idx"] if units[ix]["k"] == "h"), None)
    return {
        "kind": sec["kind"],
        "title": sec["title"],
        "line": head["n"] if head else (body[0]["n"] if body else 0),
        "chars": sum(_size(u["s"]) for u in body),
        "tables": sum(1 for u in body if u["k"] == "table" and SEPARATOR.match(u["s"])),
        "images": sum(1 for u in body if "[图：" in u["s"]),
    }


def _finish_ops(
    ops: list[tuple[Any, ...]], units_a: list[dict[str, Any]], units_b: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """合并连续的相同行；给改动不大的配对附上字符级差异。"""
    out: list[dict[str, Any]] = []
    for op in ops:
        if op[0] == "eq" and out and out[-1]["t"] == "eq":
            out[-1]["a"] += op[1]
            out[-1]["b"] += op[2]
        elif op[0] == "mod":
            _, ia, ib, s = op
            entry: dict[str, Any] = {"t": "mod", "a": ia, "b": ib, "sim": round(s, 3)}
            if s >= CHAR_MIN:
                entry["segs"] = _char_segments(
                    "\n".join(units_a[k]["s"] for k in ia),
                    "\n".join(units_b[k]["s"] for k in ib),
                )
            out.append(entry)
        else:
            out.append({"t": op[0], "a": op[1], "b": op[2]})
    return out


def _count_changes(
    ops: list[dict[str, Any]], units_a: list[dict[str, Any]], units_b: list[dict[str, Any]]
) -> tuple[int, int]:
    removed = added = 0
    for op in ops:
        if op["t"] == "eq":
            continue
        if op["t"] == "del":
            removed += sum(_size(units_a[k]["s"]) for k in op["a"])
        elif op["t"] == "ins":
            added += sum(_size(units_b[k]["s"]) for k in op["b"])
        elif "segs" in op:
            removed += sum(_size(t) for tag, t in op["segs"] if tag == "del")
            added += sum(_size(t) for tag, t in op["segs"] if tag == "ins")
        else:
            removed += sum(_size(units_a[k]["s"]) for k in op["a"])
            added += sum(_size(units_b[k]["s"]) for k in op["b"])
    return removed, added


def _make_item(
    i: int | None,
    j: int | None,
    old: list[dict[str, Any]],
    new: list[dict[str, Any]],
    units_a: list[dict[str, Any]],
    units_b: list[dict[str, Any]],
    score: list[list[float]],
    back: dict[int, int],
) -> dict[str, Any]:
    a = old[i] if i is not None else None
    b = new[j] if j is not None else None
    sim = score[i][j] if a is not None and b is not None and i is not None and j is not None else None
    status = _status_of(a, b, sim)
    item: dict[str, Any] = {
        "status": status,
        "sim": round(sim, 3) if sim is not None else None,
        "a": _side(a, units_a),
        "b": _side(b, units_b),
    }
    if a is not None and b is not None:
        item["retitled"] = _norm(a["title"]) != _norm(b["title"])
    if status == "removed" and i is not None:
        best = max(((score[i][k], k) for k in range(len(new))), default=(0.0, None))
        item["merged_into"] = (
            new[best[1]]["title"]
            if best[1] is not None and best[0] >= PAIR_MIN and best[1] in back
            else None
        )
    if a is not None and b is not None:
        ops = _section_ops(a, b, units_a, units_b)
    elif a is not None:
        ops = [("del", list(a["idx"]), [])]
    elif b is not None:
        ops = [("ins", [], list(b["idx"]))]
    else:
        ops = []
    item["ops"] = _finish_ops(ops, units_a, units_b)
    item["removed"], item["added"] = _count_changes(item["ops"], units_a, units_b)
    return item


def diff_texts(text_old: str, text_new: str) -> dict[str, Any]:
    """对比两版稿件。章节按新版顺序排列；旧版里消失的章节插回它原来的位置。"""
    units_a, units_b = parse(text_old), parse(text_new)
    old, new = _sections(units_a), _sections(units_b)
    back, score = _pair_sections(old, new)
    placed = set(back.values())
    following: dict[int, int | None] = {}
    target: int | None = None
    for i in reversed(range(len(old))):
        following[i] = target
        if i in placed:
            target = i
    inserts: dict[int | None, list[int]] = {}
    for i in range(len(old)):
        if i not in placed:
            key = back.get(following[i]) if following[i] is not None else None
            inserts.setdefault(key, []).append(i)
    items: list[dict[str, Any]] = []
    for j in range(len(new)):
        items.extend(_make_item(i, None, old, new, units_a, units_b, score, back) for i in inserts.get(j, []))
        items.append(_make_item(back.get(j), j, old, new, units_a, units_b, score, back))
    items.extend(_make_item(i, None, old, new, units_a, units_b, score, back) for i in inserts.get(None, []))
    counts: dict[str, int] = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    return {
        "a_units": units_a,
        "b_units": units_b,
        "items": items,
        "totals": {
            "added": sum(it["added"] for it in items),
            "removed": sum(it["removed"] for it in items),
            "counts": counts,
        },
    }
