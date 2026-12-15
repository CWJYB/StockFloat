"""板块资金流向窗口：行业/概念板块的主力净流入与净流出排行。"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
from data.models import SectorFlow
from providers.sector_flow_provider import SECTOR_NOTE
from utils.formatting import fmt_amount, fmt_ratio, fmt_short_time, status_text

REFRESH_MS = 30000
ROWS = 20


def _table() -> QTableWidget:
    table = QTableWidget()
    table.setColumnCount(8)
    table.setHorizontalHeaderLabels(
        ["排名", "板块", "涨跌幅", "主力净流入", "净占比", "超大单", "大单", "领涨股"]
    )
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    table.verticalHeader().setVisible(False)
    table.setShowGrid(False)
    table.setWordWrap(False)
    header = table.horizontalHeader()
    for index in (0, 2, 3, 4, 5, 6):
        header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
    header.setSectionResizeMode(7, QHeaderView.ResizeMode.Stretch)
    table.setFixedHeight(30 + ROWS * 26)
    return table


class SectorFlowDialog(QDialog):
    refresh_requested = Signal(str, bool)

    def __init__(self, palette: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.palette_map = palette
        self._cache: Dict[Tuple[str, bool], List[SectorFlow]] = {}
        self.setWindowTitle("板块资金流向")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(True)
        self.resize(880, 700)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(7)

        self.meta_label = QLabel("正在加载板块资金…")
        self.meta_label.setObjectName("Dim")
        self.meta_label.setWordWrap(True)
        layout.addWidget(self.meta_label)

        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(10)
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("行业板块", "industry")
        self.kind_combo.addItem("概念板块", "concept")
        self.order_combo = QComboBox()
        self.order_combo.addItem("主力净流入榜", False)
        self.order_combo.addItem("主力净流出榜", True)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setFixedWidth(64)
        controls.addWidget(QLabel("板块类型"))
        controls.addWidget(self.kind_combo)
        controls.addWidget(QLabel("排序"))
        controls.addWidget(self.order_combo)
        controls.addWidget(self.refresh_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.table = _table()
        layout.addWidget(self.table)

        self.empty_label = QLabel("暂无板块资金数据")
        self.empty_label.setObjectName("Muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setFixedHeight(28)
        layout.addWidget(self.empty_label)

        note = QLabel(SECTOR_NOTE)
        note.setObjectName("Muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        status = QLabel("每 30 秒自动刷新，仅在窗口打开时请求")
        status.setObjectName("Muted")
        close_button = QPushButton("关闭")
        close_button.setFixedWidth(64)
        bottom.addWidget(status)
        bottom.addStretch(1)
        bottom.addWidget(close_button)
        layout.addLayout(bottom)

        self.refresh_button.clicked.connect(self._request_current)
        self.kind_combo.currentIndexChanged.connect(self._on_selection_changed)
        self.order_combo.currentIndexChanged.connect(self._on_selection_changed)
        close_button.clicked.connect(self.accept)

        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._request_current)
        self._timer.start()

    # ------------------------------------------------------------------ 请求
    def _current(self) -> Tuple[str, bool]:
        kind = str(self.kind_combo.currentData() or "industry")
        ascending = bool(self.order_combo.currentData())
        return kind, ascending

    def _request_current(self) -> None:
        kind, ascending = self._current()
        self.refresh_requested.emit(kind, ascending)

    def request_current(self) -> None:
        """打开窗口时立即请求当前榜单。"""
        self._request_current()

    def _on_selection_changed(self, _index: int) -> None:
        kind, ascending = self._current()
        cached = self._cache.get((kind, ascending))
        if cached:
            self._render(cached)
        else:
            self.table.setRowCount(0)
            self.empty_label.setText("正在加载板块资金…")
            self.empty_label.setVisible(True)
            self.meta_label.setText("正在加载板块资金…")
        self._request_current()

    # ------------------------------------------------------------------ 展示
    def set_flows(self, kind: str, ascending: bool, items: Optional[List[SectorFlow]]) -> None:
        data = list(items or [])
        self._cache[(kind, ascending)] = data
        if (kind, ascending) != self._current():
            return
        self._render(data)

    def _render(self, items: List[SectorFlow]) -> None:
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            values = [
                str(row + 1),
                item.name or "—",
                fmt_ratio(item.change_pct),
                fmt_amount(item.main_net_inflow, signed=True),
                fmt_ratio(item.main_net_ratio),
                fmt_amount(item.super_large_net_inflow, signed=True),
                fmt_amount(item.large_net_inflow, signed=True),
                f"{item.leader_name} {item.leader_code}".strip() or "—",
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column in (2, 3, 4, 5, 6):
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                else:
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                    )
                if column in (2, 3, 4, 5, 6):
                    source = (
                        item.change_pct
                        if column == 2
                        else item.main_net_inflow
                        if column == 3
                        else item.main_net_ratio
                        if column == 4
                        else item.super_large_net_inflow
                        if column == 5
                        else item.large_net_inflow
                    )
                    cell.setForeground(QColor(change_color(source, self.palette_map)))
                self.table.setItem(row, column, cell)
            self.table.setRowHeight(row, 26)

        self.empty_label.setVisible(not items)
        if not items:
            self.meta_label.setText("暂无数据：板块资金接口未返回有效数据")
            return
        first = items[0]
        color = status_color(first.data_status, self.palette_map)
        self.meta_label.setText(
            f'<span style="color:{color}">{status_text(first.data_status)}</span>'
            f"　统计时间：{fmt_short_time(first.timestamp)}"
            f"　来源：{first.source or '—'}"
            f"　共 {len(items)} 个板块"
        )
        self.meta_label.setToolTip(SECTOR_NOTE)
