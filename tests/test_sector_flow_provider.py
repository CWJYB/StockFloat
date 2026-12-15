"""板块资金流解析与请求参数测试（纯函数 + 假客户端，不访问网络）。"""
from __future__ import annotations

from datetime import datetime

import pytest

from data.models import DataStatus
from providers.base import ProviderError
from providers.sector_flow_provider import SectorFlowAPI, parse_sector_flows


def _payload(rows):
    return {"data": {"total": len(rows), "diff": rows}}


def _row(code, name, pct, main, ratio, leader="", leader_code="", stamp=1793760000):
    base = main if isinstance(main, (int, float)) else None
    return {
        "f12": code,
        "f14": name,
        "f3": pct,
        "f62": main,
        "f184": ratio,
        "f66": base * 0.7 if base is not None else None,
        "f72": base * 0.3 if base is not None else None,
        "f78": -base * 0.2 if base is not None else None,
        "f84": -base * 0.4 if base is not None else None,
        "f204": leader,
        "f205": leader_code,
        "f124": stamp,
    }


def test_parse_sector_flows_fields():
    payload = _payload(
        [
            _row("BK1036", "半导体", 2.35, 2600786176, 8.12, "北方华创", "002371"),
            _row("BK0456", "电子", -1.2, -1862720768, -4.5, "立讯精密", "002475"),
        ]
    )
    items = parse_sector_flows(payload)
    assert [item.name for item in items] == ["半导体", "电子"]
    first = items[0]
    assert first.code == "BK1036"
    assert first.change_pct == 2.35
    assert first.main_net_inflow == 2600786176
    assert first.main_net_ratio == 8.12
    assert first.super_large_net_inflow is not None
    assert first.leader_name == "北方华创"
    assert first.leader_code == "002371"
    assert first.data_status == DataStatus.LIVE
    assert first.source == "东方财富"
    assert isinstance(first.timestamp, datetime)
    assert items[1].main_net_inflow < 0


def test_parse_sector_flows_handles_dict_and_bad_rows():
    rows = {
        "0": _row("BK0001", "银行", "0.5", "123000000", "1.2"),
        "1": {"f12": "", "f14": "缺代码"},
        "2": "not-a-dict",
    }
    items = parse_sector_flows({"data": {"diff": rows}})
    assert len(items) == 1
    assert items[0].name == "银行"
    # 缺失/坏值字段为 None，不用 0 代替
    assert items[0].main_net_ratio == 1.2
    assert items[0].timestamp is None or isinstance(items[0].timestamp, datetime)


def test_parse_sector_flows_empty():
    assert parse_sector_flows({}) == []
    assert parse_sector_flows({"data": {"diff": []}}) == []
    assert parse_sector_flows(None) == []


def test_parse_sector_flows_ignores_large_numeric_garbage():
    payload = _payload([_row("BK0001", "测试", "-", "—", "-", stamp="bad")])
    item = parse_sector_flows(payload)[0]
    assert item.change_pct is None
    assert item.main_net_inflow is None
    assert item.main_net_ratio is None
    assert item.timestamp is None


class _FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get_json(self, url, params=None, referer=None):
        self.calls.append(params or {})
        return self.payload


def _api(payload):
    return SectorFlowAPI(_FakeClient(payload))


def test_sector_api_sends_expected_params():
    payload = _payload(
        [
            _row("BK0001", "小板块", 1.0, 100000000, 2.0),
            _row("BK0002", "大板块", 2.0, 300000000, 4.0),
            _row("BK0003", "流出板块", -1.0, -50000000, -1.0),
        ]
    )
    api = _api(payload)
    items = api.get_sector_flows("industry", limit=2, ascending=False)
    params = api.client.calls[0]
    assert params["fs"] == "m:90+t:2"
    assert params["fid"] == "f62"
    assert params["po"] == "1"
    assert params["pz"] == "5"  # 最小请求 5 条，避免接口拒绝过小分页
    assert [item.name for item in items] == ["大板块", "小板块"]


def test_sector_api_outflow_ascending_and_concept():
    payload = _payload(
        [
            _row("BK0001", "流入板块", 1.0, 100000000, 2.0),
            _row("BK0002", "流出板块", -1.0, -50000000, -1.0),
        ]
    )
    api = _api(payload)
    items = api.get_sector_flows("concept", limit=2, ascending=True)
    assert api.client.calls[0]["fs"] == "m:90+t:3"
    assert api.client.calls[0]["po"] == "0"
    assert [item.name for item in items] == ["流出板块", "流入板块"]


def test_sector_api_raises_on_empty_or_bad_kind():
    api = _api({"data": {"diff": []}})
    with pytest.raises(ProviderError):
        api.get_sector_flows("industry", 20, False)
    with pytest.raises(ProviderError):
        _api(_payload([])).get_sector_flows("unknown", 20, False)


def test_sector_api_dedupes_hierarchy_duplicates():
    payload = _payload(
        [
            _row("BK0438", "食品饮料", -0.5, -1973229440, -2.0),
            _row("BK0475", "银行", -1.0, -1612269568, -3.0),
            _row("BK0476", "银行Ⅱ", -1.0, -1612269568, -3.0),
            _row("BK0477", "白酒Ⅱ", -1.0, -1211885984, -2.0),
            _row("BK0478", "白酒Ⅲ", -1.0, -1211885984, -2.0),
        ]
    )
    api = _api(payload)
    items = api.get_sector_flows("industry", limit=3, ascending=True)
    # 多取一倍条数，留出去重余量
    assert api.client.calls[0]["pz"] == "6"
    assert [item.name for item in items] == ["食品饮料", "银行", "白酒Ⅱ"]
    assert items[1].main_net_inflow == -1612269568
