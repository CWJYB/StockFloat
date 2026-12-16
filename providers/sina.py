"""新浪财经公开行情接口：第三备用源，覆盖指数/个股报价、分时与 A 股/ETF 资金流。

说明：
- 接口为新浪财经网页端公开接口，非官方授权 API，可能限流或调整；
- 报价接口返回 GBK 文本，必须带 Referer 才可访问；
- 分时接口返回分钟价格与均价，腾讯备用源分时不可用时由本源接管；
- 资金流接口提供 A 股/ETF 超大/大/中/小单净流入与近 5 日主力，港股与大盘资金流不可用。
"""
from __future__ import annotations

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
    MarketSentiment,
    MoneyFlow,
    ProviderStatus,
    Quote,
)
from providers.base import MarketDataProvider, ProviderError
from providers.http_client import HttpClient
from providers.quote_provider import (
    GLOBAL_INDEX_DEFS,
    INDEX_DEFS,
    exchange_of,
    normalize_code,
)
from utils.formatting import to_float
from utils.logger import get_logger

logger = get_logger(__name__)

SOURCE = "新浪财经"

SINA_QUOTE_URL = "https://hq.sinajs.cn/list="
SINA_MINUTE_URL = "https://quotes.sina.cn/cn/api/openapi.php/CN_MinlineService.getMinlineData"
SINA_KLINE_URL = (
    "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "CN_MarketData.getKLineData"
)
SINA_FLOW_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "MoneyFlow.ssl_qsfx_lscjfb"
)
SINA_MARKET_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData"
)
SINA_REFERER = "https://finance.sina.com.cn"

# 指数 secid 前缀：1 -> 沪市，0 -> 深市
SECID_PREFIX = {"1": "sh", "0": "sz"}


def sina_symbol(code: str) -> str:
    """600519 -> sh600519；00700 -> rt_hk00700。"""
    normalized = normalize_code(code)
    if normalized is None:
        raise ProviderError(f"无效股票代码: {code}")
    exchange = exchange_of(normalized)
    if exchange == "HK":
        return f"rt_hk{normalized}"
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(exchange, "sz")
    return f"{prefix}{normalized}"


def index_symbol(secid: str) -> str:
    """1.000001 -> sh000001，0.399001 -> sz399001。"""
    market, _, code = str(secid or "").partition(".")
    prefix = SECID_PREFIX.get(market, "sh")
    return f"{prefix}{code}"


