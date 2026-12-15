"""深色行情主题与全局样式。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QApplication

from data.models import DataStatus

BASE = {
    "bg": "#0a0e13",
    "bg_soft": "#0e141c",
    "panel": "#101822",
    "panel_alt": "#0c131b",
    "card": "#141d28",
    "card_hover": "#1a2431",
    "border": "#223040",
    "border_soft": "#1a2532",
    "text": "#e3ebf3",
    "text_dim": "#9fb0c3",
    "muted": "#6f8095",
    "accent": "#3f8cff",
    "warn": "#e8a33d",
    "danger": "#ff5c5c",
    "demo": "#b07cff",
}

SCHEMES = {
    "red_up_green_down": {"up": "#f5445b", "down": "#12b981", "flat": "#8b9aad"},
    "green_up_red_down": {"up": "#12b981", "down": "#f5445b", "flat": "#8b9aad"},
}


def _relative_luminance(color: QColor) -> float:
    def channel(value: int) -> float:
        ratio = value / 255.0
        return ratio / 12.92 if ratio <= 0.03928 else ((ratio + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * channel(color.red())
        + 0.7152 * channel(color.green())
        + 0.0722 * channel(color.blue())
    )


def _mix(base: QColor, target: QColor, ratio: float) -> str:
    ratio = max(0.0, min(1.0, ratio))
    red = round(base.red() + (target.red() - base.red()) * ratio)
    green = round(base.green() + (target.green() - base.green()) * ratio)
    blue = round(base.blue() + (target.blue() - base.blue()) * ratio)
    return QColor(red, green, blue).name()


def _background_override(background: str) -> Dict[str, str]:
    """按自定义背景色推导面板、卡片、边框与文字颜色。"""
    color = QColor(background)
    if not color.isValid():
        return {}
    white = QColor("#ffffff")
    black = QColor("#000000")
    if _relative_luminance(color) >= 0.45:
        # 浅色背景：面板更亮、文字转深，涨跌色加深保证对比度
        return {
            "bg": color.name(),
            "bg_soft": _mix(color, black, 0.06),
            "panel": _mix(color, white, 0.62),
            "panel_alt": _mix(color, white, 0.36),
            "card": _mix(color, white, 0.80),
            "card_hover": _mix(color, white, 0.95),
            "border": _mix(color, black, 0.26),
            "border_soft": _mix(color, black, 0.14),
            "text": "#1b2430",
            "text_dim": "#45505d",
            "muted": "#6b7684",
            "accent": "#1f6feb",
            "warn": "#a86a00",
            "danger": "#c62828",
            "demo": "#7a3fc4",
            "up": "#d92b3f",
            "down": "#0a8f63",
            "flat": "#6b7684",
        }
    # 深色背景：在原色上逐层提亮
    return {
        "bg": color.name(),
        "bg_soft": _mix(color, white, 0.05),
        "panel": _mix(color, white, 0.09),
        "panel_alt": _mix(color, white, 0.03),
        "card": _mix(color, white, 0.12),
        "card_hover": _mix(color, white, 0.17),
        "border": _mix(color, white, 0.22),
        "border_soft": _mix(color, white, 0.13),
    }


def palette_for(
    scheme: str,
    background: Optional[str] = None,
    opacity: int = 100,
) -> Dict[str, str]:
    colors = dict(BASE)
    colors.update(SCHEMES.get(scheme, SCHEMES["red_up_green_down"]))
    if background:
        colors.update(_background_override(str(background)))
    colors["scheme"] = scheme if scheme in SCHEMES else "red_up_green_down"
    try:
        alpha = float(opacity) / 100.0
    except (TypeError, ValueError):
        alpha = 1.0
    colors["window_opacity"] = max(0.6, min(1.0, alpha))
    return colors


def change_color(value: Optional[float], palette: Dict[str, str]) -> str:
    if value is None:
        return palette["muted"]
    if value > 0:
        return palette["up"]
    if value < 0:
        return palette["down"]
    return palette["flat"]


def status_color(status: DataStatus, palette: Dict[str, str]) -> str:
    if status == DataStatus.LIVE:
        return palette["accent"]
    if status == DataStatus.DEMO:
        return palette["demo"]
    if status in (DataStatus.STALE, DataStatus.UNAVAILABLE):
        return palette["warn"]
    if status == DataStatus.DELAYED:
        return palette["warn"]
    return palette["muted"]


def build_stylesheet(palette: Dict[str, str]) -> str:
    return f"""
    QWidget {{
        color: {palette['text']};
        font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
        font-size: 11px;
    }}
    #RootWindow {{
        background-color: {palette['bg']};
        border: 1px solid {palette['border']};
        border-radius: 10px;
    }}
    #TopBar {{
        background-color: {palette['bg_soft']};
        border-top-left-radius: 10px;
        border-top-right-radius: 10px;
        border-bottom: 1px solid {palette['border_soft']};
    }}
    #LeftPanel, #CenterPanel, #DetailPanel {{
        background-color: {palette['panel']};
        border: 1px solid {palette['border_soft']};
        border-radius: 7px;
    }}
    #CenterPanel {{
        background-color: {palette['panel_alt']};
    }}
    #StockCard {{
        background-color: {palette['card']};
        border: 1px solid {palette['border_soft']};
        border-radius: 6px;
    }}
    #StockCard:hover {{
        background-color: {palette['card_hover']};
        border-color: {palette['border']};
    }}
    #StockCard[selected="true"] {{
        border: 1px solid {palette['accent']};
        background-color: {palette['card_hover']};
    }}
    #AddCard {{
        background-color: transparent;
        border: 1px dashed {palette['border']};
        border-radius: 6px;
        color: {palette['muted']};
    }}
    #AddCard:hover {{
        border-color: {palette['accent']};
        color: {palette['accent']};
    }}
    QPushButton#TopButton {{
        background-color: transparent;
        border: 1px solid {palette['border']};
        border-radius: 4px;
        padding: 2px 7px;
        color: {palette['text_dim']};
        font-size: 10px;
    }}
    QPushButton#TopButton:hover {{
        color: {palette['text']};
        border-color: {palette['accent']};
    }}
    QPushButton#TopButton:checked {{
        color: {palette['accent']};
        border-color: {palette['accent']};
        background-color: rgba(63, 140, 255, 0.12);
    }}
    QPushButton#TopButton[warning="true"] {{
        color: {palette['warn']};
        border-color: {palette['warn']};
    }}
    QLabel#Muted {{ color: {palette['muted']}; }}
    QLabel#Dim {{ color: {palette['text_dim']}; }}
    QLabel#ErrorChip {{
        color: {palette['warn']};
        border: 1px solid {palette['warn']};
        border-radius: 3px;
        padding: 0px 4px;
        font-size: 10px;
    }}
    QScrollArea {{ background: transparent; border: none; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QScrollBar:horizontal {{
        height: 5px; background: transparent; margin: 0px;
    }}
    QScrollBar::handle:horizontal {{
        background: {palette['border']}; border-radius: 2px; min-width: 24px;
    }}
    QScrollBar::handle:horizontal:hover {{ background: {palette['muted']}; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}
    QScrollBar:vertical {{ width: 5px; background: transparent; }}
    QScrollBar::handle:vertical {{ background: {palette['border']}; border-radius: 2px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {palette['panel_alt']};
        border: 1px solid {palette['border']};
        border-radius: 4px;
        padding: 3px 6px;
        selection-background-color: {palette['accent']};
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus {{
        border-color: {palette['accent']};
    }}
    QComboBox QAbstractItemView, QListWidget {{
        background-color: {palette['panel']};
        border: 1px solid {palette['border']};
        outline: none;
        selection-background-color: rgba(63, 140, 255, 0.18);
    }}
    QListWidget::item {{ padding: 4px 6px; }}
    QListWidget::item:hover {{ background-color: rgba(255,255,255,0.04); }}
    QTableWidget, QTableView {{
        background-color: {palette['panel_alt']};
        alternate-background-color: {palette['panel']};
        border: 1px solid {palette['border_soft']};
        border-radius: 4px;
        gridline-color: {palette['border_soft']};
        selection-background-color: rgba(63, 140, 255, 0.18);
    }}
    QTableWidget::item {{ padding: 2px 6px; }}
    QHeaderView::section {{
        background-color: {palette['bg_soft']};
        color: {palette['text_dim']};
        border: none;
        border-bottom: 1px solid {palette['border_soft']};
        padding: 3px 6px;
    }}
    QDialog {{ background-color: {palette['bg']}; }}
    QGroupBox {{
        border: 1px solid {palette['border']};
        border-radius: 6px;
        margin-top: 9px;
        padding-top: 6px;
        font-size: 11px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: {palette['text_dim']};
    }}
    QTabWidget::pane {{
        border: 1px solid {palette['border']};
        border-radius: 6px;
        top: -1px;
    }}
    QTabBar::tab {{
        background: transparent;
        color: {palette['muted']};
        padding: 6px 14px;
        border: none;
    }}
    QTabBar::tab:selected {{ color: {palette['accent']}; border-bottom: 2px solid {palette['accent']}; }}
    QPushButton {{
        background-color: {palette['card']};
        border: 1px solid {palette['border']};
        border-radius: 4px;
        padding: 4px 10px;
        color: {palette['text']};
    }}
    QPushButton:hover {{ border-color: {palette['accent']}; }}
    QPushButton:disabled {{ color: {palette['muted']}; }}
    QCheckBox {{ spacing: 6px; }}
    QToolTip {{
        background-color: {palette['bg_soft']};
        color: {palette['text']};
        border: 1px solid {palette['border']};
        padding: 4px 6px;
    }}
    QMessageBox {{ background-color: {palette['bg']}; }}
    QSplitter::handle {{ background: {palette['border']}; }}
    """


def apply_theme(
    app: QApplication,
    scheme: str,
    background: Optional[str] = None,
    opacity: int = 100,
) -> Dict[str, str]:
    palette = palette_for(scheme, background, opacity)
    font = QFont("Microsoft YaHei UI", 9)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    app.setFont(font)
    app.setStyleSheet(build_stylesheet(palette))
    return palette


def qcolor(value: str) -> QColor:
    return QColor(value)
