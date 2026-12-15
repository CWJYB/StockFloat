"""数据解析与统一模型测试。"""
from __future__ import annotations

from datetime import datetime

import pytest

from data.models import (
    DailyFlow,
    DataStatus,
    IntradaySeries,
    MarketBreadth,
    MarketFlowSnapshot,
    MoneyFlow,
    Quote,
)
from providers.money_flow_provider import (
    combine_daily,
    parse_breadth,
    parse_fflow_daily,
    parse_fflow_minute,
)
from providers.quote_provider import (
    exchange_of,
    normalize_code,
    parse_stock_list,
    parse_trends,
    parse_ulist,
    secid_of,
)
from providers.tencent import (
    parse_qt_minute,
    parse_qt_quotes,
    parse_qt_search,
    tencent_symbol,
)


def test_normalize_code_accepts_common_formats():
    assert normalize_code("600519") == "600519"
    assert normalize_code("sh600519") == "600519"
    assert normalize_code("600519.SH") == "600519"
    assert normalize_code(" 000001 ") == "000001"
    assert normalize_code("60051") is None
    assert normalize_code("abcdef") is None
    assert normalize_code(None) is None


def test_normalize_code_supports_etf_and_hk():
    assert normalize_code("510300") == "510300"
    assert normalize_code("159915") == "159915"
    assert normalize_code("00700") == "00700"
    assert normalize_code("hk00700") == "00700"
    assert normalize_code("00700.HK") == "00700"
    assert normalize_code("700") == "00700"
    assert exchange_of("510300") == "SH"
    assert exchange_of("159915") == "SZ"
    assert exchange_of("00700") == "HK"


def test_exchange_and_secid_mapping():
    assert exchange_of("600519") == "SH"
    assert exchange_of("688981") == "SH"
    assert exchange_of("000001") == "SZ"
    assert exchange_of("300750") == "SZ"
    assert exchange_of("920992") == "BJ"
    assert secid_of("600519") == "1.600519"
    assert secid_of("000001") == "0.000001"
    assert secid_of("920992") == "0.920992"


def test_parse_ulist_maps_fields_and_missing_price():
    payload = {
        "data": {
            "diff": [
                {
                    "f2": 12.34,
                    "f3": 1.23,
                    "f4": 0.15,
                    "f5": 123456,
                    "f6": 987654321.0,
                    "f8": 0.88,
                    "f12": "000001",
                    "f14": "平安银行",
                    "f15": 12.5,
                    "f16": 12.1,
                    "f17": 12.2,
                    "f18": 12.19,
                    "f124": 1730000000,
                },
                {"f12": "600519", "f14": "贵州茅台", "f2": "-", "f18": 1350.0},
            ]
        }
    }
    quotes = parse_ulist(payload)
    assert [quote.symbol for quote in quotes] == ["000001", "600519"]
    first = quotes[0]
    assert first.name == "平安银行"
    assert first.exchange == "SZ"
    assert first.last_price == 12.34
    assert first.pre_close == 12.19
    assert first.amount == 987654321.0
    assert first.turnover_rate == 0.88
    assert first.data_status == DataStatus.LIVE
    assert quotes[1].last_price is None
    assert quotes[1].data_status == DataStatus.UNAVAILABLE


def test_parse_trends_keeps_minute_flag_and_points():
    payload = {
        "data": {
            "name": "平安银行",
            "preClose": 12.0,
            "trends": [
                "2026-10-27 09:30,12.00,12.01,12.02,11.99,100,1200,12.005",
                "2026-10-27 09:31,12.01,12.03,12.04,12.00,120,1400,12.010",
            ],
        }
    }
    series = parse_trends(payload, "000001")
    assert series.is_minute_bars is True
    assert series.pre_close == 12.0
    assert len(series.points) == 2
    assert series.points[-1].price == 12.03
    assert series.points[-1].avg_price == 12.010
    assert series.data_status == DataStatus.LIVE


def test_parse_trends_empty_is_unavailable():
    series = parse_trends({"data": {"trends": []}}, "000001")
    assert series.data_status == DataStatus.UNAVAILABLE
    assert series.points == []


def test_parse_fflow_minute_and_daily():
    minute_payload = {
        "data": {
            "name": "平安银行",
            "klines": ["2026-10-27 14:30,1000,200,300,400,300,1.25"],
        }
    }
    flow = parse_fflow_minute(minute_payload, "000001")
    assert flow is not None
    assert flow.main_net_inflow == 1000
    assert flow.super_large_net_inflow == 300
    assert flow.net_inflow_ratio == 1.25
    assert flow.stat_date == "2026-10-27"
    assert flow.data_status == DataStatus.LIVE

    daily_payload = {
        "data": {
            "klines": [
                "2026-10-23,100,10,20,30,40,0.5",
                "2026-10-24,200,20,30,60,90,0.8",
                "bad-line",
            ]
        }
    }
    daily = parse_fflow_daily(daily_payload, "000001")
    assert [item.day for item in daily] == ["2026-10-23", "2026-10-24"]
    assert daily[-1].main_net_inflow == 200
    # 东方财富字段顺序：主力、小单、中单、大单、超大单
    assert daily[-1].small_net_inflow == 20
    assert daily[-1].super_large_net_inflow == 90


