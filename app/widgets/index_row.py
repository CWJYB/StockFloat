"""左侧指数行。"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from app.theme import change_color
from app.widgets.sparkline import Sparkline
from data.models import Quote
from utils.formatting import fmt_iso_time, fmt_pct, fmt_price, status_text


class IndexRow(QWidget):
    def __init__(self, palette: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.palette_map = palette
        self.setFixedHeight(28)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(4)

        self.name_label = QLabel("—")
        self.name_label.setObjectName("Dim")
        self.name_label.setFixedWidth(60)

        self.price_label = QLabel("—")
        self.price_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.price_label.setFixedWidth(74)

        self.pct_label = QLabel("—")
        self.pct_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.pct_label.setFixedWidth(54)

        self.spark = Sparkline(palette, width=62, height=20)

        layout.addWidget(self.name_label)
        layout.addWidget(self.price_label)
        layout.addWidget(self.pct_label)
        layout.addWidget(self.spark, 1)

        self._apply_palette()

    def _apply_palette(self) -> None:
        palette = self.palette_map
        self.name_label.setStyleSheet(f"color:{palette['text_dim']};font-size:10px;")
        self.price_label.setStyleSheet(
            f"color:{palette['text']};font-size:11px;font-weight:600;"
        )
        self.pct_label.setStyleSheet(f"color:{palette['muted']};font-size:10px;font-weight:600;")

    def set_palette_map(self, palette: dict) -> None:
        self.palette_map = palette
        self._apply_palette()
        self.spark.set_palette_map(palette)

    def update_data(
        self,
        quote: Quote,
        points: Optional[List[float]] = None,
        palette: Optional[dict] = None,
    ) -> None:
        if palette is not None:
            self.palette_map = palette
        colors = self.palette_map
        self.name_label.setText(quote.name or quote.symbol)
        self.price_label.setText(fmt_price(quote.last_price))
        self.price_label.setStyleSheet(
            f"color:{change_color(quote.change_pct, colors)};font-size:11px;font-weight:600;"
        )
        self.pct_label.setText(fmt_pct(quote.change_pct))
        self.pct_label.setStyleSheet(
            f"color:{change_color(quote.change_pct, colors)};font-size:10px;font-weight:600;"
        )
        if points:
            self.spark.set_data(points, quote.pre_close, change_color(quote.change_pct, colors))

        amount_text = "暂无可用数据"
        if quote.amount is not None:
            from utils.formatting import fmt_amount

            amount_text = f"{fmt_amount(quote.amount)}（{quote.amount_label or '成交额'}）"
        tooltip = (
            f"{quote.name}（{quote.symbol}）\n"
            f"成交额：{amount_text}\n"
            f"数据来源：{quote.source or '未知'}\n"
            f"更新时间：{fmt_iso_time(quote.timestamp)}\n"
            f"数据状态：{status_text(quote.data_status)}"
        )
        self.setToolTip(tooltip)
