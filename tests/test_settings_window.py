"""设置窗口保存行为测试（offscreen）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

from app.settings_window import SettingsWindow
from data.storage import SettingsStore
from services.stock_manager import StockManager
from utils.paths import default_settings_path


def make_settings_window(tmp_path) -> tuple[SettingsWindow, SettingsStore]:
    store = SettingsStore(tmp_path / "settings.json", defaults_path=default_settings_path())
    store.load()
    manager = StockManager(store)
    service = SimpleNamespace(provider=SimpleNamespace(display_name="测试数据源"))
    dialog = SettingsWindow(store, manager, service)  # type: ignore[arg-type]
    return dialog, store


def test_close_autosaves_changes(tmp_path, qapp):
    dialog, store = make_settings_window(tmp_path)
    dialog.anim_spin.setValue(222)
    dialog.auto_hide_spin.setValue(800)
    dialog.reject()
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["window"]["animation_ms"] == 222
    assert saved["window"]["auto_hide_delay_ms"] == 800
    dialog.deleteLater()


def test_save_persists_hide_animation_and_emits(tmp_path, qapp):
    dialog, store = make_settings_window(tmp_path)
    received = {}
    dialog.settings_applied.connect(lambda data: received.update(data))
    dialog.hide_anim_spin.setValue(0)
    assert dialog._save(show_message=False) is True
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["window"]["hide_animation_ms"] == 0
    assert received["window"]["hide_animation_ms"] == 0
    dialog.deleteLater()


def test_save_failure_returns_false(tmp_path, qapp, monkeypatch):
    dialog, store = make_settings_window(tmp_path)
    monkeypatch.setattr(store, "save", lambda: False)
    assert dialog._save(show_message=False) is False
    dialog.deleteLater()


def test_close_button_saves_and_accepts(tmp_path, qapp):
    dialog, store = make_settings_window(tmp_path)
    dialog.width_spin.setValue(1100)
    dialog._save_and_close()
    assert not dialog.isVisible()
    saved = json.loads(store.path.read_text(encoding="utf-8"))
    assert saved["window"]["width"] == 1100
    dialog.deleteLater()
