"""测试公共配置：使用 Qt offscreen 后端，避免弹窗干扰自动化测试。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture
def wait_until(qapp):
    """在测试中驱动 Qt 事件循环，直到条件成立或超时。"""

    def _wait(condition, timeout_ms: int = 4000) -> bool:
        import time

        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            qapp.processEvents()
            if condition():
                return True
            time.sleep(0.02)
        qapp.processEvents()
        return bool(condition())

    return _wait

