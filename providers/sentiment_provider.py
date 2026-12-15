"""市场情绪数据：沪深涨跌家数（东方财富 ulist）与涨停/跌停家数（东方财富涨停池）。

说明：
- 均为网页端公开接口，非官方授权 API，可能限流或调整；
- 涨跌家数按交易所市场统计（沪市 + 深市），不含北交所；
- 涨停池 / 跌停池返回的家数（tc）为东方财富统计口径；
- 解析函数为纯函数，便于单元测试。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Optional, Tuple

from data.models import MarketSentiment
from providers.base import ProviderError
from providers.http_client import HttpClient
from utils.logger import get_logger

logger = get_logger(__name__)

SOURCE = "东方财富"

BREADTH_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
BREADTH_FALLBACK_URL = "https://82.push2.eastmoney.com/api/qt/ulist.np/get"
# 东方财富公开接口的通用 ut 参数；缺失时部分节点会以断开连接的方式拒绝请求
BREADTH_UT = "bd1d9ddb04089700cf9c27f6f7426281"
ZT_POOL_URL = "https://push2ex.eastmoney.com/getTopicZTPool"
DT_POOL_URL = "https://push2ex.eastmoney.com/getTopicDTPool"
POOL_TOKEN = "7eea3edcaed734bea9cbfc24409ed989"
REFERER = "https://quote.eastmoney.com/center/gridlist.html"

BREADTH_SECIDS = "1.000001,0.399001"
BREADTH_FIELDS = "f12,f14,f104,f105,f106"


def parse_breadth(payload: Any) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """解析 ulist 涨跌家数；返回 (上涨, 下跌, 平盘)，无有效数据时全为 None。"""
    rows = ((payload or {}).get("data") or {}).get("diff") or []
    up = down = flat = 0
    seen = False
    for row in rows:
        if not isinstance(row, dict):
            continue
        up_count = row.get("f104")
        down_count = row.get("f105")
        if up_count is None and down_count is None:
            continue
        seen = True
        up += int(up_count or 0)
        down += int(down_count or 0)
        flat += int(row.get("f106") or 0)
    if not seen:
        return None, None, None
    return up, down, flat


def parse_pool_count(payload: Any) -> Optional[int]:
    """解析涨停池/跌停池返回的家数；非交易日或空响应返回 None。"""
    data = (payload or {}).get("data")
    if not isinstance(data, dict):
        return None
    count = data.get("tc")
    if count is None:
        return None
    try:
        return int(count)
    except (TypeError, ValueError):
        return None


class SentimentAPI:
    def __init__(self, client: HttpClient) -> None:
        self.client = client

    def _pool(self, url: str, day: str, sort: str) -> Optional[int]:
        payload = self.client.get_json(
            url,
            params={
                "ut": POOL_TOKEN,
                "dpt": "wz.ztzt",
                "Pageindex": "0",
                "pagesize": "10",
                "sort": sort,
                "date": day,
            },
            referer=REFERER,
        )
        return parse_pool_count(payload)

    def _breadth(self) -> Tuple[Optional[int], Optional[int], Optional[int]]:
        """涨跌家数：主域名失败时换备用节点再试一次，单次请求不叠加内部重试。"""
        params = {
            "fltt": "2",
            "secids": BREADTH_SECIDS,
            "fields": BREADTH_FIELDS,
            "ut": BREADTH_UT,
        }
        last_error: Optional[ProviderError] = None
        for url in (BREADTH_URL, BREADTH_FALLBACK_URL):
            try:
                payload = self.client.get_json(
                    url, params=params, referer=REFERER, retries=0
                )
            except ProviderError as exc:
                last_error = exc
                continue
            up, down, flat = parse_breadth(payload)
            if up is not None:
                return up, down, flat
            last_error = ProviderError("涨跌家数字段为空")
        if last_error is not None:
            raise last_error
        return None, None, None

    def get_market_sentiment(self) -> MarketSentiment:
        now = datetime.now()
        day = now.strftime("%Y%m%d")
        errors: list[str] = []
        up = down = flat = None
        limit_up = limit_down = None
        missing: list[str] = []

        try:
            up, down, flat = self._breadth()
            if up is None:
                missing.append("涨跌家数")
        except ProviderError as exc:
            errors.append(f"涨跌家数：{exc}")
            missing.append("涨跌家数")

        try:
            limit_up = self._pool(ZT_POOL_URL, day, "fbt:asc")
        except ProviderError as exc:
            errors.append(f"涨停家数：{exc}")
            missing.append("涨停家数")
        try:
            limit_down = self._pool(DT_POOL_URL, day, "fund:asc")
        except ProviderError as exc:
            errors.append(f"跌停家数：{exc}")
            missing.append("跌停家数")

        if up is None and limit_up is None and limit_down is None:
            raise ProviderError("；".join(errors) or "市场情绪接口未返回数据")

        note = "东方财富公开接口：涨跌家数为沪市 + 深市合计，涨停/跌停为东方财富涨停池口径。"
        if missing:
            note += " 暂缺：" + "、".join(missing) + "。"
        return MarketSentiment(
            up=up,
            down=down,
            flat=flat,
            limit_up=limit_up,
            limit_down=limit_down,
            timestamp=now,
            breadth_at=now if up is not None else None,
            source=SOURCE,
            note=note,
        )
