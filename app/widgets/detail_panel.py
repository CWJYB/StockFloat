"""右侧选中股票详情：报价、分时图与资金流。"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPicture
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.theme import change_color, status_color
from data.models import (
    DailyFlow,
    DataStatus,
    IntradaySeries,
    KLineSeries,
    MoneyFlow,
    Quote,
)
from utils.formatting import (
    fmt_amount,
    fmt_change,
    fmt_pct,
    fmt_price,
    fmt_ratio,
    fmt_volume_hand,
    status_text,
)

try:  # pyqtgraph 缺失时仍可降级运行
    import pyqtgraph as pg

    pg.setConfigOptions(antialias=True)
    HAS_PYQTGRAPH = True
except Exception:  # pragma: no cover
    pg = None
    HAS_PYQTGRAPH = False


INTRADAY_TICKS = [[(0, "09:30"), (120, "11:30"), (240, "15:00")]]
PERIOD_TEXT = {"intraday": "分时", "day": "日K", "week": "周K"}


if HAS_PYQTGRAPH:

    class CandlestickItem(pg.GraphicsObject):
        """用 QPicture 预绘制的蜡烛图，避免逐根 K 线创建图元。"""

        def __init__(self, bars, up_color: str, down_color: str) -> None:
            pg.GraphicsObject.__init__(self)
            self.bars = list(bars)
            self.up_color = up_color
            self.down_color = down_color
            self.picture = QPicture()
            self._generate()

        def _generate(self) -> None:
            painter = QPainter(self.picture)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            width = 0.6
            for index, bar in enumerate(self.bars):
                color = self.up_color if bar.close >= bar.open else self.down_color
                painter.setPen(pg.mkPen(color, width=1))
                painter.drawLine(QPointF(index, bar.low), QPointF(index, bar.high))
                body_low = min(bar.open, bar.close)
                body_high = max(bar.open, bar.close)
                if body_high - body_low < bar.close * 0.0005:
                    body_high = body_low + max(bar.close * 0.0005, 0.001)
                painter.setBrush(pg.mkBrush(color))
                painter.drawRect(QRectF(index - width / 2, body_low, width, body_high - body_low))
            painter.end()

        def paint(self, painter, *args) -> None:  # pragma: no cover - 绘制由 Qt 调用
            painter.drawPicture(0, 0, self.picture)

        def boundingRect(self) -> QRectF:  # pragma: no cover - 绘制由 Qt 调用
            return QRectF(self.picture.boundingRect())

else:  # pragma: no cover
    CandlestickItem = None


def minute_index(moment: datetime) -> int:
    minutes = moment.hour * 60 + moment.minute
    morning_start = 9 * 60 + 30
    morning_end = 11 * 60 + 30
    afternoon_start = 13 * 60
    if minutes <= morning_end:
        return max(0, min(120, minutes - morning_start))
    if minutes <= afternoon_start:
        return 120
    return min(240, 120 + (minutes - afternoon_start))


class DetailPanel(QWidget):
    period_changed = Signal(str)

    def __init__(self, palette: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.palette_map = palette
        self.setObjectName("DetailPanel")
        self._quote: Optional[Quote] = None
        self._series: Optional[IntradaySeries] = None
        self._flow: Optional[MoneyFlow] = None
        self._daily: List[DailyFlow] = []
        self._period = "intraday"
        self._kline: Optional[KLineSeries] = None
        self._candle = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 6, 8, 6)
        outer.setSpacing(2)

        # 标题
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.name_label = QLabel("未选择股票")
        self.name_label.setStyleSheet("font-size:12px;font-weight:700;")
        self.code_label = QLabel("")
        self.code_label.setStyleSheet("font-size:9px;")
        self.status_badge = QLabel("")
        self.status_badge.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.status_badge.setStyleSheet("font-size:9px;")
        header.addWidget(self.name_label)
        header.addWidget(self.code_label)
        header.addStretch(1)
        header.addWidget(self.status_badge)
        outer.addLayout(header)

        # 价格
        price_row = QHBoxLayout()
        price_row.setContentsMargins(0, 0, 0, 0)
        price_row.setSpacing(6)
        self.price_label = QLabel("—")
        self.price_label.setStyleSheet("font-size:19px;font-weight:700;")
        self.change_label = QLabel("")
        self.change_label.setStyleSheet("font-size:10px;font-weight:600;")
        price_row.addWidget(self.price_label)
        price_row.addWidget(self.change_label)
        price_row.addStretch(1)
        outer.addLayout(price_row)

        # 关键指标
        stats = QGridLayout()
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setHorizontalSpacing(10)
        stats.setVerticalSpacing(1)
        self.stat_labels = {}
        keys = ["open", "high", "low", "volume", "amount", "turnover"]
        titles = ["开", "高", "低", "量", "额", "换手"]
        for index, (key, title) in enumerate(zip(keys, titles)):
            cell = QHBoxLayout()
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(3)
            key_label = QLabel(title)
            key_label.setStyleSheet("font-size:9px;")
            value_label = QLabel("—")
            value_label.setStyleSheet("font-size:9px;")
            cell.addWidget(key_label)
            cell.addWidget(value_label)
            cell.addStretch(1)
            stats.addLayout(cell, index // 3, index % 3)
            self.stat_labels[key] = (key_label, value_label)
        outer.addLayout(stats)

        # 周期切换
        period_row = QHBoxLayout()
        period_row.setContentsMargins(0, 2, 0, 0)
        period_row.setSpacing(4)
        self.period_buttons: dict[str, QPushButton] = {}
        for key, text in (("intraday", "分时"), ("day", "日K"), ("week", "周K")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setFixedHeight(16)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, item=key: self._on_period_clicked(item))
            period_row.addWidget(button)
            self.period_buttons[key] = button
        period_row.addStretch(1)
        outer.addLayout(period_row)

        # 走势图
        self.chart_note = QLabel("分时图：暂无数据")
        self.chart_note.setStyleSheet("font-size:9px;")
        outer.addWidget(self.chart_note)

        if HAS_PYQTGRAPH:
            self.chart = pg.PlotWidget()
            self.chart.setMinimumHeight(50)
            self.chart.setMaximumHeight(70)
            self.chart.setMenuEnabled(False)
            self.chart.hideButtons()
            self.chart.setMouseEnabled(x=False, y=False)
            self.chart.setXRange(0, 240, padding=0)
            self.chart.showGrid(x=False, y=True, alpha=0.12)
            self.chart.getPlotItem().setContentsMargins(0, 0, 0, 0)
            self.chart.showAxis("right", False)
            self.chart.showAxis("top", False)
            axis_left = self.chart.getAxis("left")
            axis_left.setWidth(42)
            axis_left.setStyle(showValues=True, tickLength=0)
            axis_bottom = self.chart.getAxis("bottom")
            axis_bottom.setStyle(showValues=True, tickLength=0, tickTextOffset=1)
            axis_bottom.setHeight(16)
            axis_bottom.setTicks(INTRADAY_TICKS)
            self.pre_line = pg.InfiniteLine(
                angle=0, pen=pg.mkPen(palette["border"], style=Qt.PenStyle.DotLine)
            )
            self.chart.addItem(self.pre_line)
            self.price_curve = self.chart.plot([], [])
            self.avg_curve = self.chart.plot([], [])
            outer.addWidget(self.chart)
        else:
            self.chart = None
            fallback = QLabel("pyqtgraph 未安装，分时图不可用（行情数据仍正常）")
            fallback.setStyleSheet("font-size:9px;")
            outer.addWidget(fallback)

        # 资金流
        self.flow_title_row = QHBoxLayout()
        self.flow_title_row.setContentsMargins(0, 0, 0, 0)
        self.flow_title_row.setSpacing(4)
        self.flow_title = QLabel("主力净流入")
        self.flow_title.setStyleSheet("font-size:9px;")
        self.main_value = QLabel("暂无数据")
        self.main_value.setStyleSheet("font-size:13px;font-weight:700;")
        self.ratio_label = QLabel("")
        self.ratio_label.setStyleSheet("font-size:9px;")
        self.flow_title_row.addWidget(self.flow_title)
        self.flow_title_row.addWidget(self.main_value)
        self.flow_title_row.addStretch(1)
        self.flow_title_row.addWidget(self.ratio_label)
        outer.addLayout(self.flow_title_row)

        flow_grid = QGridLayout()
        flow_grid.setContentsMargins(0, 0, 0, 0)
        flow_grid.setHorizontalSpacing(8)
        flow_grid.setVerticalSpacing(0)
        self.flow_cells = {}
        for index, (key, title) in enumerate(
            [
                ("super_large_net_inflow", "超大单"),
                ("large_net_inflow", "大单"),
                ("medium_net_inflow", "中单"),
                ("small_net_inflow", "小单"),
            ]
        ):
            box = QVBoxLayout()
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(0)
            key_label = QLabel(title)
            key_label.setStyleSheet("font-size:9px;")
            value_label = QLabel("—")
            value_label.setStyleSheet("font-size:10px;font-weight:600;")
            box.addWidget(key_label)
            box.addWidget(value_label)
            flow_grid.addLayout(box, 0, index)
            self.flow_cells[key] = value_label
        outer.addLayout(flow_grid)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(4)
        self.five_day_label = QLabel("5日主力：暂无数据")
        self.five_day_label.setStyleSheet("font-size:9px;")
        self.flow_meta_label = QLabel("")
        self.flow_meta_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.flow_meta_label.setStyleSheet("font-size:9px;")
        footer.addWidget(self.five_day_label)
        footer.addStretch(1)
        footer.addWidget(self.flow_meta_label)
        outer.addLayout(footer)
        self.flow_hint = QLabel("")
        self.flow_hint.setWordWrap(True)
        outer.addWidget(self.flow_hint)
        outer.addStretch(1)

        self._apply_palette()
        self.clear()

    # ------------------------------------------------------------------ 主题
    def _apply_palette(self) -> None:
        palette = self.palette_map
        self.name_label.setStyleSheet(f"color:{palette['text']};font-size:12px;font-weight:700;")
        self.code_label.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        self.price_label.setStyleSheet(f"color:{palette['text']};font-size:19px;font-weight:700;")
        for key_label, _ in self.stat_labels.values():
            key_label.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        for _, value_label in self.stat_labels.values():
            value_label.setStyleSheet(f"color:{palette['text_dim']};font-size:9px;")
        self.chart_note.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        self.flow_title.setStyleSheet(f"color:{palette['text_dim']};font-size:9px;")
        self.flow_hint.setStyleSheet(f"color:{palette['muted']};font-size:8px;")
        self.ratio_label.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        for label in self.flow_cells.values():
            label.setStyleSheet(f"color:{palette['text_dim']};font-size:10px;font-weight:600;")
        self.five_day_label.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        self.flow_meta_label.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        button_style = (
            "QPushButton{background:transparent;border:1px solid %s;border-radius:3px;"
            "color:%s;font-size:9px;padding:0 5px;}"
            "QPushButton:checked{background:%s;border-color:%s;color:%s;font-weight:700;}"
            % (
                palette["border_soft"],
                palette["muted"],
                palette["panel_alt"],
                palette["accent"],
                palette["text"],
            )
        )
        for button in self.period_buttons.values():
            button.setStyleSheet(button_style)
        self._update_period_buttons()
        if self.chart is not None:
            self.chart.setBackground(palette["panel"])
            for axis_name in ("left", "bottom"):
                axis = self.chart.getAxis(axis_name)
                axis.setPen(pg.mkPen(palette["border_soft"]))
                axis.setTextPen(pg.mkPen(palette["muted"]))
            self.pre_line.setPen(pg.mkPen(palette["border"], style=Qt.PenStyle.DotLine))
            if self._period != "intraday" and self._kline is not None:
                self._render_kline()
            elif self._series and self._series.points:
                self._render_series()

    def set_palette_map(self, palette: dict) -> None:
        self.palette_map = palette
        self._apply_palette()
        if self._quote is not None:
            self.set_quote(self._quote)
        if self._flow is not None:
            self.set_flow(self._flow, self._daily)

    # ------------------------------------------------------------------ 数据
    def clear(self) -> None:
        self.name_label.setText("未选择股票")
        self.code_label.setText("")
        self.status_badge.setText("")
        self.price_label.setText("—")
        self.price_label.setStyleSheet(
            f"color:{self.palette_map['text']};font-size:19px;font-weight:700;"
        )
        self.change_label.setText("")
        for _, value_label in self.stat_labels.values():
            value_label.setText("—")
        self._kline = None
        self._clear_candle()
        if self._period == "intraday":
            self.chart_note.setText("分时图：暂无数据")
        else:
            self.chart_note.setText(f"{PERIOD_TEXT[self._period]}：加载中…")
        if self.chart is not None:
            self.price_curve.setData([], [])
            self.avg_curve.setData([], [])
            self.pre_line.setValue(0)
            self.pre_line.setVisible(self._period == "intraday")
            self.chart.getAxis("bottom").setTicks(INTRADAY_TICKS)
        self.main_value.setText("暂无数据")
        self.main_value.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:13px;font-weight:700;"
        )
        self.ratio_label.setText("")
        for label in self.flow_cells.values():
            label.setText("—")
            label.setStyleSheet(
                f"color:{self.palette_map['text_dim']};font-size:10px;font-weight:600;"
            )
        self.five_day_label.setText("5日主力：暂无数据")
        self.flow_meta_label.setText("")
        self.flow_hint.setText("")

    def set_quote(self, quote: Quote) -> None:
        self._quote = quote
        colors = self.palette_map
        self.name_label.setText(quote.name or quote.symbol)
        self.code_label.setText(f"{quote.symbol} · {quote.exchange}")
        color = change_color(quote.change_pct, colors)
        self.price_label.setText(fmt_price(quote.last_price))
        self.price_label.setStyleSheet(f"color:{color};font-size:19px;font-weight:700;")
        self.change_label.setText(
            f"{fmt_change(quote.change)}  {fmt_pct(quote.change_pct)}"
        )
        self.change_label.setStyleSheet(f"color:{color};font-size:10px;font-weight:600;")
        self.status_badge.setText(status_text(quote.data_status))
        self.status_badge.setStyleSheet(
            f"color:{status_color(quote.data_status, colors)};font-size:9px;"
        )
        self.setToolTip(
            f"数据来源：{quote.source or '未知'}\n"
            f"更新时间：{quote.timestamp.strftime('%Y-%m-%d %H:%M:%S') if quote.timestamp else '暂无'}\n"
            f"数据状态：{status_text(quote.data_status)}"
        )

        values = {
            "open": fmt_price(quote.open),
            "high": fmt_price(quote.high),
            "low": fmt_price(quote.low),
            "volume": (
                fmt_amount(quote.volume)
                if quote.exchange == "HK"
                else fmt_volume_hand(quote.volume)
            ),
            "amount": fmt_amount(quote.amount) if quote.amount is not None else "暂无数据",
            "turnover": (
                f"{quote.turnover_rate:.2f}%" if quote.turnover_rate is not None else "暂无数据"
            ),
        }
        for key, value in values.items():
            self.stat_labels[key][1].setText(value)

    def set_intraday(self, series: IntradaySeries) -> None:
        self._series = series
        if self._period != "intraday":
            return
        self._clear_candle()
        if self.chart is not None:
            self.pre_line.setVisible(True)
            self.chart.getAxis("bottom").setTicks(INTRADAY_TICKS)
        if not series.points:
            self.chart_note.setText("分时图：暂无可用数据")
            if self.chart is not None:
                self.price_curve.setData([], [])
                self.avg_curve.setData([], [])
            return
        kind = "真实分钟线" if series.is_minute_bars else "快照走势（非完整分钟线）"
        self.chart_note.setText(
            f"分时图：{kind} · {status_text(series.data_status)} · 来源 {series.source or '未知'}"
        )
        self.chart_note.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:9px;"
        )
        self._render_series()

    # ------------------------------------------------------------------ 日/周 K 线
    def _on_period_clicked(self, period: str) -> None:
        if period == self._period:
            self._update_period_buttons()
            return
        self.set_period(period)
        self.period_changed.emit(period)

    def current_period(self) -> str:
        return self._period

    def set_period(self, period: str) -> None:
        self._period = period if period in PERIOD_TEXT else "intraday"
        self._update_period_buttons()
        if self._period == "intraday":
            self._clear_candle()
            if self._series is not None and self._series.points:
                self.set_intraday(self._series)
            else:
                self.chart_note.setText("分时图：暂无数据")
                if self.chart is not None:
                    self.price_curve.setData([], [])
                    self.avg_curve.setData([], [])
                    self.pre_line.setVisible(True)
                    self.chart.getAxis("bottom").setTicks(INTRADAY_TICKS)
            return

        if self.chart is not None:
            self.price_curve.setData([], [])
            self.avg_curve.setData([], [])
            self.pre_line.setVisible(False)
        if self._kline is not None and self._kline.period == self._period:
            self.set_kline(self._kline)
        else:
            self._kline = None
            self._clear_candle()
            self.chart_note.setText(f"{PERIOD_TEXT[self._period]}：加载中…")
            self.chart_note.setStyleSheet(
                f"color:{self.palette_map['muted']};font-size:9px;"
            )
            if self.chart is not None:
                self.chart.setYRange(0, 1, padding=0)
                self.chart.setXRange(0, 1, padding=0)

    def set_kline(self, series: KLineSeries) -> None:
        if series.period != self._period:
            return
        self._kline = series
        if not series.bars:
            self._clear_candle()
            self.chart_note.setText(f"{PERIOD_TEXT[self._period]}：暂无可用数据")
            self.chart_note.setStyleSheet(
                f"color:{self.palette_map['muted']};font-size:9px;"
            )
            return
        note = PERIOD_TEXT[self._period]
        if series.adjust:
            note += f"（{series.adjust}）"
        note += (
            f" · {len(series.bars)} 根 · {status_text(series.data_status)}"
            f" · 来源 {series.source or '未知'}"
        )
        self.chart_note.setText(note)
        self.chart_note.setStyleSheet(f"color:{self.palette_map['muted']};font-size:9px;")
        self._render_kline()

    def _clear_candle(self) -> None:
        if self.chart is not None and self._candle is not None:
            try:
                self.chart.removeItem(self._candle)
            except Exception:  # pragma: no cover - 防御性
                pass
        self._candle = None

    def _render_kline(self) -> None:
        series = self._kline
        if series is None or self.chart is None or not series.bars or CandlestickItem is None:
            return
        colors = self.palette_map
        self.price_curve.setData([], [])
        self.avg_curve.setData([], [])
        self.pre_line.setVisible(False)
        self._clear_candle()
        self._candle = CandlestickItem(series.bars, colors["up"], colors["down"])
        self.chart.addItem(self._candle)
        lows = [bar.low for bar in series.bars]
        highs = [bar.high for bar in series.bars]
        low = min(lows)
        high = max(highs)
        span = max(high - low, abs(high) * 0.002, 0.01)
        self.chart.setYRange(low - span * 0.08, high + span * 0.08, padding=0)
        count = len(series.bars)
        self.chart.setXRange(-0.8, count - 0.2, padding=0)
        ticks = []
        for position in (0, count // 2, count - 1):
            day = series.bars[position].day
            label = day[5:] if len(day) >= 10 else day
            item = (position, label)
            if item not in ticks:
                ticks.append(item)
        self.chart.getAxis("bottom").setTicks([ticks])

    def _update_period_buttons(self) -> None:
        for key, button in self.period_buttons.items():
            button.setChecked(key == self._period)
            if button.isChecked():
                button.setEnabled(True)

    def _render_series(self) -> None:
        series = self._series
        if series is None or self.chart is None or not series.points:
            return
        self._clear_candle()
        self.pre_line.setVisible(True)
        self.chart.getAxis("bottom").setTicks(INTRADAY_TICKS)
        colors = self.palette_map
        xs = [minute_index(point.time) for point in series.points]
        ys = [point.price for point in series.points]
        avg = [point.avg_price if point.avg_price is not None else point.price for point in series.points]
        last = ys[-1]
        pre_close = series.pre_close
        color = colors["up"] if pre_close and last >= pre_close else colors["down"]
        if pre_close is None:
            color = colors["accent"]
        self.price_curve.setData(xs, ys, pen=pg.mkPen(color, width=1.5))
        self.avg_curve.setData(
            xs,
            avg,
            pen=pg.mkPen(colors["muted"], width=1.0, style=Qt.PenStyle.DashLine),
        )
        low = min(ys + ([pre_close] if pre_close is not None else []))
        high = max(ys + ([pre_close] if pre_close is not None else []))
        span = max(high - low, abs(high) * 0.001, 0.01)
        self.chart.setYRange(low - span * 0.12, high + span * 0.12, padding=0)
        if pre_close is not None:
            self.pre_line.setValue(pre_close)
        self.chart.setXRange(0, 240, padding=0)

    def _flow_unavailable_text(self) -> str:
        """说明资金流缺失的原因，避免误以为程序故障。"""
        if self._quote is not None and self._quote.exchange == "HK":
            return "港股资金流暂不可用（moomoo 未返回数据）"
        return "资金流数据源暂不可用（东方财富与新浪均未返回数据）"

    def set_flow(self, flow: Optional[MoneyFlow], daily: Optional[List[DailyFlow]] = None) -> None:
        self._flow = flow
        self._daily = list(daily or [])
        colors = self.palette_map
        if flow is None:
            self.main_value.setText("暂无数据")
            self.main_value.setStyleSheet(
                f"color:{colors['muted']};font-size:13px;font-weight:700;"
            )
            self.ratio_label.setText("数据暂不可用")
            for label in self.flow_cells.values():
                label.setText("暂无数据")
                label.setStyleSheet(f"color:{colors['muted']};font-size:10px;")
            self.five_day_label.setText("5日主力：暂无数据")
            self.flow_meta_label.setText("")
            self.flow_hint.setText(self._flow_unavailable_text())
            return

        self.flow_hint.setText("")
        main = flow.main_net_inflow
        main_color = change_color(main, colors)
        self.main_value.setText(fmt_amount(main, signed=True) if main is not None else "暂无数据")
        self.main_value.setStyleSheet(
            f"color:{main_color};font-size:13px;font-weight:700;"
        )
        self.ratio_label.setText(
            f"占比 {fmt_ratio(flow.net_inflow_ratio)}" if flow.net_inflow_ratio is not None else "占比 —"
        )
        for key, label in self.flow_cells.items():
            value = getattr(flow, key, None)
            label.setText(fmt_amount(value, signed=True) if value is not None else "暂无数据")
            label.setStyleSheet(
                f"color:{change_color(value, colors)};font-size:10px;font-weight:600;"
            )

        five_day = flow.five_day_main
        if five_day is None and self._daily:
            recent = [item.main_net_inflow for item in self._daily[-5:]]
            if len(recent) == 5 and all(value is not None for value in recent):
                five_day = sum(recent)
        if five_day is None:
            self.five_day_label.setText("5日主力：暂无数据")
            self.five_day_label.setStyleSheet(f"color:{colors['muted']};font-size:9px;")
        else:
            self.five_day_label.setText(f"5日主力：{fmt_amount(five_day, signed=True)}")
            self.five_day_label.setStyleSheet(
                f"color:{change_color(five_day, colors)};font-size:9px;font-weight:600;"
            )

        stat = flow.stat_date or "未知日期"
        stamp = flow.timestamp.strftime("%H:%M:%S") if flow.timestamp else "时间未知"
        self.flow_meta_label.setText(f"{stat} {stamp} · {status_text(flow.data_status)}")
        self.flow_meta_label.setStyleSheet(
            f"color:{status_color(flow.data_status, colors)};font-size:9px;"
        )
        raw_bits = []
        for key, title in (
            ("main_net_inflow", "主力"),
            ("super_large_net_inflow", "超大单"),
            ("large_net_inflow", "大单"),
            ("medium_net_inflow", "中单"),
            ("small_net_inflow", "小单"),
        ):
            value = getattr(flow, key, None)
            raw_bits.append(
                f"{title}：{'暂无' if value is None else f'{value:,.0f} 元'}"
            )
        self.flow_meta_label.setToolTip(
            "资金流来源：" + (flow.source or "未知") + "\n"
            + "统计日期：" + stat + "\n"
            + "数据时间：" + (flow.timestamp.strftime("%Y-%m-%d %H:%M:%S") if flow.timestamp else "未知") + "\n"
            + "数据状态：" + status_text(flow.data_status) + "\n"
            + "\n".join(raw_bits)
            + "\n说明：资金流为主力/超大单等分类估算，并非交易所披露的真实资金净流动。"
        )
