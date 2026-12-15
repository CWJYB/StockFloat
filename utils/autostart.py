"""Windows 开机启动管理。

只在用户显式开启时写入 HKCU\\...\\Run，绝不自动修改系统设置。
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Tuple

from utils.paths import is_frozen, runtime_root

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "StockFloat"


def _interpreter() -> str:
    if is_frozen():
        return str(Path(sys.executable).resolve())
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    return str(pythonw if pythonw.exists() else python)


def _command() -> str:
    if is_frozen():
        return f'"{Path(sys.executable).resolve()}" --autostart'
    main_py = runtime_root() / "main.py"
    return f'"{_interpreter()}" "{main_py}" --autostart'


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            try:
                value, _ = winreg.QueryValueEx(key, VALUE_NAME)
                return bool(value)
            except FileNotFoundError:
                return False
    except OSError:
        return False


def set_enabled(enabled: bool) -> Tuple[bool, str]:
    if sys.platform != "win32":
        return False, "当前系统不支持 Windows 开机启动设置"
    try:
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, _command())
                return True, "已开启开机启动"
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "已关闭开机启动"
    except OSError as exc:
        return False, f"写入启动项失败：{exc}"
