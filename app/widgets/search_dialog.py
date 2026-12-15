"""自选股搜索对话框：按名称或代码检索 A 股并加入自选。"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from providers.quote_provider import normalize_code
from services.market_service import MarketService
from services.stock_manager import MAX_WATCHLIST, StockManager
from utils.logger import get_logger

logger = get_logger(__name__)


class SearchDialog(QDialog):
    def __init__(
        self,
        service: MarketService,
        manager: StockManager,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.manager = manager
        self.setWindowTitle("添加自选股票")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(True)
        self.resize(440, 430)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        hint = QLabel(
            "输入名称或代码搜索（支持沪深 A 股、创业板、科创板、北交所、ETF 与港股）。"
            f"自选最多 {MAX_WATCHLIST} 只。"
        )
        hint.setWordWrap(True)
        hint.setObjectName("Dim")
        layout.addWidget(hint)

        self.edit = QLineEdit()
        self.edit.setPlaceholderText("例如：贵州茅台 / 600519 / 510300 / 00700")
        self.edit.setClearButtonEnabled(True)
        layout.addWidget(self.edit)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(False)
        layout.addWidget(self.list, 1)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("Muted")
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        self.add_button = QPushButton("加入自选")
        self.add_button.setDefault(True)
        close_button = QPushButton("关闭")
        buttons.addStretch(1)
        buttons.addWidget(self.add_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(280)
        self._debounce.timeout.connect(self._search)

        self.edit.textChanged.connect(self._on_text_changed)
        self.edit.returnPressed.connect(self._add_current)
        self.list.itemDoubleClicked.connect(lambda _item: self._add_current())
        self.add_button.clicked.connect(self._add_current)
        close_button.clicked.connect(self.accept)

        self.service.search_results.connect(self._on_results)
        self.service.stock_list_ready.connect(self._on_stock_list_ready)

    # ------------------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.service.warmup_stock_list()
        self.edit.setFocus()

    def _on_text_changed(self, text: str) -> None:
        keyword = text.strip()
        if not keyword:
            self.list.clear()
            self.status.setText("")
            self._debounce.stop()
            return
        self._debounce.start()

    def _search(self) -> None:
        keyword = self.edit.text().strip()
        if not keyword:
            return
        self.status.setText("搜索中…")
        if not self.service.request_search(keyword):
            self.status.setText("已提交搜索，正在等待数据源返回…")

    def _on_results(self, keyword: str, rows: List[dict]) -> None:
        if keyword != self.edit.text().strip():
            return
        self.list.clear()
        for row in rows or []:
            code = str(row.get("code") or "")
            name = str(row.get("name") or code)
            exchange = str(row.get("exchange") or "")
            item = QListWidgetItem(f"{code}  {name}    {exchange}")
            item.setData(Qt.ItemDataRole.UserRole, code)
            if code in self.manager.watchlist:
                item.setText(item.text() + "  （已在自选）")
            self.list.addItem(item)
        if not rows:
            self.status.setText("未找到匹配股票，请检查名称或代码。股票列表首次加载可能需要数秒。")
        else:
            self.status.setText(f"找到 {len(rows)} 条结果，双击或回车即可加入自选。")
            self.list.setCurrentRow(0)

    def _on_stock_list_ready(self, count: int) -> None:
        if self.edit.text().strip() and self.list.count() == 0:
            self.status.setText(f"股票列表已加载（{count} 条），正在重新搜索…")
            self._search()

    def _add_current(self) -> None:
        item = self.list.currentItem()
        if item is None:
            keyword = self.edit.text().strip()
            if normalize_code(keyword):
                self._add_code(keyword)
            else:
                self.status.setText("请先在搜索结果中选择一只股票。")
            return
        self._add_code(str(item.data(Qt.ItemDataRole.UserRole) or ""))

    def _add_code(self, code: str) -> None:
        if not code:
            return
        ok, message = self.manager.add(code)
        name = ""
        item = self.list.currentItem()
        if item is not None:
            name = item.text().split("  ", 1)[-1].split("    ", 1)[0]
        self.status.setText(f"{message}：{name or code}")
        if ok:
            self.edit.clear()
            self.list.clear()
            self.edit.setFocus()
        else:
            for row in range(self.list.count()):
                entry = self.list.item(row)
                if entry and str(entry.data(Qt.ItemDataRole.UserRole) or "") == code:
                    if "已在自选" not in entry.text():
                        entry.setText(entry.text() + "  （已在自选）")
                    break

    def _disconnect(self) -> None:
        try:
            self.service.search_results.disconnect(self._on_results)
        except (RuntimeError, TypeError):
            pass
        try:
            self.service.stock_list_ready.disconnect(self._on_stock_list_ready)
        except (RuntimeError, TypeError):
            pass

    def done(self, result: int) -> None:  # noqa: D401
        self._disconnect()
        super().done(result)
