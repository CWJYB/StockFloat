"""设置窗口：自选管理、刷新间隔、窗口、配色、数据源、开机启动、缓存与日志。"""
from __future__ import annotations

import os
import threading
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.floating_window import DENSITY_MIN_HEIGHT
from providers.moomoo import MoomooClient
from providers.quote_provider import normalize_code
from services.market_service import MarketService
from services.stock_manager import MAX_WATCHLIST, StockManager
from data.storage import SettingsStore
from utils import autostart
from utils.logger import get_logger
from utils.paths import APP_VERSION, build_timestamp, log_dir

logger = get_logger(__name__)


class SettingsWindow(QDialog):
    settings_applied = Signal(dict)
    # moomoo 权限自检在工作线程完成后回传文案，避免阻塞界面
    moomoo_test_done = Signal(str)

    def __init__(
        self,
        store: SettingsStore,
        manager: StockManager,
        service: MarketService,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.manager = manager
        self.service = service
        self._loading = True
        self._saving = False
        self._test_connected = False
        self.setWindowTitle("StockFloat 设置")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setModal(True)
        self.resize(640, 580)
        self.moomoo_test_done.connect(self._on_moomoo_test_done)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_watchlist_tab(), "自选股票")
        self.tabs.addTab(self._build_refresh_tab(), "刷新")
        self.tabs.addTab(self._build_window_tab(), "窗口与系统")
        self.tabs.addTab(self._build_appearance_tab(), "外观")
        self.tabs.addTab(self._build_provider_tab(), "数据源")
        layout.addWidget(self.tabs, 1)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        self.save_button = QPushButton("保存设置")
        self.save_button.setDefault(True)
        close_button = QPushButton("保存并关闭")
        buttons.addStretch(1)
        buttons.addWidget(self.save_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self.save_button.clicked.connect(self._on_save_clicked)
        close_button.clicked.connect(self._save_and_close)
        self._load()

    # ------------------------------------------------------------------ 自选
    def _build_watchlist_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        self.stock_list = QListWidget()
        layout.addWidget(self.stock_list, 1)

        controls = QGridLayout()
        controls.setHorizontalSpacing(6)
        self.symbol_edit = QLineEdit()
        self.symbol_edit.setPlaceholderText("输入 6 位 A 股/ETF 或 5 位港股代码，例如 600519 / 510300 / 00700")
        self.symbol_edit.returnPressed.connect(self._add_symbol)
        add_button = QPushButton("按代码添加")
        add_button.clicked.connect(self._add_symbol)
        remove_button = QPushButton("删除")
        remove_button.clicked.connect(self._remove_selected)
        up_button = QPushButton("上移")
        up_button.clicked.connect(lambda: self._move(-1))
        down_button = QPushButton("下移")
        down_button.clicked.connect(lambda: self._move(1))
        search_button = QPushButton("按名称/代码搜索添加")
        search_button.clicked.connect(self._open_search)
        controls.addWidget(self.symbol_edit, 0, 0, 1, 2)
        controls.addWidget(add_button, 0, 2)
        controls.addWidget(remove_button, 0, 3)
        controls.addWidget(search_button, 1, 0, 1, 2)
        controls.addWidget(up_button, 1, 2)
        controls.addWidget(down_button, 1, 3)
        layout.addLayout(controls)
        hint = QLabel(
            f"自选股最多 {MAX_WATCHLIST} 只；保存后立即生效，重启后自动恢复。"
        )
        hint.setObjectName("Muted")
        layout.addWidget(hint)
        return page

    # ------------------------------------------------------------------ 刷新
    def _build_refresh_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(4, 8, 12, 4)
        self.refresh_map: Dict[str, QSpinBox] = {}
        pairs = [
            ("quote_interval_ms", "自选股报价间隔（秒）", 2, 120, 1),
            ("index_interval_ms", "大盘指数间隔（秒）", 2, 120, 1),
            ("intraday_interval_ms", "选中股分时更新（秒）", 5, 300, 1),
            ("trends_interval_ms", "自选迷你走势间隔（秒）", 15, 600, 1),
            ("stock_flow_interval_ms", "个股资金流间隔（秒）", 10, 600, 1),
            ("market_flow_interval_ms", "大盘资金流间隔（秒）", 10, 600, 1),
            ("request_timeout_ms", "请求超时（毫秒）", 2000, 60000, 500),
        ]
        for key, label, minimum, maximum, step in pairs:
            spin = QSpinBox()
            spin.setRange(minimum, maximum)
            spin.setSingleStep(step)
            self.refresh_map[key] = spin
            form.addRow(label, spin)
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 6)
        self.retries_spin.setSuffix(" 次")
        self.retries_spin.setSpecialValueText("不重试")
        form.addRow("失败重试次数", self.retries_spin)
        note = QLabel(
            "实际执行仍服从数据源调用频率与限流；A 股午休与收盘后会自动降低或停止轮询，"
            "连续失败时自动退避。"
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        form.addRow("", note)
        return page

    # ------------------------------------------------------------------ 窗口与系统
    def _build_window_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(4, 8, 12, 4)

        self.auto_hide_spin = QSpinBox()
        self.auto_hide_spin.setRange(10, 5000)
        self.auto_hide_spin.setSingleStep(50)
        self.auto_hide_spin.setSuffix(" 毫秒")
        form.addRow("鼠标离开后自动收起延迟", self.auto_hide_spin)

        self.trigger_mode_combo = QComboBox()
        self.trigger_mode_combo.addItem("小热区（推荐：隐蔽，需停留）", "hotspot")
        self.trigger_mode_combo.addItem("顶部整条边缘（旧方式：易误触）", "edge")
        self.trigger_mode_combo.currentIndexChanged.connect(self._on_trigger_mode_changed)
        form.addRow("展开触发方式", self.trigger_mode_combo)

        self.trigger_position_combo = QComboBox()
        self.trigger_position_combo.addItem("右上角", "right")
        self.trigger_position_combo.addItem("左上角", "left")
        self.trigger_position_combo.addItem("顶部居中", "center")
        form.addRow("小热区位置", self.trigger_position_combo)

        self.trigger_size_spin = QSpinBox()
        self.trigger_size_spin.setRange(12, 160)
        self.trigger_size_spin.setSuffix(" 像素")
        form.addRow("小热区边长", self.trigger_size_spin)

        self.dwell_spin = QSpinBox()
        self.dwell_spin.setRange(0, 2000)
        self.dwell_spin.setSingleStep(100)
        self.dwell_spin.setSuffix(" 毫秒")
        self.dwell_spin.setSpecialValueText("移入即展开")
        form.addRow("热区停留时间", self.dwell_spin)

        self.edge_spin = QSpinBox()
        self.edge_spin.setRange(1, 20)
        self.edge_spin.setSuffix(" 像素")
        form.addRow("顶部整条触发区厚度", self.edge_spin)

        trigger_note = QLabel(
            "小热区只有在鼠标停留达到设定时间后才展开，鼠标划过头顶不会误触发，也更不容易被旁人察觉；"
            "顶部整条边缘模式覆盖整个屏幕宽度，移动鼠标时容易误触。"
        )
        trigger_note.setObjectName("Muted")
        trigger_note.setWordWrap(True)
        trigger_note.setMaximumWidth(420)
        form.addRow("", trigger_note)

        self.anim_spin = QSpinBox()
        self.anim_spin.setRange(0, 500)
        self.anim_spin.setSuffix(" 毫秒")
        form.addRow("展开动画时长", self.anim_spin)

        self.hide_anim_spin = QSpinBox()
        self.hide_anim_spin.setRange(0, 500)
        self.hide_anim_spin.setSuffix(" 毫秒")
        self.hide_anim_spin.setSpecialValueText("立即收起")
        form.addRow("收起动画时长", self.hide_anim_spin)

        self.screen_combo = QComboBox()
        form.addRow("默认显示器", self.screen_combo)

        self.density_combo = QComboBox()
        self.density_combo.addItem("紧凑（小卡片，每列 3 张）", "compact")
        self.density_combo.addItem("标准（大卡片，每列 2 张）", "standard")
        form.addRow("自选卡片密度", self.density_combo)

        self.width_spin = QSpinBox()
        self.width_spin.setRange(640, 3000)
        self.width_spin.setSuffix(" 像素")
        form.addRow("窗口宽度", self.width_spin)

        self.height_spin = QSpinBox()
        self.height_spin.setRange(200, 800)
        self.height_spin.setSuffix(" 像素")
        form.addRow("窗口高度", self.height_spin)

        self.pinned_check = QCheckBox("启动后固定显示（不受鼠标离开影响）")
        self.autostart_check = QCheckBox("开机启动（仅在勾选并保存后写入启动项）")
        form.addRow("", self.pinned_check)
        form.addRow("", self.autostart_check)

        data_dir_row = QWidget()
        data_dir_layout = QHBoxLayout(data_dir_row)
        data_dir_layout.setContentsMargins(0, 0, 0, 0)
        data_dir_layout.setSpacing(8)
        self.data_dir_label = QLabel(str(log_dir().parent))
        self.data_dir_label.setObjectName("Muted")
        self.data_dir_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.data_dir_label.setMaximumWidth(330)
        self.data_dir_label.setToolTip(str(log_dir().parent))
        open_dir_button = QPushButton("打开目录")
        open_dir_button.clicked.connect(self._open_data_dir)
        data_dir_layout.addWidget(self.data_dir_label, 1)
        data_dir_layout.addWidget(open_dir_button)
        form.addRow("本地数据目录", data_dir_row)

        data_dir_hint = QLabel(
            "数据目录固定为上述路径（可用环境变量 STOCKFLOAT_HOME 指定其他磁盘），"
            "配置、缓存与日志都保存在这里，便于备份或迁移。"
        )
        data_dir_hint.setObjectName("Muted")
        data_dir_hint.setWordWrap(True)
        data_dir_hint.setMaximumWidth(420)
        form.addRow("", data_dir_hint)

        self.version_label = QLabel(f"v{APP_VERSION}（构建 {build_timestamp()}）")
        self.version_label.setObjectName("Muted")
        form.addRow("版本", self.version_label)
        self._on_trigger_mode_changed()

        # 该页设置项较多，放入滚动区域，避免小屏或高 DPI 下被裁切
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _on_trigger_mode_changed(self) -> None:
        hotspot = str(self.trigger_mode_combo.currentData() or "hotspot") == "hotspot"
        self.trigger_position_combo.setEnabled(hotspot)
        self.trigger_size_spin.setEnabled(hotspot)
        self.dwell_spin.setEnabled(hotspot)
        self.edge_spin.setEnabled(not hotspot)

    # ------------------------------------------------------------------ 外观
    def _build_appearance_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setContentsMargins(4, 8, 12, 4)

        self._custom_background = "#0a0e13"
        self.background_combo = QComboBox()
        for label, value in [
            ("默认深黑", ""),
            ("深灰", "#1b1e23"),
            ("深蓝灰", "#101a27"),
            ("墨绿灰", "#101a16"),
            ("浅灰", "#e9edf2"),
            ("米白", "#f4f0e7"),
        ]:
            self.background_combo.addItem(label, value)
        self.background_combo.addItem("自定义颜色…", "custom")
        self.background_combo.currentIndexChanged.connect(self._on_background_changed)
        form.addRow("背景颜色", self.background_combo)

        custom_row = QWidget()
        custom_layout = QHBoxLayout(custom_row)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        custom_layout.setSpacing(8)
        self.bg_swatch = QLabel()
        self.bg_swatch.setFixedSize(54, 20)
        self.bg_button = QPushButton("选择颜色…")
        self.bg_button.clicked.connect(self._choose_background)
        custom_layout.addWidget(self.bg_swatch)
        custom_layout.addWidget(self.bg_button)
        custom_layout.addStretch(1)
        form.addRow("自定义颜色", custom_row)

        self.opacity_spin = QSpinBox()
        self.opacity_spin.setRange(60, 100)
        self.opacity_spin.setSuffix(" %")
        form.addRow("窗口不透明度", self.opacity_spin)

        self.scheme_combo = QComboBox()
        self.scheme_combo.addItem("红涨绿跌（A 股默认）", "red_up_green_down")
        self.scheme_combo.addItem("绿涨红跌", "green_up_red_down")
        form.addRow("涨跌配色", self.scheme_combo)

        note = QLabel(
            "背景颜色只影响悬浮行情面板，设置窗口始终保持不透明。选择浅色背景时文字与涨跌色会自动加深；"
            "不透明度低于 100% 时整块面板半透明，数值与图表同步变淡。保存后立即生效。"
        )
        note.setObjectName("Muted")
        note.setWordWrap(True)
        form.addRow("", note)
        self._update_bg_preview()
        return page

    def _on_background_changed(self) -> None:
        data = self.background_combo.currentData()
        if data != "custom" and data:
            self._custom_background = str(data)
        self._update_bg_preview()

    def _choose_background(self) -> None:
        color = QColorDialog.getColor(
            QColor(self._custom_background), self, "选择悬浮窗背景颜色"
        )
        if color.isValid():
            self._custom_background = color.name()
            index = self.background_combo.findData("custom")
            self.background_combo.setCurrentIndex(index)
            self._update_bg_preview()

    def _update_bg_preview(self) -> None:
        data = self.background_combo.currentData()
        color = self._custom_background if data == "custom" else (data or "#0a0e13")
        if QColor(color).isValid():
            self.bg_swatch.setStyleSheet(
                f"background-color:{color};border:1px solid #808080;border-radius:3px;"
            )
        custom_selected = data == "custom"
        self.bg_button.setEnabled(custom_selected)
        self.bg_swatch.setToolTip(f"当前背景色：{color}")

    # ------------------------------------------------------------------ 数据源
    def _build_provider_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        group = QGroupBox("数据源")
        form = QFormLayout(group)
        form.setContentsMargins(8, 10, 12, 8)
        self.provider_name_label = QLabel(self.service.provider.display_name)
        form.addRow("当前数据源", self.provider_name_label)
        self.source_note = QLabel("")
        self.source_note.setWordWrap(True)
        self.source_note.setObjectName("Muted")
        form.addRow("说明", self.source_note)

        self.system_proxy_check = QCheckBox(
            "使用系统代理（默认关闭，避免系统代理导致接口代理错误）"
        )
        form.addRow("网络", self.system_proxy_check)

        self.token_edit = QLineEdit()
        self.token_edit.setPlaceholderText(
            "东方财富公开接口无需 Token；如需配置可在此填写"
        )
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Token", self.token_edit)

        self.demo_check = QCheckBox("演示模式（本地模拟数据，仅用于无网络测试界面）")
        form.addRow("", self.demo_check)
        layout.addWidget(group)

        realtime = QGroupBox("实时报价主源")
        realtime_form = QFormLayout(realtime)
        realtime_form.setContentsMargins(8, 10, 12, 8)
        self.tdx_check = QCheckBox(
            "A 股使用通达信实时行情（7709 增量推送，失败时自动降级腾讯/新浪）"
        )
        realtime_form.addRow("A 股", self.tdx_check)
        self.moomoo_check = QCheckBox(
            "港股使用 moomoo 实时行情（需账号具备港股实时行情权限）"
        )
        realtime_form.addRow("港股", self.moomoo_check)
        self.moomoo_key_edit = QLineEdit()
        self.moomoo_key_edit.setPlaceholderText("moomoo 控制台创建的 AppKey")
        realtime_form.addRow("AppKey", self.moomoo_key_edit)
        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(6)
        self.moomoo_key_path_edit = QLineEdit()
        self.moomoo_key_path_edit.setPlaceholderText(
            "AppKey 对应的 Ed25519 / RSA 私钥 PEM 文件"
        )
        key_row.addWidget(self.moomoo_key_path_edit, 1)
        browse_button = QPushButton("选择…")
        browse_button.clicked.connect(self._browse_moomoo_key)
        key_row.addWidget(browse_button)
        realtime_form.addRow("私钥文件", key_row)
        self.moomoo_test_button = QPushButton("测试 moomoo 权限")
        self.moomoo_test_button.clicked.connect(self._test_moomoo)
        realtime_form.addRow("", self.moomoo_test_button)
        self.moomoo_test_result = QLabel("")
        self.moomoo_test_result.setWordWrap(True)
        self.moomoo_test_result.setObjectName("Muted")
        realtime_form.addRow("", self.moomoo_test_result)
        layout.addWidget(realtime)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        test_button = QPushButton("测试数据源连接")
        test_button.clicked.connect(self._test_connection)
        buttons.addWidget(test_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.provider_test_result = QLabel("")
        self.provider_test_result.setWordWrap(True)
        self.provider_test_result.setObjectName("Muted")
        layout.addWidget(self.provider_test_result)

        ops = QHBoxLayout()
        ops.setContentsMargins(0, 0, 0, 0)
        ops.setSpacing(8)
        clear_cache_button = QPushButton("清空行情缓存")
        clear_cache_button.clicked.connect(self._clear_cache)
        open_log_button = QPushButton("打开日志目录")
        open_log_button.clicked.connect(self._open_log)
        ops.addWidget(clear_cache_button)
        ops.addWidget(open_log_button)
        ops.addStretch(1)
        layout.addLayout(ops)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 加载/保存
    def _refresh_screens(self) -> None:
        self.screen_combo.clear()
        self.screen_combo.addItem("主显示器", "")
        for screen in QGuiApplication.screens():
            self.screen_combo.addItem(screen.name(), screen.name())

    def _load(self) -> None:
        self._loading = True
        data = self.store.data
        refresh = data.get("refresh") or {}
        for key, spin in self.refresh_map.items():
            if key == "request_timeout_ms":
                spin.setValue(int(refresh.get(key, 8000)))
            else:
                spin.setValue(int(refresh.get(key, 4000)) // 1000)
        self.retries_spin.setValue(int(refresh.get("max_retries", 2)))

        win = data.get("window") or {}
        self.auto_hide_spin.setValue(int(win.get("auto_hide_delay_ms", 500)))
        mode = str(win.get("trigger_mode") or "hotspot").lower()
        mode_index = self.trigger_mode_combo.findData(mode)
        self.trigger_mode_combo.setCurrentIndex(max(0, mode_index))
        position = str(win.get("trigger_position") or "left").lower()
        position_index = self.trigger_position_combo.findData(position)
        self.trigger_position_combo.setCurrentIndex(max(0, position_index))
        self.trigger_size_spin.setValue(int(win.get("trigger_size", 24)))
        self.dwell_spin.setValue(int(win.get("trigger_dwell_ms", 400)))
        self.edge_spin.setValue(int(win.get("edge_trigger_px", 4)))
        self._on_trigger_mode_changed()
        self.anim_spin.setValue(int(win.get("animation_ms", 160)))
        self.hide_anim_spin.setValue(int(win.get("hide_animation_ms", 60)))
        self.width_spin.setValue(int(win.get("width", 1220)))
        density = str(win.get("card_density") or "compact").lower()
        min_height = DENSITY_MIN_HEIGHT.get(density, DENSITY_MIN_HEIGHT["compact"])
        self.height_spin.setValue(max(int(win.get("height", 238)), min_height))
        density_index = self.density_combo.findData(density)
        self.density_combo.setCurrentIndex(max(0, density_index))
        self.pinned_check.setChecked(bool(win.get("pinned", False)))
        self.autostart_check.setChecked(autostart.is_enabled())
        self._refresh_screens()
        index = self.screen_combo.findData(str(win.get("screen_name", "")))
        self.screen_combo.setCurrentIndex(max(0, index))

        appearance = data.get("appearance") or {}
        background = str(appearance.get("background") or "")
        background_index = self.background_combo.findData(background)
        if background_index < 0:
            if QColor(background).isValid():
                self._custom_background = background
            background_index = self.background_combo.findData("custom")
        self.background_combo.setCurrentIndex(max(0, background_index))
        try:
            opacity = int(appearance.get("window_opacity", 100))
        except (TypeError, ValueError):
            opacity = 100
        self.opacity_spin.setValue(max(60, min(100, opacity)))
        self._update_bg_preview()

        scheme = appearance.get("color_scheme", "red_up_green_down")
        scheme_index = self.scheme_combo.findData(scheme)
        self.scheme_combo.setCurrentIndex(scheme_index if scheme_index >= 0 else 0)

        provider = data.get("provider") or {}
        self.system_proxy_check.setChecked(bool(provider.get("use_system_proxy", False)))
        self.token_edit.setText(str(provider.get("token") or ""))
        self.demo_check.setChecked(bool(provider.get("demo", False)))

        tdx = provider.get("tdx") or {}
        self.tdx_check.setChecked(bool(tdx.get("enabled", True)))
        moomoo = provider.get("moomoo") or {}
        self.moomoo_check.setChecked(bool(moomoo.get("enabled", False)))
        self.moomoo_key_edit.setText(str(moomoo.get("api_key") or ""))
        self.moomoo_key_path_edit.setText(str(moomoo.get("private_key_path") or ""))

        for code in self.manager.watchlist:
            self._append_stock(code)
        self._loading = False

    def _append_stock(self, code: str) -> None:
        item = QListWidgetItem(code)
        item.setData(Qt.ItemDataRole.UserRole, code)
        item.setToolTip("选中后可使用下方“上移/下移/删除”按钮调整顺序")
        self.stock_list.addItem(item)

    def set_provider_notes(self, notes: str) -> None:
        if notes:
            self.source_note.setText(notes)

    def _on_save_clicked(self) -> None:
        self._save(show_message=True)

    def _save_and_close(self) -> None:
        if self._save(show_message=False):
            self.accept()

    def reject(self) -> None:
        # 关闭按钮、窗口 X 或 Esc 也自动保存，避免修改被丢弃
        if not self._saving:
            self._save(show_message=False)
        super().reject()

    def _save(self, show_message: bool = True) -> bool:
        if self._saving:
            return False
        self._saving = True
        try:
            return self._save_inner(show_message)
        finally:
            self._saving = False

    def _save_inner(self, show_message: bool) -> bool:
        data = self.store.data
        if not isinstance(data, dict):
            data = dict(self.store.data or {})
            self.store.data = data
        refresh = data.setdefault("refresh", {})
        for key, spin in self.refresh_map.items():
            if key == "request_timeout_ms":
                refresh[key] = spin.value()
            else:
                refresh[key] = spin.value() * 1000
        refresh["max_retries"] = self.retries_spin.value()
        data["refresh"] = refresh

        win = data.setdefault("window", {})
        win["auto_hide_delay_ms"] = self.auto_hide_spin.value()
        win["trigger_mode"] = str(self.trigger_mode_combo.currentData() or "hotspot")
        win["trigger_position"] = str(self.trigger_position_combo.currentData() or "left")
        win["trigger_size"] = self.trigger_size_spin.value()
        win["trigger_dwell_ms"] = self.dwell_spin.value()
        win["edge_trigger_px"] = self.edge_spin.value()
        win["animation_ms"] = self.anim_spin.value()
        win["hide_animation_ms"] = self.hide_anim_spin.value()
        win["screen_name"] = str(self.screen_combo.currentData() or "")
        win["width"] = self.width_spin.value()
        density = str(self.density_combo.currentData() or "compact")
        win["height"] = max(
            self.height_spin.value(), DENSITY_MIN_HEIGHT.get(density, DENSITY_MIN_HEIGHT["compact"])
        )
        win["card_density"] = density
        win["pinned"] = self.pinned_check.isChecked()
        data["window"] = win

        appearance = data.setdefault("appearance", {})
        appearance["color_scheme"] = str(
            self.scheme_combo.currentData() or "red_up_green_down"
        )
        background_choice = self.background_combo.currentData()
        if background_choice == "custom":
            appearance["background"] = self._custom_background
        else:
            appearance["background"] = str(background_choice or "")
        appearance["window_opacity"] = int(self.opacity_spin.value())
        data["appearance"] = appearance

        provider = data.setdefault("provider", {})
        provider["use_system_proxy"] = self.system_proxy_check.isChecked()
        provider["token"] = self.token_edit.text().strip()
        provider["demo"] = self.demo_check.isChecked()
        provider["tdx"] = {"enabled": self.tdx_check.isChecked()}
        provider["moomoo"] = {
            "enabled": self.moomoo_check.isChecked(),
            "api_key": self.moomoo_key_edit.text().strip(),
            "private_key_path": self.moomoo_key_path_edit.text().strip(),
        }
        data["provider"] = provider

        codes: List[str] = []
        for index in range(self.stock_list.count()):
            item = self.stock_list.item(index)
            code = str(item.data(Qt.ItemDataRole.UserRole) or "")
            code = normalize_code(code) or ""
            if code and code not in codes:
                codes.append(code)
        data["watchlist"] = codes
        selected = self.manager.selected
        if selected not in codes:
            selected = codes[0] if codes else ""
        data["selected_symbol"] = selected

        if not self.store.save():
            if show_message:
                QMessageBox.warning(
                    self,
                    "设置保存失败",
                    f"无法写入配置文件：\n{self.store.path}\n\n"
                    f"请检查文件是否只读、目录权限或磁盘空间。\n日志目录：{log_dir()}",
                )
            return False

        desired = self.autostart_check.isChecked()
        if desired != autostart.is_enabled():
            ok, message = autostart.set_enabled(desired)
            if not ok:
                QMessageBox.warning(self, "开机启动设置失败", message)
            self.autostart_check.setChecked(autostart.is_enabled())

        self.settings_applied.emit(dict(data))
        if show_message:
            QMessageBox.information(
                self,
                "设置已保存",
                "设置已保存并生效。\n自选股列表与界面设置会在下次启动时自动恢复。",
            )
        return True

    # ------------------------------------------------------------------ 动作
    def _add_symbol(self) -> None:
        text = self.symbol_edit.text().strip()
        code = normalize_code(text)
        if code is None:
            QMessageBox.warning(self, "无效代码", "请输入 6 位 A 股代码（如 600519 或 000001）。")
            return
        if code in self.manager.watchlist:
            QMessageBox.information(self, "已在自选", "该股票已在自选列表。")
            return
        if len(self.manager.watchlist) >= MAX_WATCHLIST:
            QMessageBox.warning(self, "自选已满", f"自选股最多 {MAX_WATCHLIST} 只。")
            return
        self.manager.add(code, select=False)
        self._append_stock(code)
        self.symbol_edit.clear()
        self.symbol_edit.setFocus()

    def _remove_selected(self) -> None:
        item = self.stock_list.currentItem()
        if item is None:
            return
        code = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not code:
            return
        self.manager.remove(code)
        self.stock_list.takeItem(self.stock_list.row(item))

    def _move(self, delta: int) -> None:
        item = self.stock_list.currentItem()
        if item is None:
            return
        row = self.stock_list.row(item)
        target = row + delta
        if target < 0 or target >= self.stock_list.count():
            return
        code = str(item.data(Qt.ItemDataRole.UserRole) or "")
        self.stock_list.takeItem(row)
        self.stock_list.insertItem(target, item)
        self.stock_list.setCurrentRow(target)
        self.manager.move(code, delta)

    def _open_search(self) -> None:
        from app.widgets.search_dialog import SearchDialog

        dialog = SearchDialog(self.service, self.manager, self)
        dialog.exec()
        existing = set()
        for index in range(self.stock_list.count()):
            item = self.stock_list.item(index)
            existing.add(str(item.data(Qt.ItemDataRole.UserRole) or ""))
        for code in self.manager.watchlist:
            if code not in existing:
                self._append_stock(code)

    def _test_connection(self) -> None:
        if self.demo_check.isChecked():
            self.provider_test_result.setText(
                "演示模式已勾选：保存后使用本地模拟数据，不会发起真实请求。"
            )
            return
        self.provider_test_result.setText("正在发起数据源连接测试…")
        self._connect_test_signal()
        self.service.check_provider_status()

    def _connect_test_signal(self) -> None:
        if self._test_connected:
            return
        self.service.provider_status.connect(self._on_provider_test)
        self._test_connected = True

    def _disconnect_test_signal(self) -> None:
        if not self._test_connected:
            return
        self._test_connected = False
        try:
            self.service.provider_status.disconnect(self._on_provider_test)
        except (RuntimeError, TypeError):
            pass

    def _on_provider_test(self, status) -> None:
        self._disconnect_test_signal()
        if status.ok:
            checked = (
                status.checked_at.strftime("%H:%M:%S") if status.checked_at else "未知"
            )
            self.provider_test_result.setText(
                f"连接正常：{status.message}（延迟 {status.latency_ms}ms，{checked}）"
            )
        else:
            self.provider_test_result.setText(f"连接异常：{status.message}")

    # ------------------------------------------------------------ moomoo 权限
    def _browse_moomoo_key(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 moomoo 私钥",
            "",
            "PEM 私钥 (*.pem *.key *.txt);;所有文件 (*)",
        )
        if path:
            self.moomoo_key_path_edit.setText(path)

    def _test_moomoo(self) -> None:
        api_key = self.moomoo_key_edit.text().strip()
        key_path = self.moomoo_key_path_edit.text().strip()
        if not api_key or not key_path:
            self.moomoo_test_result.setText("请先填写 AppKey 并选择私钥文件")
            return
        self.moomoo_test_button.setEnabled(False)
        self.moomoo_test_result.setText("正在连接 moomoo 并查询行情权限…")

        def worker() -> None:
            try:
                client = MoomooClient(api_key, key_path, timeout=8)
                data = client.permissions()
                granted = bool(data.get("open_api_granted"))
                markets = data.get("markets") or []
                hk = next(
                    (
                        market
                        for market in markets
                        if isinstance(market, dict) and market.get("market") == "HK"
                    ),
                    None,
                )
                items = (hk or {}).get("items") or []
                levels = [
                    f"{item.get('key')}={item.get('level')}"
                    for item in items
                    if isinstance(item, dict)
                ]
                text = "moomoo 连接正常"
                if not granted:
                    text += "；但 OpenAPI 尚未授权（open_api_granted=false）"
                text += "；港股权限：" + ("、".join(levels) if levels else "未返回")
                text += "。延时权限显示为 NONE，需要 LV1/LV2/SF 才能实时。"
            except Exception as exc:  # noqa: BLE001 - 需把失败原因展示给用户
                text = f"moomoo 测试失败：{exc}"
            self.moomoo_test_done.emit(text)

        threading.Thread(target=worker, daemon=True).start()

    def _on_moomoo_test_done(self, text: str) -> None:
        self.moomoo_test_button.setEnabled(True)
        self.moomoo_test_result.setText(text)

    def _clear_cache(self) -> None:
        try:
            self.service.cache.clear()
        except Exception as exc:  # pragma: no cover
            logger.warning("清空缓存失败: %s", exc)
            QMessageBox.warning(self, "清空缓存", f"清空缓存失败：{exc}")
            return
        QMessageBox.information(self, "清空缓存", "已清空本机行情缓存。")

    def _open_data_dir(self) -> None:
        path = log_dir().parent
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:  # pragma: no cover
            QMessageBox.information(self, "数据目录", f"{path}\n{exc}")

    def _open_log(self) -> None:
        path = log_dir()
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except Exception as exc:  # pragma: no cover
            QMessageBox.information(self, "日志目录", f"{path}\n{exc}")

    def done(self, result: int) -> None:  # noqa: D401
        self._disconnect_test_signal()
        super().done(result)
