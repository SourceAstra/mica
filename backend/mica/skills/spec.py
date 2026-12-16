"""SKILL.md 声明式技能规范、Frontmatter 纯标准库解析与安全校验。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mica.core.primitives import WorkspaceError

VALID_SKILL_SLOTS: tuple[str, ...] = ("reader", "studio", "ppt")
VALID_PPT_ENGINES: tuple[str, ...] = ("notebooklm", "native")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_SKILL_BYTES = 128 * 1024


@dataclass(frozen=True, slots=True)
class SkillSpec:
    slot: str
    name: str
    title: str
    description: str
    version: str
    body: str
    source: str  # "builtin" | "user" | "extra"
    path: Path
    match_hints: tuple[str, ...] = ()
    output_format: str = "markdown"
    output_kind: str = ""
    presets: tuple[dict[str, Any], ...] = ()
    engines: tuple[str, ...] = ()
    raw_markdown: str = ""

    @property
    def root_dir(self) -> Path:
        return self.path.parent

    def resolve_asset(self, rel_path: str) -> Path:
        """安全解析同目录下声明的资产文件（防路径穿越）。"""
        clean = (rel_path or "").strip().lstrip("/")
        if not clean or ".." in Path(clean).parts:
            raise WorkspaceError("非法的技能资产路径", 400)
        base = self.root_dir.resolve()
        candidate = (base / clean).resolve()
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise WorkspaceError("技能资产路径越界", 400) from exc
        if not candidate.is_file():
            raise WorkspaceError(f"未找到技能资产文件：{clean}", 404)
        return candidate

    def read_reference(self, rel_path: str) -> str:
        """安全读取同目录 references/ 下的参考文档（防路径穿越）。"""
        clean = (rel_path or "").strip().lstrip("/")
        if not clean or ".." in Path(clean).parts:
            raise WorkspaceError("非法的参考文件路径", 400)
        base = self.root_dir.resolve()
        candidate = (base / clean).resolve()
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise WorkspaceError("参考文件路径越界", 400) from exc
        if not candidate.is_file():
            raise WorkspaceError(f"未找到参考文件：{clean}", 404)
        return candidate.read_text(encoding="utf-8")

    def to_meta_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "slot": self.slot,
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "version": self.version,
            "source": self.source,
            "match_hints": list(self.match_hints),
            "output_format": self.output_format,
        }
        if self.output_kind:
            out["output_kind"] = self.output_kind
        if self.presets:
            out["presets"] = [dict(p) for p in self.presets]
        if self.engines:
            out["engines"] = list(self.engines)
        if (self.root_dir / "assets" / "template.json").is_file():
            out["has_template"] = True
        return out


def validate_skill_slot(slot: str) -> str:
    clean = (slot or "").strip().lower()
    if clean not in VALID_SKILL_SLOTS:
        raise WorkspaceError(
            f"不支持的 Skill 槽位：{slot!r}（仅支持 {', '.join(VALID_SKILL_SLOTS)}）",
            400,
        )
    return clean


def validate_skill_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or not _NAME_RE.fullmatch(clean):
        raise WorkspaceError(
            "Skill 名称仅允许小写字母、数字、下划线或连字符（1-64 字符，禁止路径穿越）",
            400,
        )
    return clean


def _unquote(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _collect_block_scalar(lines: list[str], start_idx: int, style: str) -> tuple[str, int]:
    fold = style.startswith(">")
    buf: list[str] = []
    block_indent: int | None = None
    i = start_idx
    n = len(lines)
    while i < n:
        sub = lines[i].rstrip()
        if not sub.strip():
            buf.append("")
            i += 1
            continue
        sub_indent = len(sub) - len(sub.lstrip(" "))
        if block_indent is None:
            if sub_indent == 0:
                break
            block_indent = sub_indent
        elif sub_indent < block_indent:
            break
        buf.append(sub[min(block_indent, sub_indent):])
        i += 1
    joined = (" ".join(p.strip() for p in buf if p.strip()) if fold else "\n".join(buf)).strip()
    return joined, i


def _parse_frontmatter_lines(block: str) -> dict[str, Any]:
    """零第三方依赖解析 YAML Frontmatter（标量、多行 |/> 块、列表、结构化 presets，并安全忽略未知嵌套块）。"""
    meta: dict[str, Any] = {}
    lines = block.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        raw_line = lines[i].rstrip()
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent > 0:
            i += 1
            continue
        if ":" not in raw_line:
            raise WorkspaceError(f"Frontmatter 行格式无效：{stripped[:60]}", 422)
        key, val = raw_line.split(":", 1)
        k = key.strip().lower()
        v = val.strip()
        if not k:
            raise WorkspaceError("Frontmatter 键名不能为空", 422)
        i += 1

        if v in ("|", ">", "|-", ">-", "|+", ">+"):
            joined, i = _collect_block_scalar(lines, i, v)
            meta[k] = joined
            continue

        if v == "":
            items: list[Any] = []
            nested_map: dict[str, str] = {}
            is_list = False
            while i < n:
                sub = lines[i].rstrip()
                sub_s = sub.strip()
                if not sub_s or sub_s.startswith("#"):
                    i += 1
                    continue
                sub_indent = len(sub) - len(sub.lstrip(" "))
                if sub_indent == 0 and not sub_s.startswith("- "):
                    break
                if sub_s.startswith("- "):
                    is_list = True
                    item_body = sub_s[2:].strip()
                    i += 1
                    if ":" in item_body and not item_body.startswith(('"', "'")):
                        ik, iv = item_body.split(":", 1)
                        iv_s = iv.strip()
                        entry: dict[str, Any] = {}
                        if iv_s in ("|", ">", "|-", ">-", "|+", ">+"):
                            entry[ik.strip().lower()], i = _collect_block_scalar(lines, i, iv_s)
                        else:
                            entry[ik.strip().lower()] = _unquote(iv_s)
                        while i < n:
                            cont = lines[i].rstrip()
                            cont_s = cont.strip()
                            if not cont_s or cont_s.startswith("#"):
                                i += 1
                                continue
                            cont_indent = len(cont) - len(cont.lstrip(" "))
                            if cont_indent <= sub_indent or cont_s.startswith("- "):
                                break
                            if ":" in cont_s:
                                ck, cv = cont_s.split(":", 1)
                                cv_s = cv.strip()
                                i += 1
                                if cv_s in ("|", ">", "|-", ">-", "|+", ">+"):
                                    entry[ck.strip().lower()], i = _collect_block_scalar(lines, i, cv_s)
                                else:
                                    entry[ck.strip().lower()] = _unquote(cv_s)
                            else:
                                i += 1
                        items.append(entry)
                    else:
                        unq = _unquote(item_body)
                        if unq:
                            items.append(unq)
                else:
                    if ":" in sub_s:
                        nk, nv = sub_s.split(":", 1)
                        nested_map[nk.strip().lower()] = _unquote(nv)
                    i += 1
            meta[k] = items if is_list else (nested_map if nested_map else [])
            continue

        if v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            meta[k] = [_unquote(p) for p in inner.split(",") if p.strip()] if inner else []
            continue

        meta[k] = _unquote(v)
    return meta


def _coerce_presets(raw: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list):
        return ()
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("title") or "").strip()
            instruction = str(item.get("instruction") or item.get("prompt") or item.get("question") or "").strip()
            if label and instruction:
                pid = str(item.get("id") or f"preset_{idx + 1}").strip().lower()
                raw_fu = item.get("followup", True)
                followup = raw_fu if isinstance(raw_fu, bool) else str(raw_fu).strip().lower() != "false"
                out.append({
                    "id": pid,
                    "label": label,
                    "prompt": instruction,
                    "instruction": instruction,
                    "followup": followup,
                })
        elif isinstance(item, str) and item.strip():
            text = item.strip()
            out.append({
                "id": f"preset_{idx + 1}",
                "label": text[:40],
                "prompt": text,
                "instruction": text,
                "followup": True,
            })
    return tuple(out)


def parse_skill_markdown(
    raw_markdown: str,
    *,
    slot: str,
    name: str,
    source: str,
    path: Path,
) -> SkillSpec:
    """解析并校验 SKILL.md，返回不可变 SkillSpec。"""
    clean_slot = validate_skill_slot(slot)
    clean_name = validate_skill_name(name)
    if not isinstance(raw_markdown, str) or not raw_markdown.strip():
        raise WorkspaceError("Skill 内容不能为空", 422)
    if len(raw_markdown.encode("utf-8")) > MAX_SKILL_BYTES:
        raise WorkspaceError("Skill 文件体积超过 128 KiB 上限", 422)

    normalized = raw_markdown.replace("\r\n", "\n").lstrip("\ufeff")
    if not normalized.startswith("---\n"):
        raise WorkspaceError("SKILL.md 必须以 '---' YAML Frontmatter 开头", 422)
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            end_idx = len(normalized) - 4
            body = ""
        else:
            raise WorkspaceError("SKILL.md 缺少结束 '---' Frontmatter 分隔符", 422)
    else:
        body = normalized[end_idx + 5 :].strip()

    fm_block = normalized[4:end_idx]
    meta = _parse_frontmatter_lines(fm_block)

    title = str(meta.get("title") or meta.get("name") or clean_name).strip()[:120]
    description = str(meta.get("description") or "").strip()[:400]
    if not description:
        raise WorkspaceError("SKILL.md Frontmatter 必须包含非空 description 字段", 422)
    if not body:
        raise WorkspaceError("SKILL.md 指令正文不能为空", 422)

    version = str(meta.get("version") or "1.0").strip()[:32]
    output_format = str(meta.get("output_format") or "markdown").strip().lower()[:32] or "markdown"
    output_kind = str(meta.get("output_kind") or "").strip().lower()[:64]
    raw_hints = meta.get("match_hints")
    if isinstance(raw_hints, list):
        hints = tuple(str(h).strip() for h in raw_hints if str(h).strip())
    elif isinstance(raw_hints, str) and raw_hints.strip():
        hints = tuple(p.strip() for p in raw_hints.split(",") if p.strip())
    else:
        hints = ()

    raw_engines = meta.get("engines")
    if isinstance(raw_engines, list):
        raw_eng_list = [str(e).strip().lower() for e in raw_engines]
    elif isinstance(raw_engines, str) and raw_engines.strip():
        raw_eng_list = [p.strip().lower() for p in raw_engines.split(",")]
    else:
        raw_eng_list = []
    engines = tuple(dict.fromkeys(e for e in raw_eng_list if e in VALID_PPT_ENGINES))
    if clean_slot == "ppt" and not engines:
        engines = ("notebooklm",)

    return SkillSpec(
        slot=clean_slot,
        name=clean_name,
        title=title,
        description=description,
        version=version,
        body=body,
        source=source,
        path=path,
        match_hints=hints,
        output_format=output_format,
        output_kind=output_kind,
        presets=_coerce_presets(meta.get("presets")),
        engines=engines,
        raw_markdown=normalized,
    )
