"""东方财富数据源实现（行情 + 分时 + 资金流 + 本地股票搜索）。"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
from providers.base import MarketDataProvider, ProviderError
from providers.http_client import HttpClient
from providers.money_flow_provider import FlowAPI, FLOW_NOTE
from providers.sector_flow_provider import SectorFlowAPI
from providers.sentiment_provider import SentimentAPI
from providers.quote_provider import (
    INDEX_SECIDS,
    QUOTE_FIELDS,
    QUOTE_URL,
    SOURCE,
    QuoteAPI,
    normalize_code,
)
from utils.logger import get_logger
from utils.paths import stock_list_cache_path

logger = get_logger(__name__)

NOTES = (
    "数据来源：东方财富网页公开行情接口（非官方授权 API，可能限流或调整）；"
    "无需 Token；行情为交易所授权转发数据，资金流为主力/超大单等分类估算；"
    "接口异常时自动降级为缓存数据并明确标注。"
)


class EastmoneyProvider(MarketDataProvider):
    name = "eastmoney"
    display_name = "东方财富公开行情接口"

    def __init__(self, settings: Dict[str, Any]) -> None:
        provider_cfg = (settings or {}).get("provider") or {}
        refresh_cfg = (settings or {}).get("refresh") or {}
        timeout = float(refresh_cfg.get("request_timeout_ms", 8000)) / 1000.0
        retries = int(refresh_cfg.get("max_retries", 2))
        self.client = HttpClient(
            timeout=timeout,
            retries=retries,
            use_system_proxy=bool(provider_cfg.get("use_system_proxy", False)),
            # 东方财富对同一 IP 的并发连接敏感，超过阈值会直接断开（RemoteDisconnected），
            # 限制在途请求数可显著提高成功率
            max_concurrency=2,
        )
        self.quote_api = QuoteAPI(self.client)
        self.flow_api = FlowAPI(self.client)
        self.sentiment_api = SentimentAPI(self.client)
        self.sector_api = SectorFlowAPI(self.client)
        self._list_lock = threading.RLock()
        self._stock_list: Optional[List[Dict[str, str]]] = None
        self._list_updated: Optional[datetime] = None

    # ------------------------------------------------------------------ 行情
    def get_index_quotes(self) -> List[Quote]:
        return self.quote_api.get_index_quotes()

    def get_stock_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        return self.quote_api.get_stock_quotes(codes)

    def get_intraday(self, code: str) -> IntradaySeries:
        return self.quote_api.get_intraday(code)

    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        return self.quote_api.get_index_intraday(secids or INDEX_SECIDS)

    def get_kline(self, code: str, period: str = "day", count: int = 120) -> KLineSeries:
        return self.quote_api.get_kline(code, period, count)

    # ------------------------------------------------------------------ 资金流
    def get_stock_money_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        return self.flow_api.get_stock_flow(code)

    def get_market_money_flow(self) -> MarketFlowSnapshot:
        return self.flow_api.get_market_flow()

    def get_market_sentiment(self) -> MarketSentiment:
        return self.sentiment_api.get_market_sentiment()

    def get_sector_flows(
        self, kind: str = "industry", limit: int = 20, ascending: bool = False
    ) -> List[SectorFlow]:
        return self.sector_api.get_sector_flows(kind, limit, ascending)

    def get_sector_flow_overview(
        self, kind: str = "industry", limit: int = 5
    ) -> Tuple[List[SectorFlow], List[SectorFlow]]:
        inflow = self.sector_api.get_sector_flows(kind, limit, ascending=False)
        outflow = self.sector_api.get_sector_flows(kind, limit, ascending=True)
        return inflow, outflow

    # ------------------------------------------------------------------ 股票列表/搜索
    def _list_file(self) -> Path:
        return stock_list_cache_path()

    def _load_cached_list(self, max_age_hours: float = 48.0) -> Optional[List[Dict[str, str]]]:
        path = self._list_file()
        if not path.exists():
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            stamp_text = payload.get("updated_at")
            items = payload.get("items")
            if not isinstance(items, list) or not items:
                return None
            stamp = datetime.fromisoformat(stamp_text) if stamp_text else None
            if stamp is not None and (datetime.now() - stamp).total_seconds() > max_age_hours * 3600:
                # 过期数据仍可作为网络失败时的兜底，但强制尝试刷新
                self._stock_list = items
                self._list_updated = stamp
                return None
            self._stock_list = items
            self._list_updated = stamp
            return items
        except (OSError, ValueError, TypeError) as exc:
            logger.warning("读取股票列表缓存失败: %s", exc)
            return None

    def _save_list(self, items: List[Dict[str, str]]) -> None:
        path = self._list_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(
                    {"updated_at": datetime.now().isoformat(timespec="seconds"), "items": items},
                    handle,
                    ensure_ascii=False,
                )
            tmp.replace(path)
            self._list_updated = datetime.now()
        except OSError as exc:
            logger.warning("保存股票列表缓存失败: %s", exc)

    def ensure_stock_list(self, force: bool = False) -> int:
        with self._list_lock:
            if not force and self._stock_list:
                return len(self._stock_list)
            if not force:
                cached = self._load_cached_list()
                if cached:
                    return len(cached)
            try:
                items = self.quote_api.get_stock_list()
                self._stock_list = items
                self._save_list(items)
                logger.info("股票列表已更新，共 %s 条", len(items))
                return len(items)
            except ProviderError as exc:
                logger.warning("更新股票列表失败: %s", exc)
                with self._list_lock:
                    if self._stock_list:
                        return len(self._stock_list)
                    cached = self._load_cached_list(max_age_hours=24 * 365)
                    if cached:
                        return len(cached)
                raise

    def search_stocks(self, keyword: str) -> List[Dict[str, str]]:
        text = (keyword or "").strip()
        if not text:
            return []
        normalized = normalize_code(text)
        needle = (normalized or text).upper()
        items = self._stock_list
        if not items:
            items = self._load_cached_list(max_age_hours=24 * 365)
        if not items:
            items = self.quote_api.get_stock_list()
            self._stock_list = items
            self._save_list(items)

        exact: List[Dict[str, str]] = []
        prefix: List[Dict[str, str]] = []
        contains: List[Dict[str, str]] = []
        for item in items:
            code = item["code"]
            name = item["name"]
            if code == needle or name == text:
                exact.append(item)
            elif code.startswith(needle) or name.upper().startswith(needle):
                prefix.append(item)
            elif needle in code or needle in name.upper():
                contains.append(item)
        return (exact + prefix + contains)[:20]

    # ------------------------------------------------------------------ 状态
    def get_provider_status(self) -> ProviderStatus:
        checked = datetime.now()
        start = datetime.now()
        ok = False
        message = ""
        latency = None
        try:
            payload = self.client.get_json(
                QUOTE_URL,
                params={
                    "fltt": 2,
                    "invt": 2,
                    "secids": "1.000001",
                    "fields": "f2,f12,f14,f124",
                },
            )
            rows = ((payload or {}).get("data") or {}).get("diff") or []
            if not rows:
                raise ProviderError("接口返回空行情")
            ok = True
            message = "连接正常，可获取 A 股实时行情"
            latency = int((datetime.now() - start).total_seconds() * 1000)
        except ProviderError as exc:
            message = str(exc)
        except Exception as exc:  # pragma: no cover - 防御性
            message = f"未知错误：{exc}"

        return ProviderStatus(
            provider=self.name,
            display_name=self.display_name,
            ok=ok,
            checked_at=checked,
            latency_ms=latency,
            message=message,
            capabilities={
                "index_quotes": ok,
                "stock_quotes": ok,
                "intraday": ok,
                "kline": ok,
                "stock_money_flow": ok,
                "market_money_flow": ok,
                "search": bool(self._stock_list),
                "realtime": ok,
            },
            notes=NOTES,
        )

    def close(self) -> None:
        self.client.close()
