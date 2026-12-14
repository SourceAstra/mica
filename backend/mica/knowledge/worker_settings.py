"""后台运行参数视图（单一真实源已收口至 runtime_config，保持调用点签名兼容）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mica.config import runtime_config


def _flat(data_root: Path | None = None) -> dict[str, int]:
    workers = runtime_config.section("workers", data_root=data_root)
    briefing = {f"briefing_{k}": v for k, v in runtime_config.section("briefing", data_root=data_root).items()}
    return {"version": 1, **workers, **briefing}


DEFAULT = _flat()


def get_settings(workspace: Any = None) -> dict[str, Any]:
    data_root = getattr(workspace, "root", None)
    return {"revision_id": "", "value": _flat(data_root)}
