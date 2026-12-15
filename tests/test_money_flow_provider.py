"""大盘/个股资金流多主机降级测试（假客户端，不访问网络）。"""
from __future__ import annotations

import pytest

from providers.base import ProviderError
from providers.money_flow_provider import FlowAPI

_MINUTE_PAYLOAD = {
    "data": {
        "code": "000001",
        "name": "上证指数",
        "klines": [
            "2026-12-07 11:06,-9400000000.0,7800000000.0,1600000000.0,-3300000000.0,1800000000.0",
            "2026-12-07 11:07,-9503081346.0,7840680398.0,1661383691.0,-3400000000.0,1850000000.0",
        ],
    }
}

_DAILY_PAYLOAD = {
    "data": {
        "code": "000001",
        "name": "上证指数",
        "klines": [
            "2026-12-04,-1000000000.0,300000000.0,-200000000.0,-300000000.0,400000000.0,1.5",
        ],
    }
}


class _FakeFlowClient:
    """按顺序返回预设结果，记录每次请求的 URL 与重试参数。"""

    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def get_json(self, url, params=None, referer="", retries=None):
        self.calls.append({"url": url, "params": params or {}, "retries": retries})
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def test_minute_flow_switches_host_on_failure():
    client = _FakeFlowClient([ProviderError("RemoteDisconnected"), _MINUTE_PAYLOAD])
    api = FlowAPI(client)
    flow = api._minute_flow("1.000001", "上证指数")
    assert flow is not None
    assert flow.main_net_inflow == -9503081346.0
    assert flow.super_large_net_inflow == 1850000000.0
    assert client.calls[0]["url"].startswith("https://99.push2.eastmoney.com")
    assert client.calls[1]["url"].startswith("https://push2delay.eastmoney.com")
    # 单主机只试一次，避免多个主机的超时叠加
    assert all(call["retries"] == 0 for call in client.calls)


def test_minute_flow_raises_when_all_hosts_fail():
    client = _FakeFlowClient(
        [ProviderError("a"), ProviderError("b"), ProviderError("c"), ProviderError("d")]
    )
    api = FlowAPI(client)
    with pytest.raises(ProviderError):
        api._minute_flow("1.000001", "上证指数")
    assert len(client.calls) == 4
    assert client.calls[2]["url"].startswith("https://push2.eastmoney.com")


def test_daily_flow_uses_secondary_host():
    client = _FakeFlowClient([ProviderError("gone"), _DAILY_PAYLOAD])
    api = FlowAPI(client)
    daily = api._daily_flow("1.000001", "上证指数")
    assert len(daily) == 1
    assert daily[0].day == "2026-12-04"
    assert client.calls[1]["url"].startswith("https://push2delay.eastmoney.com")
