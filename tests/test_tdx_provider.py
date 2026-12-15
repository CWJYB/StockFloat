"""通达信（eltdx）报价映射与增量刷新测试（假客户端，不访问网络）。"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from providers.base import ProviderError
from providers.tdx import (
    TdxQuoteService,
    parse_time_raw,
    quote_from_record,
    tdx_code_of,
)


def test_tdx_code_of():
    assert tdx_code_of("600519") == "sh600519"
    assert tdx_code_of("000001") == "sz000001"
    assert tdx_code_of("688981") == "sh688981"
    assert tdx_code_of("00700") is None


def test_parse_time_raw():
    stamp = parse_time_raw(105312)
    assert stamp is not None
    assert (stamp.hour, stamp.minute, stamp.second) == (10, 53, 12)
    # 8 位带百分秒
    stamp2 = parse_time_raw(10423878)
    assert (stamp2.hour, stamp2.minute, stamp2.second) == (10, 42, 38)
    assert parse_time_raw(0) is None
    assert parse_time_raw("bad") is None
    assert parse_time_raw(999999) is None


def test_parse_time_raw_moves_future_time_to_previous_day():
    # 构造一个当前时刻之后较远的日内时间，应归到前一天
    future = (datetime.now() + timedelta(hours=2)).strftime("%H%M%S")
    stamp = parse_time_raw(int(future))
    assert stamp.date() == (datetime.now() - timedelta(days=1)).date()


def _record(**kwargs):
    values = {
        "full_code": "sh600519",
        "last_price": 1519.71,
        "last_close_price": 1532.88,
        "open_price": 1535.0,
        "high_price": 1535.0,
        "low_price": 1510.15,
        "total_hand": 16050,
        "amount": 2442136064.0,
        "update_time_raw": 105312,
    }
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_quote_from_record():
    quote = quote_from_record(_record(), "600519", "贵州茅台")
    assert quote is not None
    assert quote.symbol == "600519"
    assert quote.exchange == "SH"
    assert quote.name == "贵州茅台"
    assert quote.last_price == 1519.71
    assert quote.pre_close == 1532.88
    assert quote.change < 0
    assert quote.change_pct == pytest.approx(-0.859, rel=1e-3)
    assert quote.volume == 16050
    assert quote.amount == 2442136064.0
    assert quote.source == "通达信"


class _FakeQuotes:
    def __init__(self, records):
        self.records = records
        self.calls = []

    def get_depth(self, codes):
        self.calls.append(("depth", list(codes)))
        return SimpleNamespace(records=self.records)

    def refresh(self, codes, cursors=None):
        self.calls.append(("refresh", list(codes), dict(cursors or {})))
        return SimpleNamespace(records=self.records)


class _FakeClient:
    def __init__(self, records):
        self.quotes = _FakeQuotes(records)
        self.closed = False

    def close(self):
        self.closed = True


def test_service_fetches_and_caches_quotes():
    client = _FakeClient([_record()])
    service = TdxQuoteService()
    service._client = client
    quotes = service.fetch(["600519"], {"600519": "贵州茅台"})
    assert quotes["600519"].last_price == 1519.71
    assert quotes["600519"].name == "贵州茅台"
    assert client.quotes.calls[0][0] == "depth"
    # 第二次使用游标做增量刷新
    service.fetch(["600519"], {"600519": "贵州茅台"})
    assert client.quotes.calls[1][0] == "refresh"
    assert client.quotes.calls[1][2]["sh600519"] == 105312


def test_service_drops_connection_on_error():
    class _BrokenQuotes:
        def get_depth(self, codes):
            raise RuntimeError("boom")

        def refresh(self, codes, cursors=None):
            raise RuntimeError("boom")

    client = SimpleNamespace(quotes=_BrokenQuotes(), closed=False)
    client.close = lambda: setattr(client, "closed", True)
    service = TdxQuoteService()
    service._client = client
    with pytest.raises(ProviderError):
        service.fetch(["600519"])
    assert service._client is None
    assert client.closed is True


def test_service_rejects_hk_only():
    service = TdxQuoteService()
    with pytest.raises(ProviderError):
        service.fetch(["00700"])


def test_fetch_indices_uses_explicit_mapping():
    """指数必须走显式映射，避免 000001 被当成平安银行（sz000001）。"""
    records = [
        _record(full_code="sh000001", last_price=3607.12, last_close_price=3600.62),
        _record(full_code="sz399001", last_price=10675.71, last_close_price=10620.0),
        _record(full_code="sh000688", last_price=1337.65, last_close_price=1300.0),
    ]
    service = TdxQuoteService()
    service._client = _FakeClient(records)
    quotes = service.fetch_indices()
    assert [quote.symbol for quote in quotes] == ["000001", "399001", "000688"]
    assert [quote.exchange for quote in quotes] == ["SH", "SZ", "SH"]
    assert quotes[0].name == "上证指数"
    assert quotes[2].name == "科创50"
    assert quotes[0].last_price == 3607.12


class _FakeMinuteSeries:
    def __init__(self, points, prev_close=None):
        self.points = points
        self.prev_close = prev_close


class _FakeMinutes:
    def __init__(self, series):
        self.series = series
        self.calls = []

    def today(self, code):
        self.calls.append(code)
        return self.series


class _FakeBars:
    def __init__(self, series):
        self.series = series
        self.calls = []

    def get(self, code, period="day", count=800, adjust=None):
        self.calls.append((code, period, count, adjust))
        return self.series


def _minute_client(points, prev_close=None):
    client = SimpleNamespace(
        quotes=_FakeQuotes([]),
        minutes=_FakeMinutes(_FakeMinuteSeries(points, prev_close)),
        bars=_FakeBars(None),
    )
    client.close = lambda: None
    return client


def test_fetch_minute_builds_series():
    points = [
        SimpleNamespace(time_label="09:31", price=1530.21, avg_price=1532.8, volume=1698),
        SimpleNamespace(time_label="11:25", price=1516.31, avg_price=1520.8, volume=20),
        SimpleNamespace(time_label="--", price=1510.0),
    ]
    client = _minute_client(points, prev_close=1532.88)
    service = TdxQuoteService()
    service._client = client
    series = service.fetch_minute("600519")
    assert series.symbol == "600519"
    assert series.source == "通达信"
    assert series.pre_close == 1532.88
    assert len(series.points) == 2
    assert series.points[0].time.hour == 9 and series.points[0].time.minute == 31
    assert series.points[0].price == 1530.21


def test_fetch_minute_uses_index_name():
    points = [SimpleNamespace(time_label="09:31", price=3600.0)]
    client = _minute_client(points)
    service = TdxQuoteService()
    service._client = client
    service._names["000001"] = "平安银行"
    series = service.fetch_minute("000001")
    assert series.name == "上证指数"


def test_fetch_kline_uses_qfq_and_period():
    bars = [
        SimpleNamespace(
            time=datetime(2026, 12, 5, 15, 0),
            open=1500.0, high=1520.0, low=1490.0, close=1510.0,
            volume_lots=12000.5, amount=1800000000.0,
        ),
        SimpleNamespace(
            time=datetime(2026, 12, 8, 15, 0),
            open=1510.0, high=1530.0, low=1500.0, close=1520.0,
            volume_lots=9000.0, amount=1300000000.0,
        ),
    ]
    client = SimpleNamespace(quotes=_FakeQuotes([]), bars=_FakeBars(SimpleNamespace(bars=bars)))
    client.close = lambda: None
    service = TdxQuoteService()
    service._client = client
    series = service.fetch_kline("600519", "week", 5)
    assert series.period == "week"
    assert series.adjust == "qfq"
    assert [bar.day for bar in series.bars] == ["2026-12-05", "2026-12-08"]
    assert series.bars[-1].close == 1520.0
    assert series.bars[-1].volume == 9000.0
    assert client.bars.calls == [("sh600519", "week", 5, "qfq")]
