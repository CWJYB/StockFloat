"""组合数据源切换逻辑测试。"""
from __future__ import annotations

import time
from datetime import datetime

import pytest

from data.models import (
    DataStatus,
    IntradaySeries,
    MarketFlowSnapshot,
    MarketSentiment,
    MoneyFlow,
    ProviderStatus,
    Quote,
)
from providers.base import MarketDataProvider, ProviderError
from providers.composite import CompositeProvider


class _Base(MarketDataProvider):
    def __init__(self, settings=None):
        self.settings = settings or {}

    def get_index_quotes(self):
        return []

    def get_stock_quotes(self, codes):
        return {}

    def get_intraday(self, code):
        raise ProviderError("no intraday")

    def get_index_intraday(self, secids):
        return {}

    def get_stock_money_flow(self, code):
        raise ProviderError("no flow")

    def get_market_money_flow(self):
        raise ProviderError("no market flow")

    def search_stocks(self, keyword):
        return []

    def get_provider_status(self):
        return ProviderStatus(provider=self.name)


class FailingProvider(_Base):
    name = "failing"

    def get_stock_quotes(self, codes):
        raise ProviderError("primary down", rate_limited=True)

    def get_intraday(self, code):
        raise ProviderError("primary intraday down")


class OkProvider(_Base):
    name = "ok"

    def get_stock_quotes(self, codes):
        return {
            code: Quote(
                symbol=code,
                name="备用股",
                exchange="SH",
                last_price=10.0,
                source="腾讯行情",
                data_status=DataStatus.LIVE,
                timestamp=datetime(2026, 10, 27, 10, 0),
            )
            for code in codes
        }

    def get_intraday(self, code):
        return IntradaySeries(symbol=code, data_status=DataStatus.LIVE)

    def get_provider_status(self):
        return ProviderStatus(provider=self.name, ok=True, message="备用正常")


def _composite() -> CompositeProvider:
    provider = CompositeProvider({})
    provider.primary = FailingProvider({})
    provider.fallback = OkProvider({})
    return provider


def test_quotes_fall_back_to_secondary():
    provider = _composite()
    quotes = provider.get_stock_quotes(["600519"])
    assert quotes["600519"].source == "腾讯行情"
    assert quotes["600519"].last_price == 10.0
    provider.close()


def test_cooldown_skips_primary_for_following_requests():
    provider = _composite()
    provider.get_stock_quotes(["600519"])
    # 主源被标记不可用后，后续请求直接走备用（不会再触发主源异常）
    assert provider._primary_available() is False
    series = provider.get_intraday("600519")
    assert series.data_status == DataStatus.LIVE
    provider.close()


class SinaFlowProvider(_Base):
    name = "sina"

    def get_stock_money_flow(self, code):
        flow = MoneyFlow(
            symbol=code,
            main_net_inflow=100.0,
            source="新浪财经",
            data_status=DataStatus.LIVE,
            stat_date="2026-10-27",
            timestamp=datetime(2026, 10, 27, 15, 0),
        )
        return flow, []


def test_money_flow_falls_back_to_sina():
    provider = _composite()
    provider.third = SinaFlowProvider({})
    flow, daily = provider.get_stock_money_flow("600519")
    assert flow.source == "新浪财经"
    assert flow.main_net_inflow == 100.0
    assert daily == []
    provider.close()


def test_money_flow_unavailable_when_all_sources_fail():
    provider = _composite()
    provider.third = _Base({})
    with pytest.raises(ProviderError):
        provider.get_stock_money_flow("600519")
    # 大盘资金流有独立的多主机降级，不因行情冷却而跳过主源，失败时如实报错
    with pytest.raises(ProviderError):
        provider.get_market_money_flow()
    provider.close()


class SinaSentimentProvider(_Base):
    name = "sina"

    def get_market_sentiment(self):
        return MarketSentiment(
            limit_up=35,
            limit_down=8,
            source="新浪财经",
            data_status=DataStatus.LIVE,
            timestamp=datetime(2026, 10, 27, 10, 0),
        )


def test_market_sentiment_falls_back_to_sina():
    provider = _composite()
    provider.third = SinaSentimentProvider({})
    sentiment = provider.get_market_sentiment()
    assert sentiment.limit_up == 35
    assert sentiment.limit_down == 8
    assert sentiment.up is None
    provider.close()


def test_market_sentiment_unavailable_when_all_sources_fail():
    provider = _composite()
    provider.third = _Base({})
    with pytest.raises(ProviderError):
        provider.get_market_sentiment()
    provider.close()


class _SentimentOkProvider(_Base):
    name = "eastmoney"

    def __init__(self, settings=None):
        super().__init__(settings)
        self.calls = 0

    def get_market_sentiment(self):
        self.calls += 1
        now = datetime(2026, 12, 7, 10, 30)
        return MarketSentiment(
            up=919,
            down=1367,
            flat=72,
            timestamp=now,
            breadth_at=now,
            source="东方财富",
            data_status=DataStatus.LIVE,
        )


