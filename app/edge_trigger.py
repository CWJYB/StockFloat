"""屏幕顶部触发检测。

窗口隐藏后无法依赖 enterEvent，因此使用独立的轻量定时器轮询全局鼠标位置。
支持两种触发区：整条顶部边缘（旧行为）与小热区（更隐蔽，需停留才展开）。
"""
from __future__ import annotations

import time
from typing import Callable, Optional

from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QCursor


def compute_trigger_zone(available: QRect, edge_px: int) -> QRect:
    return QRect(available.x(), available.y(), available.width(), max(1, int(edge_px)))


def compute_hotspot_zone(available: QRect, size: int, position: str = "right") -> QRect:
    """在屏幕顶部计算一个小方形热区；position 支持 right/left/center。"""
    side = max(8, int(size))
    side = min(side, available.width(), available.height())
    if position == "left":
        x = available.x()
    elif position == "center":
        x = available.x() + (available.width() - side) // 2
    else:
        x = available.x() + available.width() - side
    return QRect(x, available.y(), side, side)


class EdgeTrigger(QObject):
    hovered = Signal()

    def __init__(
        self,
        zone_provider: Callable[[], QRect],
        interval_ms: int = 45,
        dwell_ms: int = 0,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self._zone_provider = zone_provider
        self._inside = False
        self._inside_since: Optional[float] = None
        self._dwell_ms = max(0, int(dwell_ms))
        self._enabled = True
        self._timer = QTimer(self)
        self._timer.setInterval(max(20, interval_ms))
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not enabled:
            self._inside = False
            self._inside_since = None

    def set_dwell_ms(self, dwell_ms: int) -> None:
        """停留多久才触发；0 表示移入即触发。"""
        self._dwell_ms = max(0, int(dwell_ms))
        self._inside = False
        self._inside_since = None

    def reset(self) -> None:
        self._inside = False
        self._inside_since = None

    def _tick(self) -> None:
        if not self._enabled:
            return
        zone = self._zone_provider()
        if zone is None or not zone.isValid():
            return
        position = QCursor.pos()
        if not zone.contains(position):
            self._inside = False
            self._inside_since = None
            return
        if self._inside:
            return
        now = time.monotonic()
        if self._inside_since is None:
            self._inside_since = now
        if (now - self._inside_since) * 1000.0 >= self._dwell_ms:
            self._inside = True
            self.hovered.emit()

