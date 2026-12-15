"""沪深大盘资金流明细窗口。

所有数字均标注统计日期、来源与状态；缺失值显示“暂无可用数据”，不使用 0 代替。
"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.theme import change_color, status_color
from data.models import DailyFlow, MarketFlowSnapshot
from utils.formatting import fmt_amount, fmt_ratio, status_text

ROWS = [
    ("main_net_inflow", "main_total", "主力净流入"),
    ("super_large_net_inflow", "super_large_total", "超大单净流入"),
    ("large_net_inflow", "large_total", "大单净流入"),
    ("medium_net_inflow", "medium_total", "中单净流入"),
    ("small_net_inflow", "small_total", "小单净流入"),
]


def _table() -> QTableWidget:
    table = QTableWidget()
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    table.verticalHeader().setVisible(False)
    table.setShowGrid(False)
    table.setWordWrap(False)
    return table


class MarketFlowDialog(QDialog):
    refresh_requested = Signal()

    def __init__(self, palette: dict, snapshot: Optional[MarketFlowSnapshot] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.palette_map = palette
        self.setWindowTitle("沪深大盘资金流")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(True)
        self.resize(760, 540)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(7)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("Dim")
        self.meta_label.setWordWrap(True)
        layout.addWidget(self.meta_label)

        self.flow_table = _table()
        self.flow_table.setColumnCount(4)
        self.flow_table.setHorizontalHeaderLabels(["项目", "沪市", "深市", "沪深合计"])
        self.flow_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.flow_table.setFixedHeight(30 + 6 * 26)
        layout.addWidget(self.flow_table)

        breadth_row = QHBoxLayout()
        breadth_row.setContentsMargins(0, 0, 0, 0)
        breadth_row.setSpacing(14)
        self.breadth_label = QLabel("涨跌家数：暂无数据")
        self.breadth_label.setObjectName("Dim")
        self.breadth_meta = QLabel("")
        self.breadth_meta.setObjectName("Muted")
        breadth_row.addWidget(self.breadth_label)
        breadth_row.addStretch(1)
        breadth_row.addWidget(self.breadth_meta)
        layout.addLayout(breadth_row)

        history_title = QLabel("近 5 个交易日资金流（沪深合并，仅两端口径齐全时展示）")
        history_title.setObjectName("Dim")
        layout.addWidget(history_title)

        self.history_table = _table()
        self.history_table.setColumnCount(3)
        self.history_table.setHorizontalHeaderLabels(["日期", "主力净流入", "净流入占比"])
        self.history_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.history_table.setFixedHeight(30 + 6 * 25)
        layout.addWidget(self.history_table)

        self.history_empty = QLabel("暂无可用数据")
        self.history_empty.setObjectName("Muted")
        layout.addWidget(self.history_empty)

        self.note_label = QLabel("")
        self.note_label.setWordWrap(True)
        self.note_label.setObjectName("Muted")
        layout.addWidget(self.note_label, 1)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        buttons.addStretch(1)
        refresh_button = QPushButton("立即刷新")
        close_button = QPushButton("关闭")
        buttons.addWidget(refresh_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        refresh_button.clicked.connect(self.refresh_requested.emit)
        close_button.clicked.connect(self.accept)

        self.set_snapshot(snapshot)

    # ------------------------------------------------------------------
    def set_palette(self, palette: dict) -> None:
        self.palette_map = palette
        if self._snapshot() is not None:
            self.set_snapshot(self._snapshot())

    def _snapshot(self) -> Optional[MarketFlowSnapshot]:
        return getattr(self, "_snapshot_value", None)

    def set_snapshot(self, snapshot: Optional[MarketFlowSnapshot]) -> None:
        self._snapshot_value = snapshot
        colors = self.palette_map
        if snapshot is None:
            self.meta_label.setText("暂无可用数据：数据源未返回大盘资金流。")
            self._fill_flow_table(None)
            self.history_table.setRowCount(0)
            self.history_table.setVisible(False)
            self.history_empty.setVisible(True)
            self.breadth_label.setText("涨跌家数：暂无数据")
            self.breadth_meta.setText("")
            self.note_label.setText(
                "说明：资金流为行情服务商按成交单大小分类的估算值，"
                "并非交易所披露的真实资金净流动。"
            )
            return

        stamp = (
            snapshot.timestamp.strftime("%Y-%m-%d %H:%M:%S")
            if snapshot.timestamp
            else "时间未知"
        )
        self.meta_label.setText(
            f"数据状态：{status_text(snapshot.data_status)}    统计时间：{stamp}    "
            f"来源：{snapshot.source or '未知'}"
        )
        self.meta_label.setStyleSheet(
            f"color:{status_color(snapshot.data_status, colors)};font-size:10px;"
        )
        self._fill_flow_table(snapshot)

        breadth = snapshot.breadth
        if breadth is not None and (breadth.up is not None or breadth.down is not None):
            self.breadth_label.setText(
                f"涨跌家数（{breadth.scope}）：上涨 "
                f"{breadth.up if breadth.up is not None else '—'}  /  下跌 "
                f"{breadth.down if breadth.down is not None else '—'}  /  平盘 "
                f"{breadth.flat if breadth.flat is not None else '—'}"
            )
            breadth_stamp = (
                breadth.timestamp.strftime("%H:%M:%S") if breadth.timestamp else "时间未知"
            )
            self.breadth_meta.setText(
                f"{status_text(breadth.data_status)} · {breadth_stamp} · {breadth.source or '未知'}"
            )
        else:
            self.breadth_label.setText("涨跌家数：暂无可用数据")
            self.breadth_meta.setText("")

        self._fill_history(snapshot.daily)
        self.note_label.setText(snapshot.note or "资金流为行情服务商分类估算值，非交易所披露数据。")

    def _fill_flow_table(self, snapshot: Optional[MarketFlowSnapshot]) -> None:
        self.flow_table.setRowCount(len(ROWS) + 1)
        self.flow_table.setVerticalHeaderLabels([])
        colors = self.palette_map
        for index, (key, total_attr, title) in enumerate(ROWS):
            self._set_cell(index, 0, title, colors["text_dim"])
            for column, flow in enumerate((snapshot.sh if snapshot else None,
                                           snapshot.sz if snapshot else None), start=1):
                value = getattr(flow, key, None) if flow is not None else None
                text = fmt_amount(value, signed=True) if value is not None else "暂无数据"
                self._set_cell(
                    index,
                    column,
                    text,
                    change_color(value, colors) if value is not None else colors["muted"],
                )
            total = getattr(snapshot, total_attr, None) if snapshot else None
            total_text = fmt_amount(total, signed=True) if total is not None else "暂无数据"
            self._set_cell(
                index,
                3,
                total_text,
                change_color(total, colors) if total is not None else colors["muted"],
            )

        ratio_index = len(ROWS)
        self._set_cell(ratio_index, 0, "净流入占比", colors["text_dim"])
        sh_ratio = snapshot.sh.net_inflow_ratio if snapshot and snapshot.sh else None
        sz_ratio = snapshot.sz.net_inflow_ratio if snapshot and snapshot.sz else None
        total_ratio = snapshot.ratio_total if snapshot else None
        for column, value in ((1, sh_ratio), (2, sz_ratio), (3, total_ratio)):
            text = fmt_ratio(value) if value is not None else "暂无数据"
            self._set_cell(
                ratio_index,
                column,
                text,
                change_color(value, colors) if value is not None else colors["muted"],
            )

    def _set_cell(self, row: int, column: int, text: str, color: str) -> None:
        item = QTableWidgetItem(text)
        item.setTextAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            if column == 0
            else Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        item.setForeground(QColor(color))
        self.flow_table.setItem(row, column, item)

    def _fill_history(self, daily: List[DailyFlow]) -> None:
        items = [entry for entry in (daily or []) if entry.day][-5:]
        self.history_table.setRowCount(len(items))
        colors = self.palette_map
        for row, entry in enumerate(items):
            day_item = QTableWidgetItem(entry.day)
            day_item.setForeground(QColor(colors["text_dim"]))
            main_item = QTableWidgetItem(
                fmt_amount(entry.main_net_inflow, signed=True)
                if entry.main_net_inflow is not None
                else "暂无数据"
            )
            main_item.setForeground(
                QColor(
                    change_color(entry.main_net_inflow, colors)
                    if entry.main_net_inflow is not None
                    else colors["muted"]
                )
            )
            main_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            ratio_item = QTableWidgetItem(
                fmt_ratio(entry.net_inflow_ratio)
                if entry.net_inflow_ratio is not None
                else "暂无数据"
            )
            ratio_item.setForeground(
                QColor(
                    change_color(entry.net_inflow_ratio, colors)
                    if entry.net_inflow_ratio is not None
                    else colors["muted"]
                )
            )
            ratio_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.history_table.setItem(row, 0, day_item)
            self.history_table.setItem(row, 1, main_item)
            self.history_table.setItem(row, 2, ratio_item)
        has_items = bool(items)
        self.history_table.setVisible(has_items)
        self.history_empty.setVisible(not has_items)
        if has_items:
            self.history_empty.setText("")