def test_parse_breadth_sums_rows():
    payload = {
        "data": {
            "diff": [
                {"f104": 1000, "f105": 800, "f106": 50},
                {"f104": 200, "f105": 300, "f106": 10},
            ]
        }
    }
    breadth = parse_breadth(payload)
    assert breadth is not None
    assert (breadth.up, breadth.down, breadth.flat) == (1200, 1100, 60)
    assert breadth.scope == "沪深两市"


def test_combine_daily_requires_both_markets():
    sh = [
        DailyFlow("2026-10-24", 100, 40, 60, -20, -30, 1.0),
        DailyFlow("2026-10-25", 200, 80, 120, -40, -60, 2.0),
    ]
    sz = [DailyFlow("2026-10-24", 50, 20, 30, -10, -15, 0.5)]
    merged = combine_daily(sh, sz)
    assert len(merged) == 1
    assert merged[0].main_net_inflow == 150
    assert merged[0].super_large_net_inflow == 60
    assert merged[0].net_inflow_ratio == pytest.approx(0.75)


def test_market_snapshot_totals_need_both_markets():
    sh = MoneyFlow("沪市", main_net_inflow=100, super_large_net_inflow=60, large_net_inflow=40)
    sz = MoneyFlow("深市", main_net_inflow=-30, super_large_net_inflow=-10, large_net_inflow=-20)
    snapshot = MarketFlowSnapshot(sh=sh, sz=sz)
    assert snapshot.main_total == 70
    assert snapshot.super_large_total == 50
    assert snapshot.large_total == 20

    partial = MarketFlowSnapshot(sh=sh, sz=None)
    assert partial.main_total is None
    assert partial.ratio_total is None


def test_models_roundtrip_keeps_none():
    quote = Quote(
        symbol="600519",
        name="贵州茅台",
        exchange="SH",
        last_price=1350.0,
        pre_close=1340.0,
        amount=None,
        timestamp=datetime(2026, 10, 27, 10, 30),
        source="东方财富",
        data_status=DataStatus.LIVE,
    )
    restored = Quote.from_dict(quote.to_dict())
    assert restored.amount is None
    assert restored.timestamp == quote.timestamp
    assert restored.data_status == DataStatus.LIVE

    series = IntradaySeries(
        symbol="600519",
        pre_close=1340.0,
        updated_at=datetime(2026, 10, 27, 10, 30),
        data_status=DataStatus.DELAYED,
    )
    assert IntradaySeries.from_dict(series.to_dict()).data_status == DataStatus.DELAYED

    flow = MoneyFlow(
        symbol="600519",
        main_net_inflow=None,
        stat_date="2026-10-27",
        daily=[DailyFlow("2026-10-27", 1.0)],
        data_status=DataStatus.AFTER_CLOSE,
    )
    restored_flow = MoneyFlow.from_dict(flow.to_dict())
    assert restored_flow.main_net_inflow is None
    assert len(restored_flow.daily) == 1
    assert restored_flow.data_status == DataStatus.AFTER_CLOSE


def test_parse_stock_list_deduplicates():
    payload = {
        "data": {
            "diff": [
                {"f12": "600519", "f14": "贵州茅台"},
                {"f12": "600519", "f14": "贵州茅台"},
                {"f12": "000001", "f14": "平安银行"},
            ]
        }
    }
    items = parse_stock_list(payload)
    assert [item["code"] for item in items] == ["600519", "000001"]
    assert items[1]["exchange"] == "SZ"


def test_breadth_none_when_empty():
    assert parse_breadth({"data": {"diff": []}}) is None
    assert parse_breadth({}) is None
    snapshot = MarketFlowSnapshot(breadth=MarketBreadth())
    assert snapshot.breadth is snapshot.breadth


def _qt_line(parts: dict, key: str = "sh600519") -> str:
    fields = [""] * 88
    for index, value in parts.items():
        fields[index] = str(value)
    return f'v_{key}="' + "~".join(fields) + '"'


