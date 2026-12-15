"""成交额同比跟踪测试：本地留痕、同期对比、收盘后全天对比与缺失标注。"""
from __future__ import annotations

from datetime import datetime

import pytest

from data.cache import Cache
from services.amount_tracker import AmountTracker, _minute_value


def _tracker(tmp_path, name: str = "market.db") -> AmountTracker:
    return AmountTracker(Cache(tmp_path / name))


def test_compare_with_previous_day_same_time(tmp_path):
    tracker = _tracker(tmp_path)
    tracker.record(1000.0, datetime(2026, 11, 3, 9, 35))
    tracker.record(2000.0, datetime(2026, 11, 3, 10, 30))
    tracker.record(4200.0, datetime(2026, 11, 3, 15, 0))

    result = tracker.record(1100.0, datetime(2026, 11, 4, 9, 35))
    assert result.ratio == pytest.approx(10.0)
    assert result.reference == pytest.approx(1000.0)
    assert result.reference_day == "2026-11-03"
    assert result.reference_minute == "09:35"
    assert result.mode == "same_time"


def test_uses_nearest_earlier_minute(tmp_path):
    tracker = _tracker(tmp_path)
    tracker.record(3000.0, datetime(2026, 11, 3, 10, 0))

    # 当天 10:29 没有记录，取 10:00 作为同期基准（偏差 29 分钟 < 60）
    result = tracker.record(3300.0, datetime(2026, 11, 4, 10, 29))
    assert result.reference_minute == "10:00"
    assert result.ratio == pytest.approx(10.0)


def test_gap_too_large_is_reported_not_estimated(tmp_path):
    tracker = _tracker(tmp_path)
    tracker.record(3000.0, datetime(2026, 11, 3, 9, 30))

    # 当前 11:00 与基准 09:30 偏差 90 分钟，超过阈值时不做比较
    result = tracker.record(5000.0, datetime(2026, 11, 4, 11, 0))
    assert result.ratio is None
    assert "没有记录" in result.note


def test_after_close_compares_previous_full_day(tmp_path):
    tracker = _tracker(tmp_path)
    tracker.record(1000.0, datetime(2026, 11, 3, 9, 35))
    tracker.record(4100.0, datetime(2026, 11, 3, 14, 50))

    result = tracker.record(4500.0, datetime(2026, 11, 4, 15, 2))
    assert result.mode == "close"
    assert result.reference_minute == "14:50"
    assert result.ratio == pytest.approx((4500.0 - 4100.0) / 4100.0 * 100.0)


def test_without_previous_day_reports_note(tmp_path):
    tracker = _tracker(tmp_path)
    result = tracker.record(500.0, datetime(2026, 11, 4, 9, 40))
    assert result.current == pytest.approx(500.0)
    assert result.ratio is None
    assert "暂无成交额记录" in result.note


def test_invalid_total_is_ignored(tmp_path):
    tracker = _tracker(tmp_path)
    result = tracker.record(0, datetime(2026, 11, 4, 9, 40))
    assert result.current == 0
    assert result.ratio is None
    # 0 值不应写入当天记录，避免污染后续对比
    assert Cache(tmp_path / "market.db").get("amount_track:2026-11-04") is None


def test_minute_value_handles_bad_input():
    assert _minute_value("10:30") == 630
    assert _minute_value("bad") == -1
