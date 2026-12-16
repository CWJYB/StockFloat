"""东方财富行情/分时解析与请求（纯函数解析便于单元测试）。

说明：接口为东方财富网页端公开接口，非官方授权 API，可能限流或变更。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from data.models import (
    DataStatus,
    IntradayPoint,
    IntradaySeries,
    KLineBar,
    KLineSeries,
    Quote,
)
from providers.base import ProviderError
from providers.http_client import HttpClient
from utils.formatting import to_float, to_int

SOURCE = "东方财富"

QUOTE_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
TRENDS_URL = "https://push2.eastmoney.com/api/qt/stock/trends2/get"
CLIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"
KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"

QUOTE_FIELDS = "f2,f3,f4,f5,f6,f8,f12,f13,f14,f15,f16,f17,f18,f124"
SECID_PREFIX = {"SH": "1", "SZ": "0", "BJ": "0", "HK": "116"}

# (secid, 展示名, 成交额口径说明)
INDEX_DEFS = [
    ("1.000001", "上证指数", "沪市成交额"),
    ("0.399001", "深证成指", "深市成交额"),
    ("0.399006", "创业板指", "创业板成交额"),
    ("1.000300", "沪深300", "成分股成交额"),
    ("1.000688", "科创50", "成分股成交额"),
]
INDEX_SECIDS = [item[0] for item in INDEX_DEFS]
INDEX_LABELS = {item[0]: item[2] for item in INDEX_DEFS}

# 环球指数（本地代码, 展示名, 新浪代码, 市场）；A 股行情源不覆盖，只有新浪稳定提供
GLOBAL_INDEX_DEFS = [
    ("N225", "日经225", "b_NKY", "JP"),
    ("KOSPI", "韩国综合", "b_KOSPI", "KR"),
]
# 用东财风格 secid（100.N225 / 100.KS11）作为缓存与绘图键，与 A 股指数保持一致
GLOBAL_INDEX_SECIDS = [f"100.{item[0]}" for item in GLOBAL_INDEX_DEFS]
ALL_INDEX_SECIDS = INDEX_SECIDS + GLOBAL_INDEX_SECIDS


def normalize_code(code: str) -> Optional[str]:
    """接受 600519 / sh600519 / 600519.SH / 00700 / hk00700 等形式。

    返回 A 股/ETF 的 6 位代码或港股的 5 位代码。
    """
    if code is None:
        return None
    text = str(code).strip().upper()
    text = text.replace(".SH", "").replace(".SZ", "").replace(".BJ", "").replace(".HK", "")
    if text.startswith(("SH", "SZ", "BJ", "HK")):
        text = text[2:]
    if not text.isdigit():
        return None
    if len(text) == 6:
        return text
    # 港股：5 位代码（00700、09988、80700）；不足 5 位时补零，例如 700 -> 00700
    if len(text) == 5 and text[0] in ("0", "8"):
        return text
    if len(text) < 5:
        padded = text.zfill(5)
        if padded.startswith("0"):
            return padded
    return None


def exchange_of(code: str) -> str:
    """根据代码判断交易所：SH / SZ / BJ / HK。"""
    if len(code) == 5 and code.isdigit():
        return "HK"
    if code.startswith(("600", "601", "603", "605", "688", "689", "900")):
        return "SH"
    if code.startswith(("000", "001", "002", "003", "300", "301", "200", "159")):
        return "SZ"
    if code.startswith(("4", "8", "92")):
        return "BJ"
    if code.startswith(("5", "6")):
        return "SH"
    return "SZ"


def is_hk_code(code: str) -> bool:
    normalized = normalize_code(code)
    return bool(normalized and len(normalized) == 5)


def secid_of(code: str) -> str:
    normalized = normalize_code(code)
    if normalized is None:
        raise ProviderError(f"无效股票代码: {code}")
    return f"{SECID_PREFIX.get(exchange_of(normalized), '0')}.{normalized}"


def _diff_list(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("data") or {}
    diff = data.get("diff") if isinstance(data, dict) else None
    if isinstance(diff, list):
        return [row for row in diff if isinstance(row, dict)]
    if isinstance(diff, dict):
        return [row for row in diff.values() if isinstance(row, dict)]
    return []


def parse_ulist(payload: Any, source: str = SOURCE) -> List[Quote]:
    quotes: List[Quote] = []
    for row in _diff_list(payload):
        code = str(row.get("f12") or "").strip()
        if not code:
            continue
        stamp = None
        epoch = to_int(row.get("f124"))
        if epoch:
            try:
                stamp = datetime.fromtimestamp(epoch)
            except (OSError, OverflowError, ValueError):
                stamp = None
        quote = Quote(
            symbol=code,
            name=str(row.get("f14") or code),
            exchange=exchange_of(code),
            last_price=to_float(row.get("f2")),
            pre_close=to_float(row.get("f18")),
            open=to_float(row.get("f17")),
            high=to_float(row.get("f15")),
            low=to_float(row.get("f16")),
            change=to_float(row.get("f4")),
            change_pct=to_float(row.get("f3")),
            volume=to_float(row.get("f5")),
            amount=to_float(row.get("f6")),
            turnover_rate=to_float(row.get("f8")),
            timestamp=stamp,
            source=source,
            data_status=DataStatus.LIVE,
        )
        if quote.last_price is None:
            quote.data_status = DataStatus.UNAVAILABLE
        quotes.append(quote)
    return quotes


def parse_trends(payload: Any, symbol: str, source: str = SOURCE) -> IntradaySeries:
    data = (payload or {}).get("data") or {}
    series = IntradaySeries(
        symbol=symbol,
        name=str(data.get("name") or ""),
        pre_close=to_float(data.get("preClose")) or to_float(data.get("prePrice")),
        is_minute_bars=True,
        source=source,
        updated_at=datetime.now(),
        data_status=DataStatus.LIVE,
    )
    for line in data.get("trends") or []:
        parts = str(line).split(",")
        if len(parts) < 8:
            continue
        try:
            stamp = datetime.strptime(parts[0], "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        price = to_float(parts[2])
        if price is None:
            continue
        series.points.append(
            IntradayPoint(
                time=stamp,
                price=price,
                avg_price=to_float(parts[7]),
                volume=to_float(parts[5]),
            )
        )
    if not series.points:
        series.data_status = DataStatus.UNAVAILABLE
    return series


def parse_kline(
    payload: Any, symbol: str, period: str = "day", source: str = SOURCE
) -> KLineSeries:
    """解析 push2his K 线：日期,开盘,收盘,最高,最低,成交量(手),成交额(元)。"""
    data = (payload or {}).get("data") or {}
    series = KLineSeries(
        symbol=symbol,
        period=period,
        source=source,
        adjust="前复权",
        updated_at=datetime.now(),
        data_status=DataStatus.LIVE,
    )
    for line in data.get("klines") or []:
        parts = str(line).split(",")
        if len(parts) < 6:
            continue
        try:
            bar = KLineBar(
                day=str(parts[0]).strip()[:10],
                open=float(parts[1]),
                close=float(parts[2]),
                high=float(parts[3]),
                low=float(parts[4]),
                volume=to_float(parts[5]),
                amount=to_float(parts[6]) if len(parts) > 6 else None,
            )
        except (TypeError, ValueError):
            continue
        series.bars.append(bar)
    if not series.bars:
        series.data_status = DataStatus.UNAVAILABLE
    return series


def parse_stock_list(payload: Any) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    seen = set()
    for row in _diff_list(payload):
        code = str(row.get("f12") or "").strip()
        if not code or code in seen:
            continue
        seen.add(code)
        items.append(
            {
                "code": code,
                "name": str(row.get("f14") or code),
                "exchange": exchange_of(code),
            }
        )
    return items


class QuoteAPI:
    """指数、个股报价与分时。"""

    def __init__(self, client: HttpClient) -> None:
        self.client = client

    def get_index_quotes(self) -> List[Quote]:
        payload = self.client.get_json(
            QUOTE_URL,
            params={"fltt": 2, "invt": 2, "secids": ",".join(INDEX_SECIDS), "fields": QUOTE_FIELDS},
        )
        quotes = parse_ulist(payload)
        by_symbol = {quote.symbol: quote for quote in quotes}
        ordered: List[Quote] = []
        for secid, display_name, amount_label in INDEX_DEFS:
            symbol = secid.split(".", 1)[1]
            quote = by_symbol.get(symbol)
            if quote is None:
                continue
            quote.amount_label = amount_label
            if not quote.name:
                quote.name = display_name
            ordered.append(quote)
        return ordered

    def get_stock_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        normalized: List[str] = []
        for code in codes:
            item = normalize_code(code)
            if item and item not in normalized:
                normalized.append(item)
        if not normalized:
            return {}

        result: Dict[str, Quote] = {}
        chunk_size = 50
        for start in range(0, len(normalized), chunk_size):
            chunk = normalized[start : start + chunk_size]
            payload = self.client.get_json(
                QUOTE_URL,
                params={
                    "fltt": 2,
                    "invt": 2,
                    "secids": ",".join(secid_of(code) for code in chunk),
                    "fields": QUOTE_FIELDS,
                },
            )
            for quote in parse_ulist(payload):
                result[quote.symbol] = quote
        return result

    def get_intraday(self, code: str) -> IntradaySeries:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        payload = self.client.get_json(
            TRENDS_URL,
            params={
                "secid": secid_of(normalized),
                "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                "iscr": 0,
                "ndays": 1,
            },
        )
        series = parse_trends(payload, normalized)
        if series.data_status == DataStatus.UNAVAILABLE:
            raise ProviderError(f"{normalized} 分时数据暂不可用")
        series.updated_at = datetime.now()
        return series

    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        result: Dict[str, IntradaySeries] = {}
        for secid in secids:
            payload = self.client.get_json(
                TRENDS_URL,
                params={
                    "secid": secid,
                    "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
                    "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
                    "iscr": 0,
                    "ndays": 1,
                },
            )
            symbol = secid.split(".", 1)[1]
            result[secid] = parse_trends(payload, symbol)
        return result

    def get_kline(self, code: str, period: str = "day", count: int = 120) -> KLineSeries:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        klt = {"day": 101, "week": 102}.get(period, 101)
        payload = self.client.get_json(
            KLINE_URL,
            params={
                "secid": secid_of(normalized),
                "fields1": "f1,f2,f3,f4,f5,f6",
                "fields2": "f51,f52,f53,f54,f55,f56,f57",
                "klt": klt,
                "fqt": 1,
                "end": "20500101",
                "lmt": max(20, min(int(count), 600)),
            },
        )
        series = parse_kline(payload, normalized, period)
        if series.data_status == DataStatus.UNAVAILABLE:
            raise ProviderError(f"{normalized} 日/周 K 线暂不可用")
        return series

    def get_stock_list(self) -> List[Dict[str, str]]:
        # A 股/科创板/北交所 + 沪深 ETF；ETF 板块参数无效时退回纯 A 股列表
        base_fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
        etf_fs = f"{base_fs},b:MK0021,b:MK0022,b:MK0023,b:MK0024"
        items: List[Dict[str, str]] = []
        for fs in (etf_fs, base_fs):
            try:
                payload = self.client.get_json(
                    CLIST_URL,
                    params={
                        "pn": 1,
                        "pz": 9000,
                        "po": 0,
                        "np": 1,
                        "fltt": 2,
                        "invt": 2,
                        "fid": "f12",
                        "fs": fs,
                        "fields": "f12,f13,f14",
                    },
                )
            except ProviderError:
                continue
            items = parse_stock_list(payload)
            if items:
                break
        if not items:
            raise ProviderError("股票列表为空")
        items.sort(key=lambda item: item["code"])
        return items
