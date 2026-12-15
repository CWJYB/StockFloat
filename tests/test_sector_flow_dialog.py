"""板块资金窗口展示测试（offscreen）。"""
from __future__ import annotations

from datetime import datetime

from app.theme import palette_for
from app.widgets.sector_flow_dialog import SectorFlowDialog
from data.models import DataStatus, SectorFlow


def _item(name="半导体", main=2600000000, pct=2.35):
    return SectorFlow(
        code="BK1036",
        name=name,
        change_pct=pct,
        main_net_inflow=main,
        main_net_ratio=8.1,
        super_large_net_inflow=main * 0.7,
        large_net_inflow=main * 0.3,
        leader_name="北方华创",
        leader_code="002371",
        timestamp=datetime(2026, 11, 4, 11, 20),
        source="东方财富",
        data_status=DataStatus.LIVE,
    )


def test_dialog_renders_and_switches(qapp):
    dialog = SectorFlowDialog(palette_for("red_up_green_down"))
    requested = []
    dialog.refresh_requested.connect(lambda kind, asc: requested.append((kind, asc)))

    dialog.set_flows("industry", False, [_item("半导体", 2600000000), _item("电子", -1800000000, -1.2)])
    assert dialog.table.rowCount() == 2
    assert dialog.table.item(0, 1).text() == "半导体"
    assert "亿" in dialog.table.item(0, 3).text()
    assert dialog.table.item(1, 2).text().startswith("-")
    assert dialog.empty_label.isHidden() is True
    assert "东方财富" in dialog.meta_label.text()

    dialog.request_current()
    assert requested[-1] == ("industry", False)

    # 切换到概念/净流出榜时先显示加载提示，再发出新的请求
    dialog.kind_combo.setCurrentIndex(1)
    dialog.order_combo.setCurrentIndex(1)
    assert requested[-1] == ("concept", True)
    assert dialog.empty_label.isHidden() is False

    dialog.set_flows("concept", True, [])
    assert dialog.table.rowCount() == 0
    assert "暂无数据" in dialog.meta_label.text()
    dialog.accept()