def test_parse_qt_quotes_maps_fields():
    raw = _qt_line(
        {
            1: "贵州茅台",
            2: "600519",
            3: "1348.00",
            4: "1349.98",
            5: "1343.88",
            6: "16961",
            30: "20261027113622",
            31: "-1.98",
            32: "-0.15",
            33: "1352.90",
            34: "1338.01",
            37: "228635",
            38: "0.14",
        }
    )
    quotes = parse_qt_quotes(raw)
    assert len(quotes) == 1
    quote = quotes[0]
    assert quote.symbol == "600519"
    assert quote.exchange == "SH"
    assert quote.last_price == 1348.00
    assert quote.pre_close == 1349.98
    assert quote.change == -1.98
    assert quote.change_pct == -0.15
    assert quote.high == 1352.90
    assert quote.low == 1338.01
    assert quote.volume == 16961
    assert quote.amount == 228635 * 10000
    assert quote.turnover_rate == 0.14
    assert quote.timestamp == datetime(2026, 10, 27, 11, 36, 22)
    assert quote.data_status == DataStatus.LIVE


def test_parse_qt_quotes_ignores_short_and_empty_price():
    assert parse_qt_quotes("") == []
    assert parse_qt_quotes('v_sh600519="1~贵州茅台~600519"') == []
    raw = _qt_line({1: "停牌股", 2: "600000", 3: "-", 4: "10.0"})
    quotes = parse_qt_quotes(raw)
    assert len(quotes) == 1
    assert quotes[0].last_price is None
    assert quotes[0].data_status == DataStatus.UNAVAILABLE


def test_parse_qt_quotes_hong_kong_fields():
    raw = _qt_line(
        {
            1: "腾讯控股",
            2: "00700",
            3: "384.800",
            4: "386.400",
            5: "387.000",
            6: "11491034",
            30: "2026/10/27 15:05:50",
            31: "-1.600",
            32: "-0.41",
            33: "390.600",
            34: "384.400",
            37: "4447052190.080",
            38: "0.40",
        },
        key="hk00700",
    )
    quote = parse_qt_quotes(raw)[0]
    assert quote.symbol == "00700"
    assert quote.exchange == "HK"
    assert quote.last_price == 384.8
    assert quote.change_pct == -0.41
    assert quote.amount == pytest.approx(4447052190.08)
    assert quote.timestamp == datetime(2026, 10, 27, 15, 5, 50)


def test_parse_qt_search_keeps_a_shares_etf_and_hk():
    raw = (
        'v_hint="sh~688981~\\u4e2d\\u82af\\u56fd\\u9645~zxgj~GP-A-KCB'
        "^hk~00981~\\u4e2d\\u82af\\u56fd\\u9645~zxgj~GP"
        "^sz~300750~\\u5b81\\u5fb7\\u65f6\\u4ee3~ndsd~GP-A"
        "^sh~510300~\\u6caa\\u6df1300ETF~hs300etf~ETF"
        '^sz~180201~\\u5e73\\u5b89REIT~pagz~FJ";'
    )
    items = parse_qt_search(raw)
    assert [item["code"] for item in items] == ["688981", "00981", "300750", "510300"]
    assert items[0]["name"] == "中芯国际"
    assert items[0]["exchange"] == "SH"
    assert items[1]["exchange"] == "HK"
    assert items[2]["exchange"] == "SZ"
    assert items[3]["exchange"] == "SH"


def test_parse_qt_search_empty_result():
    assert parse_qt_search('v_hint="N";') == []
    assert parse_qt_search("") == []


def test_parse_qt_minute_uses_trade_date_and_preclose():
    payload = {
        "data": {
            "sh600519": {
                "data": {
                    "date": "20261027",
                    "data": [
                        "0930 1343.88 210 28221480.00",
                        "0931 1347.00 1560 209343958.05",
                    ],
                },
                "qt": {"sh600519": ["1", "贵州茅台", "600519", "1348.00", "1349.98"]},
            }
        }
    }
    series = parse_qt_minute(payload, "600519")
    assert series.name == "贵州茅台"
    assert series.pre_close == 1349.98
    assert series.is_minute_bars is True
    assert len(series.points) == 2
    assert series.points[0].time == datetime(2026, 10, 27, 9, 30)
    assert series.points[-1].price == 1347.00
    assert series.points[-1].avg_price == pytest.approx(209343958.05 / (1560 * 100), abs=0.001)
    assert series.data_status == DataStatus.LIVE


def test_parse_qt_minute_unavailable():
    assert parse_qt_minute({}, "600519").data_status == DataStatus.UNAVAILABLE
    assert parse_qt_minute({"data": {"sh600519": {"data": {"data": []}}}}, "600519").data_status == DataStatus.UNAVAILABLE


def test_tencent_symbol_prefixes():
    assert tencent_symbol("600519") == "sh600519"
    assert tencent_symbol("000001") == "sz000001"
    assert tencent_symbol("920992") == "bj920992"
    assert tencent_symbol("00700") == "hk00700"
