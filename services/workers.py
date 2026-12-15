"""后台任务：所有网络请求都在线程池中执行，UI 线程永不阻塞。"""
from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Signal

from utils.logger import get_logger

logger = get_logger(__name__)


class TaskBridge(QObject):
    ok = Signal(str, object)
    err = Signal(str, str)


class ApiTask(QRunnable):
    def __init__(self, key: str, func: Callable[[], Any], bridge: TaskBridge) -> None:
        super().__init__()
        self.key = key
        self.func = func
        self.bridge = bridge
        self.setAutoDelete(True)

    def run(self) -> None:  # noqa: D401
        try:
            result = self.func()
        except Exception as exc:  # noqa: BLE001 - 后台任务必须兜底
            logger.warning("后台任务失败[%s]: %s", self.key, exc)
            self.bridge.err.emit(self.key, str(exc) or exc.__class__.__name__)
            return
        self.bridge.ok.emit(self.key, result)
