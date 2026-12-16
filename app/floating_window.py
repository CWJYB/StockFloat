"""顶部悬浮行情窗口：无边框、置顶、动画展开/收起与自动隐藏。"""
from __future__ import annotations

from typing import Dict, List, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.edge_trigger import compute_hotspot_zone, compute_trigger_zone
from app.theme import change_color
from app.widgets.common import ClickLabel
from app.widgets.detail_panel import DetailPanel
from app.widgets.index_row import IndexRow
from app.widgets.stock_card import (
    CARD_HEIGHT,
    CARD_WIDTH,
    COMPACT_HEIGHT,
    COMPACT_WIDTH,
    StockCard,
)
from data.models import (
    DailyFlow,
    DataStatus,
    IntradaySeries,
    KLineSeries,
    MarketFlowSnapshot,
    MarketSentiment,
    MoneyFlow,
    ProviderStatus,
    Quote,
    SectorFlow,
)
from providers.quote_provider import ALL_INDEX_SECIDS
from services.amount_tracker import AmountCompare
from services.stock_manager import MAX_WATCHLIST
from services.trading_calendar import TradingCalendar, quote_status
from utils.formatting import fmt_amount, fmt_pct, status_text

WINDOW_MIN_WIDTH = 1020
TOP_BAR_HEIGHT = 28
# 卡片密度对应的最小窗口高度，保证 3 行/2 行卡片完整显示，不依赖用户此前保存的旧高度
DENSITY_MIN_HEIGHT = {"compact": 384, "standard": 360}


def compute_window_rect(available: QRect, width: int, height: int) -> QRect:
    """根据可用屏幕区域计算居中靠上的窗口矩形（已避开顶部任务栏）。"""
    safe_width = max(WINDOW_MIN_WIDTH, int(width))
    if available.width() - 20 < safe_width:
        safe_width = max(640, available.width() - 20)
    safe_height = max(200, int(height))
    if available.height() - 40 < safe_height:
        safe_height = max(160, available.height() - 40)
    x = available.x() + (available.width() - safe_width) // 2
    y = available.y()
    return QRect(x, y, safe_width, safe_height)


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child_layout = item.layout()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif child_layout is not None:
            _clear_layout(child_layout)


