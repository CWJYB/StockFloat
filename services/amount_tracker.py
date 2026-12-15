"""成交额同比跟踪：按分钟记录沪深合计成交额，与上一交易日同一时间点比较。

用途：回答“今天成交量比昨天多还是少”。做法是本地留痕，不做任何推算：
- 每次刷新把当前累计成交额写入当天缓存，键为分钟（HH:MM）；
- 与上一交易日最接近且不晚于当前时间的记录比较，得到同期涨跌幅；
- 收盘后（15:00 及以后）用上一交易日的最后一条记录做“全天对比”；
- 上一交易日没有记录时如实显示“暂无同期记录”，不臆造数字。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Dict, Optional, Tuple

from data.cache import Cache

KEY_PREFIX = "amount_track:"
MAX_POINTS = 320
LOOKBACK_DAYS = 8
# 上一交易日同期记录与当前时间的最大允许偏差（分钟），超过则认为该时段没有记录
MAX_GAP_MINUTES = 60


@dataclass
class AmountCompare:
    current: Optional[float] = None
    reference: Optional[float] = None
    ratio: Optional[float] = None  # 百分比：正=较上一交易日同期放量
    reference_day: str = ""
    reference_minute: str = ""
    mode: str = ""  # same_time = 同期对比；close = 收盘后全天对比
    note: str = ""


def _minute_value(text: str) -> int:
    try:
        hour, minute = text.split(":")
        return int(hour) * 60 + int(minute)
    except (AttributeError, ValueError):
        return -1


class AmountTracker:
    def __init__(self, cache: Cache) -> None:
        self.cache = cache
        self._ref_day = ""
        self._ref_points: Dict[str, float] = {}
        self._ref_checked_for = ""

    # ------------------------------------------------------------------ 记录
    def record(self, total: Optional[float], stamp: Optional[datetime]) -> AmountCompare:
        if total is None or total <= 0 or stamp is None:
            return AmountCompare(current=total)

        current = float(total)
        day = stamp.date().isoformat()
        minute = stamp.strftime("%H:%M")
        key = KEY_PREFIX + day
        payload = self.cache.get(key)
        points = dict(payload[0]) if payload and isinstance(payload[0], dict) else {}
        points[minute] = round(current, 2)
        if len(points) > MAX_POINTS:
            for old_key in sorted(points)[: len(points) - MAX_POINTS]:
                points.pop(old_key, None)
        self.cache.put(key, points, updated_at=stamp)

        ref_day, ref_points = self._reference(day)
        if not ref_points:
            return AmountCompare(
                current=current,
                note="上一交易日暂无成交额记录（程序当天运行后即可对比）",
            )

        if _minute_value(minute) >= _minute_value("15:00"):
            ref_minute = max(ref_points, key=_minute_value)
            mode = "close"
        else:
            candidates = [item for item in ref_points if _minute_value(item) <= _minute_value(minute)]
            ref_minute = max(candidates, key=_minute_value) if candidates else ""
            mode = "same_time"

        if not ref_minute:
            return AmountCompare(
                current=current,
                reference_day=ref_day,
                note="上一交易日该时段没有记录",
            )
        if (
            mode == "same_time"
            and _minute_value(minute) - _minute_value(ref_minute) > MAX_GAP_MINUTES
        ):
            return AmountCompare(
                current=current,
                reference=float(ref_points[ref_minute]),
                reference_day=ref_day,
                reference_minute=ref_minute,
                note="上一交易日该时段没有记录",
            )

        reference = float(ref_points[ref_minute])
        if reference <= 0:
            return AmountCompare(current=current, reference=reference, reference_day=ref_day,
                                 note="上一交易日同期成交额为 0，无法比较")
        return AmountCompare(
            current=current,
            reference=reference,
            ratio=(current - reference) / reference * 100.0,
            reference_day=ref_day,
            reference_minute=ref_minute,
            mode=mode,
        )

    # ------------------------------------------------------------------ 上一交易日
    def _reference(self, today: str) -> Tuple[str, Dict[str, float]]:
        if self._ref_checked_for == today:
            return self._ref_day, self._ref_points
        self._ref_checked_for = today
        self._ref_day = ""
        self._ref_points = {}
        try:
            base = date.fromisoformat(today)
        except ValueError:
            return "", {}
        for delta in range(1, LOOKBACK_DAYS + 1):
            day = (base - timedelta(days=delta)).isoformat()
            payload = self.cache.get(KEY_PREFIX + day)
            if not payload or not isinstance(payload[0], dict) or not payload[0]:
                continue
            points = {}
            for minute, value in payload[0].items():
                try:
                    points[str(minute)] = float(value)
                except (TypeError, ValueError):
                    continue
            if points:
                self._ref_day = day
                self._ref_points = points
                break
        return self._ref_day, self._ref_points
