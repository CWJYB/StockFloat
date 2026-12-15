"""A 股交易时段判断与数据状态推导。"""
from __future__ import annotations

from datetime import datetime, time
from enum import Enum
from typing import Optional

from data.models import DataStatus


class SessionPhase(str, Enum):
    NON_TRADING = "NON_TRADING"
    PRE_OPEN = "PRE_OPEN"
    MORNING = "MORNING"
    LUNCH = "LUNCH"
    AFTERNOON = "AFTERNOON"
    CLOSED = "CLOSED"


PHASE_TEXT = {
    SessionPhase.NON_TRADING: "非交易日",
    SessionPhase.PRE_OPEN: "集合竞价",
    SessionPhase.MORNING: "交易中",
    SessionPhase.LUNCH: "午间休市",
    SessionPhase.AFTERNOON: "交易中",
    SessionPhase.CLOSED: "已收盘",
}


class TradingCalendar:
    """按工作日 + 交易时段判断。

    法定节假日没有内置交易日历，节假日会被视为“工作日”，但行情时间戳不会更新，
    状态推导会自动退化为盘后/过期状态，不会把旧数据伪装成实时。
    """

    MORNING_START = time(9, 30)
    MORNING_END = time(11, 30)
    AFTERNOON_START = time(13, 0)
    AFTERNOON_END = time(15, 0)
    PRE_OPEN_START = time(9, 15)
    HK_MORNING_END = time(12, 0)
    HK_AFTERNOON_END = time(16, 0)

    def hk_phase(self, now: Optional[datetime] = None) -> SessionPhase:
        """港股时段：9:30-12:00、13:00-16:00，午间休市。"""
        moment = now or datetime.now()
        if moment.weekday() >= 5:
            return SessionPhase.NON_TRADING
        current = moment.time()
        if current < self.MORNING_START:
            return SessionPhase.CLOSED
        if current < self.HK_MORNING_END:
            return SessionPhase.MORNING
        if current < self.AFTERNOON_START:
            return SessionPhase.LUNCH
        if current < self.HK_AFTERNOON_END:
            return SessionPhase.AFTERNOON
        return SessionPhase.CLOSED

    def hk_active(self, now: Optional[datetime] = None) -> bool:
        return self.hk_phase(now) in (SessionPhase.MORNING, SessionPhase.AFTERNOON)

    def phase(self, now: Optional[datetime] = None) -> SessionPhase:
        moment = now or datetime.now()
        if moment.weekday() >= 5:
            return SessionPhase.NON_TRADING
        current = moment.time()
        if current < self.PRE_OPEN_START:
            return SessionPhase.CLOSED
        if current < self.MORNING_START:
            return SessionPhase.PRE_OPEN
        if current < self.MORNING_END:
            return SessionPhase.MORNING
        if current < self.AFTERNOON_START:
            return SessionPhase.LUNCH
        if current < self.AFTERNOON_END:
            return SessionPhase.AFTERNOON
        return SessionPhase.CLOSED

    def is_active(self, now: Optional[datetime] = None) -> bool:
        return self.phase(now) in (SessionPhase.MORNING, SessionPhase.AFTERNOON)

    def phase_text(self, now: Optional[datetime] = None) -> str:
        return PHASE_TEXT.get(self.phase(now), "")

    def is_closing_window(self, now: Optional[datetime] = None) -> bool:
        """收盘后的短暂刷新窗口，用一次最新快照确认收盘数据。"""
        moment = now or datetime.now()
        if moment.weekday() >= 5:
            return False
        return time(15, 0) <= moment.time() <= time(15, 35)


def quote_status(
    timestamp: Optional[datetime],
    phase: SessionPhase,
    now: Optional[datetime] = None,
    from_cache: bool = False,
    cache_age_seconds: float = 0.0,
    live_seconds: int = 90,
    delayed_seconds: int = 900,
) -> DataStatus:
    if from_cache:
        return DataStatus.CACHED if cache_age_seconds <= 300 else DataStatus.STALE
    if timestamp is None:
        return DataStatus.UNAVAILABLE

    moment = now or datetime.now()
    age = max(0.0, (moment - timestamp).total_seconds())

    if phase in (SessionPhase.MORNING, SessionPhase.AFTERNOON):
        if age <= live_seconds:
            return DataStatus.LIVE
        if age <= delayed_seconds:
            return DataStatus.DELAYED
        return DataStatus.STALE
    if phase == SessionPhase.PRE_OPEN:
        return DataStatus.LIVE if age <= delayed_seconds else DataStatus.DELAYED
    if phase == SessionPhase.LUNCH:
        return DataStatus.DELAYED
    return DataStatus.AFTER_CLOSE


def flow_status(
    flow_date: Optional[str],
    timestamp: Optional[datetime],
    phase: SessionPhase,
    now: Optional[datetime] = None,
    from_cache: bool = False,
    cache_age_seconds: float = 0.0,
) -> DataStatus:
    if from_cache:
        return DataStatus.CACHED if cache_age_seconds <= 300 else DataStatus.STALE
    if flow_date is None and timestamp is None:
        return DataStatus.UNAVAILABLE

    moment = now or datetime.now()
    today = moment.date().isoformat()
    if flow_date and flow_date == today:
        if phase in (SessionPhase.MORNING, SessionPhase.AFTERNOON):
            if timestamp is None:
                return DataStatus.DELAYED
            age = max(0.0, (moment - timestamp).total_seconds())
            if age <= 180:
                return DataStatus.LIVE
            return DataStatus.DELAYED if age <= 900 else DataStatus.STALE
        # 午间休市、集合竞价：当日数据暂停更新，但不是盘后统计
        if phase in (SessionPhase.LUNCH, SessionPhase.PRE_OPEN):
            return DataStatus.DELAYED
    return DataStatus.AFTER_CLOSE


def kline_status(
    last_day: Optional[str],
    phase: SessionPhase,
    now: Optional[datetime] = None,
) -> DataStatus:
    """日/周 K 线状态：最后一根为当天且处于交易时段视为实时，否则属于盘后数据。"""
    if not last_day:
        return DataStatus.UNAVAILABLE
    today = (now or datetime.now()).date().isoformat()
    if last_day < today:
        return DataStatus.AFTER_CLOSE
    if phase in (SessionPhase.MORNING, SessionPhase.AFTERNOON):
        return DataStatus.LIVE
    if phase in (SessionPhase.PRE_OPEN, SessionPhase.LUNCH):
        return DataStatus.DELAYED
    return DataStatus.AFTER_CLOSE


def intraday_status(
    last_point: Optional[datetime],
    phase: SessionPhase,
    now: Optional[datetime] = None,
    from_cache: bool = False,
    cache_age_seconds: float = 0.0,
) -> DataStatus:
    if from_cache:
        return DataStatus.CACHED if cache_age_seconds <= 300 else DataStatus.STALE
    if last_point is None:
        return DataStatus.UNAVAILABLE
    if phase == SessionPhase.LUNCH:
        # 午间休市：上午分时已停止更新，但不是收盘后的完整数据
        return DataStatus.DELAYED
    if phase in (SessionPhase.MORNING, SessionPhase.AFTERNOON, SessionPhase.PRE_OPEN):
        age = max(0.0, ((now or datetime.now()) - last_point).total_seconds())
        if age <= 900:
            return DataStatus.LIVE
        return DataStatus.DELAYED
    return DataStatus.AFTER_CLOSE
