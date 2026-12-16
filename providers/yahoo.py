"""Yahoo Finance 全球指数分钟走势（日经225 / 韩国综合）。

说明：
- 使用公开的 `v8/finance/chart` 接口，无需 Token；
- Yahoo 为境外服务，默认跟随系统代理（与本机 moomoo 一样），代理不可用时抛错由上层跳过；
- 只用于左侧指数迷你走势，报价仍由新浪提供，避免因代理波动影响主数据。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

import requests
from data.models import DataStatus, IntradayPoint, IntradaySeries
from providers.base import ProviderError
from providers.quote_provider import GLOBAL_INDEX_DEFS
from utils.logger import get_logger

logger = get_logger(__name__)

SOURCE = "Yahoo Finance"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
# 本地代码 -> Yahoo 标的
YAHOO_SYMBOLS = {"N225": "^N225", "KOSPI": "^KS11"}
GLOBAL_NAMES = {item[0]: item[1] for item in GLOBAL_INDEX_DEFS}

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def parse_chart(payload: Any, symbol: str) -> Optional[IntradaySeries]:
    """解析 v8/finance/chart：时间戳 + close 序列。"""
    chart = (payload or {}).get("chart") or {}
    results = chart.get("result")
    if not isinstance(results, list) or not results:
        return None
    result = results[0]
    if not isinstance(result, dict):
        return None
    meta = result.get("meta") or {}
    stamps = result.get("timestamp") or []
    indicators = result.get("indicators") or {}
    quotes = indicators.get("quote") or []
    closes: List[Any] = []
    if quotes and isinstance(quotes[0], dict):
        closes = quotes[0].get("close") or []
    points: List[IntradayPoint] = []
    for stamp, price in zip(stamps, closes):
        if price is None:
            continue
        try:
            moment = datetime.fromtimestamp(int(stamp))
            value = float(price)
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        if value <= 0:
            continue
        points.append(IntradayPoint(time=moment, price=value))
    if not points:
        return None
    pre_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    try:
        pre_close = float(pre_close) if pre_close else None
    except (TypeError, ValueError):
        pre_close = None
    return IntradaySeries(
        symbol=symbol,
        name=GLOBAL_NAMES.get(symbol, symbol),
        points=points,
        pre_close=pre_close,
        is_minute_bars=True,
        source=SOURCE,
        updated_at=points[-1].time,
        data_status=DataStatus.LIVE,
    )


class YahooIndexClient:
    def __init__(self, timeout: float = 10.0, use_system_proxy: bool = True) -> None:
        self.timeout = max(3.0, float(timeout))
        self._session = requests.Session()
        self._session.trust_env = bool(use_system_proxy)
        self._session.headers.update({"User-Agent": UA, "Accept": "application/json"})

    def get_intraday(self, symbol: str) -> IntradaySeries:
        yahoo_symbol = YAHOO_SYMBOLS.get(str(symbol).upper())
        if yahoo_symbol is None:
            raise ProviderError(f"Yahoo 不支持该指数: {symbol}")
        try:
            response = self._session.get(
                CHART_URL.format(symbol=yahoo_symbol),
                params={"interval": "1m", "range": "1d"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ProviderError(f"Yahoo 网络请求失败：{exc}") from exc
        if response.status_code != 200:
            raise ProviderError(f"Yahoo 请求失败 HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"Yahoo 返回格式错误：{exc}") from exc
        series = parse_chart(payload, str(symbol).upper())
        if series is None:
            raise ProviderError(f"{symbol} 分时暂无数据")
        return series

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # pragma: no cover - 防御性
            pass


def to_secid(symbol: str) -> str:
    """本地代码 -> 东财风格 secid（100.N225 / 100.KS11），仅作为缓存与信号键。"""
    return f"100.{str(symbol).upper()}"
