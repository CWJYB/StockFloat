"""StockFloat 启动入口。

- Windows 高 DPI 适配
- 单实例：重复启动时唤醒已运行窗口
- 全局异常记录
"""
from __future__ import annotations

import sys
import traceback

from PySide6.QtCore import QCoreApplication, QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from app.main_window import create_controller
from app.system_tray import build_icon
from utils.logger import get_logger, setup_logging
from utils.paths import APP_VERSION, log_dir

SERVER_NAME = "StockFloat-SingleInstance"
logger = get_logger(__name__)


def _install_excepthook() -> None:
    def hook(exc_type, exc_value, exc_tb) -> None:
        logger.error(
            "未捕获异常: %s",
            "".join(traceback.format_exception(exc_type, exc_value, exc_tb)),
        )

    sys.excepthook = hook


def _notify_running_instance() -> bool:
    socket = QLocalSocket()
    socket.connectToServer(SERVER_NAME)
    if not socket.waitForConnected(300):
        return False
    socket.write(b"show\n")
    socket.waitForBytesWritten(300)
    socket.disconnectFromServer()
    return True


def main() -> int:
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("StockFloat")
    app.setOrganizationName("StockFloat")
    app.setApplicationDisplayName("StockFloat")
    app.setApplicationVersion(APP_VERSION)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(build_icon())

    setup_logging()
    _install_excepthook()

    if _notify_running_instance():
        logger.info("检测到已运行的 StockFloat 实例，已请求其显示窗口")
        return 0

    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    controller = None

    if not server.listen(SERVER_NAME):
        logger.warning("单实例服务启动失败: %s", server.errorString())

    try:
        controller = create_controller(app, start_hidden="--autostart" in sys.argv)
    except Exception as exc:  # pragma: no cover - 启动失败兜底
        logger.exception("StockFloat 启动失败")
        QMessageBox.critical(
            None,
            "StockFloat 启动失败",
            f"程序无法启动：{exc}\n\n日志目录：{log_dir()}",
        )
        return 1

    def on_new_connection() -> None:
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            if client is None:
                continue
            client.readyRead.connect(
                lambda c=client: _handle_client(c, controller)
            )
            if client.bytesAvailable():
                _handle_client(client, controller)

    def _handle_client(client: QLocalSocket, ctrl) -> None:
        try:
            payload = bytes(client.readAll()).decode("utf-8", "ignore")
        except Exception:
            payload = ""
        if "show" in payload and ctrl is not None:
            QTimer.singleShot(0, ctrl.show_window)
        client.disconnectFromServer()

    server.newConnection.connect(on_new_connection)
    app.aboutToQuit.connect(controller.shutdown_cleanup)

    logger.info("StockFloat 已就绪，鼠标在屏幕小热区停留后展开行情")
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
