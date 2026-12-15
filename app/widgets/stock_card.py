"""自选股卡片。"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.theme import change_color, status_color
from app.widgets.sparkline import Sparkline
from data.models import Quote
from utils.formatting import (
    fmt_amount,
    fmt_change,
    fmt_iso_time,
    fmt_pct,
    fmt_price,
    status_text,
)

CARD_WIDTH = 156
CARD_HEIGHT = 86
COMPACT_WIDTH = 136
COMPACT_HEIGHT = 66


class StockCard(QFrame):
    clicked = Signal(str)

    def __init__(
        self,
        palette: dict,
        compact: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.palette_map = palette
        self.compact = bool(compact)
        self.card_width, self.card_height = (
            (COMPACT_WIDTH, COMPACT_HEIGHT) if self.compact else (CARD_WIDTH, CARD_HEIGHT)
        )
        self._name_size = 10 if self.compact else 11
        self._price_size = 13 if self.compact else 15
        self._pct_size = 10 if self.compact else 11
        self._meta_size = 8 if self.compact else 9
        self.setObjectName("StockCard")
        self.setFixedSize(self.card_width, self.card_height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("selected", False)
        self.symbol = ""
        self._quote: Optional[Quote] = None
        self._points: List[float] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            *((5, 3, 5, 3) if self.compact else (7, 5, 7, 5))
        )
        layout.setSpacing(0 if self.compact else 1)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(3)
        self.name_label = QLabel("—")
        self.name_label.setStyleSheet(f"font-weight:600;font-size:{self._name_size}px;")
        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status_label.setStyleSheet(f"font-size:{self._meta_size}px;")
        top.addWidget(self.name_label, 1)
        top.addWidget(self.status_label)

        middle = QHBoxLayout()
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(4)
        self.price_label = QLabel("—")
        self.price_label.setStyleSheet(f"font-size:{self._price_size}px;font-weight:700;")
        self.pct_label = QLabel("")
        self.pct_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pct_label.setStyleSheet(f"font-size:{self._pct_size}px;font-weight:600;")
        middle.addWidget(self.price_label, 1)
        middle.addWidget(self.pct_label)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(4)
        self.meta_label = QLabel("—")
        self.meta_label.setStyleSheet(f"font-size:{self._meta_size}px;")
        self.spark = Sparkline(
            palette,
            width=48 if self.compact else 56,
            height=14 if self.compact else 18,
        )
        bottom.addWidget(self.meta_label, 1)
        bottom.addWidget(self.spark)

        layout.addLayout(top)
        layout.addLayout(middle)
        layout.addLayout(bottom)

        self._apply_palette()

    # ------------------------------------------------------------------
    def _apply_palette(self) -> None:
        palette = self.palette_map
        self.name_label.setStyleSheet(
            f"color:{palette['text']};font-weight:600;font-size:{self._name_size}px;"
        )
        self.price_label.setStyleSheet(
            f"color:{palette['text']};font-size:{self._price_size}px;font-weight:700;"
        )
        self.meta_label.setStyleSheet(f"color:{palette['muted']};font-size:{self._meta_size}px;")
        self.spark.set_palette_map(palette)

    def set_palette_map(self, palette: dict) -> None:
        self.palette_map = palette
        self._apply_palette()
        if self._quote is not None:
            self.update_data(self._quote, self._points, palette)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", bool(selected))
        self.style().unpolish(self)
        self.style().polish(self)

    def update_data(
        self,
        quote: Quote,
        points: Optional[List[float]] = None,
        palette: Optional[dict] = None,
    ) -> None:
        if palette is not None:
            self.palette_map = palette
            self._apply_palette()
        self.symbol = quote.symbol
        self._quote = quote
        if points is not None:
            self._points = list(points)
        colors = self.palette_map

        self.name_label.setText(quote.name or quote.symbol)
        self.price_label.setText(fmt_price(quote.last_price))
        color = change_color(quote.change_pct, colors)
        self.price_label.setStyleSheet(
            f"color:{color};font-size:{self._price_size}px;font-weight:700;"
        )
        self.pct_label.setText(fmt_pct(quote.change_pct))
        self.pct_label.setStyleSheet(
            f"color:{color};font-size:{self._pct_size}px;font-weight:600;"
        )

        status = status_text(quote.data_status)
        self.status_label.setText(status)
        self.status_label.setStyleSheet(
            f"color:{status_color(quote.data_status, colors)};font-size:{self._meta_size}px;"
        )
        self.meta_label.setText(f"{quote.symbol}  {fmt_change(quote.change)}")
        self.meta_label.setStyleSheet(
            f"color:{colors['muted']};font-size:{self._meta_size}px;"
        )

        if self._points:
            self.spark.set_data(self._points, quote.pre_close, color)
        elif quote.last_price is not None:
            self.spark.set_data([quote.last_price, quote.last_price], quote.pre_close, color)

        amount = fmt_amount(quote.amount) if quote.amount is not None else "暂无可用数据"
        self.setToolTip(
            f"{quote.name}（{quote.symbol}）\n"
            f"最新 {fmt_price(quote.last_price)}  涨跌 {fmt_change(quote.change)} / {fmt_pct(quote.change_pct)}\n"
            f"成交额：{amount}\n"
            f"来源：{quote.source or '未知'}\n"
            f"更新时间：{fmt_iso_time(quote.timestamp)}\n"
            f"状态：{status}"
        )

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self.symbol:
            self.clicked.emit(self.symbol)
        super().mousePressEvent(event)