class FloatingWindow(QWidget):
    settings_requested = Signal()
    add_requested = Signal()
    refresh_requested = Signal()
    hide_requested = Signal()
    market_flow_requested = Signal()
    sector_flow_requested = Signal()
    status_requested = Signal()
    selection_changed = Signal(str)
    pinned_changed = Signal(bool)
    kline_period_changed = Signal(str, str)

    def __init__(
        self,
        settings: dict,
        calendar: TradingCalendar,
        palette: dict,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.calendar = calendar
        self.palette_map = palette
        self._pinned = bool(settings.get("window", {}).get("pinned", False))
        self._lock_count = 0
        self._top_zone = QRect()
        self._anim: Optional[QPropertyAnimation] = None
        self._anim_token = 0
        self._closing = False
        self._has_shown = False

        self._index_quotes: List[Quote] = []
        self._quotes: Dict[str, Quote] = {}
        self._watchlist_trends: Dict[str, IntradaySeries] = {}
        self._index_trends: Dict[str, IntradaySeries] = {}
        self._intraday_series: Dict[str, IntradaySeries] = {}
        self._kline_series: Dict[tuple, KLineSeries] = {}
        self._flows: Dict[str, MoneyFlow] = {}
        self._daily_flows: Dict[str, List[DailyFlow]] = {}
        self._market_snapshot: Optional[MarketFlowSnapshot] = None
        self._sentiment: Optional[MarketSentiment] = None
        self._amount_compare: Optional[AmountCompare] = None
        self._sector_inflow: List[SectorFlow] = []
        self._sector_outflow: List[SectorFlow] = []
        self._selected = ""
        self._cards: Dict[str, StockCard] = {}
        self._watchlist: List[str] = []
        self._provider_status: Optional[ProviderStatus] = None
        self._error_message = ""

        self.setWindowTitle("StockFloat")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setWindowOpacity(float(palette.get("window_opacity", 1.0)))

        self._build_ui()
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._confirm_hide)

        self._cursor_timer = QTimer(self)
        self._cursor_timer.setInterval(80)
        self._cursor_timer.timeout.connect(self._check_cursor)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(30000)
        self._status_timer.timeout.connect(self._refresh_stale_status)

        window_cfg = settings.get("window", {})
        self._show_animation_ms = int(window_cfg.get("animation_ms", 160))
        self._hide_animation_ms = int(window_cfg.get("hide_animation_ms", 60))
        self._set_pin_state(self._pinned, emit=False)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.root = QWidget()
        self.root.setObjectName("RootWindow")
        outer.addWidget(self.root)
        root_layout = QVBoxLayout(self.root)
        root_layout.setContentsMargins(1, 1, 1, 1)
        root_layout.setSpacing(0)

        # 顶栏
        top = QWidget()
        top.setObjectName("TopBar")
        top.setFixedHeight(TOP_BAR_HEIGHT)
        top_layout = QHBoxLayout(top)
        top_layout.setContentsMargins(10, 2, 8, 2)
        top_layout.setSpacing(8)

        self.title_label = QLabel("StockFloat")
        self.title_label.setStyleSheet(
            f"color:{self.palette_map['accent']};font-size:13px;font-weight:700;"
        )
        self.phase_label = QLabel(self.calendar.phase_text())
        self.phase_label.setStyleSheet(f"color:{self.palette_map['muted']};font-size:10px;")
        self.market_amount_label = QLabel("沪深成交额 —")
        self.market_amount_label.setStyleSheet(
            f"color:{self.palette_map['text_dim']};font-size:10px;"
        )
        self.connection_label = QLabel("正在连接数据源…")
        self.connection_label.setStyleSheet(
            f"color:{self.palette_map['warn']};font-size:10px;"
        )
        self.demo_chip = QLabel("演示模式")
        self.demo_chip.setStyleSheet(
            f"color:{self.palette_map['demo']};border:1px solid {self.palette_map['demo']};"
            "border-radius:3px;padding:0px 4px;font-size:9px;"
        )
        self.demo_chip.setVisible(False)
        self.error_chip = ClickLabel("数据异常")
        self.error_chip.setObjectName("ErrorChip")
        self.error_chip.setVisible(False)
        self.error_chip.clicked.connect(self.status_requested.emit)

        top_layout.addWidget(self.title_label)
        top_layout.addWidget(self.phase_label)
        top_layout.addWidget(self.market_amount_label)
        top_layout.addWidget(self.connection_label)
        top_layout.addWidget(self.demo_chip)
        top_layout.addWidget(self.error_chip)
        top_layout.addStretch(1)

        self.flow_button = self._make_button("大盘资金", self.market_flow_requested.emit)
        self.sector_button = self._make_button("板块资金", self.sector_flow_requested.emit)
        self.add_button = self._make_button("添加自选", self.add_requested.emit)
        self.settings_button = self._make_button("设置", self.settings_requested.emit)
        self.pin_button = self._make_button("固定", self.toggle_pinned)
        self.pin_button.setCheckable(True)
        self.refresh_button = self._make_button("刷新", self.refresh_requested.emit)
        self.hide_button = self._make_button("收起", self.hide_requested.emit)
        for button in (
            self.flow_button,
            self.sector_button,
            self.add_button,
            self.settings_button,
            self.pin_button,
            self.refresh_button,
            self.hide_button,
        ):
            top_layout.addWidget(button)
        root_layout.addWidget(top)
        root_layout.addWidget(self._build_sector_overview())

        # 主体
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(8, 5, 8, 7)
        body_layout.setSpacing(7)
        body_layout.addWidget(self._build_left_panel())
        body_layout.addWidget(self._build_center_panel(), 1)
        self.detail_panel = DetailPanel(self.palette_map)
        self.detail_panel.setFixedWidth(358)
        self.detail_panel.period_changed.connect(self._on_kline_period_changed)
        body_layout.addWidget(self.detail_panel)
        root_layout.addWidget(body, 1)

    def _make_button(self, text: str, slot) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("TopButton")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(slot)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        return button

    def _build_sector_overview(self) -> QWidget:
        strip = QWidget()
        strip.setObjectName("SectorStrip")
        strip.setFixedHeight(38)
        strip.setStyleSheet(
            f"#SectorStrip {{ border-bottom: 1px solid {self.palette_map['border']}; }}"
            "QLabel { font-size: 9px; }"
        )
        layout = QVBoxLayout(strip)
        layout.setContentsMargins(10, 3, 8, 3)
        layout.setSpacing(1)
        self.sector_inflow_label = ClickLabel("流入前五　—")
        self.sector_outflow_label = ClickLabel("流出前五　—")
        tip = (
            "行业板块主力净流入额前五 / 后五（东方财富估算口径，60 秒刷新）；"
            "点击查看完整板块资金排行"
        )
        for label in (self.sector_inflow_label, self.sector_outflow_label):
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setFixedHeight(15)
            label.setToolTip(tip)
            label.setCursor(Qt.CursorShape.PointingHandCursor)
            label.clicked.connect(self.sector_flow_requested.emit)
            layout.addWidget(label)
        return strip

    def _build_left_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("LeftPanel")
        panel.setFixedWidth(296)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setSpacing(1)

        self.index_rows: List[IndexRow] = []
        for _ in ALL_INDEX_SECIDS:
            row = IndexRow(self.palette_map)
            self.index_rows.append(row)
            layout.addWidget(row)

        self.amount_detail_label = QLabel("沪市 + 深市成交额")
        self.amount_detail_label.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:9px;"
        )
        self.amount_detail_label.setFixedHeight(15)
        self.amount_detail_label.setToolTip(
            "统计口径：上证指数成交额（沪市）+ 深证成指成交额（深市），"
            "由行情服务商提供，可能包含各自市场全部股票。"
        )
        self.amount_compare_label = QLabel("较昨日同期：—")
        self.amount_compare_label.setFixedHeight(15)
        self.amount_compare_label.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:9px;"
        )
        self.amount_compare_label.setToolTip(
            "按分钟记录沪深合计成交额，并与上一交易日同一时间点比较；"
            "需程序在上一交易日运行过才有同期记录。"
        )
        self.market_flow_label = ClickLabel("沪深主力净流入：暂无数据")
        self.market_flow_label.setFixedHeight(15)
        self.market_flow_label.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:9px;"
        )
        self.market_flow_label.clicked.connect(self.market_flow_requested.emit)
        self.breadth_label = QLabel("涨跌家数：暂无数据")
        self.breadth_label.setFixedHeight(15)
        self.breadth_label.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:9px;"
        )
        layout.addSpacing(1)
        layout.addWidget(self.amount_detail_label)
        layout.addWidget(self.amount_compare_label)
        layout.addWidget(self.market_flow_label)
        layout.addWidget(self.breadth_label)
        layout.addStretch(1)
        return panel

    def _build_center_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("CenterPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 4, 6, 5)
        layout.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(1, 0, 1, 0)
        self.watch_title = QLabel("我的自选")
        self.watch_title.setStyleSheet(
            f"color:{self.palette_map['text_dim']};font-size:10px;font-weight:600;"
        )
        self.watch_hint = QLabel("点击卡片查看详情")
        self.watch_hint.setStyleSheet(f"color:{self.palette_map['muted']};font-size:9px;")
        header.addWidget(self.watch_title)
        header.addStretch(1)
        header.addWidget(self.watch_hint)
        layout.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_host = QWidget()
        self.cards_grid = QGridLayout(self.cards_host)
        self.cards_grid.setContentsMargins(0, 0, 0, 0)
        self.cards_grid.setHorizontalSpacing(5)
        self.cards_grid.setVerticalSpacing(5)
        self.scroll.setWidget(self.cards_host)
        layout.addWidget(self.scroll, 1)
        return panel

    # ------------------------------------------------------------------ 尺寸/屏幕
    def _current_screen(self):
        name = (self.settings.get("window") or {}).get("screen_name") or ""
        screens = QGuiApplication.screens()
        if name:
            for screen in screens:
                if screen.name() == name:
                    return screen
        return QGuiApplication.primaryScreen()

    def target_rect(self) -> QRect:
        screen = self._current_screen()
        available = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        window_cfg = self.settings.get("window") or {}
        width = int(window_cfg.get("width", 1220))
        density = str(window_cfg.get("card_density") or "compact").lower()
        min_height = DENSITY_MIN_HEIGHT.get(density, DENSITY_MIN_HEIGHT["compact"])
        height = max(int(window_cfg.get("height", 238)), min_height)
        return compute_window_rect(available, width, height)

    def trigger_zone(self) -> QRect:
        screen = self._current_screen()
        if screen is None:
            return QRect()
        available = screen.availableGeometry()
        window_cfg = self.settings.get("window") or {}
        mode = str(window_cfg.get("trigger_mode") or "hotspot").lower()
        if mode == "edge":
            return compute_trigger_zone(
                available, int(window_cfg.get("edge_trigger_px", 4))
            )
        return compute_hotspot_zone(
            available,
            int(window_cfg.get("trigger_size", 24)),
            str(window_cfg.get("trigger_position") or "left").lower(),
        )

    def set_top_zone(self, rect: QRect) -> None:
        self._top_zone = rect

    def reposition(self) -> None:
        target = self.target_rect()
        self._top_zone = self.trigger_zone()
        self.setFixedSize(target.size())
        if self.isVisible():
            self.setGeometry(target)

    # ------------------------------------------------------------------ 显示/隐藏
    def show_panel(self, animated: bool = True) -> None:
        self._cancel_hide()
        target = self.target_rect()
        self.setFixedSize(target.size())
        if self.isVisible() and self._anim is None:
            self.raise_()
            self._cursor_timer.start()
            self._status_timer.start()
            return

        if self.isVisible():
            start = self.geometry()
        else:
            start = QRect(
                target.x(), target.y() - target.height(), target.width(), target.height()
            )
        self._stop_animation()
        self.setGeometry(start)
        self.show()
        self.raise_()
        self._cursor_timer.start()
        self._status_timer.start()
        self._has_shown = True
        self._top_zone = self.trigger_zone()

        duration = self._show_animation_ms if animated else 0
        if duration <= 0 or start == target:
            self.setGeometry(target)
            return
        anim = QPropertyAnimation(self, b"geometry", self)
        anim.setDuration(duration)
        anim.setStartValue(start)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        token = self._anim_token
        anim.finished.connect(lambda: self._on_show_finished(token))
        self._anim = anim
        anim.start()

    def _on_show_finished(self, token: int) -> None:
        if token != self._anim_token:
            return
        self._anim = None
        self.raise_()

    def hide_panel(self, animated: bool = True) -> None:
        if not self.isVisible():
            return
        self._cancel_hide()
        self._cursor_timer.stop()
        self._status_timer.stop()
        self._stop_animation()
        current = self.geometry()
        end = QRect(current.x(), current.top() - current.height(), current.width(), current.height())
        duration = self._hide_animation_ms if animated else 0
        if duration <= 0:
            self.hide()
            return
        anim = QPropertyAnimation(self, b"geometry", self)
        anim.setDuration(duration)
        anim.setStartValue(current)
        anim.setEndValue(end)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        token = self._anim_token
        anim.finished.connect(lambda: self._on_hide_finished(token))
        self._anim = anim
        anim.start()

    def _on_hide_finished(self, token: int) -> None:
        if token != self._anim_token:
            return
        self._anim = None
        if not self._closing:
            self.hide()

    def _stop_animation(self) -> None:
        self._anim_token += 1
        if self._anim is not None:
            self._anim.stop()
            self._anim = None

    def _cancel_hide(self) -> None:
        if self._hide_timer.isActive():
            self._hide_timer.stop()

    def _cursor_allowed(self, cursor_pos) -> bool:
        return self.geometry().contains(cursor_pos) or self.trigger_zone().contains(cursor_pos)

    def _confirm_hide(self) -> None:
        if self._pinned or self._lock_count > 0:
            return
        if self._cursor_allowed(QCursor.pos()):
            return
        self.hide_panel()

    def _check_cursor(self) -> None:
        if self._pinned or self._lock_count > 0:
            self._cancel_hide()
            return
        if self._cursor_allowed(QCursor.pos()):
            self._cancel_hide()
            return
        if not self._hide_timer.isActive():
            delay = int((self.settings.get("window") or {}).get("auto_hide_delay_ms", 500))
            self._hide_timer.start(max(10, delay))

    def set_interaction_lock(self, locked: bool) -> None:
        if locked:
            self._lock_count += 1
            self._cancel_hide()
        else:
            self._lock_count = max(0, self._lock_count - 1)

    def toggle_pinned(self) -> None:
        self._set_pin_state(not self._pinned, emit=True)

    def _set_pin_state(self, pinned: bool, emit: bool = True) -> None:
        self._pinned = pinned
        self.pin_button.setChecked(pinned)
        self.pin_button.setText("已固定" if pinned else "固定")
        self.pin_button.setToolTip(
            "当前为固定显示，不受鼠标离开影响" if pinned else "点击固定显示，鼠标离开不再自动收起"
        )
        if pinned and emit:
            self.show_panel(animated=self.isVisible())
        self._cancel_hide()
        if emit:
            self.pinned_changed.emit(pinned)

    @property
    def pinned(self) -> bool:
        return self._pinned

    def set_closing(self, closing: bool) -> None:
        self._closing = closing

    # ------------------------------------------------------------------ 数据更新
    def set_watchlist(self, codes: List[str], selected: str) -> None:
        self._watchlist = list(codes)
        self._selected = selected
        self._rebuild_cards()
        self.set_selected(selected)

    def set_selected(self, symbol: str) -> None:
        self._selected = symbol
        for code, card in self._cards.items():
            card.set_selected(code == symbol)
        quote = self._quotes.get(symbol)
        self.detail_panel.clear()
        if quote is None:
            return
        self.detail_panel.set_quote(quote)
        series = self._intraday_series.get(symbol) or self._watchlist_trends.get(symbol)
        if series is not None:
            self.detail_panel.set_intraday(series)
        period = self.current_kline_period()
        if period != "intraday":
            cached = self._kline_series.get((symbol, period))
            if cached is not None:
                self.detail_panel.set_kline(cached)
        flow = self._flows.get(symbol)
        if flow is not None:
            self.detail_panel.set_flow(flow, self._daily_flows.get(symbol, []))
        elif quote.exchange == "HK":
            # 港股资金流由 moomoo 提供，失败时清空并显示原因
            self.detail_panel.set_flow(None)

    def _rebuild_cards(self) -> None:
        _clear_layout(self.cards_grid)
        self._cards.clear()
        density = str((self.settings.get("window") or {}).get("card_density", "compact"))
        compact = density.lower() != "standard"
        card_width, card_height = (
            (COMPACT_WIDTH, COMPACT_HEIGHT) if compact else (CARD_WIDTH, CARD_HEIGHT)
        )
        rows = 3 if compact else 2
        if not self._watchlist:
            hint = QLabel("尚未添加自选股\n点击上方“添加自选”搜索股票")
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setStyleSheet(
                f"color:{self.palette_map['muted']};font-size:10px;line-height:1.5;"
            )
            self.cards_grid.addWidget(hint, 0, 0, rows, 1)
            self.cards_host.setMinimumWidth(0)
            self.watch_title.setText("我的自选  0")
            return

        for index, code in enumerate(self._watchlist[:MAX_WATCHLIST]):
            card = StockCard(self.palette_map, compact=compact)
            card.clicked.connect(self._on_card_clicked)
            quote = self._quotes.get(code)
            if quote is not None:
                points = self._points_for(code)
                card.update_data(quote, points)
            else:
                card.name_label.setText(code)
                card.meta_label.setText(code)
            card.set_selected(code == self._selected)
            self.cards_grid.addWidget(card, index % rows, index // rows)
            self._cards[code] = card

        add_card = QFrame()
        add_card.setObjectName("AddCard")
        add_card.setFixedSize(card_width, card_height)
        add_card.setCursor(Qt.CursorShape.PointingHandCursor)
        add_layout = QVBoxLayout(add_card)
        add_layout.setContentsMargins(6, 6, 6, 6)
        add_label = QLabel("+ 添加自选")
        add_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        add_label.setStyleSheet(
            f"color:{self.palette_map['muted']};font-size:10px;border:none;"
        )
        add_layout.addWidget(add_label)
        add_card.mousePressEvent = lambda event: self.add_requested.emit()  # type: ignore[assignment]
        index = len(self._watchlist)
        self.cards_grid.addWidget(add_card, index % rows, index // rows)

        columns = (len(self._watchlist) + 1 + rows - 1) // rows
        self.cards_host.setMinimumWidth(columns * (card_width + 5))
        self.watch_title.setText(f"我的自选  {len(self._watchlist)}")

    def _points_for(self, code: str) -> List[float]:
        series = self._watchlist_trends.get(code)
        if series is None or not series.points:
            return []
        points = [point.price for point in series.points]
        if len(points) > 120:
            step = max(1, len(points) // 120)
            points = points[::step]
            points.append(series.points[-1].price)
        return points

    def _on_card_clicked(self, symbol: str) -> None:
        self.set_selected(symbol)
        self.selection_changed.emit(symbol)

    def update_indices(self, quotes: List[Quote]) -> None:
        self._index_quotes = list(quotes or [])
        for row, quote in zip(self.index_rows, self._index_quotes):
            row.update_data(quote)
        total = self._market_amount()
        if total is None:
            self.market_amount_label.setText("沪深成交额 暂无数据")
        else:
            self.market_amount_label.setText(f"沪深成交额 {fmt_amount(total)}")
        self._update_amount_tooltip()

    def _market_amount(self) -> Optional[float]:
        sh = next((q for q in self._index_quotes if q.symbol == "000001"), None)
        sz = next((q for q in self._index_quotes if q.symbol == "399001"), None)
        if sh is None or sz is None or sh.amount is None or sz.amount is None:
            return None
        return sh.amount + sz.amount

    def _update_amount_tooltip(self) -> None:
        sh = next((q for q in self._index_quotes if q.symbol == "000001"), None)
        sz = next((q for q in self._index_quotes if q.symbol == "399001"), None)
        parts = []
        if sh and sh.amount is not None:
            parts.append(f"沪市成交额：{fmt_amount(sh.amount)}")
        if sz and sz.amount is not None:
            parts.append(f"深市成交额：{fmt_amount(sz.amount)}")
        total = self._market_amount()
        parts.append(f"沪深合计：{fmt_amount(total) if total is not None else '暂无可用数据'}")
        parts.append("口径：行情服务商提供的各市场成交额，两端口径齐全才显示合计")
        text = "\n".join(parts)
        self.market_amount_label.setToolTip(text)
        self.amount_detail_label.setToolTip(text)

    def update_index_trends(self, mapping: Dict[str, IntradaySeries]) -> None:
        self._index_trends.update(mapping or {})
        for row, secid in zip(self.index_rows, ALL_INDEX_SECIDS):
            series = self._index_trends.get(secid)
            if series is None or not series.points:
                continue
            symbol = secid.split(".", 1)[1]
            quote = next((q for q in self._index_quotes if q.symbol == symbol), None)
            if quote is None:
                continue
            points = [point.price for point in series.points]
            if len(points) > 80:
                step = max(1, len(points) // 80)
                points = points[::step]
                points.append(series.points[-1].price)
            row.update_data(quote, points)

    def update_quotes(self, mapping: Dict[str, Quote]) -> None:
        self._quotes.update(mapping or {})
        for code, card in self._cards.items():
            quote = self._quotes.get(code)
            if quote is not None:
                card.update_data(quote, self._points_for(code))
        quote = self._quotes.get(self._selected)
        if quote is not None:
            self.detail_panel.set_quote(quote)

    def update_watchlist_trends(self, mapping: Dict[str, IntradaySeries]) -> None:
        self._watchlist_trends.update(mapping or {})
        for code, series in (mapping or {}).items():
            self._intraday_series.setdefault(code, series)
            card = self._cards.get(code)
            quote = self._quotes.get(code)
            if card is not None and quote is not None:
                card.update_data(quote, self._points_for(code))

    def update_intraday(self, symbol: str, series: IntradaySeries) -> None:
        self._intraday_series[symbol] = series
        if symbol == self._selected:
            self.detail_panel.set_intraday(series)

    def update_kline(self, symbol: str, period: str, series: KLineSeries) -> None:
        self._kline_series[(symbol, period)] = series
        if symbol == self._selected and period == self.current_kline_period():
            self.detail_panel.set_kline(series)

    def current_kline_period(self) -> str:
        return self.detail_panel.current_period()

    def _on_kline_period_changed(self, period: str) -> None:
        symbol = self._selected
        if not symbol:
            return
        cached = self._kline_series.get((symbol, period))
        if cached is not None:
            self.detail_panel.set_kline(cached)
        self.kline_period_changed.emit(symbol, period)

    def update_stock_flow(
        self, symbol: str, flow: Optional[MoneyFlow], daily: Optional[List[DailyFlow]] = None
    ) -> None:
        self._flows[symbol] = flow
        self._daily_flows[symbol] = list(daily or [])
        if symbol == self._selected:
            self.detail_panel.set_flow(flow, daily)

    def update_market_flow(self, snapshot: MarketFlowSnapshot) -> None:
        self._market_snapshot = snapshot
        colors = self.palette_map
        if snapshot.main_total is None:
            self.market_flow_label.setText("沪深主力净流入：暂无数据")
            self.market_flow_label.setStyleSheet(
                f"color:{colors['muted']};font-size:9px;"
            )
        else:
            color = change_color(snapshot.main_total, colors)
            self.market_flow_label.setText(
                f"沪深主力净流入 {fmt_amount(snapshot.main_total, signed=True)}"
                f"  {status_text(snapshot.data_status)}"
            )
            self.market_flow_label.setStyleSheet(
                f"color:{color};font-size:9px;font-weight:600;"
            )
        self.market_flow_label.setToolTip(
            (snapshot.note or "")
            + "\n点击查看沪深资金流明细（含超大单/大单/中单/小单与历史）"
        )
        breadth = snapshot.breadth
        # 情绪专用接口（涨跌家数 + 涨停/跌停）优先；它没有涨跌家数时才回退资金流附带的广度
        if self._sentiment is not None and self._sentiment.up is not None:
            return
        if breadth and (breadth.up is not None or breadth.down is not None):
            self.breadth_label.setText(
                f"涨跌家数 {breadth.up if breadth.up is not None else '—'} / "
                f"{breadth.down if breadth.down is not None else '—'} / "
                f"{breadth.flat if breadth.flat is not None else '—'}（沪深）"
            )
        else:
            self.breadth_label.setText("涨跌家数：暂无数据")
        self.breadth_label.setToolTip(
            f"统计范围：{(breadth.scope if breadth else '沪深两市')}\n"
            f"更新时间：{breadth.timestamp.strftime('%H:%M:%S') if breadth and breadth.timestamp else '暂无'}\n"
            f"来源：{breadth.source if breadth else '未知'}"
        )

    def update_amount_compare(self, comparison: Optional[AmountCompare]) -> None:
        self._amount_compare = comparison
        colors = self.palette_map
        if comparison is None or comparison.ratio is None:
            self.amount_compare_label.setText("较昨日同期：暂无记录")
            self.amount_compare_label.setStyleSheet(
                f"color:{colors['muted']};font-size:9px;"
            )
            note = (comparison.note if comparison else "") or "暂无同期记录"
            self.amount_compare_label.setToolTip(note)
            return
        period = "较昨日同期" if comparison.mode == "same_time" else "较昨日全天"
        text = f"{period} {comparison.ratio:+.1f}%"
        if comparison.reference_minute:
            text += f"（{comparison.reference_minute}）"
        color = change_color(comparison.ratio, colors)
        self.amount_compare_label.setText(text)
        self.amount_compare_label.setStyleSheet(
            f"color:{color};font-size:9px;font-weight:600;"
        )
        tooltip = [
            f"今日累计：{fmt_amount(comparison.current)}",
            f"对比基准：{fmt_amount(comparison.reference)}"
            f"（{comparison.reference_day} {comparison.reference_minute}）",
            "口径：沪市成交额 + 深市成交额，按分钟本地留痕，不做推算",
        ]
        if comparison.note:
            tooltip.append(comparison.note)
        self.amount_compare_label.setToolTip("\n".join(tooltip))

    def update_market_sentiment(self, sentiment: Optional[MarketSentiment]) -> None:
        self._sentiment = sentiment
        colors = self.palette_map
        if sentiment is None or (
            sentiment.up is None and sentiment.limit_up is None and sentiment.limit_down is None
        ):
            self.breadth_label.setText("涨跌家数：暂无数据")
            self.breadth_label.setToolTip("市场情绪数据暂不可用（东方财富与新浪均未返回）")
            return
        up_color = change_color(1, colors)
        down_color = change_color(-1, colors)
        parts: List[str] = []
        if sentiment.up is not None and sentiment.down is not None:
            flat = sentiment.flat if sentiment.flat is not None else 0
            parts.append(
                f'涨<b style="color:{up_color}">{sentiment.up}</b> '
                f'跌<b style="color:{down_color}">{sentiment.down}</b> 平{flat}'
            )
        else:
            parts.append("涨跌家数：暂无")
        if sentiment.limit_up is not None:
            parts.append(f'涨停<b style="color:{up_color}">{sentiment.limit_up}</b>')
        if sentiment.limit_down is not None:
            parts.append(f'跌停<b style="color:{down_color}">{sentiment.limit_down}</b>')
        self.breadth_label.setText("  ".join(parts))
        tooltip = [
            f"统计范围：{sentiment.scope}",
            f"更新时间：{sentiment.timestamp.strftime('%H:%M:%S') if sentiment.timestamp else '暂无'}",
            f"来源：{sentiment.source or '未知'}",
            f"状态：{status_text(sentiment.data_status)}",
        ]
        if sentiment.breadth_at is not None and (
            sentiment.timestamp is None
            or abs((sentiment.timestamp - sentiment.breadth_at).total_seconds()) > 60
        ):
            tooltip.append(
                f"涨跌家数更新：{sentiment.breadth_at.strftime('%H:%M:%S')}（沿用上次结果）"
            )
        if sentiment.up_ratio is not None:
            tooltip.append(f"上涨占比：{sentiment.up_ratio:.1f}%")
        if sentiment.note:
            tooltip.append(sentiment.note)
        self.breadth_label.setToolTip("\n".join(tooltip))

    def update_sector_overview(
        self, inflow: Optional[List[SectorFlow]], outflow: Optional[List[SectorFlow]]
    ) -> None:
        self._sector_inflow = [
            item for item in (inflow or []) if isinstance(item, SectorFlow)
        ]
        self._sector_outflow = [
            item for item in (outflow or []) if isinstance(item, SectorFlow)
        ]
        self._render_sector_overview()

    def _render_sector_overview(self) -> None:
        colors = self.palette_map
        self.sector_inflow_label.setText(
            self._sector_line("流入前五", self._sector_inflow, colors)
        )
        line = self._sector_line("流出前五", self._sector_outflow, colors)
        first = (self._sector_outflow or self._sector_inflow or [None])[0]
        status = getattr(first, "data_status", None)
        if status in (DataStatus.CACHED, DataStatus.STALE, DataStatus.UNAVAILABLE):
            line += (
                f'　<span style="color:{colors["warn"]}">'
                f"（{status_text(status)}）</span>"
            )
        self.sector_outflow_label.setText(line)
        if first is None:
            tip = "行业板块资金速览暂无数据；点击查看完整板块资金排行"
        else:
            tip = (
                f"更新时间：{first.timestamp.strftime('%H:%M:%S') if first.timestamp else '暂无'}"
                f"　来源：{first.source or '未知'}"
                f"　状态：{status_text(first.data_status)}\n"
                "口径：行业板块主力净流入额前五 / 后五（东方财富估算值），"
                "60 秒刷新；点击查看完整板块资金排行"
            )
        self.sector_inflow_label.setToolTip(tip)
        self.sector_outflow_label.setToolTip(tip)

    def _sector_line(self, title: str, items: List[SectorFlow], colors: dict) -> str:
        head = f'<span style="color:{colors["muted"]}">{title}</span>　'
        if not items:
            return head + f'<span style="color:{colors["muted"]}">暂无数据</span>'
        parts = []
        for item in items:
            color = change_color(item.main_net_inflow, colors)
            amount = fmt_amount(item.main_net_inflow, signed=True, digits=1)
            parts.append(f'{item.name} <b style="color:{color}">{amount}</b>')
        return head + "　".join(parts)

    @property
    def market_snapshot(self) -> Optional[MarketFlowSnapshot]:
        return self._market_snapshot

    def set_provider_status(self, status: ProviderStatus) -> None:
        self._provider_status = status
        self.connection_label.setVisible(not status.ok)
        if not status.ok:
            self.connection_label.setText("数据源连接异常")
            self.error_chip.setVisible(True)
            self.error_chip.setToolTip(
                f"数据源异常：{status.message}\n点击查看数据源状态"
            )
        else:
            self.error_chip.setVisible(False)

    def set_error(self, message: str) -> None:
        self._error_message = message
        self.error_chip.setVisible(True)
        self.error_chip.setToolTip(f"最近一次请求失败：{message}\n已尝试使用缓存数据，点击查看详情")
        if self._provider_status is None or not self._provider_status.ok:
            self.connection_label.setVisible(True)
            self.connection_label.setText("数据异常，尝试使用缓存")

    def clear_error(self) -> None:
        self._error_message = ""
        if self._provider_status is not None and self._provider_status.ok:
            self.error_chip.setVisible(False)
            self.connection_label.setVisible(False)

    def set_demo_mode(self, enabled: bool) -> None:
        self.demo_chip.setVisible(bool(enabled))

    def _refresh_stale_status(self) -> None:
        self.phase_label.setText(self.calendar.phase_text())
        for quote in self._index_quotes:
            if quote.data_status != DataStatus.DEMO:
                quote.data_status = quote_status(quote.timestamp, self.calendar.phase())
        for code, card in self._cards.items():
            quote = self._quotes.get(code)
            if quote is not None and quote.data_status != DataStatus.DEMO:
                quote.data_status = quote_status(quote.timestamp, self.calendar.phase())
                card.update_data(quote, self._points_for(code))
        selected_quote = self._quotes.get(self._selected)
        if selected_quote is not None and selected_quote.data_status != DataStatus.DEMO:
            selected_quote.data_status = quote_status(
                selected_quote.timestamp, self.calendar.phase()
            )
            self.detail_panel.set_quote(selected_quote)
        for item in self._sector_inflow + self._sector_outflow:
            if item.data_status != DataStatus.DEMO:
                item.data_status = quote_status(item.timestamp, self.calendar.phase())
        if self._sector_inflow or self._sector_outflow:
            self._render_sector_overview()

    # ------------------------------------------------------------------ 设置/事件
    def apply_settings(self, settings: dict, palette: dict) -> None:
        self.settings = settings
        self.palette_map = palette
        window_cfg = settings.get("window") or {}
        self._show_animation_ms = int(window_cfg.get("animation_ms", 160))
        self._hide_animation_ms = int(window_cfg.get("hide_animation_ms", 60))
        pinned = bool(window_cfg.get("pinned", self._pinned))
        if pinned != self._pinned:
            self._set_pin_state(pinned, emit=False)
        self.setWindowOpacity(float(palette.get("window_opacity", 1.0)))
        self._apply_palette()
        target = self.target_rect()
        self.setFixedSize(target.size())
        if self.isVisible():
            self.setGeometry(target)
        self._rebuild_cards()
        for row, quote in zip(self.index_rows, self._index_quotes):
            row.update_data(quote, None, palette)
        self.detail_panel.set_palette_map(palette)
        if self._market_snapshot is not None:
            self.update_market_flow(self._market_snapshot)
        self.phase_label.setText(self.calendar.phase_text())

    def _apply_palette(self) -> None:
        palette = self.palette_map
        self.title_label.setStyleSheet(
            f"color:{palette['accent']};font-size:13px;font-weight:700;"
        )
        self.phase_label.setStyleSheet(f"color:{palette['muted']};font-size:10px;")
        self.market_amount_label.setStyleSheet(
            f"color:{palette['text_dim']};font-size:10px;"
        )
        self.connection_label.setStyleSheet(
            f"color:{palette['warn']};font-size:10px;"
        )
        self.demo_chip.setStyleSheet(
            f"color:{palette['demo']};border:1px solid {palette['demo']};"
            "border-radius:3px;padding:0px 4px;font-size:9px;"
        )
        self.amount_detail_label.setStyleSheet(
            f"color:{palette['muted']};font-size:9px;"
        )
        self.amount_compare_label.setStyleSheet(
            f"color:{palette['muted']};font-size:9px;"
        )
        self.breadth_label.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        strip = self.sector_inflow_label.parentWidget()
        if strip is not None:
            strip.setStyleSheet(
                f"#SectorStrip {{ border-bottom: 1px solid {palette['border']}; }}"
                "QLabel { font-size: 9px; }"
            )
        self._render_sector_overview()
        self.watch_hint.setStyleSheet(f"color:{palette['muted']};font-size:9px;")
        self.watch_title.setStyleSheet(
            f"color:{palette['text_dim']};font-size:10px;font-weight:600;"
        )
        for row in getattr(self, "index_rows", []):
            row.set_palette_map(palette)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape and not self._pinned:
            self.hide_panel(animated=False)
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._closing:
            event.accept()
            return
        event.ignore()
        self.hide_panel(animated=False)
