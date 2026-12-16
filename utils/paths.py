"""统一的本地路径管理。

配置、缓存和日志一律写入用户本地数据目录，避免依赖程序安装目录的写权限。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

APP_NAME = "StockFloat"
APP_VERSION = "1.12.4"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _base_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local)
    return Path.home() / "AppData" / "Local"


def app_data_dir() -> Path:
    """本地数据目录，可用环境变量 STOCKFLOAT_HOME 指定到其他磁盘。"""
    custom = os.environ.get("STOCKFLOAT_HOME")
    path = Path(custom).expanduser() if custom else _base_dir() / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_dir() -> Path:
    path = app_data_dir() / "config"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    path = app_data_dir() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    path = app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_settings_path() -> Path:
    return config_dir() / "settings.json"


def stock_list_cache_path() -> Path:
    return cache_dir() / "stock_list.json"


def cache_db_path() -> Path:
    return cache_dir() / "market_cache.db"


def resource_path(relative: str) -> Path:
    """读取打包资源（PyInstaller 单文件模式下位于 sys._MEIPASS）。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return base / relative


def default_settings_path() -> Path:
    return resource_path("config/default_settings.json")


def build_timestamp() -> str:
    """当前运行版本的构建时间，便于确认是否运行了最新打包产物。"""
    if is_frozen():
        target = Path(sys.executable)
    else:
        target = runtime_root() / "main.py"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(target.stat().st_mtime))
    except OSError:
        return "未知"


def runtime_root() -> Path:
    """开发模式下的项目根目录；打包后为可执行文件所在目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]