def test_market_flow_failure_does_not_cool_down_primary():
    """大盘资金流端点长期不可用时，不应把整个东方财富标记为冷却。

    否则涨跌家数、板块资金这类只有东方财富提供的数据会被一并拖成“暂无”。
    """
    provider = _composite()
    provider.primary = _Base({})  # get_market_money_flow 直接抛错
    with pytest.raises(ProviderError):
        provider.get_market_money_flow()
    assert provider._primary_available() is True
    provider.close()


def test_market_sentiment_ignores_cooldown():
    """情绪接口与行情端点不同，主源冷却时仍应尝试，否则涨跌家数会长期缺失。"""
    provider = _composite()
    primary = _SentimentOkProvider({})
    provider.primary = primary
    provider.third = _Base({})
    provider._primary_down_until = time.time() + 300
    sentiment = provider.get_market_sentiment()
    assert sentiment.up == 919
    assert sentiment.down == 1367
    assert primary.calls == 1
    provider.close()


class _FakeTdx:
    def __init__(self, quotes):
        self.quotes = quotes
        self.calls = 0

    def fetch(self, codes, names=None):
        self.calls += 1
        return {
            code: quote for code, quote in self.quotes.items() if code in codes
        }

    def fetch_indices(self):
        self.calls += 1
        return list(self.quotes.values())

    def close(self):
        pass


class _FakeMoomoo:
    def __init__(self, items):
        self.items = items
        self.calls = 0

    def snapshots(self, codes):
        self.calls += 1
        return self.items


def _quote(symbol, source, price=10.0):
    return Quote(
        symbol=symbol,
        name=f"测试{symbol}",
        exchange="SH" if len(symbol) == 6 else "HK",
        last_price=price,
        source=source,
        data_status=DataStatus.LIVE,
    )


def test_a_share_quotes_prefer_tdx():
    provider = _composite()
    provider.tdx = _FakeTdx({"600519": _quote("600519", "通达信")})
    quotes = provider.get_stock_quotes(["600519"])
    assert quotes["600519"].source == "通达信"
    provider.close()


def test_a_share_falls_back_when_tdx_returns_nothing():
    provider = _composite()
    provider.tdx = _FakeTdx({})
    quotes = provider.get_stock_quotes(["600519"])
    assert quotes["600519"].source == "腾讯行情"
    provider.close()


def test_hk_quotes_prefer_moomoo():
    provider = _composite()
    provider.moomoo = _FakeMoomoo(
        [
            {
                "code": "HK.00700",
                "sc_name": "腾讯控股",
                "last_price": 380.0,
                "prev_close_price": 375.0,
                "update_time": 1795406397000,
            }
        ]
    )
    quotes = provider.get_stock_quotes(["00700"])
    assert quotes["00700"].source == "moomoo"
    assert provider.moomoo.calls == 1
    provider.close()


def test_index_quotes_prefer_tdx():
    provider = _composite()
    provider.tdx = _FakeTdx({"000001": _quote("000001", "通达信", 3600.0)})
    quotes = provider.get_index_quotes()
    assert quotes[0].source == "通达信"
    provider.close()


def test_status_reports_secondary_when_primary_fails():
    provider = _composite()
    status = provider.get_provider_status()
    assert status.ok is True
    assert status.capabilities["stock_quotes"] is True
    assert status.capabilities["stock_money_flow"] is False
    assert "腾讯" in status.message
    provider.close()


def test_falls_back_to_third_when_secondary_fails():
    provider = _composite()
    provider.fallback = FailingProvider({})
    provider.third = OkProvider({})
    quotes = provider.get_stock_quotes(["600519"])
    assert quotes["600519"].last_price == 10.0
    provider.close()


class SinaQuoteProvider(_Base):
    name = "sina"

    def get_stock_quotes(self, codes):
        return {
            code: Quote(
                symbol=code,
                name="港股",
                exchange="HK",
                last_price=380.0,
                source="新浪行情",
                data_status=DataStatus.LIVE,
                timestamp=datetime(2026, 10, 27, 15, 30),
            )
            for code in codes
        }


def test_hong_kong_quotes_prefer_sina_over_tencent():
    provider = _composite()
    provider.third = SinaQuoteProvider({})
    quotes = provider.get_stock_quotes(["600519", "00700"])
    # 港股与 A 股独立降级：港股新浪优先，避免腾讯港股报价滞后
    assert quotes["00700"].source == "新浪行情"
    # A 股按自身顺序降级（东财不可用时腾讯第二），不再被港股拖去新浪
    assert quotes["600519"].source == "腾讯行情"
    provider.close()

    a_share_only = _composite()
    a_share_only.third = SinaQuoteProvider({})
    quotes = a_share_only.get_stock_quotes(["600519"])
    assert quotes["600519"].source == "腾讯行情"
    a_share_only.close()


def test_status_reports_third_when_primary_and_secondary_fail():
    provider = _composite()
    provider.fallback = FailingProvider({})
    provider.third = OkProvider({})
    status = provider.get_provider_status()
    assert status.ok is True
    assert "新浪" in status.message
    assert status.capabilities["stock_money_flow"] is False
    provider.close()
