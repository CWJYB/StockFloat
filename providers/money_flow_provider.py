"""东方财富资金流解析与请求。

注意：资金流向是行情服务商根据成交单大小分类的估算数据，并非交易所披露的
真实资金净流动。本模块保留统计日期与时间戳，供界面明确标注。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from data.models import (
    DailyFlow,
    DataStatus,
    MarketBreadth,
    MarketFlowSnapshot,
    MoneyFlow,
)
from providers.base import ProviderError
from providers.http_client import HttpClient
from providers.quote_provider import SOURCE, normalize_code, secid_of
from utils.formatting import to_float, to_int

FLOW_MIN_PATH = "/api/qt/stock/fflow/kline/get"
FLOW_DAY_PATH = "/api/qt/stock/fflow/daykline/get"
# 东方财富各节点数据一致，但主节点会间歇性拒绝资金流请求（RemoteDisconnected），
# 备用节点仍可正常返回；按顺序降级可显著提高资金流取数成功率。
FLOW_MIN_HOSTS = (
    "https://99.push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
    "https://push2.eastmoney.com",
    "https://82.push2.eastmoney.com",
)
FLOW_DAY_HOSTS = (
    "https://push2his.eastmoney.com",
    "https://push2delay.eastmoney.com",
)
QUOTE_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
UT = "b2884a393a59ad64002292a3e90d46a5"

FLOW_MIN_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
FLOW_DAY_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
FLOW_FIELDS1 = "f1,f2,f3,f7"

MARKET_SH_SECID = "1.000001"
MARKET_SZ_SECID = "0.399001"

FLOW_NOTE = "资金流向为行情服务商按成交单大小分类估算，非交易所披露的真实资金净流动"


def _parse_time(text: str) -> Optional[datetime]:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _klines(payload: Any) -> List[str]:
    data = (payload or {}).get("data") or {}
    if not isinstance(data, dict):
        return []
    lines = data.get("klines")
    return list(lines) if isinstance(lines, list) else []


def parse_fflow_minute(
    payload: Any, symbol: str, name: str = "", source: str = SOURCE
) -> Optional[MoneyFlow]:
    lines = _klines(payload)
    if not lines:
        return None
    data = payload.get("data") or {}
    display_name = str(data.get("name") or name or symbol)
    parts = str(lines[-1]).split(",")
    if len(parts) < 6:
        return None
    stamp = _parse_time(parts[0])
    flow = MoneyFlow(
        symbol=symbol,
        name=display_name,
        main_net_inflow=to_float(parts[1]),
        small_net_inflow=to_float(parts[2]),
        medium_net_inflow=to_float(parts[3]),
        large_net_inflow=to_float(parts[4]),
        super_large_net_inflow=to_float(parts[5]),
        net_inflow_ratio=to_float(parts[6]) if len(parts) > 6 else None,
        stat_date=stamp.date().isoformat() if stamp else None,
        timestamp=stamp,
        source=source,
        data_status=DataStatus.LIVE,
    )
    return flow


def parse_fflow_daily(
    payload: Any, symbol: str, name: str = "", source: str = SOURCE
) -> List[DailyFlow]:
    result: List[DailyFlow] = []
    for line in _klines(payload):
        parts = str(line).split(",")
        if len(parts) < 6:
            continue
        day = parts[0][:10]
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            continue
        result.append(
            DailyFlow(
                day=day,
                main_net_inflow=to_float(parts[1]),
                small_net_inflow=to_float(parts[2]),
                medium_net_inflow=to_float(parts[3]),
                large_net_inflow=to_float(parts[4]),
                super_large_net_inflow=to_float(parts[5]),
                net_inflow_ratio=to_float(parts[6]) if len(parts) > 6 else None,
            )
        )
    return result


def parse_breadth(payload: Any, source: str = SOURCE) -> Optional[MarketBreadth]:
    data = (payload or {}).get("data") or {}
    diff = data.get("diff") if isinstance(data, dict) else None
    rows = []
    if isinstance(diff, list):
        rows = [row for row in diff if isinstance(row, dict)]
    elif isinstance(diff, dict):
        rows = [row for row in diff.values() if isinstance(row, dict)]
    if not rows:
        return None
    up = down = flat = 0
    has_any = False
    for row in rows:
        row_up = to_int(row.get("f104"))
        row_down = to_int(row.get("f105"))
        row_flat = to_int(row.get("f106"))
        if row_up is None or row_down is None:
            continue
        up += row_up
        down += row_down
        flat += row_flat or 0
        has_any = True
    if not has_any:
        return None
    return MarketBreadth(
        up=up,
        down=down,
        flat=flat,
        scope="沪深两市",
        timestamp=datetime.now(),
        source=source,
        data_status=DataStatus.LIVE,
    )


def combine_daily(
    sh_daily: List[DailyFlow], sz_daily: List[DailyFlow]
) -> List[DailyFlow]:
    """按日期合并沪深两市历史资金流，仅保留两边都齐全的日期。"""
    sz_map = {item.day: item for item in sz_daily}
    merged: List[DailyFlow] = []
    for sh_item in sh_daily:
        sz_item = sz_map.get(sh_item.day)
        if sz_item is None:
            continue
        values_sh = [
            sh_item.main_net_inflow,
            sh_item.super_large_net_inflow,
            sh_item.large_net_inflow,
            sh_item.medium_net_inflow,
            sh_item.small_net_inflow,
        ]
        values_sz = [
            sz_item.main_net_inflow,
            sz_item.super_large_net_inflow,
            sz_item.large_net_inflow,
            sz_item.medium_net_inflow,
            sz_item.small_net_inflow,
        ]
        if any(value is None for value in values_sh + values_sz):
            continue
        ratio = None
        if sh_item.net_inflow_ratio is not None and sz_item.net_inflow_ratio is not None:
            ratio = (sh_item.net_inflow_ratio + sz_item.net_inflow_ratio) / 2
        merged.append(
            DailyFlow(
                day=sh_item.day,
                main_net_inflow=sum(values_sh[0:1] + values_sz[0:1]),
                super_large_net_inflow=sum(values_sh[1:2] + values_sz[1:2]),
                large_net_inflow=sum(values_sh[2:3] + values_sz[2:3]),
                medium_net_inflow=sum(values_sh[3:4] + values_sz[3:4]),
                small_net_inflow=sum(values_sh[4:5] + values_sz[4:5]),
                net_inflow_ratio=ratio,
            )
        )
    merged.sort(key=lambda item: item.day)
    return merged


class FlowAPI:
    # 东方财富对短时间内的突发请求很敏感，连续快速请求会被直接断开；
    # 请求之间留出最小间隔，可明显提高资金流取数成功率。
    MIN_REQUEST_INTERVAL = 0.25

    def __init__(self, client: HttpClient) -> None:
        self.client = client
        self._throttle_lock = threading.Lock()
        self._last_request_at = 0.0

    def _get_json(self, url: str, params: Dict[str, Any]) -> Any:
        with self._throttle_lock:
            wait = self._last_request_at + self.MIN_REQUEST_INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()
        return self.client.get_json(url, params=params, retries=0)

    def _request_hosts(
        self, hosts: Tuple[str, ...], path: str, params: Dict[str, Any]
    ) -> Any:
        """按主机顺序请求同一路径，单主机只试一次，避免超时叠加。"""
        last_error: Optional[ProviderError] = None
        for host in hosts:
            try:
                return self._get_json(f"{host}{path}", params)
            except ProviderError as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise ProviderError("资金流接口暂不可用")

    def _minute_flow(self, secid: str, symbol: str) -> Optional[MoneyFlow]:
        payload = self._request_hosts(
            FLOW_MIN_HOSTS,
            FLOW_MIN_PATH,
            {
                "secid": secid,
                "fields1": FLOW_FIELDS1,
                "fields2": FLOW_MIN_FIELDS2,
                "klt": 1,
                "lmt": 0,
                "ut": UT,
            },
        )
        return parse_fflow_minute(payload, symbol)

    def _daily_flow(self, secid: str, symbol: str) -> List[DailyFlow]:
        payload = self._request_hosts(
            FLOW_DAY_HOSTS,
            FLOW_DAY_PATH,
            {
                "secid": secid,
                "fields1": FLOW_FIELDS1,
                "fields2": FLOW_DAY_FIELDS2,
                "klt": 101,
                "lmt": 0,
                "ut": UT,
            },
        )
        return parse_fflow_daily(payload, symbol)

    def get_stock_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        normalized = normalize_code(code)
        if normalized is None:
            raise ProviderError(f"无效股票代码: {code}")
        secid = secid_of(normalized)

        flow: Optional[MoneyFlow] = None
        daily: List[DailyFlow] = []
        first_error: Optional[Exception] = None

        try:
            flow = self._minute_flow(secid, normalized)
        except ProviderError as exc:
            first_error = exc

        try:
            daily = self._daily_flow(secid, normalized)
        except ProviderError as exc:
            if first_error is None:
                first_error = exc

        if flow is None and daily:
            latest = daily[-1]
            flow = MoneyFlow(
                symbol=normalized,
                main_net_inflow=latest.main_net_inflow,
                super_large_net_inflow=latest.super_large_net_inflow,
                large_net_inflow=latest.large_net_inflow,
                medium_net_inflow=latest.medium_net_inflow,
                small_net_inflow=latest.small_net_inflow,
                net_inflow_ratio=latest.net_inflow_ratio,
                stat_date=latest.day,
                timestamp=None,
                source=SOURCE,
                data_status=DataStatus.AFTER_CLOSE,
            )

        if flow is None:
            if first_error is not None:
                raise first_error
            raise ProviderError(f"{normalized} 暂无资金流数据")

        flow.daily = daily
        recent = [item for item in daily if item.main_net_inflow is not None][-5:]
        if len(recent) == 5:
            flow.five_day_main = sum(item.main_net_inflow for item in recent)
        return flow, daily

    def get_market_flow(self) -> MarketFlowSnapshot:
        sh: Optional[MoneyFlow] = None
        sz: Optional[MoneyFlow] = None
        errors: List[str] = []

        try:
            sh = self._minute_flow(MARKET_SH_SECID, "沪市")
        except ProviderError as exc:
            errors.append(f"沪市资金流: {exc}")
        try:
            sz = self._minute_flow(MARKET_SZ_SECID, "深市")
        except ProviderError as exc:
            errors.append(f"深市资金流: {exc}")

        breadth = None
        try:
            payload = self._get_json(
                QUOTE_URL,
                {
                    "fltt": 2,
                    "invt": 2,
                    "secids": f"{MARKET_SH_SECID},{MARKET_SZ_SECID}",
                    "fields": "f12,f14,f104,f105,f106",
                    "ut": UT,
                },
            )
            breadth = parse_breadth(payload)
        except ProviderError as exc:
            errors.append(f"涨跌家数: {exc}")

        daily: List[DailyFlow] = []
        market_daily_error = ""
        try:
            sh_daily = self._daily_flow(MARKET_SH_SECID, "沪市")
            sz_daily = self._daily_flow(MARKET_SZ_SECID, "深市")
            daily = combine_daily(sh_daily, sz_daily)
        except ProviderError as exc:
            market_daily_error = str(exc)

        if sh is None and sz is None:
            if errors:
                raise ProviderError("；".join(errors))
            raise ProviderError("大盘资金流暂不可用")

        stamps = [flow.timestamp for flow in (sh, sz) if flow and flow.timestamp]
        note_parts = [FLOW_NOTE, "沪市、深市分别统计，合计仅在两边口径齐全时给出"]
        if market_daily_error:
            note_parts.append("历史大盘资金流暂不可用")
        elif not daily:
            note_parts.append("暂无可用的历史大盘资金流")

        return MarketFlowSnapshot(
            sh=sh,
            sz=sz,
            breadth=breadth,
            daily=daily,
            timestamp=max(stamps) if stamps else datetime.now(),
            source=SOURCE,
            data_status=DataStatus.LIVE if (sh and sz) else DataStatus.DELAYED,
            note="；".join(note_parts),
        )
