"""市场情绪解析测试：涨跌家数求和、涨停池家数与容错。"""
from __future__ import annotations

import pytest

from providers.base import ProviderError
from providers.sentiment_provider import (
    BREADTH_FALLBACK_URL,
    BREADTH_UT,
    SentimentAPI,
    parse_breadth,
    parse_pool_count,
)


def test_parse_breadth_sums_shanghai_and_shenzhen():
    payload = {
        "data": {
            "total": 2,
            "diff": [
                {"f12": "000001", "f14": "上证指数", "f104": 952, "f105": 1307, "f106": 98},
                {"f12": "399001", "f14": "深证成指", "f104": 1100, "f105": 1200, "f106": 100},
            ],
        }
    }
    assert parse_breadth(payload) == (2052, 2507, 198)


def test_parse_breadth_missing_payload():
    assert parse_breadth(None) == (None, None, None)
    assert parse_breadth({}) == (None, None, None)
    assert parse_breadth({"data": {"diff": []}}) == (None, None, None)
    # 单边缺失（只有上涨家数）仍可给出部分数据
    assert parse_breadth({"data": {"diff": [{"f104": 10}]}}) == (10, 0, 0)


def test_parse_pool_count():
    assert parse_pool_count({"data": {"tc": 31}}) == 31
    assert parse_pool_count({"data": {"tc": "12"}}) == 12
    assert parse_pool_count({"data": None}) is None
    assert parse_pool_count({}) is None
    assert parse_pool_count({"data": {"tc": "bad"}}) is None


class _FakeBreadthClient:
    """按顺序返回预设结果，记录每次请求的 URL 与参数。"""

    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def get_json(self, url, params=None, referer="", retries=None):
        self.calls.append({"url": url, "params": params or {}, "retries": retries})
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


_BREADTH_PAYLOAD = {
    "data": {
        "total": 2,
        "diff": [
            {"f12": "000001", "f104": 919, "f105": 1367, "f106": 72},
            {"f12": "399001", "f104": 1100, "f105": 1200, "f106": 100},
        ],
    }
}


def test_breadth_switches_to_fallback_host_on_failure():
    client = _FakeBreadthClient(
        [ProviderError("RemoteDisconnected"), _BREADTH_PAYLOAD]
    )
    api = SentimentAPI(client)
    assert api._breadth() == (2019, 2567, 172)
    assert len(client.calls) == 2
    assert client.calls[0]["url"].startswith("https://push2.eastmoney.com")
    assert client.calls[1]["url"] == BREADTH_FALLBACK_URL
    # 两个域名都不叠加内部重试，避免超时叠加拖住 30 秒一轮的情绪刷新
    assert all(call["retries"] == 0 for call in client.calls)
    assert all(call["params"].get("ut") == BREADTH_UT for call in client.calls)


def test_breadth_raises_when_both_hosts_empty():
    client = _FakeBreadthClient([{"data": {"diff": []}}, {"data": {"diff": []}}])
    api = SentimentAPI(client)
    with pytest.raises(ProviderError):
        api._breadth()
    assert len(client.calls) == 2
