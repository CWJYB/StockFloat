"""新浪财经公开接口解析测试（纯函数，不访问网络）。"""
from __future__ import annotations

from datetime import datetime

import pytest

from data.models import DataStatus
from providers.base import ProviderError
from providers.sina import (
    index_symbol,
    parse_global_indices,
    parse_sina_limit_counts,
    parse_sina_minute,
    parse_sina_money_flow,
    parse_sina_quotes,
    sina_symbol,
)


def _quote_line(key: str, name: str, open_p: str, pre: str, last: str,
                high: str, low: str, volume: str, amount: str,
                date: str = "2026-10-27", time: str = "14:37:04") -> str:
    parts = [name, open_p, pre, last, high, low, "0", "0", volume, amount]
    parts += ["0"] * 20
    parts += [date, time, "00"]
    return f'var hq_str_{key}="{",".join(parts)},";'


def test_parse_sina_stock_quote():
    raw = _quote_line("sh600519", "贵州茅台", "1343.880", "1349.980", "1356.550",
                      "1357.000", "1338.010", "3139360", "4239995656.000")
    quotes = parse_sina_quotes(raw)
    assert len(quotes) == 1
    quote = quotes[0]
    assert quote.symbol == "600519"
    assert quote.name == "贵州茅台"
    assert quote.last_price == 1356.55
    assert quote.pre_close == 1349.98
    assert quote.high == 1357.0
    assert quote.low == 1338.01
    assert quote.volume == 3139360.0
    assert quote.amount == 4239995656.0
    assert round(quote.change, 2) == 6.57
    assert round(quote.change_pct, 2) == 0.49
    assert quote.timestamp == datetime(2026, 10, 27, 14, 37, 4)
    assert quote.source == "新浪财经"
    assert quote.data_status == DataStatus.LIVE


def test_parse_sina_suspended_quote_is_unavailable():
    raw = _quote_line("bj430047", "测试股", "0.000", "0.000", "0.000",
                      "0.000", "0.000", "0", "0.000")
    quote = parse_sina_quotes(raw)[0]
    assert quote.last_price is None
    assert quote.data_status == DataStatus.UNAVAILABLE


def test_parse_sina_multiple_lines_and_garbage():
    raw = (
        _quote_line("sh000001", "上证指数", "3698.44", "3697.52", "3672.99",
                    "3708.20", "3671.09", "361596283", "581269965156")
        + ";;"
        + "var hq_str_sz000001="
    )
    quotes = parse_sina_quotes(raw)
    assert [quote.symbol for quote in quotes] == ["000001"]
    assert quotes[0].exchange == "SH"


def test_parse_sina_minute_payload():
    payload = {
        "result": {
            "status": {"code": 0},
            "data": [
                {"m": "09:25:00", "v": "21000", "p": "1343.88", "avg_p": "1343.88"},
                {"m": "09:30:00", "v": "2600", "p": "1356.75", "avg_p": "1350.622"},
                {"m": "bad", "p": "1"},
            ],
        }
    }
    series = parse_sina_minute(payload, "600519")
    assert series.data_status == DataStatus.LIVE
    assert len(series.points) == 2
    assert series.points[0].price == 1343.88
    assert series.points[1].avg_price == 1350.622
    assert series.points[1].time.hour == 9
    assert series.points[1].time.minute == 30


def test_parse_sina_minute_empty_is_unavailable():
    series = parse_sina_minute({"result": {"data": []}}, "600519")
    assert series.data_status == DataStatus.UNAVAILABLE


def test_sina_symbols():
    assert sina_symbol("600519") == "sh600519"
    assert sina_symbol("000001") == "sz000001"
    assert sina_symbol("430047") == "bj430047"
    assert sina_symbol("00700") == "rt_hk00700"
    assert index_symbol("1.000001") == "sh000001"
    assert index_symbol("0.399001") == "sz399001"


def test_parse_sina_limit_counts_by_board():
    rows = [
        {"code": "600001", "name": "主板涨停", "changepercent": "10.02"},
        {"code": "300001", "name": "创业板10cm未涨停", "changepercent": "10.02"},
        {"code": "300002", "name": "创业板20cm涨停", "changepercent": "20.01"},
        {"code": "688001", "name": "科创板20cm涨停", "changepercent": "19.98"},
        {"code": "600002", "name": "ST涨停", "changepercent": "5.01"},
        {"code": "920001", "name": "北交所30cm涨停", "changepercent": "30.00"},
        {"code": "600003", "name": "主板跌停", "changepercent": "-10.05"},
        {"code": "300003", "name": "创业板跌停", "changepercent": "-20.03"},
        {"code": "600004", "name": "普通下跌", "changepercent": "-4.00"},
    ]
    assert parse_sina_limit_counts(rows) == (5, 2)


def test_parse_sina_limit_counts_tolerates_bad_rows():
    rows = [
        {"code": "sh600001", "name": "涨停", "changepercent": "10.02"},
        {"code": "600002", "name": "坏数据", "changepercent": "bad"},
        {"name": "缺代码", "changepercent": "9.9"},
        "not-a-dict",
    ]
    assert parse_sina_limit_counts(rows) == (1, 0)
    assert parse_sina_limit_counts(None) == (0, 0)


