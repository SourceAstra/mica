"""Skill 目录热加载器（内置目录 + 可选 MICA_EXTRA_SKILLS_DIR / 用户覆盖层），复用 core/ext.py。"""

from __future__ import annotations

import os
from pathlib import Path

from mica.core.ext import HotDirectoryLoader

from .spec import VALID_SKILL_SLOTS, SkillSpec, parse_skill_markdown

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "builtin"


class SkillLoader:
    """扫描 builtin、用户覆盖层及可选 MICA_EXTRA_SKILLS_DIR，按 mtime_ns 热重载并隔离损坏文件。"""

    def __init__(
        self,
        data_dir: Path,
        *,
        builtin_dir: Path | None = None,
        extra_dir: Path | None = None,
    ) -> None:
        self.user_dir = Path(data_dir) / "skills"
        self.builtin_dir = builtin_dir or BUILTIN_SKILLS_DIR
        self._explicit_extra_dir = extra_dir
        self._loaders: dict[tuple[str, str], HotDirectoryLoader[SkillSpec]] = {}
        for source in ("builtin", "user", "extra"):
            for slot in VALID_SKILL_SLOTS:
                self._loaders[(source, slot)] = HotDirectoryLoader(
                    pattern="*/SKILL.md",
                    parser=self._make_parser(source, slot),
                    source_key=lambda p, _s=source, _sl=slot: f"skill:{_s}:{_sl}/{p.parent.name}",
                )

    def _resolve_extra_dir(self) -> Path | None:
        if self._explicit_extra_dir is not None:
            return self._explicit_extra_dir
        raw = os.environ.get("MICA_EXTRA_SKILLS_DIR", "").strip()
        return Path(raw) if raw else None

    @staticmethod
    def _make_parser(source: str, slot: str):
        def _parse(path: Path) -> SkillSpec:
            raw = path.read_text(encoding="utf-8")
            return parse_skill_markdown(
                raw,
                slot=slot,
                name=path.parent.name,
                source=source,
                path=path,
            )

        return _parse

    def load_builtin_slot(self, slot: str, *, force: bool = False) -> dict[str, SkillSpec]:
        """仅返回内置目录中指定槽位的 {name: SkillSpec}，供局部覆盖回退 references/presets 使用。"""
        builtin_loader = self._loaders[("builtin", slot)]
        return {spec.name: spec for spec in builtin_loader.scan([self.builtin_dir / slot], force=force).values()}

    def load_slot(self, slot: str, *, force: bool = False) -> tuple[dict[str, SkillSpec], list[dict[str, str]]]:
        """返回指定槽位合并后的 {name: SkillSpec}（覆盖顺序：extra > user > builtin）与去重错误列表。"""
        merged: dict[str, SkillSpec] = {}
        errors: list[dict[str, str]] = []

        builtin_loader = self._loaders[("builtin", slot)]
        for spec in builtin_loader.scan([self.builtin_dir / slot], force=force).values():
            merged[spec.name] = spec
        errors.extend(builtin_loader.errors())

        user_loader = self._loaders[("user", slot)]
        for spec in user_loader.scan([self.user_dir / slot], force=force).values():
            merged[spec.name] = spec
        errors.extend(user_loader.errors())

        extra_root = self._resolve_extra_dir()
        if extra_root is not None:
            extra_loader = self._loaders[("extra", slot)]
            for spec in extra_loader.scan([extra_root / slot], force=force).values():
                merged[spec.name] = spec
            errors.extend(extra_loader.errors())

        return merged, errors
