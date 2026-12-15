"""moomoo OpenAPI 港股报价（AppKey + 私钥签名）。

说明：
- 使用官方 REST 接口 `POST /api/v1.0/quote/snapshot`，需要账号具备港股实时行情权限；
- 认证走传统 API Key：请求头带 AppKey、毫秒时间戳与请求签名，签名算法支持 Ed25519 与 RSA-SHA256；
- 私钥只从本地文件读取，不写入配置、日志或缓存；私钥缺失或格式错误时明确报错；
- 返回字段与本地 Quote 模型映射见 `parse_snapshot_quote`。
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import string
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from data.models import (
    DailyFlow,
    DataStatus,
    IntradayPoint,
    IntradaySeries,
    MoneyFlow,
    Quote,
)
from providers.base import ProviderError
from providers.quote_provider import normalize_code
from utils.formatting import to_float, to_int
from utils.logger import get_logger

logger = get_logger(__name__)

SOURCE = "moomoo"
API_HOST = "https://webapi.moomoo.com"
SNAPSHOT_PATH = "/api/v1.0/quote/snapshot"
PERMISSIONS_PATH = "/api/v1.0/quote/permissions"

PERMISSION_HINT = (
    "moomoo 返回权限不足：请确认 AppKey 已授权 quote:read，"
    "且账号具备港股实时行情权限（LV1/LV2/SF）"
)


class MoomooClient:
    """最简 REST 客户端：AppKey + 私钥签名，GET/POST JSON。"""

    def __init__(
        self,
        api_key: str,
        private_key_path: str,
        timeout: float = 8.0,
        use_system_proxy: bool = True,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.private_key_path = (private_key_path or "").strip()
        self.timeout = max(2.0, float(timeout))
        self.use_system_proxy = bool(use_system_proxy)
        self._private_key: Any = None
        self._session = requests.Session()
        self._session.trust_env = self.use_system_proxy
        self._session.headers.update(
            {"Accept": "application/json", "User-Agent": "StockFloat/moomoo"}
        )

    # ------------------------------------------------------------------ 密钥
    def _key(self):
        if self._private_key is not None:
            return self._private_key
        if not self.api_key:
            raise ProviderError("未配置 moomoo AppKey")
        if not self.private_key_path:
            raise ProviderError("未配置 moomoo 私钥文件路径")
        path = Path(self.private_key_path)
        if not path.exists():
            raise ProviderError(f"moomoo 私钥文件不存在：{path}")
        try:
            data = path.read_bytes()
            self._private_key = serialization.load_pem_private_key(data, password=None)
        except Exception as exc:
            raise ProviderError(f"moomoo 私钥读取失败：{exc}") from exc
        return self._private_key

    def _sign(self, message: bytes) -> str:
        key = self._key()
        if isinstance(key, ed25519.Ed25519PrivateKey):
            signature = key.sign(message)
        elif isinstance(key, rsa.RSAPrivateKey):
            signature = key.sign(message, padding.PKCS1v15(), hashes.SHA256())
        else:
            raise ProviderError("moomoo 私钥类型不支持，仅支持 Ed25519 或 RSA")
        return base64.b64encode(signature).decode("ascii")

    # ------------------------------------------------------------------ 请求
    def request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        query = urlencode(params or {})
        body = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            if payload is not None
            else ""
        )
        body_bytes = body.encode("utf-8") if body else b""
        # 文档要求：没有请求体时 body_part 为空字符串，有请求体时用其 SHA256 小写十六进制
        body_part = hashlib.sha256(body_bytes).hexdigest() if body_bytes else ""
        timestamp = str(int(time.time() * 1000))
        # 签名原文：时间戳\n方法\n路径\n查询串\n请求体摘要，字段之间用换行连接
        message = (
            f"{timestamp}\n{method.upper()}\n{path}\n{query}\n{body_part}"
        ).encode("utf-8")
        nonce = "".join(
            secrets.choice(string.ascii_letters + string.digits) for _ in range(32)
        )
        headers = {
            "X-Api-Key": self.api_key,
            "X-Timestamp": timestamp,
            "X-Nonce": nonce,
            "Authorization": self._sign(message),
        }
        url = f"{API_HOST}{path}" + (f"?{query}" if query else "")
        try:
            response = self._session.request(
                method.upper(),
                url,
                data=body_bytes if payload is not None else None,
                headers=dict(headers, **({"Content-Type": "application/json"} if payload is not None else {})),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ProviderError(f"moomoo 网络请求失败：{exc}") from exc
        if response.status_code in (401, 403):
            detail = response.text[:200].replace("\n", " ")
            raise ProviderError(
                f"{PERMISSION_HINT}（HTTP {response.status_code}）{detail}",
                status_code=response.status_code,
            )
        if response.status_code == 429:
            raise ProviderError("moomoo 请求过于频繁", status_code=429, rate_limited=True)
        if response.status_code >= 400:
            detail = response.text[:300].replace("\n", " ")
            raise ProviderError(
                f"moomoo 请求失败 HTTP {response.status_code}：{detail}",
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderError(f"moomoo 返回格式错误：{exc}") from exc
        if not isinstance(data, dict):
            raise ProviderError("moomoo 返回格式错误")
        ret_code = to_int(data.get("ret_code"))
        if ret_code not in (0, None):
            message_text = str(data.get("ret_msg") or data.get("message") or "")
            if ret_code == -9:
                raise ProviderError(PERMISSION_HINT, rate_limited=False)
            if ret_code == -11:
                raise ProviderError("moomoo 请求过于频繁", rate_limited=True)
            raise ProviderError(f"moomoo 错误 {ret_code}：{message_text}")
        return data.get("data") or {}

    def permissions(self) -> Dict[str, Any]:
        return self.request("GET", PERMISSIONS_PATH)

    def snapshots(self, moomoo_codes: List[str]) -> List[Dict[str, Any]]:
        data = self.request("POST", SNAPSHOT_PATH, payload={"code_list": moomoo_codes})
        items = data.get("snapshot_list") if isinstance(data, dict) else None
        return [item for item in (items or []) if isinstance(item, dict)]

    def rt_data(self, symbol: str) -> IntradaySeries:
        """港股当日分时：合并各交易时段分钟点，均价按累计成交额/累计成交量计算。"""
        moomoo_code = to_moomoo_code(symbol)
        if moomoo_code is None:
            raise ProviderError(f"无效港股代码: {symbol}")
        normalized = normalize_code(symbol) or symbol
        data = self.request(
            "GET",
            f"/api/v1.0/quote/{moomoo_code}/rt-data",
            params={"request_section": "NORMAL"},
        )
        sections = data.get("section_list") or []
        points: List[IntradayPoint] = []
        pre_close: Optional[float] = None
        name = ""
        cum_volume = 0.0
        cum_turnover = 0.0
        for section in sections:
            if not isinstance(section, dict):
                continue
            name = name or str(
                section.get("sc_name") or section.get("tc_name") or ""
            ).strip()
            if pre_close is None:
                value = to_float(section.get("last_close"))
                pre_close = value if value and value > 0 else None
            for item in section.get("point_list") or []:
                if not isinstance(item, dict):
                    continue
                price = to_float(item.get("cur_price"))
                epoch_ms = to_int(item.get("time"))
                if price is None or not epoch_ms or epoch_ms <= 0:
                    continue
                try:
                    stamp = datetime.fromtimestamp(epoch_ms / 1000.0)
                except (OSError, OverflowError, ValueError):
                    continue
                volume = to_float(item.get("volume")) or 0.0
                turnover = to_float(item.get("turnover")) or 0.0
                cum_volume += volume
                cum_turnover += turnover
                avg_price = cum_turnover / cum_volume if cum_volume > 0 else None
                points.append(
                    IntradayPoint(
                        time=stamp,
                        price=price,
                        avg_price=avg_price,
                        volume=volume,
                    )
                )
        if not points:
            raise ProviderError(f"{normalized} 分时暂无数据")
        points.sort(key=lambda point: point.time)
        return IntradaySeries(
            symbol=normalized,
            name=name or normalized,
            points=points,
            pre_close=pre_close,
            is_minute_bars=True,
            source=SOURCE,
            updated_at=points[-1].time,
            data_status=DataStatus.LIVE,
        )

    def stock_money_flow(
        self, symbol: str
    ) -> Tuple[MoneyFlow, List[DailyFlow]]:
        """港股个股资金流：日内累计快照 + 近 5 日历史。"""
        moomoo_code = to_moomoo_code(symbol)
        if moomoo_code is None:
            raise ProviderError(f"无效港股代码: {symbol}")
        normalized = normalize_code(symbol) or symbol
        data = self.request(
            "GET", f"/api/v1.0/quote/{moomoo_code}/capital-flow"
        )
        flows = [item for item in (data.get("flow_list") or []) if isinstance(item, dict)]
        latest: Optional[Dict[str, Any]] = None
        for item in reversed(flows):
            if any(
                (to_float(item.get(key)) or 0.0) != 0.0
                for key in (
                    "in_flow",
                    "super_in_flow",
                    "big_in_flow",
                    "mid_in_flow",
                    "sml_in_flow",
                )
            ):
                latest = item
                break
        if latest is None:
            raise ProviderError(f"{normalized} 资金流暂无数据")

        super_flow = to_float(latest.get("super_in_flow"))
        big_flow = to_float(latest.get("big_in_flow"))
        main_flow = None
        if super_flow is not None or big_flow is not None:
            main_flow = (super_flow or 0.0) + (big_flow or 0.0)
        stamp: Optional[datetime] = None
        epoch_ms = to_int(latest.get("capital_flow_item_time"))
        if epoch_ms and epoch_ms > 0:
            try:
                stamp = datetime.fromtimestamp(epoch_ms / 1000.0)
            except (OSError, OverflowError, ValueError):
                stamp = None

        daily: List[DailyFlow] = []
        try:
            history = self.request(
                "GET",
                f"/api/v1.0/quote/{moomoo_code}/capital-flow/history",
                params={"period_type": "DAY", "count": 5},
            )
            for item in history.get("flow_list") or []:
                if not isinstance(item, dict):
                    continue
                item_ms = to_int(item.get("capital_flow_item_time"))
                if not item_ms:
                    continue
                try:
                    day = datetime.fromtimestamp(item_ms / 1000.0).date().isoformat()
                except (OSError, OverflowError, ValueError):
                    continue
                daily.append(
                    DailyFlow(
                        day=day,
                        main_net_inflow=to_float(item.get("main_in_flow")),
                        super_large_net_inflow=to_float(item.get("super_in_flow")),
                        large_net_inflow=to_float(item.get("big_in_flow")),
                        medium_net_inflow=to_float(item.get("mid_in_flow")),
                        small_net_inflow=to_float(item.get("sml_in_flow")),
                    )
                )
            daily.sort(key=lambda item: item.day)
        except ProviderError:
            daily = []

        five_day = None
        if daily:
            values = [item.main_net_inflow for item in daily if item.main_net_inflow is not None]
            if len(values) == len(daily):
                five_day = sum(values)

        flow = MoneyFlow(
            symbol=normalized,
            main_net_inflow=main_flow,
            super_large_net_inflow=super_flow,
            large_net_inflow=big_flow,
            medium_net_inflow=to_float(latest.get("mid_in_flow")),
            small_net_inflow=to_float(latest.get("sml_in_flow")),
            stat_date=stamp.date().isoformat() if stamp else None,
            timestamp=stamp,
            source=SOURCE,
            data_status=DataStatus.LIVE if stamp is not None else DataStatus.UNAVAILABLE,
            daily=daily,
            five_day_main=five_day,
        )
        return flow, daily


def to_moomoo_code(symbol: str) -> Optional[str]:
    """本地 5 位港股代码 -> moomoo 标的格式 HK.00700。"""
    normalized = normalize_code(symbol)
    if normalized is None or len(normalized) != 5:
        return None
    return f"HK.{normalized}"


def parse_snapshot_quote(item: Dict[str, Any], source: str = SOURCE) -> Optional[Quote]:
    """把 moomoo 快照转成 Quote；无法识别或不支持的市场返回 None。"""
    code_text = str(item.get("code") or "").strip().upper()
    if "." not in code_text:
        return None
    market, raw_code = code_text.split(".", 1)
    if market != "HK":
        return None
    symbol = normalize_code(raw_code)
    if symbol is None:
        return None

    last_price = to_float(item.get("last_price"))
    prev_close = to_float(item.get("prev_close_price"))
    if last_price is not None and last_price <= 0:
        last_price = None
    if prev_close is not None and prev_close <= 0:
        prev_close = None
    change = change_pct = None
    if last_price is not None and prev_close:
        change = last_price - prev_close
        change_pct = change / prev_close * 100.0

    stamp = None
    epoch_ms = to_int(item.get("update_time"))
    if epoch_ms and epoch_ms > 0:
        try:
            stamp = datetime.fromtimestamp(epoch_ms / 1000.0)
        except (OSError, OverflowError, ValueError):
            stamp = None

    name = str(
        item.get("sc_name") or item.get("tc_name") or item.get("name") or symbol
    ).strip()
    status = DataStatus.LIVE if stamp is not None else DataStatus.UNAVAILABLE
    return Quote(
        symbol=symbol,
        name=name,
        exchange="HK",
        last_price=last_price,
        pre_close=prev_close,
        open=to_float(item.get("open_price")) or None,
        high=to_float(item.get("high_price")) or None,
        low=to_float(item.get("low_price")) or None,
        change=change,
        change_pct=change_pct,
        volume=to_float(item.get("volume")),
        amount=to_float(item.get("turnover")),
        turnover_rate=to_float(item.get("turnover_rate")),
        timestamp=stamp,
        source=source,
        data_status=status,
        amount_label="港元成交额",
    )
