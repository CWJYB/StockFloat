"""行情服务：后台请求编排、状态推导、缓存降级与信号分发。"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, QThreadPool, Signal, Slot

from data.cache import Cache, cache_age_seconds
from data.models import (
    DailyFlow,
    DataStatus,
    IntradaySeries,
    KLineSeries,
    MarketFlowSnapshot,
    MarketSentiment,
    MoneyFlow,
    ProviderStatus,
    Quote,
    SectorFlow,
)
from providers.base import MarketDataProvider, ProviderError
from providers.quote_provider import ALL_INDEX_SECIDS, is_hk_code, normalize_code
from services.amount_tracker import AmountTracker
from services.trading_calendar import (
    SessionPhase,
    TradingCalendar,
    flow_status,
    intraday_status,
    kline_status,
    quote_status,
)
from services.workers import ApiTask, TaskBridge
from utils.logger import get_logger

logger = get_logger(__name__)


class MarketService(QObject):
    index_quotes = Signal(list)
    index_trends = Signal(dict)
    quotes = Signal(dict)
    watchlist_trends = Signal(dict)
    intraday = Signal(str, object)
    kline = Signal(str, str, object)
    stock_flow = Signal(str, object, list)
    market_flow = Signal(object)
    market_sentiment = Signal(object)
    amount_compare = Signal(object)
    sector_flows = Signal(str, bool, object)
    sector_overview = Signal(object, object)
    provider_status = Signal(object)
    search_results = Signal(str, list)
    stock_list_ready = Signal(int)
    data_error = Signal(str, str)
    request_finished = Signal(str, bool)

    def __init__(
        self,
        provider: MarketDataProvider,
        cache: Cache,
        calendar: TradingCalendar,
        settings: Dict[str, Any],
        parent: Optional[QObject] = None,
    ) -> None:
        super().__init__(parent)
        self.provider = provider
        self.cache = cache
        self.calendar = calendar
        self.settings = settings or {}
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(3)
        self._bridge = TaskBridge()
        self._bridge.ok.connect(self._on_task_ok)
        self._bridge.err.connect(self._on_task_error)
        self._lock = threading.RLock()
        self._inflight: set[str] = set()
        self._callbacks: Dict[str, Tuple[Callable, Callable]] = {}
        self._failures = 0
        self._last_error = ""
        self._rate_limited = False
        self._last_status: Optional[ProviderStatus] = None
        self._closed = False
        self._amount_tracker = AmountTracker(cache)

    # ------------------------------------------------------------------ 属性
    @property
    def consecutive_failures(self) -> int:
        return self._failures

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def is_rate_limited(self) -> bool:
        return self._rate_limited

    @property
    def last_provider_status(self) -> Optional[ProviderStatus]:
        return self._last_status

    # ------------------------------------------------------------------ 调度入口
    def request_indices(self) -> bool:
        def on_ok(result: Any) -> None:
            quotes = [quote for quote in (result or []) if isinstance(quote, Quote)]
            for quote in quotes:
                self._decorate_quote(quote)
            self.cache.put("indices", [quote.to_dict() for quote in quotes])
            self.index_quotes.emit(quotes)
            self._track_amount(quotes)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache("indices")
            if isinstance(payload, list):
                quotes = [Quote.from_dict(item) for item in payload]
                for quote in quotes:
                    self._decorate_cached_quote(quote, age)
                self.index_quotes.emit(quotes)

        return self._submit("indices", self.provider.get_index_quotes, on_ok, on_err)

    def request_index_trends(self) -> bool:
        def fetch() -> Dict[str, IntradaySeries]:
            return self.provider.get_index_intraday(ALL_INDEX_SECIDS)

        def on_ok(result: Any) -> None:
            mapping = {
                secid: series
                for secid, series in (result or {}).items()
                if isinstance(series, IntradaySeries)
            }
            merged: Dict[str, IntradaySeries] = {}
            payload: Dict[str, Any] = {}
            for secid, series in mapping.items():
                self._decorate_series(series)
                merged[secid] = series
                payload[secid] = series.to_dict()
                self.cache.put(f"index_trend:{secid}", series.to_dict())

            # 某个指数（尤其是走 Yahoo 的环球指数）本轮失败时，沿用当天上一次的走势，
            # 避免迷你图突然消失；跨天的旧数据不再沿用，防止显示过时曲线。
            cached, _age = self._read_cache("index_trends")
            if isinstance(cached, dict):
                today = datetime.now().date()
                for secid, item in cached.items():
                    if secid in merged:
                        continue
                    try:
                        series = IntradaySeries.from_dict(item)
                    except (TypeError, ValueError):
                        continue
                    if series.updated_at is None or series.updated_at.date() != today:
                        continue
                    series.data_status = DataStatus.STALE
                    merged[secid] = series
                    payload[secid] = series.to_dict()

            if merged:
                self.cache.put("index_trends", payload)
                self.index_trends.emit(merged)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache("index_trends")
            if not isinstance(payload, dict):
                return
            mapping: Dict[str, IntradaySeries] = {}
            for secid, item in payload.items():
                try:
                    series = IntradaySeries.from_dict(item)
                except (TypeError, ValueError):
                    continue
                series.data_status = (
                    DataStatus.CACHED if age <= 300 else DataStatus.STALE
                )
                mapping[secid] = series
            if mapping:
                self.index_trends.emit(mapping)

        return self._submit("index_trends", fetch, on_ok, on_err)

    def request_quotes(self, codes: List[str]) -> bool:
        normalized: List[str] = []
        for code in codes:
            item = normalize_code(code)
            if item and item not in normalized:
                normalized.append(item)
        if not normalized:
            return False
        key = "quotes:" + ",".join(sorted(normalized))

        def on_ok(result: Any) -> None:
            mapping = dict(result or {})
            for code, quote in mapping.items():
                if not isinstance(quote, Quote):
                    continue
                self._decorate_quote(quote)
                self.cache.put(f"quote:{code}", quote.to_dict())
            if mapping:
                self.quotes.emit(mapping)

        def on_err(_message: str) -> None:
            mapping: Dict[str, Quote] = {}
            for code in normalized:
                payload, age = self._read_cache(f"quote:{code}")
                if not isinstance(payload, dict):
                    continue
                quote = Quote.from_dict(payload)
                self._decorate_cached_quote(quote, age)
                mapping[code] = quote
            if mapping:
                self.quotes.emit(mapping)

        return self._submit(key, lambda: self.provider.get_stock_quotes(normalized), on_ok, on_err)

    def request_watchlist_trends(self, codes: List[str]) -> bool:
        normalized: List[str] = []
        for code in codes:
            item = normalize_code(code)
            if item and item not in normalized:
                normalized.append(item)
        if not normalized:
            return False
        key = "trends:" + ",".join(sorted(normalized))

        def fetch() -> Dict[str, IntradaySeries]:
            result: Dict[str, IntradaySeries] = {}
            for code in normalized:
                try:
                    result[code] = self.provider.get_intraday(code)
                except ProviderError as exc:
                    logger.debug("自选分时获取失败 %s: %s", code, exc)
            if not result:
                raise ProviderError("自选股分时数据暂不可用")
            return result

        def on_ok(result: Any) -> None:
            mapping = result or {}
            for code, series in mapping.items():
                if not isinstance(series, IntradaySeries):
                    continue
                self._decorate_series(series)
                self.cache.put(f"trend:{code}", series.to_dict())
            if mapping:
                self.watchlist_trends.emit(mapping)

        def on_err(_message: str) -> None:
            mapping: Dict[str, IntradaySeries] = {}
            for code in normalized:
                payload, age = self._read_cache(f"trend:{code}")
                if not isinstance(payload, dict):
                    continue
                series = IntradaySeries.from_dict(payload)
                series.data_status = DataStatus.CACHED if age <= 300 else DataStatus.STALE
                mapping[code] = series
            if mapping:
                self.watchlist_trends.emit(mapping)

        return self._submit(key, fetch, on_ok, on_err)

    def request_intraday(self, code: str) -> bool:
        normalized = normalize_code(code)
        if normalized is None:
            return False
        key = f"intraday:{normalized}"

        def on_ok(result: Any) -> None:
            series = result
            if not isinstance(series, IntradaySeries):
                return
            self._decorate_series(series)
            self.cache.put(key, series.to_dict())
            self.intraday.emit(normalized, series)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if isinstance(payload, dict):
                series = IntradaySeries.from_dict(payload)
                series.data_status = DataStatus.CACHED if age <= 300 else DataStatus.STALE
                self.intraday.emit(normalized, series)
            else:
                self.intraday.emit(
                    normalized,
                    IntradaySeries(
                        symbol=normalized,
                        source=self.provider.name,
                        data_status=DataStatus.UNAVAILABLE,
                    ),
                )

        return self._submit(key, lambda: self.provider.get_intraday(normalized), on_ok, on_err)

    def request_kline(self, code: str, period: str = "day", count: int = 120) -> bool:
        normalized = normalize_code(code)
        if normalized is None:
            return False
        key_period = "week" if str(period).lower().startswith("w") else "day"
        key = f"kline:{normalized}:{key_period}"

        def on_ok(result: Any) -> None:
            series = result
            if not isinstance(series, KLineSeries):
                return
            self._decorate_kline(series)
            self.cache.put(key, series.to_dict())
            self.kline.emit(normalized, key_period, series)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if isinstance(payload, dict):
                series = KLineSeries.from_dict(payload)
                series.data_status = DataStatus.CACHED if age <= 3600 else DataStatus.STALE
                self.kline.emit(normalized, key_period, series)
            else:
                self.kline.emit(
                    normalized,
                    key_period,
                    KLineSeries(
                        symbol=normalized,
                        period=key_period,
                        source=self.provider.name,
                        data_status=DataStatus.UNAVAILABLE,
                    ),
                )

        return self._submit(
            key,
            lambda: self.provider.get_kline(normalized, key_period, count),
            on_ok,
            on_err,
        )

    def request_stock_flow(self, code: str) -> bool:
        normalized = normalize_code(code)
        if normalized is None:
            return False
        key = f"flow:{normalized}"

        def on_ok(result: Any) -> None:
            flow, daily = result if isinstance(result, tuple) else (result, [])
            if not isinstance(flow, MoneyFlow):
                return
            self._decorate_flow(flow)
            self.cache.put(
                key, {"flow": flow.to_dict(), "daily": [item.to_dict() for item in daily]}
            )
            self.stock_flow.emit(normalized, flow, list(daily or []))

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if isinstance(payload, dict) and isinstance(payload.get("flow"), dict):
                flow = MoneyFlow.from_dict(payload["flow"])
                flow.data_status = DataStatus.CACHED if age <= 300 else DataStatus.STALE
                daily = [DailyFlow.from_dict(item) for item in payload.get("daily", [])]
                self.stock_flow.emit(normalized, flow, daily)
            else:
                self.stock_flow.emit(normalized, None, [])

        return self._submit(
            key, lambda: self.provider.get_stock_money_flow(normalized), on_ok, on_err
        )

    def request_market_flow(self) -> bool:
        key = "market_flow"

        def on_ok(result: Any) -> None:
            snapshot = result
            if not isinstance(snapshot, MarketFlowSnapshot):
                return
            self._decorate_snapshot(snapshot)
            self.cache.put(key, snapshot.to_dict())
            self.market_flow.emit(snapshot)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if not isinstance(payload, dict):
                return
            snapshot = MarketFlowSnapshot.from_dict(payload)
            self._decorate_snapshot(snapshot, cached_age=age)
            self.market_flow.emit(snapshot)

        return self._submit(key, self.provider.get_market_money_flow, on_ok, on_err)

    def request_market_sentiment(self) -> bool:
        key = "market_sentiment"

        def on_ok(result: Any) -> None:
            sentiment = result
            if not isinstance(sentiment, MarketSentiment):
                return
            self._decorate_sentiment(sentiment)
            if sentiment.up is None:
                self._fill_breadth_from_cache(sentiment, key)
            self.cache.put(key, sentiment.to_dict())
            self.market_sentiment.emit(sentiment)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if not isinstance(payload, dict):
                return
            sentiment = MarketSentiment.from_dict(payload)
            sentiment.data_status = DataStatus.CACHED if age <= 300 else DataStatus.STALE
            self.market_sentiment.emit(sentiment)

        return self._submit(key, self.provider.get_market_sentiment, on_ok, on_err)

    def _fill_breadth_from_cache(self, sentiment: MarketSentiment, key: str) -> None:
        """涨跌家数缺失时沿用最近 10 分钟内东方财富的成功结果，并保留原始数据时间。

        新浪备用源只提供涨跌停家数，没有涨跌家数；东方财富接口受并发/限流影响会间歇失败，
        此时直接显示“暂无”会让左侧情绪行频繁空掉。沿用旧值时通过 breadth_at 标注真实时间，
        不把旧数据冒充成当前数据。
        """
        payload, _age = self._read_cache(key)
        if not isinstance(payload, dict):
            return
        cached = MarketSentiment.from_dict(payload)
        stamp = cached.breadth_at or cached.timestamp
        if cached.up is None or stamp is None:
            return
        if (datetime.now() - stamp).total_seconds() > 600:
            return
        sentiment.up = cached.up
        sentiment.down = cached.down
        sentiment.flat = cached.flat
        sentiment.breadth_at = stamp
        note = (sentiment.note or "").strip()
        extra = f"涨跌家数沿用 {stamp.strftime('%H:%M')} 东方财富口径（本次未刷新）。"
        sentiment.note = f"{note} {extra}".strip()

    def request_sector_flows(self, kind: str = "industry", ascending: bool = False) -> bool:
        normalized = "concept" if str(kind or "").strip().lower() == "concept" else "industry"
        key = f"sector_flows:{normalized}:{'out' if ascending else 'in'}"

        def on_ok(result: Any) -> None:
            items = [item for item in (result or []) if isinstance(item, SectorFlow)]
            if not items:
                return
            self._decorate_sector_flows(items)
            self.cache.put(key, [item.to_dict() for item in items])
            self.sector_flows.emit(normalized, ascending, items)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if not isinstance(payload, list):
                self.sector_flows.emit(normalized, ascending, [])
                return
            items: List[SectorFlow] = []
            for entry in payload:
                try:
                    item = SectorFlow.from_dict(entry)
                except (TypeError, ValueError):
                    continue
                item.data_status = DataStatus.CACHED if age <= 300 else DataStatus.STALE
                items.append(item)
            self.sector_flows.emit(normalized, ascending, items)

        return self._submit(
            key,
            lambda: self.provider.get_sector_flows(normalized, 20, ascending),
            on_ok,
            on_err,
        )

    def request_sector_overview(self, kind: str = "industry") -> bool:
        normalized = "concept" if str(kind or "").strip().lower() == "concept" else "industry"
        key = f"sector_overview:{normalized}"

        def on_ok(result: Any) -> None:
            if not isinstance(result, (tuple, list)) or len(result) != 2:
                return
            inflow = [item for item in result[0] if isinstance(item, SectorFlow)]
            outflow = [item for item in result[1] if isinstance(item, SectorFlow)]
            if not inflow and not outflow:
                return
            self._decorate_sector_flows(inflow)
            self._decorate_sector_flows(outflow)
            self.cache.put(
                key,
                {
                    "inflow": [item.to_dict() for item in inflow],
                    "outflow": [item.to_dict() for item in outflow],
                },
            )
            self.sector_overview.emit(inflow, outflow)

        def on_err(_message: str) -> None:
            payload, age = self._read_cache(key)
            if not isinstance(payload, dict):
                self.sector_overview.emit(None, None)
                return
            boards = {}
            for name in ("inflow", "outflow"):
                items: List[SectorFlow] = []
                for entry in payload.get(name) or []:
                    try:
                        item = SectorFlow.from_dict(entry)
                    except (TypeError, ValueError):
                        continue
                    item.data_status = DataStatus.CACHED if age <= 300 else DataStatus.STALE
                    items.append(item)
                boards[name] = items
            self.sector_overview.emit(boards["inflow"], boards["outflow"])

        return self._submit(
            key,
            lambda: self.provider.get_sector_flow_overview(normalized, 5),
            on_ok,
            on_err,
        )

    def request_search(self, keyword: str) -> bool:
        text = (keyword or "").strip()
        if not text:
            return False
        key = f"search:{text}"

        def on_ok(result: Any) -> None:
            self.search_results.emit(text, list(result or []))

        def on_err(_message: str) -> None:
            self.search_results.emit(text, [])

        return self._submit(key, lambda: self.provider.search_stocks(text), on_ok, on_err)

    def warmup_stock_list(self) -> bool:
        def on_ok(result: Any) -> None:
            count = int(result or 0)
            if count:
                self.stock_list_ready.emit(count)

        def on_err(_message: str) -> None:
            pass

        return self._submit("warmup", lambda: self.provider.ensure_stock_list(False), on_ok, on_err)

    def check_provider_status(self) -> bool:
        def on_ok(result: Any) -> None:
            if isinstance(result, ProviderStatus):
                self._last_status = result
                self.provider_status.emit(result)

        def on_err(message: str) -> None:
            status = ProviderStatus(
                provider=self.provider.name,
                display_name=self.provider.display_name,
                ok=False,
                checked_at=datetime.now(),
                message=message,
                notes="检查数据源连接失败",
            )
            self._last_status = status
            self.provider_status.emit(status)

        return self._submit("status", self.provider.get_provider_status, on_ok, on_err)

    # ------------------------------------------------------------------ 内部
    def _track_amount(self, quotes: List[Quote]) -> None:
        """记录沪市 + 深市累计成交额，并与上一交易日同期比较。"""
        by_symbol = {quote.symbol: quote for quote in quotes}
        sh = by_symbol.get("000001")
        sz = by_symbol.get("399001")
        if sh is None or sz is None:
            return
        if sh.amount is None or sz.amount is None:
            return
        live = (DataStatus.LIVE, DataStatus.DELAYED, DataStatus.AFTER_CLOSE)
        if sh.data_status not in live or sz.data_status not in live:
            return
        stamp = sh.timestamp or sz.timestamp
        if stamp is None or stamp.date() != datetime.now().date():
            return
        comparison = self._amount_tracker.record(sh.amount + sz.amount, stamp)
        self.amount_compare.emit(comparison)

    def _submit(self, key: str, func: Callable[[], Any], on_ok: Callable, on_err: Callable) -> bool:
        if self._closed:
            return False
        with self._lock:
            if key in self._inflight:
                return False
            self._inflight.add(key)
            self._callbacks[key] = (on_ok, on_err)
        self._pool.start(ApiTask(key, func, self._bridge))
        return True

    @Slot(str, object)
    def _on_task_ok(self, key: str, result: Any) -> None:
        with self._lock:
            callback = self._callbacks.pop(key, None)
            self._inflight.discard(key)
        self._failures = 0
        self._last_error = ""
        self._rate_limited = False
        if callback is not None:
            try:
                callback[0](result)
            except Exception:  # pragma: no cover
                logger.exception("处理行情结果失败[%s]", key)
        self.request_finished.emit(key, True)

    @Slot(str, str)
    def _on_task_error(self, key: str, message: str) -> None:
        with self._lock:
            callback = self._callbacks.pop(key, None)
            self._inflight.discard(key)
        self._failures += 1
        self._last_error = message
        if "限流" in message or "冷却" in message:
            self._rate_limited = True
        if callback is not None:
            try:
                callback[1](message)
            except Exception:  # pragma: no cover
                logger.exception("处理行情失败回调失败[%s]", key)
        self.data_error.emit(key, message)
        self.request_finished.emit(key, False)

    def _read_cache(self, key: str) -> Tuple[Any, float]:
        entry = self.cache.get(key)
        if not entry:
            return None, 0.0
        payload, stamp = entry
        return payload, cache_age_seconds(stamp)

    def _decorate_quote(self, quote: Quote) -> None:
        if quote.data_status == DataStatus.DEMO or quote.source == "演示模式":
            quote.data_status = DataStatus.DEMO
            return
        if quote.last_price is None:
            quote.data_status = DataStatus.UNAVAILABLE
            return
        if quote.exchange in ("JP", "KR"):
            # 环球指数交易时段与 A 股不同，按数据时间差判断，避免午休/收盘被误标
            if quote.timestamp is None:
                quote.data_status = DataStatus.UNAVAILABLE
            else:
                age = (datetime.now() - quote.timestamp).total_seconds()
                if age <= 180:
                    quote.data_status = DataStatus.LIVE
                elif age <= 900:
                    quote.data_status = DataStatus.DELAYED
                else:
                    quote.data_status = DataStatus.AFTER_CLOSE
            return
        phase = (
            self.calendar.hk_phase()
            if quote.exchange == "HK"
            else self.calendar.phase()
        )
        quote.data_status = quote_status(quote.timestamp, phase)

    def _decorate_cached_quote(self, quote: Quote, age: float) -> None:
        if quote.source == "演示模式":
            quote.data_status = DataStatus.DEMO
            return
        phase = (
            self.calendar.hk_phase()
            if quote.exchange == "HK"
            else self.calendar.phase()
        )
        quote.data_status = quote_status(
            quote.timestamp, phase, from_cache=True, cache_age_seconds=age
        )

    def _decorate_series(self, series: IntradaySeries) -> None:
        if series.data_status == DataStatus.DEMO or series.source == "演示模式":
            series.data_status = DataStatus.DEMO
            return
        last = series.points[-1].time if series.points else None
        series.data_status = intraday_status(last, self.calendar.phase())

    def _decorate_kline(self, series: KLineSeries) -> None:
        if series.data_status == DataStatus.DEMO or series.source == "演示模式":
            series.data_status = DataStatus.DEMO
            return
        last_day = series.bars[-1].day if series.bars else None
        phase = (
            self.calendar.hk_phase()
            if is_hk_code(series.symbol)
            else self.calendar.phase()
        )
        series.data_status = kline_status(last_day, phase)

    def _decorate_flow(self, flow: MoneyFlow) -> None:
        if flow.data_status == DataStatus.DEMO or flow.source == "演示模式":
            flow.data_status = DataStatus.DEMO
            return
        flow.data_status = flow_status(flow.stat_date, flow.timestamp, self.calendar.phase())

    def _decorate_snapshot(self, snapshot: MarketFlowSnapshot, cached_age: Optional[float] = None) -> None:
        if snapshot.data_status == DataStatus.DEMO or snapshot.source == "演示模式":
            snapshot.data_status = DataStatus.DEMO
            return
        for flow in (snapshot.sh, snapshot.sz):
            if flow is None:
                continue
            if cached_age is not None:
                flow.data_status = DataStatus.CACHED if cached_age <= 300 else DataStatus.STALE
            else:
                flow.data_status = flow_status(
                    flow.stat_date, flow.timestamp, self.calendar.phase()
                )
        if cached_age is not None:
            snapshot.data_status = DataStatus.CACHED if cached_age <= 300 else DataStatus.STALE
        else:
            sh_live = (
                snapshot.sh is not None
                and snapshot.sh.data_status in (DataStatus.LIVE, DataStatus.DELAYED)
            )
            sz_live = (
                snapshot.sz is not None
                and snapshot.sz.data_status in (DataStatus.LIVE, DataStatus.DELAYED)
            )
            if sh_live and sz_live:
                snapshot.data_status = (
                    DataStatus.LIVE
                    if min(
                        snapshot.sh.data_status == DataStatus.LIVE,
                        snapshot.sz.data_status == DataStatus.LIVE,
                    )
                    else DataStatus.DELAYED
                )
            elif snapshot.sh or snapshot.sz:
                snapshot.data_status = DataStatus.DELAYED
            else:
                snapshot.data_status = DataStatus.AFTER_CLOSE

    def _decorate_sentiment(self, sentiment: MarketSentiment) -> None:
        if sentiment.data_status == DataStatus.DEMO or sentiment.source == "演示模式":
            sentiment.data_status = DataStatus.DEMO
            return
        if sentiment.timestamp is None:
            sentiment.data_status = DataStatus.UNAVAILABLE
            return
        sentiment.data_status = quote_status(sentiment.timestamp, self.calendar.phase())

    def _decorate_sector_flows(self, items: List[SectorFlow]) -> None:
        phase = self.calendar.phase()
        for item in items:
            if item.data_status == DataStatus.DEMO or item.source == "演示模式":
                item.data_status = DataStatus.DEMO
                continue
            if item.timestamp is None:
                item.data_status = DataStatus.UNAVAILABLE
                continue
            item.data_status = quote_status(item.timestamp, phase)

    def shutdown(self) -> None:
        self._closed = True
        with self._lock:
            self._callbacks.clear()
            self._inflight.clear()
        self._pool.clear()
        self._pool.waitForDone(3000)


__all__ = ["MarketService", "SessionPhase"]
