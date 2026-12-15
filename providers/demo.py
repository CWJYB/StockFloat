"""演示数据源：仅在用户显式开启时使用，所有数据标记 DEMO，绝不与真实行情混用。"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from data.models import (
    DailyFlow,
    DataStatus,
    IntradayPoint,
    IntradaySeries,
    KLineBar,
    KLineSeries,
    MarketBreadth,
    MarketFlowSnapshot,
    MarketSentiment,
    MoneyFlow,
    ProviderStatus,
    Quote,
    SectorFlow,
)
from providers.base import MarketDataProvider
from providers.quote_provider import INDEX_DEFS

DEMO_SOURCE = "演示模式"
DEMO_NOTE = "演示模式：页面内所有数字均为本地生成，仅用于测试界面，不代表任何真实行情。"

DEMO_STOCKS: List[Dict[str, str]] = [
    {"code": "600519", "name": "贵州茅台", "exchange": "SH", "base": 1350.0},
    {"code": "000001", "name": "平安银行", "exchange": "SZ", "base": 11.4},
    {"code": "300750", "name": "宁德时代", "exchange": "SZ", "base": 235.0},
    {"code": "688981", "name": "中芯国际", "exchange": "SH", "base": 82.0},
    {"code": "920992", "name": "中科美菱", "exchange": "BJ", "base": 11.3},
    {"code": "600036", "name": "招商银行", "exchange": "SH", "base": 38.5},
    {"code": "000858", "name": "五粮液", "exchange": "SZ", "base": 152.0},
    {"code": "601318", "name": "中国平安", "exchange": "SH", "base": 52.0},
    {"code": "002594", "name": "比亚迪", "exchange": "SZ", "base": 268.0},
    {"code": "600030", "name": "中信证券", "exchange": "SH", "base": 25.0},
]

DEMO_INDEX_BASE = {
    "1.000001": 3350.0,
    "0.399001": 10600.0,
    "0.399006": 2150.0,
    "1.000300": 3950.0,
    "1.000688": 1050.0,
}

DEMO_INDEX_NAME = {secid: name for secid, name, _ in INDEX_DEFS}


def _wave(seed: int, now: datetime, amplitude: float = 0.012) -> float:
    phase = (seed % 97) / 97.0 * math.pi * 2
    minutes = now.hour * 60 + now.minute + now.second / 60.0
    return amplitude * math.sin(minutes / 37.0 + phase) + amplitude * 0.35 * math.sin(
        minutes / 7.0 + phase * 2
    )


class DemoProvider(MarketDataProvider):
    name = "demo"
    display_name = "演示数据源（模拟）"

    def __init__(self, settings: Optional[Dict] = None) -> None:
        self._settings = settings or {}
        self._map = {item["code"]: item for item in DEMO_STOCKS}

    # ---------------------------------------------------------------- 报价
    def _quote(self, code: str, now: Optional[datetime] = None) -> Quote:
        now = now or datetime.now()
        item = self._map.get(code)
        if item is None:
            base = 10.0 + (int(code) % 90)
            item = {"code": code, "name": f"演示{code}", "exchange": "SH", "base": base}
        base = float(item["base"])
        seed = int(code) if code.isdigit() else sum(ord(ch) for ch in code)
        price = base * (1 + _wave(seed, now))
        change = price - base
        pct = change / base * 100 if base else None
        volume = 5000 + (seed % 200) * 137
        amount = price * volume * 100
        return Quote(
            symbol=code,
            name=item["name"],
            exchange=item["exchange"],
            last_price=round(price, 2),
            pre_close=round(base, 2),
            open=round(base * (1 + _wave(seed, now) * 0.4), 2),
            high=round(max(price, base) * 1.004, 2),
            low=round(min(price, base) * 0.996, 2),
            change=round(change, 2),
            change_pct=round(pct, 2) if pct is not None else None,
            volume=volume,
            amount=amount,
            turnover_rate=round(0.4 + (seed % 30) / 10, 2),
            timestamp=now,
            source=DEMO_SOURCE,
            data_status=DataStatus.DEMO,
        )

    def get_index_quotes(self) -> List[Quote]:
        now = datetime.now()
        result: List[Quote] = []
        for secid, name, label in INDEX_DEFS:
            base = DEMO_INDEX_BASE.get(secid, 3000.0)
            seed = int(secid.replace(".", "")) % 9999
            price = base * (1 + _wave(seed, now, 0.008))
            change = price - base
            quote = Quote(
                symbol=secid.split(".", 1)[1],
                name=name,
                exchange="SH" if secid.startswith("1.") else "SZ",
                last_price=round(price, 2),
                pre_close=round(base, 2),
                open=round(base * 1.001, 2),
                high=round(max(price, base) * 1.002, 2),
                low=round(min(price, base) * 0.998, 2),
                change=round(change, 2),
                change_pct=round(change / base * 100, 2),
                volume=2.5e8 + seed * 1000,
                amount=3.2e11,
                turnover_rate=None,
                timestamp=now,
                source=DEMO_SOURCE,
                data_status=DataStatus.DEMO,
                amount_label=label,
            )
            result.append(quote)
        return result

    def get_stock_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        now = datetime.now()
        return {code: self._quote(code, now) for code in codes if code}

    def get_intraday(self, code: str) -> IntradaySeries:
        now = datetime.now()
        quote = self._quote(code, now)
        base = quote.pre_close or 10.0
        series = IntradaySeries(
            symbol=code,
            name=quote.name,
            pre_close=base,
            is_minute_bars=False,
            source=DEMO_SOURCE,
            updated_at=now,
            data_status=DataStatus.DEMO,
        )
        seed = int(code) if code.isdigit() else 1
        total = 0.0
        for minute in range(0, 241, 1):
            stamp = self._minute_time(now, minute)
            price = base * (1 + _wave(seed, stamp, 0.011))
            total += price
            series.points.append(
                IntradayPoint(
                    time=stamp,
                    price=round(price, 2),
                    avg_price=round(total / (minute + 1), 3),
                    volume=float(100 + (seed + minute) % 60),
                )
            )
        return series

    def _minute_time(self, now: datetime, minute: int) -> datetime:
        if minute <= 120:
            base = now.replace(hour=9, minute=30, second=0, microsecond=0)
            return base + timedelta(minutes=minute)
        base = now.replace(hour=13, minute=0, second=0, microsecond=0)
        return base + timedelta(minutes=minute - 120)

    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        result: Dict[str, IntradaySeries] = {}
        for secid in secids:
            symbol = secid.split(".", 1)[1]
            series = self.get_intraday(symbol)
            series.name = DEMO_INDEX_NAME.get(secid, series.name)
            base = DEMO_INDEX_BASE.get(secid, 3000.0)
            series.pre_close = base
            for point in series.points:
                point.price = round(base * (1 + _wave(int(symbol), point.time, 0.008)), 2)
            series.is_minute_bars = True
            result[secid] = series
        return result

    # ---------------------------------------------------------------- 日/周 K 线
    def get_kline(self, code: str, period: str = "day", count: int = 120) -> KLineSeries:
        now = datetime.now()
        quote = self._quote(code, now)
        base = quote.pre_close or 10.0
        seed = int(code) if code.isdigit() else 1
        weekly = str(period).lower().startswith("w")
        step_days = 7 if weekly else 1
        bars: List[KLineBar] = []
        cursor = now
        closes: List[float] = []
        # 先按交易日生成收盘序列，再倒序补齐开高低
        while len(closes) < count:
            cursor -= timedelta(days=step_days)
            if not weekly and cursor.weekday() >= 5:
                continue
            wave = math.sin((len(closes) + seed) / 9.0) * 0.06 + math.sin(
                (len(closes) + seed) / 3.0
            ) * 0.015
            closes.append(base * (1 + wave))
        closes.reverse()
        day_cursor = now
        for index, close in enumerate(closes):
            prior = closes[index - 1] if index > 0 else close
            open_price = prior * (1 + math.sin(index + seed) * 0.004)
            high = max(open_price, close) * (1 + 0.006 + abs(math.sin(index * 1.7)) * 0.008)
            low = min(open_price, close) * (1 - 0.006 - abs(math.cos(index * 2.1)) * 0.008)
            day_cursor -= timedelta(days=step_days)
            while not weekly and day_cursor.weekday() >= 5:
                day_cursor -= timedelta(days=1)
            bars.append(
                KLineBar(
                    day=day_cursor.date().isoformat(),
                    open=round(open_price, 2),
                    high=round(high, 2),
                    low=round(low, 2),
                    close=round(close, 2),
                    volume=float(100000 + (seed * 37 + index * 11) % 90000),
                )
            )
        bars.sort(key=lambda bar: bar.day)
        return KLineSeries(
            symbol=code,
            period="week" if weekly else "day",
            bars=bars,
            source=DEMO_SOURCE,
            adjust="演示",
            updated_at=now,
            data_status=DataStatus.DEMO,
        )

    # ---------------------------------------------------------------- 资金流
    def get_stock_money_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        now = datetime.now()
        quote = self._quote(code, now)
        pct = quote.change_pct or 0.0
        scale = 8.2e7
        main = scale * pct / 3 + 1.2e7
        super_large = main * 0.55
        large = main * 0.45
        medium = -main * 0.4
        small = -main * 0.6
        daily: List[DailyFlow] = []
        for days_ago in range(6, -1, -1):
            day = (now - timedelta(days=days_ago)).date()
            if day.weekday() >= 5:
                continue
            factor = 1.0 - days_ago * 0.08
            daily.append(
                DailyFlow(
                    day=day.isoformat(),
                    main_net_inflow=main * factor,
                    super_large_net_inflow=super_large * factor,
                    large_net_inflow=large * factor,
                    medium_net_inflow=medium * factor,
                    small_net_inflow=small * factor,
                    net_inflow_ratio=round(pct * factor, 2),
                )
            )
        recent = daily[-5:]
        five_day = sum(item.main_net_inflow or 0.0 for item in recent) if len(recent) == 5 else None
        flow = MoneyFlow(
            symbol=code,
            name=quote.name,
            main_net_inflow=round(main, 2),
            super_large_net_inflow=round(super_large, 2),
            large_net_inflow=round(large, 2),
            medium_net_inflow=round(medium, 2),
            small_net_inflow=round(small, 2),
            net_inflow_ratio=round(pct * 0.8, 2),
            stat_date=now.date().isoformat(),
            timestamp=now,
            source=DEMO_SOURCE,
            data_status=DataStatus.DEMO,
            daily=daily,
            five_day_main=round(five_day, 2) if five_day is not None else None,
        )
        return flow, daily

    def get_market_money_flow(self) -> MarketFlowSnapshot:
        now = datetime.now()

        def make_flow(name: str, multiplier: float, seed: int) -> MoneyFlow:
            main = 6.0e9 * multiplier * math.sin(now.minute / 9 + seed)
            return MoneyFlow(
                symbol=name,
                name=name,
                main_net_inflow=main,
                super_large_net_inflow=main * 0.52,
                large_net_inflow=main * 0.48,
                medium_net_inflow=-main * 0.35,
                small_net_inflow=-main * 0.65,
                net_inflow_ratio=round(main / 8.0e9, 2),
                stat_date=now.date().isoformat(),
                timestamp=now,
                source=DEMO_SOURCE,
                data_status=DataStatus.DEMO,
            )

        sh = make_flow("沪市", 1.0, 0.7)
        sz = make_flow("深市", 0.9, 2.1)
        breadth = MarketBreadth(
            up=2680,
            down=2140,
            flat=210,
            scope="沪深两市",
            timestamp=now,
            source=DEMO_SOURCE,
            data_status=DataStatus.DEMO,
        )
        daily: List[DailyFlow] = []
        for days_ago in range(5, -1, -1):
            day = (now - timedelta(days=days_ago)).date()
            if day.weekday() >= 5:
                continue
            main = 3.0e9 * math.sin(days_ago + 1.3)
            daily.append(
                DailyFlow(
                    day=day.isoformat(),
                    main_net_inflow=main,
                    super_large_net_inflow=main * 0.5,
                    large_net_inflow=main * 0.5,
                    medium_net_inflow=-main * 0.4,
                    small_net_inflow=-main * 0.6,
                    net_inflow_ratio=round(main / 8.0e9, 2),
                )
            )
        return MarketFlowSnapshot(
            sh=sh,
            sz=sz,
            breadth=breadth,
            daily=daily,
            timestamp=now,
            source=DEMO_SOURCE,
            data_status=DataStatus.DEMO,
            note=DEMO_NOTE,
        )

    def get_market_sentiment(self) -> MarketSentiment:
        now = datetime.now()
        return MarketSentiment(
            up=2680,
            down=2140,
            flat=210,
            limit_up=42,
            limit_down=9,
            timestamp=now,
            source=DEMO_SOURCE,
            data_status=DataStatus.DEMO,
            note=DEMO_NOTE,
        )

    def get_sector_flows(
        self, kind: str = "industry", limit: int = 20, ascending: bool = False
    ) -> List[SectorFlow]:
        now = datetime.now()
        names = (
            ["半导体", "电子", "半导体设备", "小金属", "消费电子", "元件", "通信", "非银金融"]
            if str(kind).lower() == "industry"
            else ["AI算力", "芯片", "先进封装", "存储芯片", "CPO", "数据要素", "机器人", "固态电池"]
        )
        items = []
        for index, name in enumerate(names):
            main = (2600 - index * 420) * 1e6
            items.append(
                SectorFlow(
                    code=f"BK9{index:03d}",
                    name=name,
                    change_pct=2.0 - index * 0.45,
                    main_net_inflow=main,
                    main_net_ratio=2.5 - index * 0.35,
                    super_large_net_inflow=main * 0.8,
                    large_net_inflow=main * 0.2,
                    medium_net_inflow=-main * 0.3,
                    small_net_inflow=-main * 0.5,
                    leader_name="演示龙头",
                    leader_code="600000",
                    timestamp=now,
                    source=DEMO_SOURCE,
                    data_status=DataStatus.DEMO,
                )
            )
        items.sort(key=lambda item: item.main_net_inflow or 0.0, reverse=not ascending)
        return items[: max(5, min(60, int(limit)))]

    def get_sector_flow_overview(
        self, kind: str = "industry", limit: int = 5
    ) -> Tuple[List[SectorFlow], List[SectorFlow]]:
        inflow = self.get_sector_flows(kind, limit, ascending=False)
        outflow = self.get_sector_flows(kind, limit, ascending=True)
        return inflow, outflow

    # ---------------------------------------------------------------- 搜索/状态
    def search_stocks(self, keyword: str) -> List[Dict[str, str]]:
        text = (keyword or "").strip().upper()
        if not text:
            return []
        result = []
        for item in DEMO_STOCKS:
            if text in item["code"] or text in item["name"].upper():
                result.append({"code": item["code"], "name": item["name"], "exchange": item["exchange"]})
        return result

    def get_provider_status(self) -> ProviderStatus:
        return ProviderStatus(
            provider=self.name,
            display_name=self.display_name,
            ok=True,
            checked_at=datetime.now(),
            latency_ms=0,
            message="演示模式已启用：不会发起真实行情请求",
            capabilities={key: True for key in (
                "index_quotes",
                "stock_quotes",
                "intraday",
                "kline",
                "stock_money_flow",
                "market_money_flow",
                "search",
                "realtime",
            )},
            notes=DEMO_NOTE,
        )

    def ensure_stock_list(self, force: bool = False) -> int:
        return len(DEMO_STOCKS)
