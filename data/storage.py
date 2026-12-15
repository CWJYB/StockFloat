"""用户配置持久化：JSON、原子写入、损坏自动恢复。"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from utils.logger import get_logger
from utils.paths import default_settings_path, user_settings_path

logger = get_logger(__name__)

FALLBACK_SETTINGS: Dict[str, Any] = {
    "version": 1,
    "watchlist": ["600519", "000001", "300750"],
    "selected_symbol": "600519",
    "refresh": {
        "quote_interval_ms": 4000,
        "index_interval_ms": 5000,
        "intraday_interval_ms": 12000,
        "trends_interval_ms": 45000,
        "stock_flow_interval_ms": 20000,
        "market_flow_interval_ms": 25000,
        "sentiment_interval_ms": 30000,
        "sector_overview_interval_ms": 60000,
        "kline_interval_ms": 180000,
        "request_timeout_ms": 8000,
        "max_retries": 2,
        "idle_interval_ms": 300000,
    },
    "window": {
        "auto_hide_delay_ms": 500,
        "trigger_mode": "hotspot",
        "trigger_position": "left",
        "trigger_size": 24,
        "trigger_dwell_ms": 400,
        "edge_trigger_px": 4,
        "animation_ms": 160,
        "hide_animation_ms": 60,
        "screen_name": "",
        "card_density": "compact",
        "width": 1220,
        "height": 288,
        "pinned": False,
    },
    "appearance": {
        "color_scheme": "red_up_green_down",
        "background": "",
        "window_opacity": 100,
        "font_scale": 1.0,
    },
    "provider": {
        "name": "composite",
        "use_system_proxy": False,
        "token": "",
        "demo": False,
        "tdx": {"enabled": True},
        "moomoo": {"enabled": False, "api_key": "", "private_key_path": ""},
    },
    "logging": {"level": "INFO", "max_bytes": 5242880, "backup_count": 3},
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


class SettingsStore:
    def __init__(self, path: Optional[Path] = None, defaults_path: Optional[Path] = None):
        self.path = Path(path) if path else user_settings_path()
        self.defaults_path = Path(defaults_path) if defaults_path else default_settings_path()
        self.data: Dict[str, Any] = {}

    def _load_defaults(self) -> Dict[str, Any]:
        try:
            with open(self.defaults_path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
                if isinstance(loaded, dict):
                    return deep_merge(FALLBACK_SETTINGS, loaded)
        except (OSError, ValueError) as exc:
            logger.warning("读取默认配置失败，使用内置默认值: %s", exc)
        return copy.deepcopy(FALLBACK_SETTINGS)

    def load(self) -> Dict[str, Any]:
        defaults = self._load_defaults()
        data: Optional[Dict[str, Any]] = None
        if self.path.exists():
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict):
                    data = deep_merge(defaults, loaded)
                else:
                    raise ValueError("配置文件根节点不是对象")
            except (OSError, ValueError) as exc:
                logger.warning("配置文件损坏，尝试恢复默认配置: %s", exc)
                self._backup_broken()
        if data is None:
            data = defaults
            self.data = data
            self.save()
            logger.info("已创建默认配置文件: %s", self.path)
            return data
        self.data = data
        return data

    def _backup_broken(self) -> None:
        try:
            if self.path.exists():
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                target = self.path.with_name(f"settings.corrupt-{stamp}.json")
                shutil.copy2(self.path, target)
                logger.info("损坏配置已备份到: %s", target)
        except OSError:
            pass

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("创建配置目录失败: %s", exc)
            return False
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix="settings-", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(self.data, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)
                logger.info("配置已保存: %s", self.path)
                return True
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        except Exception as exc:  # noqa: BLE001 - 配置保存失败不应中断程序
            logger.exception("保存配置失败: %s", exc)
            return False
