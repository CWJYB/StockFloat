"""刷新调度：交易时段按不同频率请求，非交易时段停止无意义轮询，失败自动退避。"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import QObject, QTimer, Slot

from services.market_service import MarketService
from services.trading_calendar import SessionPhase, TradingCalendar
from utils.logger import get_logger

logger = get_logger(__name__)


class RefreshScheduler(QObject):
    def __init__(
        self,
        service: MarketService,
        settings: Dict[str, Any],
        calendar: TradingCalendar,
        codes_provider: Callable[[], list],
        selected_provider: Callable[[], str],
        period_provider: Optional[Callable[[], str]] = None,
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.settings = settings
        self.calendar = calendar
        self._codes_provider = codes_provider
        self._selected_provider = selected_provider
        self._period_provider = period_provider
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._last: Dict[str, float] = {}
        self._started_at = 0.0

    def start(self) -> None:
        self._started_at = time.monotonic()
        self._timer.start()
        self.force_refresh()

    def stop(self) -> None:
        self._timer.stop()

    def set_settings(self, settings: Dict[str, Any]) -> None:
        self.settings = settings

    def force_refresh(self) -> None:
        codes = self._codes_provider() or []
        selected = self._selected_provider() or ""
        self.service.request_indices()
        if codes:
            self.service.request_quotes(codes)
            self.service.request_watchlist_trends(codes)
        if selected:
            self.service.request_intraday(selected)
            self.service.request_stock_flow(selected)
            period = self._kline_period()
            if period != "intraday":
                self.service.request_kline(selected, period)
        self.service.request_index_trends()
        self.service.request_market_flow()
        self.service.request_market_sentiment()
        self.service.request_sector_overview()
        self.service.check_provider_status()
        self._mark_all()

    # ------------------------------------------------------------------ 周期
    def _tick(self) -> None:
        now = time.monotonic()
        phase = self.calendar.phase()
        active = phase in (SessionPhase.MORNING, SessionPhase.AFTERNOON)
        # 港股交易至 16:00，午后继续刷新报价与 K 线
        if not active and self.calendar.hk_active():
            active = True
        pre_open = phase == SessionPhase.PRE_OPEN
        closing = self.calendar.is_closing_window()
        codes = self._codes_provider() or []
        selected = self._selected_provider() or ""

        refresh_cfg = (self.settings or {}).get("refresh") or {}
        quote_ms = max(2000, int(refresh_cfg.get("quote_interval_ms", 4000)))
        index_ms = max(2000, int(refresh_cfg.get("index_interval_ms", 5000)))
        intraday_ms = max(5000, int(refresh_cfg.get("intraday_interval_ms", 12000)))
        trends_ms = max(15000, int(refresh_cfg.get("trends_interval_ms", 45000)))
        stock_flow_ms = max(10000, int(refresh_cfg.get("stock_flow_interval_ms", 20000)))
        market_flow_ms = max(10000, int(refresh_cfg.get("market_flow_interval_ms", 25000)))
        sentiment_ms = max(10000, int(refresh_cfg.get("sentiment_interval_ms", 30000)))
        sector_overview_ms = max(
            30000, int(refresh_cfg.get("sector_overview_interval_ms", 60000))
        )
        kline_ms = max(60000, int(refresh_cfg.get("kline_interval_ms", 180000)))
        status_ms = 300_000 if active else 900_000

        if self.service.is_rate_limited:
            # 限流时仅保留状态检查，等待冷却
            if self._due("status", status_ms, now):
                self.service.check_provider_status()
            return

        if active or pre_open:
            if codes and self._due("quotes", self._scaled(quote_ms), now):
                self.service.request_quotes(codes)
            if self._due("indices", self._scaled(index_ms), now):
                self.service.request_indices()
            if selected and self._due("intraday", self._scaled(intraday_ms), now):
                self.service.request_intraday(selected)
            if selected and self._due("stock_flow", self._scaled(stock_flow_ms), now):
                self.service.request_stock_flow(selected)
            period = self._kline_period()
            if (
                selected
                and period != "intraday"
                and self._due("kline", kline_ms, now)
            ):
                self.service.request_kline(selected, period)
            if codes and self._due("trends", trends_ms, now):
                self.service.request_watchlist_trends(codes)
            if self._due("index_trends", max(trends_ms, 30000), now):
                self.service.request_index_trends()
            if self._due("market_flow", self._scaled(market_flow_ms), now):
                self.service.request_market_flow()
            if self._due("sentiment", self._scaled(sentiment_ms), now):
                self.service.request_market_sentiment()
            if self._due("sector_overview", self._scaled(sector_overview_ms), now):
                self.service.request_sector_overview()
            if self._due("status", status_ms, now):
                self.service.check_provider_status()
            return

        if phase == SessionPhase.LUNCH:
            # 午间休市数据静止，不再高频轮询
            return

        if closing:
            # 收盘后短暂窗口，用低频确认最终收盘数据
            if self._due("quotes", 60_000, now):
                if codes:
                    self.service.request_quotes(codes)
                self.service.request_indices()
                self.service.request_market_flow()
                self.service.request_market_sentiment()
                self.service.request_sector_overview()
                if selected:
                    self.service.request_stock_flow(selected)
                    self.service.request_intraday(selected)
            return

        # 非交易日/深夜：只在启动后低频检查一次连接状态
        if self._due("status", 1_800_000, now):
            self.service.check_provider_status()

    def _kline_period(self) -> str:
        if self._period_provider is None:
            return "intraday"
        try:
            return str(self._period_provider() or "intraday")
        except Exception:  # pragma: no cover - 防御性
            return "intraday"

    def _scaled(self, base_ms: int) -> int:
        failures = getattr(self.service, "consecutive_failures", 0)
        factor = min(4.0, 1.0 + failures * 0.75)
        return int(base_ms * factor)

    def _due(self, key: str, interval_ms: int, now: float) -> bool:
        last = self._last.get(key, 0.0)
        if now - last >= interval_ms / 1000.0:
            self._last[key] = now
            return True
        return False

    def _mark_all(self) -> None:
        now = time.monotonic()
        for key in (
            "quotes",
            "indices",
            "intraday",
            "kline",
            "stock_flow",
            "trends",
            "index_trends",
            "market_flow",
            "sentiment",
            "sector_overview",
            "status",
        ):
            self._last[key] = now
