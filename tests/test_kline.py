"""日/周 K 线解析、状态与降级测试（纯函数，不访问网络）。"""
from __future__ import annotations

from datetime import datetime

import pytest

from data.models import DataStatus, KLineBar, KLineSeries
from providers.base import ProviderError
from providers.composite import CompositeProvider
from providers.demo import DemoProvider
from providers.quote_provider import parse_kline
from providers.sina import parse_sina_kline
from providers.tencent import parse_tencent_kline
from services.trading_calendar import SessionPhase, kline_status


def test_parse_eastmoney_kline():
    payload = {
        "data": {
            "klines": [
                "2026-10-23,1300.00,1310.50,1315.00,1295.00,12345,1612345678.00",
                "2026-10-24,1310.50,1320.00,1325.00,1305.00,22345,2912345678.00",
            ]
        }
    }
    series = parse_kline(payload, "600519", "day")
    assert series.symbol == "600519"
    assert series.period == "day"
    assert series.adjust == "前复权"
    assert len(series.bars) == 2
    first = series.bars[0]
    assert first.day == "2026-10-23"
    assert first.open == 1300.0
    assert first.close == 1310.5
    assert first.high == 1315.0
    assert first.low == 1295.0
    assert first.volume == 12345.0
    assert first.amount == pytest.approx(1612345678.0)


def test_parse_eastmoney_kline_empty_is_unavailable():
    series = parse_kline({"data": {"klines": []}}, "600519")
    assert series.bars == []
    assert series.data_status == DataStatus.UNAVAILABLE


def test_parse_tencent_kline_prefers_qfq():
    payload = {
        "data": {
            "sh600519": {
                "qfqday": [["2026-10-24", "1310.5", "1320.0", "1325.0", "1305.0", "22345"]],
                "day": [["2026-10-24", "1.0", "2.0", "3.0", "0.5", "1"]],
            }
        }
    }
    series = parse_tencent_kline(payload, "600519", "day")
    assert series.adjust == "前复权"
    assert len(series.bars) == 1
    bar = series.bars[0]
    assert bar.day == "2026-10-24"
    assert bar.open == 1310.5
    assert bar.close == 1320.0
    assert bar.high == 1325.0
    assert bar.low == 1305.0
    assert bar.volume == 22345.0


def test_parse_tencent_kline_without_qfq_is_unadjusted():
    payload = {"data": {"sh600519": {"week": [["2026-10-23", "1", "2", "3", "0.5", "10"]]}}}
    series = parse_tencent_kline(payload, "600519", "week")
    assert series.adjust == "不复权"
    assert series.bars[0].close == 2.0


def test_parse_sina_kline():
    payload = [
        {"day": "2026-10-24", "open": "1310.500", "high": "1325.000",
         "low": "1305.000", "close": "1320.000", "volume": "2234500"},
    ]
    series = parse_sina_kline(payload, "600519", "day")
    assert series.adjust == "不复权"
    assert len(series.bars) == 1
    bar = series.bars[0]
    assert bar.day == "2026-10-24"
    assert bar.open == 1310.5
    assert bar.high == 1325.0
    assert bar.low == 1305.0
    assert bar.close == 1320.0
    assert bar.volume == 2234500.0


def test_kline_series_roundtrip():
    series = KLineSeries(
        symbol="600519",
        period="day",
        bars=[KLineBar("2026-10-24", 10.0, 11.0, 9.5, 10.5, 100.0, 1000.0)],
        source="东方财富",
        adjust="前复权",
        updated_at=datetime(2026, 10, 27, 15, 1),
        data_status=DataStatus.AFTER_CLOSE,
    )
    restored = KLineSeries.from_dict(series.to_dict())
    assert restored.symbol == "600519"
    assert restored.period == "day"
    assert restored.adjust == "前复权"
    assert restored.data_status == DataStatus.AFTER_CLOSE
    assert restored.bars[0].close == 10.5
    assert restored.updated_at == datetime(2026, 10, 27, 15, 1)


def test_kline_status():
    now = datetime(2026, 10, 27, 10, 30)
    assert kline_status("2026-10-27", SessionPhase.MORNING, now) == DataStatus.LIVE
    assert kline_status("2026-10-27", SessionPhase.LUNCH, now) == DataStatus.DELAYED
    assert kline_status("2026-10-27", SessionPhase.CLOSED, now) == DataStatus.AFTER_CLOSE
    assert kline_status("2026-10-24", SessionPhase.MORNING, now) == DataStatus.AFTER_CLOSE
    assert kline_status(None, SessionPhase.MORNING, now) == DataStatus.UNAVAILABLE


class _NoKlineProvider:
    name = "no-kline"
    display_name = "无K线源"

    def get_kline(self, code, period="day", count=120):
        raise ProviderError("no kline")


class _KlineProvider:
    name = "kline"
    display_name = "K线源"

    def get_kline(self, code, period="day", count=120):
        return KLineSeries(
            symbol=code,
            period=period,
            bars=[KLineBar("2026-10-24", 10.0, 11.0, 9.5, 10.5)],
            source=self.display_name,
            data_status=DataStatus.LIVE,
        )


def test_composite_falls_back_for_kline():
    provider = CompositeProvider({})
    provider.primary = _NoKlineProvider()
    provider.fallback = _KlineProvider()
    series = provider.get_kline("600519", "week", 60)
    assert series.period == "week"
    assert series.source == "K线源"
    provider.close()


def test_composite_kline_raises_when_all_sources_fail():
    provider = CompositeProvider({})
    provider.primary = _NoKlineProvider()
    provider.fallback = _NoKlineProvider()
    provider.third = _NoKlineProvider()
    with pytest.raises(ProviderError):
        provider.get_kline("600519", "day")
    provider.close()


def test_demo_kline_is_deterministic_and_demo_status():
    provider = DemoProvider({})
    daily = provider.get_kline("600519", "day", 60)
    weekly = provider.get_kline("600519", "week", 30)
    assert daily.data_status == DataStatus.DEMO
    assert daily.adjust == "演示"
    assert len(daily.bars) == 60
    assert len(weekly.bars) == 30
    assert daily.bars == sorted(daily.bars, key=lambda bar: bar.day)
    again = provider.get_kline("600519", "day", 60)
    assert [bar.close for bar in daily.bars] == [bar.close for bar in again.bars]
