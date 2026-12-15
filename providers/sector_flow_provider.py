"""板块资金流：东方财富行业/概念板块实时主力净流入。

说明：
- 网页端公开接口，非官方授权 API，可能限流或调整；
- 主力净流入为行情服务商按成交单大小分类的估算值，不是交易所披露数据；
- 排序字段 f62（主力净流入），po=1 降序（净流入榜）、po=0 升序（净流出榜）；
- 解析函数为纯函数，便于单元测试。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List

from data.models import DataStatus, SectorFlow
from providers.base import ProviderError
from providers.http_client import HttpClient
from utils.formatting import to_float
from utils.logger import get_logger

logger = get_logger(__name__)

SOURCE = "东方财富"

SECTOR_URL = "https://push2.eastmoney.com/api/qt/clist/get"
REFERER = "https://quote.eastmoney.com/center/boardlist.html#boards2"
FIELDS = "f12,f14,f3,f62,f184,f66,f72,f78,f84,f204,f205,f124"
BOARD_FS = {"industry": "m:90+t:2", "concept": "m:90+t:3"}
BOARD_NAMES = {"industry": "行业板块", "concept": "概念板块"}

SECTOR_NOTE = (
"说明：板块分类与资金流来自东方财富公开接口；主力净流入=超大单+大单的估算值，"
"不是交易所披露的真实资金净流入；净流出榜按主力净流入升序排列。"
)

# 东方财富同时挂出申万二级/三级板块，同一资金池会出现“银行”/“银行Ⅱ”这类重复名称
LEVEL_SUFFIXES = ("III", "II", "IV", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ")


def sector_base_name(name: str) -> str:
    """去掉板块名的层级后缀（如“银行Ⅱ”→“银行”），用于识别重复板块。"""
    text = (name or "").strip()
    for suffix in LEVEL_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)].strip()
    return text


def _rows(payload: Any) -> List[Dict[str, Any]]:
    data = (payload or {}).get("data")
    if not isinstance(data, dict):
        return []
    diff = data.get("diff")
    if isinstance(diff, dict):
        return [row for row in diff.values() if isinstance(row, dict)]
    if isinstance(diff, list):
        return [row for row in diff if isinstance(row, dict)]
    return []


def _timestamp(value: Any) -> Any:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if seconds <= 0 or seconds > 4102444800:
        return None
    try:
        return datetime.fromtimestamp(seconds)
    except (OSError, OverflowError, ValueError):
        return None


def parse_sector_flows(payload: Any, source: str = SOURCE) -> List[SectorFlow]:
    """解析 clist 板块资金流响应；无有效行时返回空列表。"""
    items: List[SectorFlow] = []
    for row in _rows(payload):
        code = str(row.get("f12") or "").strip()
        name = str(row.get("f14") or "").strip()
        if not code or not name:
            continue
        items.append(
            SectorFlow(
                code=code,
                name=name,
                change_pct=to_float(row.get("f3")),
                main_net_inflow=to_float(row.get("f62")),
                main_net_ratio=to_float(row.get("f184")),
                super_large_net_inflow=to_float(row.get("f66")),
                large_net_inflow=to_float(row.get("f72")),
                medium_net_inflow=to_float(row.get("f78")),
                small_net_inflow=to_float(row.get("f84")),
                leader_name=str(row.get("f204") or "").strip(),
                leader_code=str(row.get("f205") or "").strip(),
                timestamp=_timestamp(row.get("f124")),
                source=source,
                data_status=DataStatus.LIVE,
            )
        )
    return items


class SectorFlowAPI:
    def __init__(self, client: HttpClient) -> None:
        self.client = client

    def get_sector_flows(
        self, kind: str = "industry", limit: int = 20, ascending: bool = False
    ) -> List[SectorFlow]:
        key = str(kind or "").strip().lower()
        if key not in BOARD_FS:
            raise ProviderError(f"不支持的板块类型：{kind}")
        wanted = max(1, min(60, int(limit)))
        # 多取一倍，留出层级重复板块（如“银行”/“银行Ⅱ”）被去重后的余量
        size = max(5, min(60, wanted * 2))
        payload = self.client.get_json(
            SECTOR_URL,
            params={
                "pn": "1",
                "pz": str(size),
                "po": "0" if ascending else "1",
                "np": "1",
                "fltt": "2",
                "invt": "2",
                "fid": "f62",
                "fs": BOARD_FS[key],
                "fields": FIELDS,
            },
            referer=REFERER,
        )
        items = parse_sector_flows(payload)
        if not items:
            raise ProviderError(f"{BOARD_NAMES[key]}资金流接口未返回数据")
        items.sort(
            key=lambda item: (
                item.main_net_inflow
                if item.main_net_inflow is not None
                else (float("-inf") if not ascending else float("inf"))
            ),
            reverse=not ascending,
        )
        deduped: List[SectorFlow] = []
        seen: set = set()
        for item in items:
            base = sector_base_name(item.name)
            if base in seen:
                continue
            seen.add(base)
            deduped.append(item)
        return deduped[:wanted]
