"""SkillRegistry：统一管理 reader / studio / ppt 三大槽位声明式技能检索与解析。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mica.core.primitives import WorkspaceError

from .loader import SkillLoader
from .spec import (
    VALID_SKILL_SLOTS,
    SkillSpec,
    parse_skill_markdown,
    validate_skill_name,
    validate_skill_slot,
)

DEFAULT_SKILL_BY_SLOT: dict[str, str] = {
    "reader": "default_tech",
    "studio": "research_memo",
    "ppt": "default_deck",
}


class SkillRegistry:
    """面向 Web / IM / MCP 三端统一的声明式技能注册表。"""

    def __init__(
        self,
        data_dir: Path,
        *,
        builtin_dir: Path | None = None,
        extra_dir: Path | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.user_root = self.data_dir / "skills"
        self._loader = SkillLoader(self.data_dir, builtin_dir=builtin_dir, extra_dir=extra_dir)

    def list_skills(self, slot: str = "", *, force: bool = False) -> dict[str, Any]:
        target_slots = (validate_skill_slot(slot),) if slot.strip() else VALID_SKILL_SLOTS
        slots_payload: dict[str, list[dict[str, Any]]] = {}
        all_errors: list[dict[str, str]] = []
        for sl in target_slots:
            items, errs = self._loader.load_slot(sl, force=force)
            slots_payload[sl] = [items[k].to_meta_dict() for k in sorted(items)]
            all_errors.extend(errs)
        return {"slots": slots_payload, "errors": all_errors}

    def get_skill(self, slot: str, name: str) -> SkillSpec | None:
        sl = validate_skill_slot(slot)
        nm = validate_skill_name(name)
        items, _ = self._loader.load_slot(sl)
        return items.get(nm)

    def get_builtin_skill(self, slot: str, name: str) -> SkillSpec | None:
        sl = validate_skill_slot(slot)
        nm = validate_skill_name(name)
        return self._loader.load_builtin_slot(sl).get(nm)

    def resolve(self, slot: str, requested_name: str = "") -> SkillSpec:
        sl = validate_skill_slot(slot)
        items, _ = self._loader.load_slot(sl)
        req = (requested_name or "").strip()
        if req:
            nm = validate_skill_name(req)
            if nm in items:
                return items[nm]
            raise WorkspaceError(f"未找到技能：{sl}/{nm}", 404)
        default_name = DEFAULT_SKILL_BY_SLOT.get(sl, "")
        if default_name and default_name in items:
            return items[default_name]
        if items:
            return items[sorted(items)[0]]
        raise WorkspaceError(f"槽位 {sl} 暂无可用技能", 404)

    def _safe_user_skill_path(self, slot: str, name: str) -> Path:
        sl = validate_skill_slot(slot)
        nm = validate_skill_name(name)
        base = (self.user_root / sl).resolve()
        target = (base / nm / "SKILL.md").resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise WorkspaceError("非法的技能路径", 400) from exc
        return target

    def save_user_skill(self, slot: str, name: str, raw_markdown: str) -> SkillSpec:
        sl = validate_skill_slot(slot)
        nm = validate_skill_name(name)
        target = self._safe_user_skill_path(sl, nm)
        # 先解析校验，格式不合法绝不落盘
        spec = parse_skill_markdown(
            raw_markdown,
            slot=sl,
            name=nm,
            source="user",
            path=target,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(spec.raw_markdown, encoding="utf-8")
        # 强制刷新缓存以立刻可见
        self._loader.load_slot(sl, force=True)
        return spec

    def delete_user_skill(self, slot: str, name: str) -> bool:
        sl = validate_skill_slot(slot)
        nm = validate_skill_name(name)
        target = self._safe_user_skill_path(sl, nm)
        if not target.is_file():
            existing = self.get_skill(sl, nm)
            if existing is not None and existing.source == "builtin":
                raise WorkspaceError("内置只读技能不允许删除（可直接新建同名用户技能覆盖）", 400)
            raise WorkspaceError(f"未找到用户自定义技能：{sl}/{nm}", 404)
        target.unlink()
        try:
            if target.parent.is_dir() and not any(target.parent.iterdir()):
                target.parent.rmdir()
        except OSError:
            pass
        self._loader.load_slot(sl, force=True)
        return True
