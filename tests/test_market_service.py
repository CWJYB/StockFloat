"""服务层、缓存、配置与状态推导测试。"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

from PySide6.QtTest import QSignalSpy

from data.cache import Cache, cache_age_seconds
from data.models import DataStatus, MarketFlowSnapshot, MarketSentiment, MoneyFlow, Quote
from data.storage import FALLBACK_SETTINGS, SettingsStore, deep_merge
from providers.base import MarketDataProvider, ProviderError
from providers.demo import DemoProvider
from services.market_service import MarketService
from services.stock_manager import StockManager
from services.trading_calendar import (
    SessionPhase,
    TradingCalendar,
    flow_status,
    intraday_status,
    quote_status,
)


class StaticProvider(MarketDataProvider):
    name = "static"
    display_name = "测试数据源"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.quote_calls = 0
        self._gate: threading.Event | None = None

    def _check(self) -> None:
        if self._gate is not None:
            self._gate.wait(5)
        if self.fail:
            raise ProviderError("模拟网络失败")

    def get_index_quotes(self):
        self._check()
        return [self._quote("000001", "上证指数")]

    def get_stock_quotes(self, codes):
        self._check()
        self.quote_calls += 1
        return {code: self._quote(code, f"测试{code}") for code in codes}

    def get_intraday(self, code):
        self._check()
        raise ProviderError("暂无分时")

    def get_index_intraday(self, secids):
        self._check()
        return {}

    def get_stock_money_flow(self, code):
        self._check()
        raise ProviderError("暂无资金流")

    def get_market_money_flow(self):
        self._check()
        return MarketFlowSnapshot()

    def search_stocks(self, keyword):
        self._check()
        return []

    def get_provider_status(self):
        self._check()
        from data.models import ProviderStatus

        return ProviderStatus(
            provider=self.name, display_name=self.display_name, ok=True, message="ok"
        )

    def _quote(self, code: str, name: str) -> Quote:
        return Quote(
            symbol=code,
            name=name,
            exchange="SH",
            last_price=10.0,
            pre_close=9.8,
            change=0.2,
            change_pct=2.04,
            timestamp=datetime.now(),
            source="测试",
            data_status=DataStatus.LIVE,
        )


def make_store(tmp_path) -> SettingsStore:
    store = SettingsStore(path=tmp_path / "settings.json")
    store.load()
    return store


def test_settings_store_creates_defaults(tmp_path):
    store = make_store(tmp_path)
    assert store.path.exists()
    assert store.data["watchlist"] == FALLBACK_SETTINGS["watchlist"]
    assert store.data["refresh"]["quote_interval_ms"] == 4000


def test_settings_store_recovers_corrupt_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{ not valid json", encoding="utf-8")
    store = SettingsStore(path=path)
    data = store.load()
    assert data["watchlist"] == FALLBACK_SETTINGS["watchlist"]
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1
    assert list(tmp_path.glob("settings.corrupt-*.json"))


def test_settings_store_merges_partial_user_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps({"window": {"width": 1100}, "watchlist": ["600519"]}),
        encoding="utf-8",
    )
    store = SettingsStore(path=path)
    data = store.load()
    assert data["window"]["width"] == 1100
    assert data["window"]["auto_hide_delay_ms"] == 500
    assert data["watchlist"] == ["600519"]


def test_deep_merge_does_not_mutate_source():
    base = {"a": {"b": 1}, "c": 2}
    merged = deep_merge(base, {"a": {"d": 3}})
    assert merged == {"a": {"b": 1, "d": 3}, "c": 2}
    assert base == {"a": {"b": 1}, "c": 2}


def test_cache_roundtrip_and_prune(tmp_path):
    cache = Cache(tmp_path / "cache.db")
    cache.put("quote:600519", {"symbol": "600519"})
    payload, stamp = cache.get("quote:600519")
    assert payload == {"symbol": "600519"}
    assert cache_age_seconds(stamp) < 5

    cache.put("old", {"x": 1}, updated_at=datetime.now() - timedelta(days=10))
    assert cache.prune(days=7) == 1
    assert cache.get("old") is None
    cache.close()


def test_trading_calendar_phases():
    calendar = TradingCalendar()
    assert calendar.phase(datetime(2026, 10, 24, 10, 0)) == SessionPhase.NON_TRADING  # 周六
    assert calendar.phase(datetime(2026, 10, 26, 9, 20)) == SessionPhase.PRE_OPEN
    assert calendar.phase(datetime(2026, 10, 26, 10, 0)) == SessionPhase.MORNING
    assert calendar.phase(datetime(2026, 10, 26, 12, 0)) == SessionPhase.LUNCH
    assert calendar.phase(datetime(2026, 10, 26, 14, 0)) == SessionPhase.AFTERNOON
    assert calendar.phase(datetime(2026, 10, 26, 16, 0)) == SessionPhase.CLOSED


def test_hong_kong_trading_phases():
    calendar = TradingCalendar()
    assert calendar.hk_phase(datetime(2026, 10, 24, 10, 0)) == SessionPhase.NON_TRADING  # 周六
    assert calendar.hk_phase(datetime(2026, 10, 27, 9, 0)) == SessionPhase.CLOSED
    assert calendar.hk_phase(datetime(2026, 10, 27, 10, 0)) == SessionPhase.MORNING
    assert calendar.hk_phase(datetime(2026, 10, 27, 11, 45)) == SessionPhase.MORNING
    assert calendar.hk_phase(datetime(2026, 10, 27, 12, 30)) == SessionPhase.LUNCH
    assert calendar.hk_phase(datetime(2026, 10, 27, 14, 0)) == SessionPhase.AFTERNOON
    assert calendar.hk_phase(datetime(2026, 10, 27, 15, 45)) == SessionPhase.AFTERNOON
    assert calendar.hk_phase(datetime(2026, 10, 27, 16, 30)) == SessionPhase.CLOSED

    assert calendar.hk_active(datetime(2026, 10, 27, 15, 45)) is True
    assert calendar.hk_active(datetime(2026, 10, 27, 10, 0)) is True
    assert calendar.hk_active(datetime(2026, 10, 27, 12, 30)) is False
    assert calendar.hk_active(datetime(2026, 10, 27, 16, 30)) is False


def test_quote_status_variants():
    now = datetime(2026, 10, 26, 10, 0)
    assert quote_status(now - timedelta(seconds=5), SessionPhase.MORNING, now=now) == DataStatus.LIVE
    assert quote_status(now - timedelta(minutes=5), SessionPhase.MORNING, now=now) == DataStatus.DELAYED
    assert quote_status(now - timedelta(minutes=40), SessionPhase.MORNING, now=now) == DataStatus.STALE
    assert quote_status(now, SessionPhase.LUNCH, now=now) == DataStatus.DELAYED
    assert quote_status(now, SessionPhase.CLOSED, now=now) == DataStatus.AFTER_CLOSE
    assert quote_status(None, SessionPhase.MORNING, now=now) == DataStatus.UNAVAILABLE
    assert (
        quote_status(None, SessionPhase.MORNING, now=now, from_cache=True, cache_age_seconds=10)
        == DataStatus.CACHED
    )
    assert (
        quote_status(None, SessionPhase.MORNING, now=now, from_cache=True, cache_age_seconds=900)
        == DataStatus.STALE
    )


def test_flow_and_intraday_status():
    now = datetime(2026, 10, 26, 10, 0)
    today = now.date().isoformat()
    assert (
        flow_status(today, now - timedelta(seconds=10), SessionPhase.MORNING, now=now)
        == DataStatus.LIVE
    )
    assert (
        flow_status("2026-10-23", now, SessionPhase.MORNING, now=now)
        == DataStatus.AFTER_CLOSE
    )
    assert flow_status(None, None, SessionPhase.MORNING, now=now) == DataStatus.UNAVAILABLE
    # 午间休市：当日数据暂停更新，不能标记成盘后
    lunch = datetime(2026, 10, 26, 12, 0)
    assert (
        flow_status(today, lunch - timedelta(minutes=30), SessionPhase.LUNCH, now=lunch)
        == DataStatus.DELAYED
    )
    assert intraday_status(now - timedelta(seconds=30), SessionPhase.MORNING, now=now) == DataStatus.LIVE
    assert intraday_status(now, SessionPhase.LUNCH, now=now) == DataStatus.DELAYED
    assert intraday_status(now, SessionPhase.CLOSED, now=now) == DataStatus.AFTER_CLOSE
    assert intraday_status(None, SessionPhase.CLOSED, now=now) == DataStatus.UNAVAILABLE


def test_stock_manager_persists_order_and_selection(qapp, tmp_path):
    store = make_store(tmp_path)
    manager = StockManager(store)
    assert manager.watchlist == ["600519", "000001", "300750"]

    ok, _ = manager.add("688981")
    assert ok and manager.selected == "688981"
    assert manager.move("688981", -1)

    reloaded = StockManager(SettingsStore(path=store.path))
    assert reloaded.watchlist[2] == "688981"
    assert reloaded.selected == "688981"

    assert reloaded.remove("688981")
    persisted = json.loads(store.path.read_text(encoding="utf-8"))
    assert persisted["watchlist"] == ["600519", "000001", "300750"]
    assert persisted["selected_symbol"] == "600519"


def test_stock_manager_rejects_invalid_and_duplicate(qapp, tmp_path):
    manager = StockManager(make_store(tmp_path))
    ok, message = manager.add("abc")
    assert not ok and "6 位" in message
    ok, message = manager.add("600519")
    assert not ok and "已在自选" in message


def test_market_service_emits_and_decorates(qapp, wait_until, tmp_path):
    cache = Cache(tmp_path / "cache.db")
    service = MarketService(StaticProvider(), cache, TradingCalendar(), {})
    spy = QSignalSpy(service.quotes)
    assert service.request_quotes(["600519"]) is True
    assert wait_until(lambda: spy.count() == 1)
    mapping = spy.at(0)[0]
    # 状态取决于运行测试时的真实交易时段（午休/收盘会标记 DELAYED/AFTER_CLOSE）
    assert mapping["600519"].data_status in (
        DataStatus.LIVE,
        DataStatus.DELAYED,
        DataStatus.AFTER_CLOSE,
    )
    service.shutdown()
    cache.close()


def test_market_service_falls_back_to_cache(qapp, wait_until, tmp_path):
    cache = Cache(tmp_path / "cache.db")
    quote = Quote(
        symbol="600519",
        name="贵州茅台",
        exchange="SH",
        last_price=1350.0,
        pre_close=1340.0,
        timestamp=datetime.now(),
        source="东方财富",
        data_status=DataStatus.LIVE,
    )
    cache.put("quote:600519", quote.to_dict())

    service = MarketService(StaticProvider(fail=True), cache, TradingCalendar(), {})
    quotes_spy = QSignalSpy(service.quotes)
    error_spy = QSignalSpy(service.data_error)
    assert service.request_quotes(["600519"]) is True
    assert wait_until(lambda: quotes_spy.count() == 1 and error_spy.count() >= 1)
    mapping = quotes_spy.at(0)[0]
    assert mapping["600519"].last_price == 1350.0
    assert mapping["600519"].data_status in (DataStatus.CACHED, DataStatus.STALE)
    assert service.consecutive_failures >= 1
    service.shutdown()
    cache.close()


def test_market_service_deduplicates_inflight(qapp, wait_until, tmp_path):
    cache = Cache(tmp_path / "cache.db")
    provider = StaticProvider()
    gate = threading.Event()
    provider._gate = gate
    service = MarketService(provider, cache, TradingCalendar(), {})
    finished = QSignalSpy(service.request_finished)
    try:
        assert service.request_quotes(["600519"]) is True
        assert service.request_quotes(["600519"]) is False
        gate.set()
        assert wait_until(lambda: finished.count() >= 1)
        assert provider.quote_calls == 1
    finally:
        gate.set()
        service.shutdown()
        cache.close()


def test_demo_provider_marks_everything_demo(qapp, wait_until, tmp_path):
    cache = Cache(tmp_path / "cache.db")
    service = MarketService(DemoProvider(), cache, TradingCalendar(), {})
    spy = QSignalSpy(service.index_quotes)
    assert service.request_indices() is True
    assert wait_until(lambda: spy.count() == 1)
    quotes = spy.at(0)[0]
    assert quotes
    assert all(quote.data_status == DataStatus.DEMO for quote in quotes)
    assert all(quote.source == "演示模式" for quote in quotes)
    service.shutdown()
    cache.close()


def test_market_sentiment_breadth_at_roundtrip():
    stamp = datetime(2026, 12, 7, 10, 30)
    item = MarketSentiment(up=919, timestamp=stamp, breadth_at=stamp)
    restored = MarketSentiment.from_dict(item.to_dict())
    assert restored.breadth_at == stamp


def test_sentiment_reuses_recent_breadth_when_missing(qapp, tmp_path):
    """新浪备用源没有涨跌家数时，沿用 10 分钟内东方财富的成功结果并保留原时间。"""
    cache = Cache(tmp_path / "cache.db")
    service = MarketService(StaticProvider(), cache, TradingCalendar(), {})
    now = datetime.now()
    cache.put(
        "market_sentiment",
        MarketSentiment(up=919, down=1367, flat=72, timestamp=now, breadth_at=now).to_dict(),
    )
    fresh = MarketSentiment(limit_up=40, limit_down=5, timestamp=now, source="新浪财经")
    service._fill_breadth_from_cache(fresh, "market_sentiment")
    assert (fresh.up, fresh.down, fresh.flat) == (919, 1367, 72)
    assert fresh.breadth_at == now
    assert "沿用" in fresh.note
    service.shutdown()
    cache.close()


def test_sentiment_does_not_reuse_stale_breadth(qapp, tmp_path):
    cache = Cache(tmp_path / "cache.db")
    service = MarketService(StaticProvider(), cache, TradingCalendar(), {})
    old = datetime.now() - timedelta(minutes=30)
    cache.put(
        "market_sentiment",
        MarketSentiment(up=919, down=1367, flat=72, timestamp=old, breadth_at=old).to_dict(),
    )
    fresh = MarketSentiment(limit_up=40, limit_down=5, timestamp=datetime.now())
    service._fill_breadth_from_cache(fresh, "market_sentiment")
    assert fresh.up is None
    assert "沿用" not in fresh.note
    service.shutdown()
    cache.close()


def test_snapshot_totals_none_when_one_side_missing():
    snapshot = MarketFlowSnapshot(sh=MoneyFlow("沪市", main_net_inflow=1.0), sz=None)
    assert snapshot.main_total is None
    snapshot.sz = MoneyFlow("深市", main_net_inflow=2.0)
    assert snapshot.main_total == 3.0
