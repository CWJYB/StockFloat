"""应用控制器：串联设置、数据源、服务、刷新调度、悬浮窗与系统托盘。"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from PySide6.QtCore import QObject, QTimer, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from app.edge_trigger import EdgeTrigger
from app.floating_window import FloatingWindow
from app.settings_window import SettingsWindow
from app.system_tray import SystemTray
from app.theme import apply_theme
from app.widgets.market_flow_dialog import MarketFlowDialog
from app.widgets.search_dialog import SearchDialog
from app.widgets.sector_flow_dialog import SectorFlowDialog
from data.cache import Cache
from data.storage import SettingsStore
from data.models import ProviderStatus
from providers.base import MarketDataProvider
from providers.composite import COMPOSITE_NOTES, CompositeProvider
from providers.demo import DEMO_NOTE, DemoProvider
from services.market_service import MarketService
from services.refresh_scheduler import RefreshScheduler
from services.stock_manager import StockManager
from services.trading_calendar import TradingCalendar
from utils import autostart
from utils.logger import get_logger, setup_logging
from utils.paths import log_dir, user_settings_path

logger = get_logger(__name__)

CAPABILITY_TEXT = {
    "index_quotes": "大盘指数",
    "stock_quotes": "自选股报价",
    "intraday": "分时走势",
    "kline": "日/周K线",
    "stock_money_flow": "个股资金流",
    "market_money_flow": "大盘资金流",
    "search": "股票搜索",
    "realtime": "实时行情",
}


class AppController(QObject):
    def __init__(self, app: QApplication, start_hidden: bool = False) -> None:
        super().__init__()
        self.app = app
        self.start_hidden = start_hidden
        self.first_run = not user_settings_path().exists()
        self._closing = False
        self._cleaned = False
        self._last_force_refresh = 0.0

        self.store = SettingsStore()
        self.settings = self.store.load()
        logging_cfg = self.settings.get("logging") or {}
        setup_logging(
            level=str(logging_cfg.get("level", "INFO")),
            max_bytes=int(logging_cfg.get("max_bytes", 5 * 1024 * 1024)),
            backup_count=int(logging_cfg.get("backup_count", 3)),
            log_path=log_dir() / "stockfloat.log",
        )
        logger.info("StockFloat 启动，配置目录: %s", self.store.path.parent)

        appearance = self.settings.get("appearance") or {}
        self.palette = apply_theme(
            app,
            appearance.get("color_scheme", "red_up_green_down"),
            appearance.get("background") or None,
            int(appearance.get("window_opacity", 100)),
        )
        self.calendar = TradingCalendar()
        self.cache = Cache()
        self.manager = StockManager(self.store)

        self.window = FloatingWindow(self.settings, self.calendar, self.palette)
        self.window.reposition()
        self.window.set_watchlist(self.manager.watchlist, self.manager.selected)
        self._connect_window()

        self.provider: Optional[MarketDataProvider] = None
        self.service = None  # type: ignore[assignment]
        self.scheduler = None  # type: ignore[assignment]
        self._retired_services: List[MarketService] = []
        self._active_demo = False
        self._build_services()

        self._settings_dialog: Optional[SettingsWindow] = None
        self._search_dialog: Optional[SearchDialog] = None
        self._market_dialog: Optional[MarketFlowDialog] = None
        self._sector_dialog: Optional[SectorFlowDialog] = None
        self._status_popup_pending = False
        self._last_status_ok: Optional[bool] = None
        self._pending_rebuild = False

        self._tray = SystemTray(autostart.is_enabled(), parent=self)
        self._connect_tray()
        self._tray.show()

        self._edge = EdgeTrigger(
            self.window.trigger_zone,
            dwell_ms=int((self.settings.get("window") or {}).get("trigger_dwell_ms", 400)),
            parent=self,
        )
        self._edge.hovered.connect(self._on_edge_hover)
        self._edge.start()

        self.manager.changed.connect(self._on_watchlist_changed)
        self._bind_screens()

        self.window.set_demo_mode(self._active_demo)
        self.scheduler.start()

        if not self._tray.available:
            logger.warning("系统托盘不可用，启动时直接显示行情面板")
            self.window.show_panel(animated=False)
        elif self.first_run:
            QTimer.singleShot(
                2500,
                lambda: self._tray.show_message(
                    "StockFloat 已启动",
                    "把鼠标移到屏幕左上角的小热区停留约 0.4 秒即可展开行情；点击托盘图标可打开菜单。",
                    6000,
                ),
            )
        if bool((self.settings.get("window") or {}).get("pinned", False)) and not start_hidden:
            self.window.show_panel(animated=False)

    # ------------------------------------------------------------------ 服务装配
    def _is_demo(self) -> bool:
        return bool((self.settings.get("provider") or {}).get("demo", False))

    def _build_services(self) -> None:
        if self._is_demo():
            self.provider = DemoProvider(self.settings)
            self._active_demo = True
        else:
            self.provider = CompositeProvider(self.settings)
            self._active_demo = False

        service = MarketService(
            self.provider, self.cache, self.calendar, self.settings, parent=self
        )
        self._connect_service(service)
        self.service = service
        self.scheduler = RefreshScheduler(
            service,
            self.settings,
            self.calendar,
            lambda: self.manager.watchlist,
            lambda: self.manager.selected,
            period_provider=self.window.current_kline_period,
            parent=self,
        )
        self.service.warmup_stock_list()

    def _connect_service(self, service: MarketService) -> None:
        service.index_quotes.connect(self.window.update_indices)
        service.index_trends.connect(self.window.update_index_trends)
        service.quotes.connect(self.window.update_quotes)
        service.watchlist_trends.connect(self.window.update_watchlist_trends)
        service.intraday.connect(self.window.update_intraday)
        service.kline.connect(self.window.update_kline)
        service.stock_flow.connect(self.window.update_stock_flow)
        service.market_flow.connect(self.window.update_market_flow)
        service.market_sentiment.connect(self.window.update_market_sentiment)
        service.amount_compare.connect(self.window.update_amount_compare)
        service.sector_overview.connect(self.window.update_sector_overview)
        service.provider_status.connect(self._on_provider_status)
        service.data_error.connect(self._on_data_error)
        service.request_finished.connect(self._on_request_finished)

    def _disconnect_service(self, service: MarketService) -> None:
        for signal in (
            service.index_quotes,
            service.index_trends,
            service.quotes,
            service.watchlist_trends,
            service.intraday,
            service.kline,
            service.stock_flow,
            service.market_flow,
            service.market_sentiment,
            service.amount_compare,
            service.sector_overview,
            service.provider_status,
            service.data_error,
            service.request_finished,
        ):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _rebuild_services(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop()
            self.scheduler.deleteLater()
        if self.service is not None:
            self._disconnect_service(self.service)
            self.service.shutdown()
            self.service.deleteLater()
            self._retired_services.append(self.service)
        if self.provider is not None:
            try:
                self.provider.close()
            except Exception as exc:  # pragma: no cover
                logger.debug("关闭旧数据源失败: %s", exc)
        self._build_services()
        self.scheduler.start()
        self.window.set_demo_mode(self._active_demo)
        logger.info("已切换数据源：%s", self.provider.display_name)

    # ------------------------------------------------------------------ 信号连接
    def _connect_window(self) -> None:
        self.window.settings_requested.connect(lambda: self.open_settings(0))
        self.window.add_requested.connect(self.open_search)
        self.window.refresh_requested.connect(self.force_refresh)
        self.window.hide_requested.connect(self.hide_window)
        self.window.market_flow_requested.connect(self.open_market_flow)
        self.window.sector_flow_requested.connect(self.open_sector_flow)
        self.window.status_requested.connect(self.show_status)
        self.window.selection_changed.connect(self._on_selection_changed)
        self.window.pinned_changed.connect(self._on_pinned_changed)
        self.window.kline_period_changed.connect(self._on_kline_period_changed)

    def _connect_tray(self) -> None:
        self._tray.show_requested.connect(self.show_window)
        self._tray.hide_requested.connect(self.hide_window)
        self._tray.toggle_requested.connect(self.toggle_window)
        self._tray.manage_requested.connect(lambda: self.open_settings(0))
        self._tray.settings_requested.connect(lambda: self.open_settings(0))
        self._tray.market_flow_requested.connect(self.open_market_flow)
        self._tray.sector_flow_requested.connect(self.open_sector_flow)
        self._tray.status_requested.connect(self.show_status)
        self._tray.autostart_requested.connect(self._on_autostart_toggled)
        self._tray.quit_requested.connect(self.quit)

    def _bind_screens(self) -> None:
        app = QGuiApplication.instance()
        if app is None:
            return
        app.screenAdded.connect(self._on_screen_added)
        app.screenRemoved.connect(lambda _screen: self._on_screens_changed())
        app.primaryScreenChanged.connect(lambda _screen: self._on_screens_changed())
        for screen in app.screens():
            self._bind_screen(screen)

    def _bind_screen(self, screen) -> None:
        try:
            screen.availableGeometryChanged.connect(lambda _rect: self._on_screens_changed())
            screen.logicalDotsPerInchChanged.connect(
                lambda _dpi: self._on_screens_changed()
            )
        except (RuntimeError, AttributeError):
            pass

    def _on_screen_added(self, screen) -> None:
        self._bind_screen(screen)
        self._on_screens_changed()

    def _on_screens_changed(self) -> None:
        data = self.store.data or self.settings
        name = (data.get("window") or {}).get("screen_name") or ""
        if name:
            known = [screen.name() for screen in QGuiApplication.screens()]
            if name not in known:
                logger.info("默认显示器 %s 已不存在，回退到主显示器", name)
                data.setdefault("window", {})["screen_name"] = ""
                self.settings = data
                self.store.save()
        self.window.reposition()

    # ------------------------------------------------------------------ 悬浮窗
    def _on_edge_hover(self) -> None:
        self.window.show_panel(animated=True)
        now = time.monotonic()
        if now - self._last_force_refresh > 3.0:
            self._last_force_refresh = now
            self.force_refresh()

    def show_window(self) -> None:
        self.window.show_panel(animated=False)
        self.window.raise_()
        self.force_refresh()

    def hide_window(self) -> None:
        self.window.hide_panel(animated=False)

    def toggle_window(self) -> None:
        if self.window.isVisible():
            self.hide_window()
        else:
            self.show_window()

    def force_refresh(self) -> None:
        if self.scheduler is not None:
            self.scheduler.force_refresh()

    def _on_selection_changed(self, symbol: str) -> None:
        self.manager.set_selected(symbol)
        if symbol:
            self.service.request_intraday(symbol)
            self.service.request_stock_flow(symbol)
            self._request_kline(symbol)

    def _on_watchlist_changed(self, codes: List[str], selected: str) -> None:
        self.window.set_watchlist(codes, selected)
        if codes:
            self.service.request_quotes(codes)
            self.service.request_watchlist_trends(codes)
        if selected:
            self.service.request_intraday(selected)
            self.service.request_stock_flow(selected)
            self._request_kline(selected)

    def _on_kline_period_changed(self, symbol: str, period: str) -> None:
        if symbol and period != "intraday":
            self.service.request_kline(symbol, period)

    def _request_kline(self, symbol: str) -> None:
        period = self.window.current_kline_period()
        if symbol and period != "intraday":
            self.service.request_kline(symbol, period)

    def _on_pinned_changed(self, pinned: bool) -> None:
        # 直接修改 store.data，避免用启动时的旧快照覆盖刚保存的设置
        data = self.store.data or self.settings
        data.setdefault("window", {})["pinned"] = bool(pinned)
        self.settings = data
        if not self.store.save():
            logger.error("固定状态保存失败")

    # ------------------------------------------------------------------ 数据/状态
    def _on_data_error(self, key: str, message: str) -> None:
        logger.debug("请求失败[%s]: %s", key, message)
        # 资金流/情绪/板块速览属辅助数据，备用源本就没有对应能力，失败属预期，
        # 由各面板显示缓存或“暂无”，不反复提示“数据异常”
        if key in ("market_flow", "market_sentiment") or key.startswith(
            ("flow:", "sector_flows:", "sector_overview")
        ):
            return
        self.window.set_error(f"{key}：{message}")

    def _on_request_finished(self, _key: str, ok: bool) -> None:
        if ok and self.service.consecutive_failures == 0:
            self.window.clear_error()

    @Slot(object)
    def _on_provider_status(self, status: ProviderStatus) -> None:
        self.window.set_provider_status(status)
        if self._last_status_ok is not None and self._last_status_ok != status.ok:
            if status.ok:
                self._tray.show_message("数据源已恢复", "行情连接恢复正常。")
            else:
                self._tray.show_message(
                    "数据源连接异常", f"{status.message}\n将尝试显示最近缓存数据。", 6000
                )
        self._last_status_ok = status.ok

        if self._status_popup_pending:
            self._status_popup_pending = False
            if self._settings_dialog is None:
                self._show_status_message(status)

    def _show_status_message(self, status: ProviderStatus) -> None:
        capabilities = []
        for key, value in (status.capabilities or {}).items():
            text = CAPABILITY_TEXT.get(key, key)
            capabilities.append(f"{text}：{'可用' if value else '不可用'}")
        latency = f"{status.latency_ms} ms" if status.latency_ms is not None else "未知"
        checked = (
            status.checked_at.strftime("%Y-%m-%d %H:%M:%S") if status.checked_at else "未知"
        )
        body = (
            f"数据源：{status.display_name or status.provider}\n"
            f"连接状态：{'正常' if status.ok else '异常'}\n"
            f"检查时间：{checked}\n"
            f"响应延迟：{latency}\n"
            f"消息：{status.message}\n"
            f"能力：{'；'.join(capabilities) if capabilities else '暂无'}\n\n"
            f"{status.notes}"
        )
        box = QMessageBox(self.window)
        box.setWindowTitle("数据源状态")
        box.setIcon(
            QMessageBox.Icon.Information if status.ok else QMessageBox.Icon.Warning
        )
        box.setText("数据源连接正常" if status.ok else "数据源连接异常")
        box.setDetailedText(body)
        box.setInformativeText(
            "点击“显示详情”可查看能力与限制说明。\n数据异常时会自动使用缓存并标注状态。"
        )
        self.window.set_interaction_lock(True)
        was_pinned = self.window.pinned
        self.window.hide_panel(animated=False)
        try:
            box.exec()
        finally:
            if was_pinned:
                self.window.show_panel(animated=False)
            self.window.set_interaction_lock(False)

    def show_status(self) -> None:
        if self._status_popup_pending:
            return
        self._status_popup_pending = True
        if not self.service.check_provider_status():
            self._status_popup_pending = False
            if self.service.last_provider_status is not None:
                self._show_status_message(self.service.last_provider_status)
            else:
                self._tray.show_message("数据源状态", "正在检查数据源，请稍候…")

    # ------------------------------------------------------------------ 对话框
    def open_search(self) -> None:
        if self._search_dialog is not None:
            self._search_dialog.raise_()
            return
        dialog = SearchDialog(self.service, self.manager)
        self._search_dialog = dialog
        was_pinned = self.window.pinned
        self.window.hide_panel(animated=False)
        try:
            dialog.exec()
        finally:
            self._search_dialog = None
            if was_pinned:
                self.window.show_panel(animated=False)

    def open_market_flow(self) -> None:
        if self._market_dialog is not None:
            self._market_dialog.raise_()
            return
        dialog = MarketFlowDialog(self.palette, self.window.market_snapshot)
        dialog.refresh_requested.connect(self._refresh_market_flow)
        self.service.market_flow.connect(dialog.set_snapshot)
        self._market_dialog = dialog
        self.service.request_market_flow()
        was_pinned = self.window.pinned
        self.window.hide_panel(animated=False)
        try:
            dialog.exec()
        finally:
            try:
                self.service.market_flow.disconnect(dialog.set_snapshot)
            except (RuntimeError, TypeError):
                pass
            self._market_dialog = None
            if was_pinned:
                self.window.show_panel(animated=False)

    def _refresh_market_flow(self) -> None:
        self.service.request_market_flow()

    def open_sector_flow(self) -> None:
        if self._sector_dialog is not None:
            self._sector_dialog.raise_()
            return
        dialog = SectorFlowDialog(self.palette)
        dialog.refresh_requested.connect(self._request_sector_flows)
        self.service.sector_flows.connect(dialog.set_flows)
        self._sector_dialog = dialog
        dialog.request_current()
        was_pinned = self.window.pinned
        self.window.hide_panel(animated=False)
        try:
            dialog.exec()
        finally:
            try:
                self.service.sector_flows.disconnect(dialog.set_flows)
            except (RuntimeError, TypeError):
                pass
            self._sector_dialog = None
            dialog.deleteLater()
            if was_pinned:
                self.window.show_panel(animated=False)

    def _request_sector_flows(self, kind: str, ascending: bool) -> None:
        self.service.request_sector_flows(kind, ascending)

    def open_settings(self, tab: int = 0) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.raise_()
            self._settings_dialog.tabs.setCurrentIndex(tab)
            return
        dialog = SettingsWindow(self.store, self.manager, self.service)
        if isinstance(self.provider, DemoProvider):
            dialog.set_provider_notes(DEMO_NOTE)
        elif isinstance(self.provider, CompositeProvider):
            dialog.set_provider_notes(COMPOSITE_NOTES)
        dialog.tabs.setCurrentIndex(max(0, min(tab, dialog.tabs.count() - 1)))
        dialog.settings_applied.connect(self.apply_settings)
        self._settings_dialog = dialog
        was_pinned = self.window.pinned
        self.window.hide_panel(animated=False)
        try:
            dialog.exec()
        finally:
            self._settings_dialog = None
            self._tray.set_autostart_state(autostart.is_enabled())
            if self._pending_rebuild:
                self._pending_rebuild = False
                self._rebuild_services()
            if was_pinned:
                self.window.show_panel(animated=False)

    # ------------------------------------------------------------------ 设置应用
    def apply_settings(self, new_settings: Dict) -> None:
        old_provider = dict(self.settings.get("provider") or {})
        old_refresh = dict(self.settings.get("refresh") or {})
        self.settings = new_settings
        new_refresh = dict(new_settings.get("refresh") or {})
        new_settings["watchlist"] = self.manager.watchlist
        if self.manager.selected:
            new_settings["selected_symbol"] = self.manager.selected
        self.store.data = new_settings
        self.store.save()

        appearance = new_settings.get("appearance") or {}
        self.palette = apply_theme(
            self.app,
            appearance.get("color_scheme", "red_up_green_down"),
            appearance.get("background") or None,
            int(appearance.get("window_opacity", 100)),
        )
        self.window.apply_settings(new_settings, self.palette)
        window_cfg = new_settings.get("window") or {}
        self._edge.set_dwell_ms(int(window_cfg.get("trigger_dwell_ms", 400)))
        self.window.reposition()
        if self.scheduler is not None:
            self.scheduler.set_settings(new_settings)

        provider_changed = old_provider != dict(new_settings.get("provider") or {})
        network_changed = (
            old_refresh.get("request_timeout_ms") != new_refresh.get("request_timeout_ms")
            or old_refresh.get("max_retries") != new_refresh.get("max_retries")
        )
        if provider_changed or network_changed:
            if self._settings_dialog is not None:
                self._pending_rebuild = True
            else:
                self._rebuild_services()
        self.force_refresh()
        logger.info("设置已应用")

    # ------------------------------------------------------------------ 开机启动
    def _on_autostart_toggled(self, enabled: bool) -> None:
        ok, message = autostart.set_enabled(bool(enabled))
        if not ok:
            self._tray.show_message("开机启动设置失败", message)
        else:
            self._tray.show_message("开机启动", message)
        self._tray.set_autostart_state(autostart.is_enabled())

    # ------------------------------------------------------------------ 退出
    def shutdown_cleanup(self) -> None:
        if self._cleaned:
            return
        self._cleaned = True
        logger.info("StockFloat 正在清理后台资源")
        try:
            self._edge.stop()
        except Exception:
            pass
        if self.scheduler is not None:
            self.scheduler.stop()
            self.scheduler.deleteLater()
        self.window.set_closing(True)
        self.window.close()
        if self.service is not None:
            self._disconnect_service(self.service)
            self.service.shutdown()
            self.service.deleteLater()
        for service in self._retired_services:
            try:
                service.shutdown()
            except Exception:
                pass
        self._retired_services.clear()
        if self.provider is not None:
            try:
                self.provider.close()
            except Exception:
                pass
        self._tray.hide()
        self.cache.close()

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.shutdown_cleanup()
        self.app.quit()


def create_controller(app: QApplication, start_hidden: bool = False) -> AppController:
    return AppController(app, start_hidden=start_hidden)
