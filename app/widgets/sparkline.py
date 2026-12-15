"""轻量迷你走势图（QPainter 绘制，避免为小图引入额外开销）。"""
from __future__ import annotations

from typing import List, Optional, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


class Sparkline(QWidget):
    def __init__(
        self,
        palette: dict,
        width: int = 58,
        height: int = 20,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.palette_map = palette
        self._points: List[float] = []
        self._pre_close: Optional[float] = None
        self._color = palette.get("flat", "#8b9aad")
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_palette_map(self, palette: dict) -> None:
        self.palette_map = palette
        self.update()

    def set_data(
        self,
        points: Sequence[float],
        pre_close: Optional[float] = None,
        color: Optional[str] = None,
    ) -> None:
        self._points = [float(value) for value in points if value is not None]
        self._pre_close = pre_close
        if color:
            self._color = color
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 1.0, -0.5, -1.0)

        if len(self._points) < 2:
            pen = QPen(QColor(self.palette_map.get("border", "#223040")))
            pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.drawLine(rect.left(), rect.center().y(), rect.right(), rect.center().y())
            return

        values = self._points
        low = min(values)
        high = max(values)
        if self._pre_close is not None:
            low = min(low, self._pre_close)
            high = max(high, self._pre_close)
        span = high - low
        if span <= 0:
            span = max(abs(high) * 0.001, 0.01)

        def y_of(value: float) -> float:
            return rect.bottom() - (value - low) / span * rect.height()

        if self._pre_close is not None:
            pen = QPen(QColor(self.palette_map.get("border", "#223040")))
            pen.setStyle(Qt.PenStyle.DotLine)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            y = y_of(self._pre_close)
            painter.drawLine(rect.left(), y, rect.right(), y)

        path = QPainterPath()
        step = rect.width() / max(1, len(values) - 1)
        for index, value in enumerate(values):
            point = QPointF(rect.left() + index * step, y_of(value))
            if index == 0:
                path.moveTo(point)
            else:
                path.lineTo(point)

        color = QColor(self._color)
        area = QPainterPath(path)
        area.lineTo(rect.right(), rect.bottom())
        area.lineTo(rect.left(), rect.bottom())
        area.closeSubpath()
        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        top = QColor(color)
        top.setAlpha(70)
        bottom = QColor(color)
        bottom.setAlpha(0)
        gradient.setColorAt(0.0, top)
        gradient.setColorAt(1.0, bottom)
        painter.fillPath(area, gradient)

        pen = QPen(color)
        pen.setWidthF(1.2)
        painter.setPen(pen)
        painter.drawPath(path)