def test_parse_sina_money_flow():
    payload = [
        {
            "opendate": "2026-10-27",
            "netamount": "21201319.9500",
            "ratioamount": "0.0398975",
            "r0_net": "30933651.9500",
            "r1_net": "7720459.0000",
            "r2_net": "-12917391.9000",
            "r3_net": "-4535399.1000",
        },
        {
            "opendate": "2026-10-26",
            "ratioamount": "-0.0884122",
            "r0_net": "-35926786.6800",
            "r1_net": "-19384591.6400",
            "r2_net": "35147956.0000",
            "r3_net": "20163422.3200",
        },
        {"opendate": "2026-10-23", "r0_net": "1", "r1_net": "2", "r2_net": "3", "r3_net": "4"},
        {"opendate": "2026-10-22", "r0_net": "1", "r1_net": "2", "r2_net": "3", "r3_net": "4"},
        {"opendate": "2026-10-21", "r0_net": "1", "r1_net": "2", "r2_net": "3", "r3_net": "4"},
        {"opendate": "2026-10-20", "r0_net": "1", "r1_net": "2", "r2_net": "3", "r3_net": "4"},
    ]
    flow, daily = parse_sina_money_flow(payload, "002975")
    assert len(daily) == 6
    assert daily[0].day == "2026-10-20" and daily[-1].day == "2026-10-27"
    assert round(flow.main_net_inflow, 2) == 38654110.95
    assert round(flow.super_large_net_inflow, 2) == 30933651.95
    assert round(flow.large_net_inflow, 2) == 7720459.0
    assert round(flow.medium_net_inflow, 2) == -12917391.9
    assert round(flow.small_net_inflow, 2) == -4535399.1
    assert round(flow.net_inflow_ratio, 4) == 3.9898
    assert flow.stat_date == "2026-10-27"
    assert flow.source == "新浪财经"
    assert flow.data_status == DataStatus.LIVE
    assert flow.timestamp is not None
    # 5 日主力 = 最近 5 个交易日主力净流入之和
    assert round(flow.five_day_main, 2) == round(
        sum(item.main_net_inflow for item in daily[-5:]), 2
    )


def test_parse_sina_money_flow_empty():
    with pytest.raises(ProviderError):
        parse_sina_money_flow([], "002975")


def test_parse_sina_hong_kong_quote():
    raw = (
        'var hq_str_rt_hk00700="TENCENT,腾讯控股,387.000,386.400,390.600,'
        "384.200,384.200,-2.200,-0.569,384.200,384.400,4643998495.580,12003210,"
        '13.967,0.000,656.353,378.000,2026/10/27,15:20:54,30|3,N|Y|Y,0.000|0.000";'
    )
    quote = parse_sina_quotes(raw)[0]
    assert quote.symbol == "00700"
    assert quote.name == "腾讯控股"
    assert quote.exchange == "HK"
    assert quote.last_price == 384.2
    assert quote.pre_close == 386.4
    assert quote.open == 387.0
    assert quote.high == 390.6
    assert quote.low == 384.2
    assert round(quote.change, 3) == -2.2
    assert round(quote.change_pct, 3) == -0.569
    assert quote.volume == 12003210.0
    assert quote.amount == 4643998495.58
    assert quote.timestamp == datetime(2026, 10, 27, 15, 20, 54)


def test_parse_global_indices():
    raw = (
        'var hq_str_b_NKY="日经225指数,58229.5900,31.60,0.05,2:12 AM,14:12:00,'
        '2026-12-16,11:37:00,57486.6700,58197.9900,58229.5900,56803.6300,0";\n'
        'var hq_str_b_KOSPI="韩国KOSPI指数,5047.0400,37.00,0.74,2:27 AM,14:27:00,'
        '2026-12-16,11:37:00,4883.3100,5010.0400,5052.7100,4862.1200,0";'
    )
    quotes = parse_global_indices(raw)
    assert [quote.symbol for quote in quotes] == ["N225", "KOSPI"]
    nikkei = quotes[0]
    assert nikkei.name == "日经225"
    assert nikkei.exchange == "JP"
    assert nikkei.last_price == 58229.59
    assert nikkei.change == 31.6
    assert nikkei.change_pct == 0.05
    assert nikkei.pre_close == pytest.approx(58197.99)
    assert nikkei.open == 58229.59
    assert nikkei.low == 56803.63
    assert nikkei.timestamp == datetime(2026, 12, 16, 11, 37)
    assert quotes[1].symbol == "KOSPI"
    assert quotes[1].exchange == "KR"
    assert quotes[1].last_price == 5047.04


def test_parse_global_indices_ignores_empty_and_unknown():
    raw = (
        'var hq_str_b_NKY="";\n'
        'var hq_str_int_dji="道琼斯,46247.29,299.97,0.65";'
    )
    assert parse_global_indices(raw) == []
