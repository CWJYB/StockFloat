"""通达信（eltdx）A 股实时报价。

说明：
- 通过 eltdx 的 7709 增量刷新接口取 A 股与指数行情，首次建立五档基线，之后按游标取增量；
- 只覆盖 A 股/ETF 与 A 股指数，港股不支持，由组合数据源继续使用 moomoo/新浪；
- eltdx 为第三方库，连接或协议异常时统一抛 ProviderError，交给上层降级到其他数据源；
- 通达信行情本身不带证券名称，名称优先取调用方传入值，其次从本地股票列表缓存补齐。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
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
from providers.quote_provider import INDEX_DEFS, exchange_of, normalize_code
from utils.formatting import to_float
from utils.logger import get_logger
from utils.paths import stock_list_cache_path

logger = get_logger(__name__)

SOURCE = "通达信"
TDX_EXCHANGE = {"sh": "SH", "sz": "SZ", "bj": "BJ"}

# 本地指数代码（INDEX_DEFS 的 secid 后半段）到通达信代码
INDEX_TO_TDX = {
    "000001": "sh000001",
    "399001": "sz399001",
    "399006": "sz399006",
    "000300": "sh000300",
    "000688": "sh000688",
}
INDEX_NAMES = {item[0].split(".")[-1]: item[1] for item in INDEX_DEFS}


def tdx_code_of(symbol: str) -> Optional[str]:
    """本地代码 -> 通达信代码（sh600519 / sz000001）；港股返回 None。"""
    normalized = normalize_code(symbol)
    if normalized is None or len(normalized) == 5:
        return None
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(exchange_of(normalized))
    if prefix is None:
        return None
    return f"{prefix}{normalized}"


def parse_time_raw(raw: Any) -> Optional[datetime]:
    """通达信时间字段（HHMMSS 或 HHMMSSss）转成本地时间。"""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    text = str(value).zfill(6)
    try:
        hour, minute, second = int(text[0:2]), int(text[2:4]), int(text[4:6])
    except ValueError:
        return None
    if hour > 23 or minute > 59 or second > 59:
        return None
    now = datetime.now()
    stamp = now.replace(hour=hour, minute=minute, second=second, microsecond=0)
    # 隔夜数据（例如早盘读到昨天 15:00 的时间戳）归到前一天
    if stamp > now + timedelta(minutes=5):
        stamp -= timedelta(days=1)
    return stamp


def load_stock_names() -> Dict[str, str]:
    """从本地股票列表缓存加载 代码 -> 名称，缺失时返回空映射。"""
    try:
        path = stock_list_cache_path()
        if not path.exists():
            return {}
        payload = json.loads(path.read_text(encoding="utf-8"))
        items = payload.get("items") if isinstance(payload, dict) else None
        names: Dict[str, str] = {}
        for item in items or []:
            if not isinstance(item, dict):
                continue
            code = normalize_code(str(item.get("code") or ""))
            name = str(item.get("name") or "").strip()
            if code and name:
                names[code] = name
        return names
    except (OSError, ValueError, TypeError) as exc:
        logger.debug("读取股票名称缓存失败: %s", exc)
        return {}


def quote_from_record(
    record: Any, symbol: str, name: str = "", exchange: str = ""
) -> Optional[Quote]:
    last_price = to_float(getattr(record, "last_price", None))
    prev_close = to_float(getattr(record, "last_close_price", None))
    if last_price is not None and last_price <= 0:
        last_price = None
    if prev_close is not None and prev_close <= 0:
        prev_close = None
    change = change_pct = None
    if last_price is not None and prev_close:
        change = last_price - prev_close
        change_pct = change / prev_close * 100.0
    stamp = parse_time_raw(getattr(record, "update_time_raw", None))
    return Quote(
        symbol=symbol,
        name=name or symbol,
        exchange=exchange or exchange_of(symbol),
        last_price=last_price,
        pre_close=prev_close,
        open=to_float(getattr(record, "open_price", None)) or None,
        high=to_float(getattr(record, "high_price", None)) or None,
        low=to_float(getattr(record, "low_price", None)) or None,
        change=change,
        change_pct=change_pct,
        volume=to_float(getattr(record, "total_hand", None)),
        amount=to_float(getattr(record, "amount", None)),
        timestamp=stamp,
        source=SOURCE,
        data_status=DataStatus.LIVE if stamp is not None else DataStatus.UNAVAILABLE,
        amount_label="成交额",
    )


class TdxQuoteService:
    """持有单个 TdxClient，按游标做增量刷新；调用方在工作线程中使用。"""

    def __init__(self, timeout: float = 5.0) -> None:
        self.timeout = max(2.0, float(timeout))
        self._lock = threading.Lock()
        self._client: Any = None
        self._cursors: Dict[str, int] = {}
        # 以通达信代码为键，避免指数 000001 与平安银行 000001 冲突
        self._cache: Dict[str, Quote] = {}
        self._names = load_stock_names()

    def _ensure_client(self):
        if self._client is None:
            try:
                from eltdx import TdxClient
            except ImportError as exc:
                raise ProviderError(f"未安装 eltdx：{exc}") from exc
            try:
                self._client = TdxClient(pool_size=1, timeout=self.timeout)
            except Exception as exc:
                raise ProviderError(f"通达信连接失败：{exc}") from exc
        return self._client

    def _reset(self) -> None:
        client, self._client = self._client, None
        self._cursors.clear()
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _fetch_codes(
        self,
        codes: List[str],
        mapping: Dict[str, str],
        names: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Quote]:
        with self._lock:
            client = self._ensure_client()
            try:
                if not self._cursors:
                    page = client.quotes.get_depth(codes)
                else:
                    cursors = {code: self._cursors.get(code, 0) for code in codes}
                    page = client.quotes.refresh(codes, cursors=cursors)
            except Exception as exc:
                self._reset()
                raise ProviderError(f"通达信行情失败：{exc}") from exc

            for record in getattr(page, "records", []) or []:
                full_code = str(getattr(record, "full_code", ""))
                symbol = mapping.get(full_code)
                if symbol is None:
                    continue
                self._cursors[full_code] = int(
                    getattr(record, "update_time_raw", 0) or 0
                )
                name = (names or {}).get(symbol) or self._names.get(symbol, "")
                exchange = TDX_EXCHANGE.get(full_code[:2], "")
                quote = quote_from_record(record, symbol, name, exchange)
                if quote is not None:
                    self._cache[full_code] = quote

            result: Dict[str, Quote] = {}
            for code in codes:
                quote = self._cache.get(code)
                if quote is not None:
                    result[mapping[code]] = quote
            return result

    def fetch(
        self, symbols: List[str], names: Optional[Dict[str, str]] = None
    ) -> Dict[str, Quote]:
        mapping: Dict[str, str] = {}
        codes: List[str] = []
        for symbol in symbols:
            code = tdx_code_of(symbol)
            normalized = normalize_code(symbol)
            if code is None or normalized is None:
                continue
            codes.append(code)
            mapping[code] = normalized
        if not codes:
            raise ProviderError("通达信不支持该代码")
        return self._fetch_codes(codes, mapping, names)

    def fetch_indices(self) -> List[Quote]:
        codes = list(INDEX_TO_TDX.values())
        mapping = {code: symbol for symbol, code in INDEX_TO_TDX.items()}
        quotes = self._fetch_codes(codes, mapping, INDEX_NAMES)
        ordered: List[Quote] = []
        for symbol in INDEX_TO_TDX:
            quote = quotes.get(symbol)
            if quote is not None:
                ordered.append(quote)
        if not ordered:
            raise ProviderError("通达信未返回指数行情")
        return ordered

    def remember_name(self, symbol: str, name: str) -> None:
        """记录证券名称，供热达信行情补齐显示名。"""
        normalized = normalize_code(symbol)
        if normalized and name and name != normalized:
            self._names[normalized] = name

    def _code_for(self, symbol: str) -> Optional[str]:
        """普通代码或指数代码 -> 通达信代码。"""
        normalized = normalize_code(symbol)
        if normalized is None:
            return None
        if normalized in INDEX_TO_TDX:
            return INDEX_TO_TDX[normalized]
        return tdx_code_of(normalized)

    def fetch_minute(self, symbol: str, name: str = "") -> IntradaySeries:
        normalized = normalize_code(symbol)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {symbol}")
        code = self._code_for(normalized)
        if code is None:
            raise ProviderError("通达信不支持该代码")
        with self._lock:
            client = self._ensure_client()
            try:
                series = client.minutes.today(code)
            except Exception as exc:
                self._reset()
                raise ProviderError(f"通达信分时失败：{exc}") from exc

        points: List[IntradayPoint] = []
        today = datetime.now()
        for item in getattr(series, "points", []) or []:
            label = str(getattr(item, "time_label", "") or "")
            try:
                hour, minute = int(label[0:2]), int(label[3:5])
            except (ValueError, IndexError):
                continue
            stamp = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
            price = to_float(getattr(item, "price", None))
            if price is None:
                continue
            points.append(
                IntradayPoint(
                    time=stamp,
                    price=price,
                    avg_price=to_float(getattr(item, "avg_price", None)),
                    volume=to_float(getattr(item, "volume", None)),
                )
            )
        if not points:
            raise ProviderError("通达信未返回分时数据")
        if normalized in INDEX_NAMES:
            display = INDEX_NAMES[normalized]
        else:
            display = name or self._names.get(normalized, "") or normalized
        pre_close = to_float(getattr(series, "prev_close", None))
        if not pre_close:
            cached = self._cache.get(code)
            if cached is None:
                try:
                    self.fetch([normalized])
                except ProviderError:
                    cached = None
                else:
                    cached = self._cache.get(code)
            pre_close = cached.pre_close if cached is not None else None
        return IntradaySeries(
            symbol=normalized,
            name=display,
            points=points,
            pre_close=pre_close,
            is_minute_bars=True,
            source=SOURCE,
            updated_at=points[-1].time,
            data_status=DataStatus.LIVE,
        )

    def fetch_kline(
        self, symbol: str, period: str = "day", count: int = 120
    ) -> KLineSeries:
        normalized = normalize_code(symbol)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {symbol}")
        code = self._code_for(normalized)
        if code is None:
            raise ProviderError("通达信不支持该代码")
        period_key = "week" if str(period).startswith("w") else "day"
        wanted = max(1, min(800, int(count)))
        with self._lock:
            client = self._ensure_client()
            try:
                series = client.bars.get(
                    code, period=period_key, count=wanted, adjust="qfq"
                )
            except Exception as exc:
                self._reset()
                raise ProviderError(f"通达信K线失败：{exc}") from exc

        bars: List[KLineBar] = []
        for item in getattr(series, "bars", []) or []:
            stamp = getattr(item, "time", None)
            day = stamp.strftime("%Y-%m-%d") if stamp is not None else ""
            try:
                bars.append(
                    KLineBar(
                        day=day,
                        open=float(getattr(item, "open", 0.0) or 0.0),
                        high=float(getattr(item, "high", 0.0) or 0.0),
                        low=float(getattr(item, "low", 0.0) or 0.0),
                        close=float(getattr(item, "close", 0.0) or 0.0),
                        volume=to_float(getattr(item, "volume_lots", None)),
                        amount=to_float(getattr(item, "amount", None)),
                    )
                )
            except (TypeError, ValueError):
                continue
        if not bars:
            raise ProviderError("通达信未返回K线数据")
        return KLineSeries(
            symbol=normalized,
            period=period_key,
            bars=bars,
            source=SOURCE,
            adjust="qfq",
            updated_at=datetime.now(),
            data_status=DataStatus.LIVE,
        )

    def close(self) -> None:
        with self._lock:
            self._reset()
