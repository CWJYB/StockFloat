"""行情数值格式化工具。未知值统一显示占位符，绝不把缺失数据写成 0。"""
from __future__ import annotations

from typing import Optional

EMPTY = "—"
NO_DATA = "暂无数据"


def to_float(value) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if text in ("", "-", "--", "None", "null"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def to_int(value) -> Optional[int]:
    number = to_float(value)
    if number is None:
        return None
    try:
        return int(number)
    except (ValueError, OverflowError):
        return None


def fmt_price(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return EMPTY
    # 指数点位通常需要 2 位；低价股保留 2 位即可
    return f"{value:.{digits}f}"


def fmt_change(value: Optional[float], digits: int = 2, signed: bool = True) -> str:
    if value is None:
        return EMPTY
    if signed:
        return f"{value:+.{digits}f}"
    return f"{value:.{digits}f}"


def fmt_pct(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return EMPTY
    return f"{value:+.{digits}f}%"


def fmt_amount(value: Optional[float], signed: bool = False, digits: int = 2) -> str:
    """金额格式化：元 -> 万 / 亿 / 万亿。"""
    if value is None:
        return EMPTY
    sign = ""
    number = value
    if signed:
        sign = "+" if value > 0 else ("-" if value < 0 else "")
    number = abs(number)
    if number >= 1e12:
        text = f"{number / 1e12:.{digits}f}万亿"
    elif number >= 1e8:
        text = f"{number / 1e8:.{digits}f}亿"
    elif number >= 1e4:
        text = f"{number / 1e4:.{digits}f}万"
    else:
        text = f"{number:.0f}元"
    return f"{sign}{text}" if sign else text


def fmt_volume_hand(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return EMPTY
    number = abs(value)
    if number >= 1e8:
        return f"{value / 1e8:.{digits}f}亿手"
    if number >= 1e4:
        return f"{value / 1e4:.{digits}f}万手"
    return f"{value:.0f}手"


def fmt_ratio(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return EMPTY
    return f"{value:+.{digits}f}%"


def fmt_ratio_plain(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return EMPTY
    return f"{value:.{digits}f}%"


def fmt_iso_time(dt) -> str:
    if dt is None:
        return EMPTY
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def fmt_short_time(dt) -> str:
    if dt is None:
        return EMPTY
    return dt.strftime("%H:%M:%S")


STATUS_TEXT = {
    "LIVE": "实时",
    "DELAYED": "延迟",
    "AFTER_CLOSE": "盘后",
    "CACHED": "缓存",
    "STALE": "已过期",
    "UNAVAILABLE": "暂无数据",
    "DEMO": "演示",
}


def status_text(status) -> str:
    key = getattr(status, "value", status)
    return STATUS_TEXT.get(key, str(key))


def sign_of(value: Optional[float]) -> int:
    if value is None:
        return 0
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0