def _stamp(date_text: str, time_text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(
            f"{date_text.strip().replace('/', '-')} {time_text.strip()}",
            "%Y-%m-%d %H:%M:%S",
        )
    except (TypeError, ValueError):
        return None


def parse_sina_quotes(raw_text: str) -> List[Quote]:
    """解析 hq.sinajs.cn 报价响应。

    字段：0 名称、1 今开、2 昨收、3 当前、4 最高、5 最低、8 成交量(股)、
    9 成交额(元)、30 日期、31 时间。
    港股字段：0 英文名、1 名称、2 今开、3 昨收、4 最高、5 最低、6 当前、
    7 涨跌、8 涨跌幅、11 成交额(港元)、12 成交量(股)、17 日期、18 时间。
    """
    quotes: List[Quote] = []
    for line in (raw_text or "").split(";"):
        text = line.strip()
        if "hq_str_" not in text or "=" not in text:
            continue
        key_part, _, payload = text.partition("=")
        key = key_part.split("hq_str_")[-1].strip()
        if len(key) < 8:
            continue
        parts = payload.strip().strip('"').split(",")

        if key.lower().startswith("rt_hk"):
            code = key[5:].strip()
            if len(parts) < 19 or not code:
                continue
            last_price = to_float(parts[6])
            if last_price is not None and last_price <= 0:
                last_price = None
            pre_close = to_float(parts[3])
            change = to_float(parts[7])
            change_pct = to_float(parts[8])
            if change is None and last_price is not None and pre_close:
                change = round(last_price - pre_close, 4)
            if change_pct is None and change is not None and pre_close:
                change_pct = round(change / pre_close * 100.0, 2)
            quotes.append(
                Quote(
                    symbol=code,
                    name=str(parts[1] or parts[0] or code).strip(),
                    exchange="HK",
                    last_price=last_price,
                    pre_close=pre_close,
                    open=to_float(parts[2]),
                    high=to_float(parts[4]),
                    low=to_float(parts[5]),
                    change=change,
                    change_pct=change_pct,
                    volume=to_float(parts[12]),
                    amount=to_float(parts[11]),
                    turnover_rate=None,
                    timestamp=_stamp(parts[17], parts[18]),
                    source=SOURCE,
                    data_status=(
                        DataStatus.LIVE if last_price is not None else DataStatus.UNAVAILABLE
                    ),
                )
            )
            continue

        if len(parts) < 32:
            continue
        code = key[2:]
        prefix = key[:2].lower()
        exchange = {"sh": "SH", "sz": "SZ", "bj": "BJ"}.get(prefix) or exchange_of(code)
        last_price = to_float(parts[3])
        if last_price is not None and last_price <= 0:
            last_price = None
        pre_close = to_float(parts[2])
        change = None
        change_pct = None
        if last_price is not None and pre_close:
            change = round(last_price - pre_close, 4)
            change_pct = round(change / pre_close * 100.0, 2)
        quotes.append(
            Quote(
                symbol=code,
                name=str(parts[0] or code).strip(),
                exchange=exchange,
                last_price=last_price,
                pre_close=pre_close,
                open=to_float(parts[1]),
                high=to_float(parts[4]),
                low=to_float(parts[5]),
                change=change,
                change_pct=change_pct,
                volume=to_float(parts[8]),
                amount=to_float(parts[9]),
                turnover_rate=None,
                timestamp=_stamp(parts[30], parts[31]),
                source=SOURCE,
                data_status=DataStatus.LIVE if last_price is not None else DataStatus.UNAVAILABLE,
            )
        )
    return quotes


# 环球指数：新浪代码 -> (本地代码, 展示名, 市场) 见 quote_provider.GLOBAL_INDEX_DEFS


def parse_global_indices(raw_text: str) -> List[Quote]:
    """解析新浪环球指数（b_NKY / b_KOSPI）。

    字段：名称,点位,涨跌额,涨跌幅,12小时时间,当地时间,日期,北京时间,参考价,昨收,今开,最低,状态。
    昨收用“点位 - 涨跌额”换算，避免字段含义随品种变化。
    """
    quotes: List[Quote] = []
    by_code = {item[2]: item for item in GLOBAL_INDEX_DEFS}
    for line in str(raw_text or "").splitlines():
        if "hq_str_" not in line or "=" not in line:
            continue
        name_part, payload = line.split("=", 1)
        code = name_part.split("hq_str_")[-1].strip()
        definition = by_code.get(code)
        if definition is None:
            continue
        text = payload.strip().strip(';').strip('"')
        parts = text.split(",")
        if len(parts) < 8:
            continue
        last_price = to_float(parts[1])
        change = to_float(parts[2])
        change_pct = to_float(parts[3])
        if last_price is None or last_price <= 0:
            continue
        pre_close = None
        if change is not None:
            pre_close = last_price - change
        stamp = None
        try:
            stamp = datetime.strptime(
                f"{parts[6].strip()} {parts[7].strip()}", "%Y-%m-%d %H:%M:%S"
            )
        except (ValueError, IndexError):
            stamp = None
        symbol, display_name, _, exchange = definition
        quotes.append(
            Quote(
                symbol=symbol,
                # 左栏宽度有限，使用短名称（日经225 / 韩国综合），完整名称放 tooltip
                name=display_name,
                exchange=exchange,
                last_price=last_price,
                pre_close=pre_close,
                open=to_float(parts[10]) if len(parts) > 10 else None,
                high=None,
                low=to_float(parts[11]) if len(parts) > 11 else None,
                change=change,
                change_pct=change_pct,
                volume=None,
                amount=None,
                timestamp=stamp,
                source=SOURCE,
                data_status=DataStatus.LIVE,
                amount_label="",
            )
        )
    return quotes


def parse_sina_minute(payload: Any, symbol: str) -> IntradaySeries:
    """解析 CN_MinlineService.getMinlineData 分钟数据。"""
    series = IntradaySeries(
        symbol=symbol,
        name="",
        pre_close=None,
        is_minute_bars=True,
        source=SOURCE,
        updated_at=datetime.now(),
        data_status=DataStatus.LIVE,
    )
    rows = ((payload or {}).get("result") or {}).get("data") or []
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    for row in rows:
        if not isinstance(row, dict):
            continue
        moment = str(row.get("m") or "")
        pieces = moment.split(":")
        if len(pieces) < 2 or not (pieces[0].isdigit() and pieces[1].isdigit()):
            continue
        hour_text, minute_text = pieces[0], pieces[1]
        price = to_float(row.get("p"))
        if price is None:
            continue
        series.points.append(
            IntradayPoint(
                time=today.replace(hour=int(hour_text), minute=int(minute_text)),
                price=price,
                avg_price=to_float(row.get("avg_p")),
                volume=to_float(row.get("v")),
            )
        )
    if not series.points:
        series.data_status = DataStatus.UNAVAILABLE
    return series


def parse_sina_kline(
    payload: Any, symbol: str, period: str = "day", source: str = SOURCE
) -> KLineSeries:
    """解析 CN_MarketData.getKLineData：[{day, open, high, low, close, volume}]。

    新浪该接口返回不复权数据，成交量单位为股。
    """
    series = KLineSeries(
        symbol=symbol,
        period=period,
        source=source,
        adjust="不复权",
        updated_at=datetime.now(),
        data_status=DataStatus.LIVE,
    )
    rows = payload if isinstance(payload, list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            bar = KLineBar(
                day=str(row.get("day") or "").strip()[:10],
                open=float(row.get("open")),
                high=float(row.get("high")),
                low=float(row.get("low")),
                close=float(row.get("close")),
                volume=to_float(row.get("volume")),
            )
        except (TypeError, ValueError):
            continue
        if not bar.day:
            continue
        series.bars.append(bar)
    if not series.bars:
        series.data_status = DataStatus.UNAVAILABLE
    return series


def parse_sina_money_flow(payload: Any, symbol: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
    """解析 MoneyFlow.ssl_qsfx_lscjfb 资金流向历史。

    字段：r0/r1/r2/r3 为超大/大/中/小单流入，r0_net... 为对应净流入（元），
    netamount 为四类合计净流入，ratioamount 为净流入占比（小数）。
    主力净流入按东方财富口径取“超大单 + 大单”。
    """
    rows = payload if isinstance(payload, list) else []
    daily: List[DailyFlow] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("opendate") or "").strip()[:10]
        if not day:
            continue
        super_net = to_float(row.get("r0_net"))
        large_net = to_float(row.get("r1_net"))
        main = (
            super_net + large_net
            if super_net is not None and large_net is not None
            else None
        )
        ratio = to_float(row.get("ratioamount"))
        daily.append(
            DailyFlow(
                day=day,
                main_net_inflow=main,
                super_large_net_inflow=super_net,
                large_net_inflow=large_net,
                medium_net_inflow=to_float(row.get("r2_net")),
                small_net_inflow=to_float(row.get("r3_net")),
                net_inflow_ratio=ratio * 100 if ratio is not None else None,
            )
        )
    if not daily:
        raise ProviderError(f"{symbol} 新浪资金流为空")
    daily.sort(key=lambda item: item.day)
    latest = daily[-1]
    recent = [item.main_net_inflow for item in daily[-5:]]
    five_day = (
        sum(recent)
        if len(recent) == 5 and all(value is not None for value in recent)
        else None
    )
    try:
        stamp = datetime.strptime(latest.day, "%Y-%m-%d")
    except ValueError:
        stamp = datetime.now()
    stamp = (
        datetime.now()
        if stamp.date() == datetime.now().date()
        else stamp.replace(hour=15, minute=0, second=0)
    )
    flow = MoneyFlow(
        symbol=symbol,
        main_net_inflow=latest.main_net_inflow,
        super_large_net_inflow=latest.super_large_net_inflow,
        large_net_inflow=latest.large_net_inflow,
        medium_net_inflow=latest.medium_net_inflow,
        small_net_inflow=latest.small_net_inflow,
        net_inflow_ratio=latest.net_inflow_ratio,
        stat_date=latest.day,
        timestamp=stamp,
        source=SOURCE,
        data_status=DataStatus.LIVE,
        daily=daily,
        five_day_main=five_day,
    )
    return flow, daily


def _limit_threshold(code: str, name: str) -> float:
    """按板块推断涨跌停幅度：ST 5%、创业板/科创板 20%、北交所 30%、其余 10%。"""
    text = f"{code}{name}".upper()
    if "ST" in text:
        return 4.8
    if code.startswith(("30", "68")):
        return 19.5
    if code.startswith(("8", "92")):
        return 29.5
    return 9.8


def parse_sina_limit_counts(rows: Any) -> Tuple[int, int]:
    """从涨幅榜/跌幅榜列表中统计涨停、跌停家数（近似口径）。"""
    limit_up = 0
    limit_down = 0
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or row.get("symbol") or "").strip()
        name = str(row.get("name") or "").strip()
        code = code[2:] if code[:2].lower() in ("sh", "sz", "bj") else code
        if not code:
            continue
        pct = to_float(row.get("changepercent"))
        if pct is None:
            continue
        threshold = _limit_threshold(code, name)
        if pct >= threshold:
            limit_up += 1
        elif pct <= -threshold:
            limit_down += 1
    return limit_up, limit_down


NOTES = (
    "数据来源：新浪财经网页公开行情接口（非官方授权 API，可能限流或调整）；"
    "无需 Token；提供指数/个股报价、分钟分时、日/周 K 线（不复权）"
    "与 A 股/ETF 个股资金流（超大/大/中/小单）；不提供大盘资金流与港股资金流。"
)


class SinaProvider(MarketDataProvider):
    name = "sina"
    display_name = "新浪财经公开行情接口"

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

    # ---------------------------------------------------------------- 行情
    def _fetch(self, symbols: List[str]) -> List[Quote]:
        if not symbols:
            return []
        text = self.client.get_text(
            SINA_QUOTE_URL + ",".join(symbols), referer=SINA_REFERER, encoding="gbk"
        )
        return parse_sina_quotes(text)

    def get_index_quotes(self) -> List[Quote]:
        symbols = [index_symbol(item[0]) for item in INDEX_DEFS]
        by_symbol = {quote.symbol: quote for quote in self._fetch(symbols)}
        ordered: List[Quote] = []
        for secid, display_name, amount_label in INDEX_DEFS:
            quote = by_symbol.get(secid.split(".", 1)[1])
            if quote is None:
                continue
            quote.amount_label = amount_label
            if not quote.name:
                quote.name = display_name
            ordered.append(quote)
        if not ordered:
            raise ProviderError("新浪指数行情为空")
        return ordered

    def get_global_indices(self) -> List[Quote]:
        """环球指数：日经225 与韩国综合（新浪 b_NKY / b_KOSPI）。"""
        codes = [item[2] for item in GLOBAL_INDEX_DEFS]
        text = self.client.get_text(
            SINA_QUOTE_URL + ",".join(codes), referer=SINA_REFERER, encoding="gbk"
        )
        by_symbol = {quote.symbol: quote for quote in parse_global_indices(text)}
        ordered: List[Quote] = []
        for symbol, display_name, _, _ in GLOBAL_INDEX_DEFS:
            quote = by_symbol.get(symbol)
            if quote is None:
                continue
            if not quote.name:
                quote.name = display_name
            ordered.append(quote)
        if not ordered:
            raise ProviderError("新浪环球指数为空")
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
            for quote in self._fetch([sina_symbol(code) for code in chunk]):
                result[quote.symbol] = quote
        valid = [quote for quote in result.values() if quote.last_price is not None]
        if not valid:
            raise ProviderError("新浪报价为空")
        return result

    # ---------------------------------------------------------------- 分时
    def get_intraday(self, code: str) -> IntradaySeries:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        if exchange_of(normalized) == "HK":
            raise ProviderError("新浪公开接口未提供港股分时")
        payload = self.client.get_json(
            SINA_MINUTE_URL, params={"symbol": sina_symbol(normalized)}
        )
        series = parse_sina_minute(payload, normalized)
        if series.data_status == DataStatus.UNAVAILABLE:
            raise ProviderError(f"{normalized} 分时数据暂不可用")
        return series

    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        result: Dict[str, IntradaySeries] = {}
        for secid in secids:
            symbol = str(secid).split(".", 1)[-1]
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
        if exchange_of(normalized) == "HK":
            raise ProviderError("新浪公开接口未提供港股 K 线")
        scale = 1200 if key == "week" else 240
        payload = self.client.get_json(
            SINA_KLINE_URL,
            params={
                "symbol": sina_symbol(normalized),
                "scale": scale,
                "ma": "no",
                "datalen": max(20, min(int(count), 600)),
            },
        )
        series = parse_sina_kline(payload, normalized, key)
        if series.data_status == DataStatus.UNAVAILABLE:
            raise ProviderError(f"{normalized} 日/周 K 线暂不可用")
        return series

    # ---------------------------------------------------------------- 资金流
    def get_stock_money_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        if exchange_of(normalized) == "HK":
            raise ProviderError("新浪公开接口未提供港股资金流")
        payload = self.client.get_json(
            SINA_FLOW_URL,
            params={
                "page": 1,
                "num": 5,
                "sort": "opendate",
                "asc": 0,
                "daima": sina_symbol(normalized),
            },
            referer=SINA_REFERER,
        )
        return parse_sina_money_flow(payload, normalized)

    def get_market_money_flow(self) -> MarketFlowSnapshot:
        return MarketFlowSnapshot(
            timestamp=datetime.now(),
            source=SOURCE,
            data_status=DataStatus.UNAVAILABLE,
            note="新浪公开接口未提供大盘资金流统计。",
        )

    # ---------------------------------------------------------------- 市场情绪
    def _rank_page(self, page: int, ascending: bool) -> List[Dict[str, Any]]:
        payload = self.client.get_json(
            SINA_MARKET_URL,
            params={
                "page": page,
                "num": 100,
                "sort": "changepercent",
                "asc": 1 if ascending else 0,
                "node": "hs_a",
                "symbol": "",
                "_s_r_a": "page",
            },
            referer=SINA_REFERER,
        )
        return payload if isinstance(payload, list) else []

    def get_market_sentiment(self) -> MarketSentiment:
        """新浪备用口径：只统计涨停/跌停家数，不提供涨跌家数。"""
        pages_desc = [self._rank_page(1, False), self._rank_page(2, False)]
        pages_asc = [self._rank_page(1, True), self._rank_page(2, True)]
        limit_up, _ = parse_sina_limit_counts([row for page in pages_desc for row in page])
        _, limit_down = parse_sina_limit_counts([row for page in pages_asc for row in page])
        return MarketSentiment(
            limit_up=limit_up,
            limit_down=limit_down,
            timestamp=datetime.now(),
            source=SOURCE,
            note=(
                "新浪涨幅榜/跌幅榜前 200 名统计的涨停、跌停家数（近似口径）；"
                "涨跌家数需东方财富接口，暂缺。"
            ),
        )

    # ---------------------------------------------------------------- 搜索
    def search_stocks(self, keyword: str) -> List[Dict[str, str]]:
        raise ProviderError("新浪备用源不提供股票搜索")

    # ---------------------------------------------------------------- 状态
    def get_provider_status(self) -> ProviderStatus:
        checked = datetime.now()
        start = datetime.now()
        ok = False
        message = ""
        latency = None
        try:
            quotes = self._fetch([index_symbol(INDEX_DEFS[0][0])])
            if quotes and quotes[0].last_price is not None:
                ok = True
                message = "连接正常，可获取 A 股实时行情与分钟分时"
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
                "search": False,
                "realtime": ok,
            },
            notes=NOTES,
        )

    def close(self) -> None:
        self.client.close()
