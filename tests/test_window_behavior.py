"""悬浮窗几何、触发区与显隐行为测试（offscreen）。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from app import edge_trigger as edge_trigger_module
from app.edge_trigger import EdgeTrigger, compute_hotspot_zone, compute_trigger_zone
from app.floating_window import DENSITY_MIN_HEIGHT, FloatingWindow, compute_window_rect
from app.theme import BASE, palette_for
from data.models import DataStatus, IntradaySeries, MarketSentiment, Quote, SectorFlow
from data.storage import FALLBACK_SETTINGS
from services.amount_tracker import AmountCompare
from services.trading_calendar import TradingCalendar


def make_window(settings=None) -> FloatingWindow:
    data = deepcopy(FALLBACK_SETTINGS)
    if settings:
        for key, value in settings.items():
            data.setdefault(key, {})
            if isinstance(value, dict):
                data[key].update(value)
            else:
                data[key] = value
    return FloatingWindow(data, TradingCalendar(), palette_for("red_up_green_down"))


def test_compute_window_rect_centers_and_fits():
    available = QRect(0, 0, 1920, 1080)
    rect = compute_window_rect(available, 1220, 238)
    assert rect.x() == 350
    assert rect.y() == 0
    assert rect.width() == 1220
    assert rect.height() == 238

    narrow = compute_window_rect(QRect(100, 40, 800, 600), 3000, 2000)
    assert narrow.x() == 110
    assert narrow.y() == 40
    assert narrow.width() == 780
    assert narrow.height() == 560


def test_compute_trigger_zone_follows_available_geometry():
    zone = compute_trigger_zone(QRect(100, 50, 1600, 900), 4)
    assert zone == QRect(100, 50, 1600, 4)
    assert compute_trigger_zone(QRect(0, 0, 800, 600), 0).height() == 1


def test_compute_hotspot_zone_positions():
    available = QRect(0, 0, 1920, 1040)
    assert compute_hotspot_zone(available, 24, "right") == QRect(1896, 0, 24, 24)
    assert compute_hotspot_zone(available, 24, "left") == QRect(0, 0, 24, 24)
    assert compute_hotspot_zone(available, 24, "center") == QRect(948, 0, 24, 24)
    # 尺寸下限 8，且不会超过屏幕可用区域
    assert compute_hotspot_zone(QRect(0, 0, 800, 600), 0, "right").width() == 8
    assert compute_hotspot_zone(QRect(0, 0, 5, 5), 24, "right").width() == 5


def test_window_target_and_trigger_zone(qapp):
    window = make_window({"window": {"width": 1220, "height": 238}})
    target = window.target_rect()
    zone = window.trigger_zone()
    # 紧凑密度下窗口高度会被抬到最小高度，保证每列 3 张卡片完整显示
    assert target.height() == DENSITY_MIN_HEIGHT["compact"]
    # 默认小热区：右上角 24×24，贴在可用屏幕顶部
    assert zone.width() == 24
    assert zone.height() == 24
    assert zone.top() == target.top()
    window.set_closing(True)
    window.close()

    edge = make_window(
        {"window": {"trigger_mode": "edge", "edge_trigger_px": 5}}
    )
    edge_zone = edge.trigger_zone()
    assert edge_zone.height() == 5
    assert edge_zone.top() == edge.target_rect().top()
    edge.set_closing(True)
    edge.close()

    standard = make_window(
        {"window": {"height": 200, "card_density": "standard"}}
    )
    assert standard.target_rect().height() == DENSITY_MIN_HEIGHT["standard"]
    standard.set_closing(True)
    standard.close()


def test_sentiment_and_amount_compare_labels(qapp):
    window = make_window({})
    sentiment = MarketSentiment(
        up=1500,
        down=3500,
        flat=200,
        limit_up=28,
        limit_down=12,
        timestamp=datetime(2026, 11, 4, 10, 0),
        source="东方财富",
        data_status=DataStatus.LIVE,
    )
    window.update_market_sentiment(sentiment)
    text = window.breadth_label.text()
    assert "1500" in text and "3500" in text and "涨停" in text and "跌停" in text

    comparison = AmountCompare(
        current=1.2e12,
        reference=1.0e12,
        ratio=20.0,
        reference_day="2026-11-03",
        reference_minute="10:00",
        mode="same_time",
    )
    window.update_amount_compare(comparison)
    assert "+20.0%" in window.amount_compare_label.text()

    window.update_market_sentiment(None)
    assert "暂无数据" in window.breadth_label.text()
    window.update_amount_compare(None)
    assert "暂无记录" in window.amount_compare_label.text()

    window.set_closing(True)
    window.close()


def test_sector_overview_labels(qapp):
    window = make_window({})
    inflow = [
        SectorFlow(
            code="BK1036",
            name="半导体",
            main_net_inflow=2.6e9,
            timestamp=datetime(2026, 11, 4, 11, 20),
            source="东方财富",
            data_status=DataStatus.LIVE,
        )
    ]
    outflow = [
        SectorFlow(
            code="BK0456",
            name="银行",
            main_net_inflow=-1.2e9,
            timestamp=datetime(2026, 11, 4, 11, 20),
            source="东方财富",
            data_status=DataStatus.LIVE,
        )
    ]
    window.update_sector_overview(inflow, outflow)
    assert "半导体" in window.sector_inflow_label.text()
    assert "+26.0亿" in window.sector_inflow_label.text()
    assert "银行" in window.sector_outflow_label.text()
    assert "-12.0亿" in window.sector_outflow_label.text()
    assert "更新时间" in window.sector_inflow_label.toolTip()

    window.update_sector_overview(None, None)
    assert "暂无数据" in window.sector_inflow_label.text()
    assert "暂无数据" in window.sector_outflow_label.text()
    window.set_closing(True)
    window.close()


class _FakeCursor:
    position = QPoint(0, 0)

    @classmethod
    def pos(cls) -> QPoint:
        return cls.position


def test_edge_trigger_requires_dwell(qapp, monkeypatch):
    monkeypatch.setattr(edge_trigger_module, "QCursor", _FakeCursor)
    clock = {"now": 100.0}
    monkeypatch.setattr(edge_trigger_module.time, "monotonic", lambda: clock["now"])
    _FakeCursor.position = QPoint(10, 10)

    trigger = EdgeTrigger(lambda: QRect(0, 0, 24, 24), dwell_ms=400)
    fired = []
    trigger.hovered.connect(lambda: fired.append(1))

    trigger._tick()
    clock["now"] += 0.2
    trigger._tick()
    assert fired == []
    clock["now"] += 0.25
    trigger._tick()
    assert fired == [1]
    trigger._tick()
    assert fired == [1]

    # 移出热区后重新计时，再次停留满 400ms 才再次触发
    _FakeCursor.position = QPoint(500, 500)
    trigger._tick()
    clock["now"] += 1.0
    _FakeCursor.position = QPoint(10, 10)
    trigger._tick()
    assert fired == [1]
    clock["now"] += 0.5
    trigger._tick()
    assert fired == [1, 1]

    # 停留时间为 0 时移入即触发
    trigger.set_dwell_ms(0)
    _FakeCursor.position = QPoint(500, 500)
    trigger._tick()
    _FakeCursor.position = QPoint(10, 10)
    trigger._tick()
    assert fired == [1, 1, 1]


def test_trigger_outside_zone_does_not_fire(qapp, monkeypatch):
    monkeypatch.setattr(edge_trigger_module, "QCursor", _FakeCursor)
    _FakeCursor.position = QPoint(300, 300)
    trigger = EdgeTrigger(lambda: QRect(0, 0, 24, 24), dwell_ms=0)
    fired = []
    trigger.hovered.connect(lambda: fired.append(1))
    trigger._tick()
    assert fired == []


def test_show_and_hide_cycle(qapp):
    window = make_window({"window": {"animation_ms": 0, "hide_animation_ms": 0}})
    window._cursor_allowed = lambda _pos: False  # type: ignore[assignment]
    window.show_panel(animated=False)
    qapp.processEvents()
    assert window.isVisible()
    assert window.geometry() == window.target_rect()

    window._confirm_hide()
    qapp.processEvents()
    assert not window.isVisible()
    window.set_closing(True)
    window.close()


def test_pin_prevents_auto_hide(qapp):
    window = make_window({"window": {"animation_ms": 0, "hide_animation_ms": 0}})
    window._cursor_allowed = lambda _pos: False  # type: ignore[assignment]
    window.show_panel(animated=False)
    window._set_pin_state(True, emit=False)
    window._confirm_hide()
    qapp.processEvents()
    assert window.isVisible()
    assert window.pin_button.isChecked()
    window._set_pin_state(False, emit=False)
    window._confirm_hide()
    qapp.processEvents()
    assert not window.isVisible()
    window.set_closing(True)
    window.close()


def test_interaction_lock_blocks_hide(qapp):
    window = make_window({"window": {"animation_ms": 0, "hide_animation_ms": 0}})
    window._cursor_allowed = lambda _pos: False  # type: ignore[assignment]
    window.show_panel(animated=False)
    window.set_interaction_lock(True)
    window._confirm_hide()
    qapp.processEvents()
    assert window.isVisible()
    window.set_interaction_lock(False)
    window._confirm_hide()
    qapp.processEvents()
    assert not window.isVisible()
    window.set_closing(True)
    window.close()


def test_escape_hides_when_not_pinned(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    window.show_panel(animated=False)
    qapp.processEvents()
    QTest.keyClick(window, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert not window.isVisible()
    window.set_closing(True)
    window.close()


def test_escape_does_not_hide_when_pinned(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    window.show_panel(animated=False)
    window._set_pin_state(True, emit=False)
    QTest.keyClick(window, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert window.isVisible()
    window.set_closing(True)
    window.close()


def test_pinned_toggle_emits_and_updates_settings(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    received = []
    window.pinned_changed.connect(received.append)
    window.toggle_pinned()
    assert window.pinned is True
    assert received == [True]
    window.toggle_pinned()
    assert window.pinned is False
    assert received == [True, False]
    window.set_closing(True)
    window.close()


def test_watchlist_cards_and_selection(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    window.set_watchlist(["600519", "000001", "300750"], "000001")
    qapp.processEvents()
    assert list(window._cards.keys()) == ["600519", "000001", "300750"]
    assert window._cards["000001"].property("selected") is True
    assert "我的自选  3" == window.watch_title.text()

    quote = Quote(
        symbol="000001",
        name="平安银行",
        exchange="SZ",
        last_price=11.5,
        pre_close=11.2,
        change=0.3,
        change_pct=2.68,
        amount=1.2e9,
        timestamp=None,
        source="测试",
        data_status=DataStatus.AFTER_CLOSE,
    )
    window.update_quotes({"000001": quote})
    assert window._cards["000001"].price_label.text() == "11.50"
    assert window.detail_panel.name_label.text() == "平安银行"
    window.set_closing(True)
    window.close()


def test_empty_watchlist_hint(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    window.set_watchlist([], "")
    qapp.processEvents()
    assert window._cards == {}
    assert "我的自选  0" == window.watch_title.text()
    window.set_closing(True)
    window.close()


def test_index_amount_requires_both_markets(qapp):
    window = make_window({"window": {"animation_ms": 0}})

    def quote(symbol, amount):
        return Quote(
            symbol=symbol,
            name=symbol,
            exchange="SH",
            last_price=3000.0,
            amount=amount,
            source="测试",
            data_status=DataStatus.LIVE,
        )

    window.update_indices([quote("000001", None), quote("399001", 2.0e11)])
    assert "暂无数据" in window.market_amount_label.text()

    window.update_indices([quote("000001", 1.0e11), quote("399001", 2.0e11)])
    assert "3000.00亿" in window.market_amount_label.text()
    window.set_closing(True)
    window.close()


def test_intraday_updates_detail_only_for_selected(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    window.set_watchlist(["600519", "000001"], "600519")
    series = IntradaySeries(
        symbol="000001",
        points=[],
        is_minute_bars=True,
        source="测试",
        data_status=DataStatus.LIVE,
    )
    window.update_intraday("000001", series)
    assert "600519" not in window._intraday_series
    assert "000001" in window._intraday_series
    window.set_closing(True)
    window.close()


def test_apply_settings_resizes_and_repaints(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    window.set_watchlist(["600519"], "600519")
    new_settings = deepcopy(FALLBACK_SETTINGS)
    new_settings["window"].update({"width": 1100, "height": 280, "animation_ms": 0})
    window.apply_settings(new_settings, palette_for("green_up_red_down"))
    qapp.processEvents()
    assert window.height() == window.target_rect().height()
    assert window.palette_map["scheme"] == "green_up_red_down"
    assert list(window._cards.keys()) == ["600519"]
    window.set_closing(True)
    window.close()


def test_light_background_switches_to_dark_text():
    palette = palette_for("red_up_green_down", "#e9edf2")
    assert palette["bg"].lower() == "#e9edf2"
    assert palette["text"].lower() == "#1b2430"
    assert palette["window_opacity"] == 1.0


def test_dark_background_keeps_light_text():
    palette = palette_for("red_up_green_down", "#101a27")
    assert palette["bg"].lower() == "#101a27"
    assert palette["text"].lower() == BASE["text"].lower()


def test_invalid_background_falls_back_to_default():
    palette = palette_for("red_up_green_down", "not-a-color")
    assert palette["bg"].lower() == BASE["bg"].lower()


def test_window_opacity_is_clamped():
    assert palette_for("red_up_green_down", "", 30)["window_opacity"] == 0.6
    assert palette_for("red_up_green_down", "", 120)["window_opacity"] == 1.0


def test_hide_animation_defaults_and_updates(qapp):
    window = make_window()
    assert window._hide_animation_ms == 60
    assert window._cursor_timer.interval() == 80
    new_settings = deepcopy(FALLBACK_SETTINGS)
    new_settings["window"]["hide_animation_ms"] = 0
    window.apply_settings(new_settings, palette_for("red_up_green_down"))
    assert window._hide_animation_ms == 0
    window.set_closing(True)
    window.close()


def test_hide_animation_completes_and_hides(qapp, wait_until):
    window = make_window({"window": {"animation_ms": 0, "hide_animation_ms": 60}})
    window._cursor_allowed = lambda _pos: False  # type: ignore[assignment]
    window.show_panel(animated=False)
    qapp.processEvents()
    window.hide_panel(animated=True)
    assert wait_until(lambda: not window.isVisible(), 2000)
    window.set_closing(True)
    window.close()


def test_instant_hide_before_dialogs(qapp):
    window = make_window({"window": {"animation_ms": 0, "hide_animation_ms": 500}})
    window.show_panel(animated=False)
    qapp.processEvents()
    window.hide_panel(animated=False)
    assert not window.isVisible()
    window.set_closing(True)
    window.close()


def test_apply_settings_syncs_pinned_state(qapp):
    window = make_window({"window": {"animation_ms": 0}})
    new_settings = deepcopy(FALLBACK_SETTINGS)
    new_settings["window"]["pinned"] = True
    window.apply_settings(new_settings, palette_for("red_up_green_down"))
    assert window.pinned is True
    assert window.pin_button.isChecked()
    window.set_closing(True)
    window.close()

