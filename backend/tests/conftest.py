"""全量测试共享夹具。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))


@pytest.fixture(autouse=True)
def _no_real_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认禁用真实浏览器内核：装了 Chrome 的机器上测试不得拉浏览器、不得出网；需要内核的用例自行打开。"""
    from mica.knowledge import web_capture

    monkeypatch.setattr(web_capture, "_find_kernel", lambda: "")
