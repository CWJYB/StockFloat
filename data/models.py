"""内部统一数据结构。

所有数据源都转换为这里的结构，界面只依赖本模块，便于后续替换/扩展数据源。
缺失字段统一为 None，不使用 0 代替未知值。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class DataStatus(str, Enum):
    LIVE = "LIVE"
    DELAYED = "DELAYED"
    AFTER_CLOSE = "AFTER_CLOSE"
    CACHED = "CACHED"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"
    DEMO = "DEMO"


def _dt(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _date(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    return text[:10] if len(text) >= 10 else text


@dataclass
class Quote:
    symbol: str
    name: str
    exchange: str
    last_price: Optional[float] = None
    pre_close: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    change: Optional[float] = None
    change_pct: Optional[float] = None
    volume: Optional[float] = None
    amount: Optional[float] = None
    turnover_rate: Optional[float] = None
    timestamp: Optional[datetime] = None
    source: str = ""
    data_status: DataStatus = DataStatus.UNAVAILABLE
    amount_label: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "exchange": self.exchange,
            "last_price": self.last_price,
            "pre_close": self.pre_close,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "change": self.change,
            "change_pct": self.change_pct,
            "volume": self.volume,
            "amount": self.amount,
            "turnover_rate": self.turnover_rate,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "source": self.source,
            "data_status": self.data_status.value,
            "amount_label": self.amount_label,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Quote":
        return cls(
            symbol=str(data.get("symbol", "")),
            name=str(data.get("name", "")),
            exchange=str(data.get("exchange", "")),
            last_price=data.get("last_price"),
            pre_close=data.get("pre_close"),
            open=data.get("open"),
            high=data.get("high"),
            low=data.get("low"),
            change=data.get("change"),
            change_pct=data.get("change_pct"),
            volume=data.get("volume"),
            amount=data.get("amount"),
            turnover_rate=data.get("turnover_rate"),
            timestamp=_dt(data.get("timestamp")),
            source=str(data.get("source", "")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
            amount_label=str(data.get("amount_label", "")),
        )


@dataclass
class IntradayPoint:
    time: datetime
    price: float
    avg_price: Optional[float] = None
    volume: Optional[float] = None


@dataclass
class IntradaySeries:
    symbol: str
    name: str = ""
    points: List[IntradayPoint] = field(default_factory=list)
    pre_close: Optional[float] = None
    is_minute_bars: bool = True
    source: str = ""
    updated_at: Optional[datetime] = None
    data_status: DataStatus = DataStatus.UNAVAILABLE

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "pre_close": self.pre_close,
            "is_minute_bars": self.is_minute_bars,
            "source": self.source,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "data_status": self.data_status.value,
            "points": [
                {
                    "time": point.time.isoformat(),
                    "price": point.price,
                    "avg_price": point.avg_price,
                    "volume": point.volume,
                }
                for point in self.points
            ],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "IntradaySeries":
        points = []
        for item in data.get("points", []):
            time_value = _dt(item.get("time"))
            if time_value is None:
                continue
            points.append(
                IntradayPoint(
                    time=time_value,
                    price=item.get("price") or 0.0,
                    avg_price=item.get("avg_price"),
                    volume=item.get("volume"),
                )
            )
        return cls(
            symbol=str(data.get("symbol", "")),
            name=str(data.get("name", "")),
            points=points,
            pre_close=data.get("pre_close"),
            is_minute_bars=bool(data.get("is_minute_bars", True)),
            source=str(data.get("source", "")),
            updated_at=_dt(data.get("updated_at")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
        )


@dataclass
class KLineBar:
    """单根日/周 K 线。day 统一为 YYYY-MM-DD。"""

    day: str
    open: float
    high: float
    low: float
    close: float
    volume: Optional[float] = None
    amount: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day": self.day,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
            "amount": self.amount,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "KLineBar":
        return cls(
            day=str(data.get("day", "")),
            open=float(data.get("open") or 0.0),
            high=float(data.get("high") or 0.0),
            low=float(data.get("low") or 0.0),
            close=float(data.get("close") or 0.0),
            volume=data.get("volume"),
            amount=data.get("amount"),
        )


@dataclass
class KLineSeries:
    """日/周 K 线序列。period: day / week。"""

    symbol: str
    period: str = "day"
    bars: List[KLineBar] = field(default_factory=list)
    source: str = ""
    adjust: str = ""
    updated_at: Optional[datetime] = None
    data_status: DataStatus = DataStatus.UNAVAILABLE

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "period": self.period,
            "bars": [bar.to_dict() for bar in self.bars],
            "source": self.source,
            "adjust": self.adjust,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "data_status": self.data_status.value,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "KLineSeries":
        bars: List[KLineBar] = []
        for item in data.get("bars", []):
            try:
                bars.append(KLineBar.from_dict(item))
            except (TypeError, ValueError):
                continue
        return cls(
            symbol=str(data.get("symbol", "")),
            period=str(data.get("period", "day")),
            bars=bars,
            source=str(data.get("source", "")),
            adjust=str(data.get("adjust", "")),
            updated_at=_dt(data.get("updated_at")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
        )


@dataclass
class DailyFlow:
    day: str
    main_net_inflow: Optional[float] = None
    super_large_net_inflow: Optional[float] = None
    large_net_inflow: Optional[float] = None
    medium_net_inflow: Optional[float] = None
    small_net_inflow: Optional[float] = None
    net_inflow_ratio: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day": self.day,
            "main_net_inflow": self.main_net_inflow,
            "super_large_net_inflow": self.super_large_net_inflow,
            "large_net_inflow": self.large_net_inflow,
            "medium_net_inflow": self.medium_net_inflow,
            "small_net_inflow": self.small_net_inflow,
            "net_inflow_ratio": self.net_inflow_ratio,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DailyFlow":
        return cls(
            day=str(data.get("day", "")),
            main_net_inflow=data.get("main_net_inflow"),
            super_large_net_inflow=data.get("super_large_net_inflow"),
            large_net_inflow=data.get("large_net_inflow"),
            medium_net_inflow=data.get("medium_net_inflow"),
            small_net_inflow=data.get("small_net_inflow"),
            net_inflow_ratio=data.get("net_inflow_ratio"),
        )


@dataclass
class MoneyFlow:
    symbol: str
    name: str = ""
    main_net_inflow: Optional[float] = None
    super_large_net_inflow: Optional[float] = None
    large_net_inflow: Optional[float] = None
    medium_net_inflow: Optional[float] = None
    small_net_inflow: Optional[float] = None
    net_inflow_ratio: Optional[float] = None
    stat_date: Optional[str] = None
    timestamp: Optional[datetime] = None
    source: str = ""
    data_status: DataStatus = DataStatus.UNAVAILABLE
    daily: List[DailyFlow] = field(default_factory=list)
    five_day_main: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "main_net_inflow": self.main_net_inflow,
            "super_large_net_inflow": self.super_large_net_inflow,
            "large_net_inflow": self.large_net_inflow,
            "medium_net_inflow": self.medium_net_inflow,
            "small_net_inflow": self.small_net_inflow,
            "net_inflow_ratio": self.net_inflow_ratio,
            "stat_date": self.stat_date,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "source": self.source,
            "data_status": self.data_status.value,
            "daily": [item.to_dict() for item in self.daily],
            "five_day_main": self.five_day_main,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MoneyFlow":
        return cls(
            symbol=str(data.get("symbol", "")),
            name=str(data.get("name", "")),
            main_net_inflow=data.get("main_net_inflow"),
            super_large_net_inflow=data.get("super_large_net_inflow"),
            large_net_inflow=data.get("large_net_inflow"),
            medium_net_inflow=data.get("medium_net_inflow"),
            small_net_inflow=data.get("small_net_inflow"),
            net_inflow_ratio=data.get("net_inflow_ratio"),
            stat_date=_date(data.get("stat_date")),
            timestamp=_dt(data.get("timestamp")),
            source=str(data.get("source", "")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
            daily=[DailyFlow.from_dict(item) for item in data.get("daily", [])],
            five_day_main=data.get("five_day_main"),
        )


@dataclass
class MarketBreadth:
    up: Optional[int] = None
    down: Optional[int] = None
    flat: Optional[int] = None
    scope: str = "沪深两市"
    timestamp: Optional[datetime] = None
    source: str = ""
    data_status: DataStatus = DataStatus.UNAVAILABLE

    def to_dict(self) -> Dict[str, Any]:
        return {
            "up": self.up,
            "down": self.down,
            "flat": self.flat,
            "scope": self.scope,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "source": self.source,
            "data_status": self.data_status.value,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MarketBreadth":
        return cls(
            up=data.get("up"),
            down=data.get("down"),
            flat=data.get("flat"),
            scope=str(data.get("scope", "沪深两市")),
            timestamp=_dt(data.get("timestamp")),
            source=str(data.get("source", "")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
        )


@dataclass
class MarketSentiment:
    """市场情绪快照：涨跌家数与涨停/跌停家数，缺失项保持 None 并如实标注。"""

    up: Optional[int] = None
    down: Optional[int] = None
    flat: Optional[int] = None
    limit_up: Optional[int] = None
    limit_down: Optional[int] = None
    scope: str = "沪深两市"
    timestamp: Optional[datetime] = None
    # 涨跌家数的实际数据时间；涨跌家数沿用上一次成功结果时会早于 timestamp
    breadth_at: Optional[datetime] = None
    source: str = ""
    data_status: DataStatus = DataStatus.UNAVAILABLE
    note: str = ""

    @property
    def up_ratio(self) -> Optional[float]:
        """上涨家数占比（0-100），口径不全时返回 None。"""
        if self.up is None or self.down is None:
            return None
        total = self.up + self.down + (self.flat or 0)
        if total <= 0:
            return None
        return self.up * 100.0 / total

    def to_dict(self) -> Dict[str, Any]:
        return {
            "up": self.up,
            "down": self.down,
            "flat": self.flat,
            "limit_up": self.limit_up,
            "limit_down": self.limit_down,
            "scope": self.scope,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "breadth_at": self.breadth_at.isoformat() if self.breadth_at else None,
            "source": self.source,
            "data_status": self.data_status.value,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MarketSentiment":
        return cls(
            up=data.get("up"),
            down=data.get("down"),
            flat=data.get("flat"),
            limit_up=data.get("limit_up"),
            limit_down=data.get("limit_down"),
            scope=str(data.get("scope", "沪深两市")),
            timestamp=_dt(data.get("timestamp")),
            breadth_at=_dt(data.get("breadth_at")),
            source=str(data.get("source", "")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
            note=str(data.get("note", "")),
        )


@dataclass
class SectorFlow:
    """板块资金流：东方财富行业/概念板块的主力净流入与涨跌幅。"""

    code: str = ""
    name: str = ""
    change_pct: Optional[float] = None
    main_net_inflow: Optional[float] = None
    main_net_ratio: Optional[float] = None
    super_large_net_inflow: Optional[float] = None
    large_net_inflow: Optional[float] = None
    medium_net_inflow: Optional[float] = None
    small_net_inflow: Optional[float] = None
    leader_name: str = ""
    leader_code: str = ""
    timestamp: Optional[datetime] = None
    source: str = ""
    data_status: DataStatus = DataStatus.UNAVAILABLE

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "change_pct": self.change_pct,
            "main_net_inflow": self.main_net_inflow,
            "main_net_ratio": self.main_net_ratio,
            "super_large_net_inflow": self.super_large_net_inflow,
            "large_net_inflow": self.large_net_inflow,
            "medium_net_inflow": self.medium_net_inflow,
            "small_net_inflow": self.small_net_inflow,
            "leader_name": self.leader_name,
            "leader_code": self.leader_code,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "source": self.source,
            "data_status": self.data_status.value,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SectorFlow":
        return cls(
            code=str(data.get("code", "")),
            name=str(data.get("name", "")),
            change_pct=data.get("change_pct"),
            main_net_inflow=data.get("main_net_inflow"),
            main_net_ratio=data.get("main_net_ratio"),
            super_large_net_inflow=data.get("super_large_net_inflow"),
            large_net_inflow=data.get("large_net_inflow"),
            medium_net_inflow=data.get("medium_net_inflow"),
            small_net_inflow=data.get("small_net_inflow"),
            leader_name=str(data.get("leader_name", "")),
            leader_code=str(data.get("leader_code", "")),
            timestamp=_dt(data.get("timestamp")),
            source=str(data.get("source", "")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
        )


@dataclass
class MarketFlowSnapshot:
    sh: Optional[MoneyFlow] = None
    sz: Optional[MoneyFlow] = None
    breadth: Optional[MarketBreadth] = None
    daily: List[DailyFlow] = field(default_factory=list)
    timestamp: Optional[datetime] = None
    source: str = ""
    data_status: DataStatus = DataStatus.UNAVAILABLE
    note: str = ""

    @staticmethod
    def _total(flows: List[Optional[MoneyFlow]], attr: str) -> Optional[float]:
        # 只有沪深两边口径都齐全时才给出合计，避免拼接口径
        if any(flow is None for flow in flows):
            return None
        values = [getattr(flow, attr, None) for flow in flows]
        if any(value is None for value in values):
            return None
        return sum(values)

    @property
    def main_total(self) -> Optional[float]:
        return self._total([self.sh, self.sz], "main_net_inflow")

    @property
    def super_large_total(self) -> Optional[float]:
        return self._total([self.sh, self.sz], "super_large_net_inflow")

    @property
    def large_total(self) -> Optional[float]:
        return self._total([self.sh, self.sz], "large_net_inflow")

    @property
    def medium_total(self) -> Optional[float]:
        return self._total([self.sh, self.sz], "medium_net_inflow")

    @property
    def small_total(self) -> Optional[float]:
        return self._total([self.sh, self.sz], "small_net_inflow")

    @property
    def ratio_total(self) -> Optional[float]:
        values = [flow.net_inflow_ratio for flow in (self.sh, self.sz) if flow]
        if len(values) != 2 or any(value is None for value in values):
            return None
        return sum(values) / 2

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sh": self.sh.to_dict() if self.sh else None,
            "sz": self.sz.to_dict() if self.sz else None,
            "breadth": self.breadth.to_dict() if self.breadth else None,
            "daily": [item.to_dict() for item in self.daily],
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "source": self.source,
            "data_status": self.data_status.value,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MarketFlowSnapshot":
        sh = data.get("sh")
        sz = data.get("sz")
        breadth = data.get("breadth")
        return cls(
            sh=MoneyFlow.from_dict(sh) if sh else None,
            sz=MoneyFlow.from_dict(sz) if sz else None,
            breadth=MarketBreadth.from_dict(breadth) if breadth else None,
            daily=[DailyFlow.from_dict(item) for item in data.get("daily", [])],
            timestamp=_dt(data.get("timestamp")),
            source=str(data.get("source", "")),
            data_status=DataStatus(str(data.get("data_status", "UNAVAILABLE"))),
            note=str(data.get("note", "")),
        )


@dataclass
class ProviderStatus:
    provider: str
    display_name: str = ""
    ok: bool = False
    checked_at: Optional[datetime] = None
    latency_ms: Optional[int] = None
    message: str = ""
    capabilities: Dict[str, bool] = field(default_factory=dict)
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "display_name": self.display_name,
            "ok": self.ok,
            "checked_at": self.checked_at.isoformat() if self.checked_at else None,
            "latency_ms": self.latency_ms,
            "message": self.message,
            "capabilities": self.capabilities,
            "notes": self.notes,
        }
