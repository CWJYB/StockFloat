"""系统托盘图标与菜单。"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from utils.logger import get_logger

logger = get_logger(__name__)


def build_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    gradient = QLinearGradient(0, 0, 64, 64)
    gradient.setColorAt(0.0, QColor("#2f6fe0"))
    gradient.setColorAt(1.0, QColor("#0d3f8f"))
    painter.setBrush(gradient)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, 60, 60, 14, 14)
    painter.setPen(QColor("#ffffff"))
    font = QFont("Microsoft YaHei UI", 30)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "股")
    painter.end()
    return QIcon(pixmap)


class SystemTray(QObject):
    show_requested = Signal()
    hide_requested = Signal()
    manage_requested = Signal()
    settings_requested = Signal()
    market_flow_requested = Signal()
    sector_flow_requested = Signal()
    status_requested = Signal()
    autostart_requested = Signal(bool)
    quit_requested = Signal()
    toggle_requested = Signal()

    def __init__(self, autostart_enabled: bool = False, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.available = QSystemTrayIcon.isSystemTrayAvailable()
        self.icon = QSystemTrayIcon(build_icon(), self)
        self.icon.setToolTip("StockFloat · 鼠标移到屏幕顶部展开行情")
        self.menu = QMenu()
        self._build_menu(autostart_enabled)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._on_activated)

    def _build_menu(self, autostart_enabled: bool) -> None:
        show_action = QAction("显示行情窗口", self.menu)
        show_action.triggered.connect(self.show_requested.emit)
        hide_action = QAction("隐藏行情窗口", self.menu)
        hide_action.triggered.connect(self.hide_requested.emit)
        manage_action = QAction("管理自选股票", self.menu)
        manage_action.triggered.connect(self.manage_requested.emit)
        market_action = QAction("大盘资金流向", self.menu)
        market_action.triggered.connect(self.market_flow_requested.emit)
        sector_action = QAction("板块资金流向", self.menu)
        sector_action.triggered.connect(self.sector_flow_requested.emit)
        settings_action = QAction("设置", self.menu)
        settings_action.triggered.connect(self.settings_requested.emit)
        status_action = QAction("检查数据源状态", self.menu)
        status_action.triggered.connect(self.status_requested.emit)

        self.autostart_action = QAction("开机启动", self.menu)
        self.autostart_action.setCheckable(True)
        self.autostart_action.setChecked(bool(autostart_enabled))
        self.autostart_action.toggled.connect(self.autostart_requested.emit)

        quit_action = QAction("退出程序", self.menu)
        quit_action.triggered.connect(self.quit_requested.emit)

        self.menu.addAction(show_action)
        self.menu.addAction(hide_action)
        self.menu.addSeparator()
        self.menu.addAction(manage_action)
        self.menu.addAction(market_action)
        self.menu.addAction(sector_action)
        self.menu.addAction(settings_action)
        self.menu.addAction(status_action)
        self.menu.addSeparator()
        self.menu.addAction(self.autostart_action)
        self.menu.addSeparator()
        self.menu.addAction(quit_action)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_requested.emit()

    def show(self) -> None:
        if self.available:
            self.icon.show()
        else:
            logger.warning("当前系统不支持系统托盘图标")

    def hide(self) -> None:
        self.icon.hide()

    def show_message(self, title: str, message: str, timeout_ms: int = 4000) -> None:
        if self.available:
            self.icon.showMessage(
                title, message, QSystemTrayIcon.MessageIcon.Information, timeout_ms
            )

    def set_autostart_state(self, enabled: bool) -> None:
        self.autostart_action.blockSignals(True)
        self.autostart_action.setChecked(bool(enabled))
        self.autostart_action.blockSignals(False)
