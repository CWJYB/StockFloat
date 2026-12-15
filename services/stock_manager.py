"""自选股管理：增删、排序、选中与持久化。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, Signal

from data.storage import SettingsStore
from providers.quote_provider import normalize_code
from utils.logger import get_logger

logger = get_logger(__name__)

MAX_WATCHLIST = 60


class StockManager(QObject):
    changed = Signal(list, str)

    def __init__(self, store: SettingsStore, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.store = store
        data = store.data or store.load()
        raw = data.get("watchlist") or []
        watchlist: List[str] = []
        for item in raw:
            code = normalize_code(str(item))
            if code and code not in watchlist:
                watchlist.append(code)
        self._watchlist = watchlist[:MAX_WATCHLIST]
        selected = normalize_code(str(data.get("selected_symbol") or ""))
        if selected not in self._watchlist:
            selected = self._watchlist[0] if self._watchlist else ""
        self._selected = selected
        self._persist()

    @property
    def watchlist(self) -> List[str]:
        return list(self._watchlist)

    @property
    def selected(self) -> str:
        return self._selected

    def add(self, code: str, select: bool = True) -> Tuple[bool, str]:
        normalized = normalize_code(code)
        if normalized is None:
            return False, "请输入 6 位 A 股/ETF 代码或 5 位港股代码"
        if normalized in self._watchlist:
            if select:
                self.set_selected(normalized)
            return False, "该股票已在自选列表"
        if len(self._watchlist) >= MAX_WATCHLIST:
            return False, f"自选股最多 {MAX_WATCHLIST} 只，请先删除部分股票"
        self._watchlist.append(normalized)
        if select or not self._selected:
            self._selected = normalized
        self._persist()
        self.changed.emit(self.watchlist, self._selected)
        return True, "已添加"

    def remove(self, code: str) -> bool:
        normalized = normalize_code(code)
        if normalized not in self._watchlist:
            return False
        self._watchlist.remove(normalized)
        if self._selected == normalized:
            self._selected = self._watchlist[0] if self._watchlist else ""
        self._persist()
        self.changed.emit(self.watchlist, self._selected)
        return True

    def move(self, code: str, delta: int) -> bool:
        normalized = normalize_code(code)
        if normalized not in self._watchlist:
            return False
        index = self._watchlist.index(normalized)
        target = index + delta
        if target < 0 or target >= len(self._watchlist):
            return False
        self._watchlist.pop(index)
        self._watchlist.insert(target, normalized)
        self._persist()
        self.changed.emit(self.watchlist, self._selected)
        return True

    def set_selected(self, code: str) -> None:
        normalized = normalize_code(code)
        if normalized is None or normalized not in self._watchlist:
            return
        if normalized == self._selected:
            return
        self._selected = normalized
        self._persist()
        self.changed.emit(self.watchlist, self._selected)

    def _persist(self) -> None:
        data: Dict[str, Any] = self.store.data
        data["watchlist"] = list(self._watchlist)
        data["selected_symbol"] = self._selected
        self.store.save()
