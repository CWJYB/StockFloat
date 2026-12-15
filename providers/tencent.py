"""腾讯公开行情接口实现：备用主数据源，覆盖报价、分时、股票搜索。

注意：本接口为网页端公开接口，非官方授权 API，可能限流或变更；
资金流（主力/超大单等）腾讯公开接口未提供，统一显示“暂无可用数据”。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from data.models import (
    DailyFlow,
    DataStatus,
    IntradayPoint,
    IntradaySeries,
    KLineBar,
    KLineSeries,
    MarketFlowSnapshot,
    MoneyFlow,
    ProviderStatus,
    Quote,
)
from providers.base import MarketDataProvider, ProviderError
from providers.http_client import HttpClient
from providers.quote_provider import INDEX_DEFS, exchange_of, normalize_code
from utils.logger import get_logger

logger = get_logger(__name__)
SOURCE = "腾讯行情"

QT_QUOTE_URL = "https://qt.gtimg.cn/q="
QT_MINUTE_URL = "https://web.ifzq.gtimg.cn/appstock/app/minute/query"
QT_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
QT_SEARCH_URL = "https://smartbox.gtimg.cn/s3/"

# 腾讯 smartbox 搜索保留 A 股、科创板、ETF 与港股
SEARCH_TYPES = {"GP-A", "GP-A-KCB", "ETF", "GP"}


def tencent_symbol(code: str) -> str:
    """600519 -> sh600519；00700 -> hk00700。"""
    normalized = normalize_code(code)
    if normalized is None:
        raise ProviderError(f"无效股票代码: {code}")
    exchange = exchange_of(normalized)
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj", "HK": "hk"}.get(exchange, "sz")
    return f"{prefix}{normalized}"


def _float(text: Any) -> Optional[float]:
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    value = str(text).strip()
    if value in ("", "-", "--", "None"):
        return None
    try:
        return float(value)
    except ValueError:
        return None


def parse_qt_quotes(raw_text: str) -> List[Quote]:
    """解析 qt.gtimg.cn 报价响应（GBK 文本）。"""
    quotes: List[Quote] = []
    for line in (raw_text or "").split(";"):
        line = line.strip()
        if not line or "=" not in line:
            continue
        _, _, payload = line.partition("=")
        parts = payload.strip().strip('"').split("~")
        if len(parts) < 40:
            continue
        code = str(parts[2] or "").strip()
        if not code:
            continue
        last_price = _float(parts[3])
        is_hk = len(code) == 5 and code.isdigit()
        stamp_text = str(parts[30] or "").strip()
        timestamp = None
        if len(stamp_text) == 14 and stamp_text.isdigit():
            try:
                timestamp = datetime.strptime(stamp_text, "%Y%m%d%H%M%S")
            except ValueError:
                timestamp = None
        elif " " in stamp_text:
            try:
                timestamp = datetime.strptime(stamp_text, "%Y/%m/%d %H:%M:%S")
            except ValueError:
                timestamp = None
        # 腾讯第 37 字段为成交额：A 股单位为万元，港股为元
        amount_raw = _float(parts[37])
        quote = Quote(
            symbol=code,
            name=str(parts[1] or code),
            exchange=exchange_of(code),
            last_price=last_price,
            pre_close=_float(parts[4]),
            open=_float(parts[5]),
            high=_float(parts[33]),
            low=_float(parts[34]),
            change=_float(parts[31]),
            change_pct=_float(parts[32]),
            volume=_float(parts[6]),
            amount=(
                amount_raw
                if is_hk
                else (amount_raw * 10000.0 if amount_raw is not None else None)
            ),
            turnover_rate=_float(parts[38]),
            timestamp=timestamp,
            source=SOURCE,
            data_status=DataStatus.LIVE if last_price is not None else DataStatus.UNAVAILABLE,
        )
        quotes.append(quote)
    return quotes


def _decode_unicode(text: str) -> str:
    """解码 smartbox 返回的 \\uXXXX 转义。"""
    if "\\u" not in text:
        return text
    try:
        return json.loads(f'"{text}"')
    except ValueError:
        return text


def parse_qt_search(raw_text: str) -> List[Dict[str, str]]:
    """解析 smartbox.gtimg.cn 搜索响应，保留 A 股、ETF 与港股。"""
    items: List[Dict[str, str]] = []
    text = (raw_text or "").strip()
    if "=" not in text:
        return items
    _, _, payload = text.partition("=")
    payload = payload.strip().strip('"').strip(";").strip('"')
    if not payload or payload == "N":
        return items
    seen = set()
    for segment in payload.split("^"):
        parts = segment.split("~")
        if len(parts) < 5:
            continue
        market = parts[0].strip().lower()
        code = parts[1].strip()
        name = _decode_unicode(parts[2].strip())
        kind = parts[4].strip().upper()
        if market not in ("sh", "sz", "bj", "hk") or kind not in SEARCH_TYPES:
            continue
        if not code or not name or code in seen:
            continue
        seen.add(code)
        items.append(
            {
                "code": code,
                "name": name,
                "exchange": "HK" if market == "hk" else market.upper(),
            }
        )
    return items


def parse_qt_minute(payload: Any, symbol: str) -> IntradaySeries:
    """解析 web.ifzq.gtimg.cn/minute 分钟数据。

    返回的每行格式：HHMM 最新价 累计成交量(手) 累计成交额(元)。
    """
    series = IntradaySeries(
        symbol=symbol,
        name="",
        pre_close=None,
        is_minute_bars=True,
        source=SOURCE,
        updated_at=datetime.now(),
        data_status=DataStatus.LIVE,
    )
    data = (payload or {}).get("data") or {}
    block = None
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(value.get("data"), dict):
            block = value
            break
    if block is None:
        series.data_status = DataStatus.UNAVAILABLE
        return series

    rows = (block.get("data") or {}).get("data") or []
    date_text = str((block.get("data") or {}).get("date") or "")
    trade_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if len(date_text) == 8:
        try:
            trade_day = datetime.strptime(date_text, "%Y%m%d")
        except ValueError:
            pass

    qt = block.get("qt") or {}
    for qt_key, qt_values in qt.items():
        if not isinstance(qt_values, list) or len(qt_values) < 5:
            continue
        series.name = str(qt_values[1] or "")
        series.pre_close = _float(qt_values[4])
        break

    for row in rows:
        parts = str(row).split(" ")
        if len(parts) < 4:
            continue
        time_text = parts[0].strip()
        price = _float(parts[1])
        if price is None or len(time_text) != 4 or not time_text.isdigit():
            continue
        volume = _float(parts[2])
        amount = _float(parts[3])
        avg_price = None
        if volume and amount and volume > 0:
            # 累计成交额(元) / 累计成交量(手 * 100)
            avg_price = round(amount / (volume * 100.0), 3)
        series.points.append(
            IntradayPoint(
                time=trade_day.replace(hour=int(time_text[:2]), minute=int(time_text[2:])),
                price=price,
                avg_price=avg_price,
                volume=volume,
            )
        )
    if not series.points:
        series.data_status = DataStatus.UNAVAILABLE
    return series


def parse_tencent_kline(
    payload: Any, symbol: str, period: str = "day", source: str = SOURCE
) -> KLineSeries:
    """解析 fqkline：每行 [日期, 开, 收, 高, 低, 成交量(手), ...]。"""
    series = KLineSeries(
        symbol=symbol,
        period=period,
        source=source,
        adjust="前复权",
        updated_at=datetime.now(),
        data_status=DataStatus.LIVE,
    )
    data = (payload or {}).get("data") or {}
    block: Optional[Dict[str, Any]] = None
    for value in data.values():
        if isinstance(value, dict):
            block = value
            break
    if block is None:
        series.data_status = DataStatus.UNAVAILABLE
        return series

    rows: Optional[List[Any]] = None
    for key in (f"qfq{period}", period):
        candidate = block.get(key)
        if isinstance(candidate, list) and candidate:
            rows = candidate
            if key == period:
                series.adjust = "不复权"
            break
    if not rows:
        series.data_status = DataStatus.UNAVAILABLE
        return series

    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            continue
        try:
            bar = KLineBar(
                day=str(row[0]).strip()[:10],
                open=float(row[1]),
                close=float(row[2]),
                high=float(row[3]),
                low=float(row[4]),
                volume=_float(row[5]),
            )
        except (TypeError, ValueError):
            continue
        series.bars.append(bar)
    if not series.bars:
        series.data_status = DataStatus.UNAVAILABLE
    return series


NOTES = (
    "数据来源：腾讯网页公开行情接口（非官方授权 API，可能限流或调整）；"
    "无需 Token；行情为交易所授权转发数据；分时支持分钟级别；"
    "资金流（主力/超大单等）腾讯公开接口未提供，统一显示“暂无可用数据”；"
    "异常时自动降级为缓存数据并明确标注。"
)


class TencentProvider(MarketDataProvider):
    name = "tencent"
    display_name = "腾讯公开行情接口"

    def __init__(self, settings: Dict[str, Any]) -> None:
        provider_cfg = (settings or {}).get("provider") or {}
        refresh_cfg = (settings or {}).get("refresh") or {}
        timeout = float(refresh_cfg.get("request_timeout_ms", 8000)) / 1000.0
        retries = int(refresh_cfg.get("max_retries", 2))
        self.client = HttpClient(
            timeout=timeout,
            retries=retries,
            use_system_proxy=bool(provider_cfg.get("use_system_proxy", False)),
        )
        self._search_cache: Dict[str, List[Dict[str, str]]] = {}

    # ---------------------------------------------------------------- 指数行情
    def get_index_quotes(self) -> List[Quote]:
        symbols = [
            "sh000001",
            "sz399001",
            "sz399006",
            "sh000300",
            "sh000688",
        ]
        text = self.client.get_text(QT_QUOTE_URL + ",".join(symbols))
        by_symbol = {quote.symbol: quote for quote in parse_qt_quotes(text)}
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

    # ---------------------------------------------------------------- 个股行情
    def get_stock_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        symbols = [tencent_symbol(code) for code in codes if normalize_code(code)]
        if not symbols:
            return {}
        result: Dict[str, Quote] = {}
        chunk_size = 50
        for start in range(0, len(symbols), chunk_size):
            chunk = symbols[start : start + chunk_size]
            text = self.client.get_text(QT_QUOTE_URL + ",".join(chunk))
            for quote in parse_qt_quotes(text):
                result[quote.symbol] = quote
        return result

    # ---------------------------------------------------------------- 分时
    def get_intraday(self, code: str) -> IntradaySeries:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        payload = self.client.get_json(
            QT_MINUTE_URL, params={"code": tencent_symbol(normalized)}
        )
        series = parse_qt_minute(payload, normalized)
        if series.data_status == DataStatus.UNAVAILABLE:
            raise ProviderError(f"{normalized} 分时数据暂不可用")
        return series

    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        result: Dict[str, IntradaySeries] = {}
        for secid in secids:
            symbol = secid.split(".", 1)[1]
            try:
                result[secid] = self.get_intraday(symbol)
            except ProviderError:
                continue
        return result

    # ---------------------------------------------------------------- 日/周 K 线
    def get_kline(self, code: str, period: str = "day", count: int = 120) -> KLineSeries:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        key = "week" if str(period).lower().startswith("w") else "day"
        limit = max(20, min(int(count), 600))
        payload = self.client.get_json(
            QT_KLINE_URL,
            params={"param": f"{tencent_symbol(normalized)},{key},,,{limit},qfq"},
        )
        series = parse_tencent_kline(payload, normalized, key)
        if series.data_status == DataStatus.UNAVAILABLE:
            raise ProviderError(f"{normalized} 日/周 K 线暂不可用")
        return series

    # ---------------------------------------------------------------- 资金流
    def get_stock_money_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        flow = MoneyFlow(
            symbol=code,
            name="",
            stat_date=None,
            timestamp=datetime.now(),
            source=SOURCE,
            data_status=DataStatus.UNAVAILABLE,
        )
        return flow, []

    def get_market_money_flow(self) -> MarketFlowSnapshot:
        return MarketFlowSnapshot(
            timestamp=datetime.now(),
            source=SOURCE,
            data_status=DataStatus.UNAVAILABLE,
            note="腾讯公开接口未提供大盘资金流统计。",
        )

    # ---------------------------------------------------------------- 搜索
    def search_stocks(self, keyword: str) -> List[Dict[str, str]]:
        text = (keyword or "").strip()
        if not text:
            return []
        cached = self._search_cache.get(text)
        if cached is not None:
            return cached
        raw = self.client.get_text(QT_SEARCH_URL, params={"q": text, "t": "all"})
        items = parse_qt_search(raw)
        self._search_cache[text] = items
        return items

    # ---------------------------------------------------------------- 状态
    def get_provider_status(self) -> ProviderStatus:
        checked = datetime.now()
        start = datetime.now()
        ok = False
        message = ""
        latency = None
        try:
            text = self.client.get_text(QT_QUOTE_URL + "sh000001")
            quotes = parse_qt_quotes(text)
            if quotes and quotes[0].last_price is not None:
                ok = True
                message = "连接正常，可获取 A 股实时行情与分时数据"
                latency = int((datetime.now() - start).total_seconds() * 1000)
            else:
                raise ProviderError("接口返回无效行情")
        except ProviderError as exc:
            message = str(exc)
        except Exception as exc:  # pragma: no cover - 防御性
            message = f"未知错误：{exc}"
        return ProviderStatus(
            provider=self.name,
            display_name=self.display_name,
            ok=ok,
            checked_at=checked,
            latency_ms=latency,
            message=message,
            capabilities={
                "index_quotes": ok,
                "stock_quotes": ok,
                "intraday": ok,
                "kline": ok,
                "stock_money_flow": False,
                "market_money_flow": False,
                "search": ok,
                "realtime": ok,
            },
            notes=NOTES,
        )

    def close(self) -> None:
        self.client.close()
