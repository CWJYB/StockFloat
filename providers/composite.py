"""组合数据源：东方财富为主，腾讯为备用，新浪为第三备用，按能力自动切换。

设计目标：
- 行情/分时/搜索 按 东方财富 -> 腾讯 -> 新浪 依次降级，避免单一接口限流导致界面空白；
- 资金流仅东方财富提供，失败时明确返回不可用，由服务层降级为缓存/暂无数据；
- 每次切换写入日志，状态接口如实报告各源的可用性。
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

from data.models import (
    DailyFlow,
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
from providers.eastmoney import NOTES as EASTMONEY_NOTES
from providers.eastmoney import EastmoneyProvider
from providers.moomoo import MoomooClient, parse_snapshot_quote, to_moomoo_code
from providers.quote_provider import (
    GLOBAL_INDEX_SECIDS,
    is_hk_code,
    normalize_code,
)
from providers.sina import NOTES as SINA_NOTES
from providers.sina import SinaProvider
from providers.tdx import TdxQuoteService
from providers.tencent import NOTES as TENCENT_NOTES
from providers.tencent import TencentProvider
from providers.yahoo import YahooIndexClient
from utils.logger import get_logger

logger = get_logger(__name__)

T = TypeVar("T")

PRIMARY_COOLDOWN_SECONDS = 45.0

COMPOSITE_NOTES = (
    "数据来源：东方财富公开行情接口（主）+ 腾讯公开行情接口（备用）+ 新浪财经公开行情接口（第三备用）。"
    "三者均为网页公开接口，非官方授权 API，可能限流或调整，无需 Token。行情为交易所授权转发数据；"
    "资金流为主力/超大单等分类估算，仅东方财富提供，接口不可用时显示缓存或“暂无可用数据”。"
)


class CompositeProvider(MarketDataProvider):
    name = "composite"
    display_name = "东方财富 + 腾讯 + 新浪（自动切换）"

    def __init__(self, settings: Dict[str, Any]) -> None:
        self.primary = EastmoneyProvider(settings)
        self.fallback = TencentProvider(settings)
        self.third = SinaProvider(settings)
        provider_cfg = (settings or {}).get("provider") or {}
        refresh_cfg = (settings or {}).get("refresh") or {}
        timeout = float(refresh_cfg.get("request_timeout_ms", 8000)) / 1000.0

        # A 股实时报价主源：通达信 7709 增量刷新（港股不支持）；默认关闭，由配置显式启用
        tdx_cfg = provider_cfg.get("tdx") or {}
        self.tdx: Optional[TdxQuoteService] = (
            TdxQuoteService(timeout=min(5.0, timeout))
            if tdx_cfg.get("enabled", False)
            else None
        )

        # 港股实时报价主源：moomoo OpenAPI，需要 AppKey + 私钥
        moomoo_cfg = provider_cfg.get("moomoo") or {}
        self.moomoo: Optional[MoomooClient] = None
        if (
            moomoo_cfg.get("enabled")
            and str(moomoo_cfg.get("api_key") or "").strip()
            and str(moomoo_cfg.get("private_key_path") or "").strip()
        ):
            self.moomoo = MoomooClient(
                api_key=str(moomoo_cfg.get("api_key") or ""),
                private_key_path=str(moomoo_cfg.get("private_key_path") or ""),
                timeout=timeout,
                # moomoo 为境外服务，默认跟随系统代理
                use_system_proxy=bool(moomoo_cfg.get("use_system_proxy", True)),
            )

        self._names: Dict[str, str] = {}
        # 环球指数迷你走势：Yahoo 分钟数据，境外服务默认跟随系统代理
        self.yahoo = YahooIndexClient(
            timeout=timeout,
            use_system_proxy=bool(
                (provider_cfg.get("yahoo") or {}).get("use_system_proxy", True)
            ),
        )
        self._primary_down_until = 0.0
        self._last_active = self.primary.name

    # ------------------------------------------------------------------ 内部
    def _primary_available(self) -> bool:
        return time.time() >= self._primary_down_until

    def _mark_primary_down(self) -> None:
        self._primary_down_until = time.time() + PRIMARY_COOLDOWN_SECONDS

    def _call(
        self,
        label: str,
        primary_fn: Callable[[], T],
        fallback_fn: Callable[[], T],
        third_fn: Optional[Callable[[], T]] = None,
        allow_fallback: bool = True,
    ) -> T:
        providers: List[Tuple[MarketDataProvider, Callable[[], T]]] = [
            (self.primary, primary_fn)
        ]
        if allow_fallback:
            providers.append((self.fallback, fallback_fn))
            if third_fn is not None:
                providers.append((self.third, third_fn))

        errors: List[str] = []
        for provider, fn in providers:
            if provider is self.primary and not self._primary_available():
                errors.append("东方财富冷却中")
                continue
            try:
                result = fn()
                self._last_active = provider.name
                return result
            except ProviderError as exc:
                errors.append(f"{provider.display_name}：{exc}")
                logger.warning("%s：%s 失败（%s）", label, provider.display_name, exc)
                if provider is self.primary:
                    self._mark_primary_down()
                continue
        raise ProviderError(
            "；".join(errors) or "所有数据源均不可用", rate_limited=True
        )

    # ------------------------------------------------------------------ 行情
    def _remember_names(self, quotes) -> None:
        for quote in quotes:
            name = getattr(quote, "name", "")
            symbol = getattr(quote, "symbol", "")
            if symbol and name and name != symbol:
                self._names[symbol] = name

    def _tdx_quotes(self, codes: List[str]) -> Optional[Dict[str, Quote]]:
        """通达信 A 股报价；覆盖全部请求代码才返回，否则交给备用源补齐。"""
        if self.tdx is None or not codes:
            return None
        names = {
            code: self._names.get(normalize_code(code) or "", "")
            for code in codes
        }
        try:
            quotes = self.tdx.fetch(codes, names)
        except ProviderError as exc:
            logger.warning("自选股报价：通达信失败（%s）", exc)
            return None
        if not quotes:
            return None
        self._remember_names(quotes.values())
        missing = [
            code
            for code in codes
            if (normalize_code(code) or code) not in quotes
        ]
        if missing:
            return None
        # 通达信行情不带名称：仅对仍显示代码的标的用腾讯补一次名称并缓存
        unnamed = [
            symbol for symbol, quote in quotes.items() if quote.name == symbol
        ]
        if unnamed:
            try:
                extra = self.fallback.get_stock_quotes(unnamed)
            except ProviderError:
                extra = {}
            for symbol, quote in extra.items():
                if quote.name and quote.name != symbol:
                    self._names[symbol] = quote.name
                    quotes[symbol].name = quote.name
                    if self.tdx is not None:
                        self.tdx.remember_name(symbol, quote.name)
        return quotes

    def _a_share_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        quotes = self._tdx_quotes(codes)
        if quotes is not None:
            return quotes
        result = self._call(
            "自选股报价",
            lambda: self.primary.get_stock_quotes(codes),
            lambda: self.fallback.get_stock_quotes(codes),
            lambda: self.third.get_stock_quotes(codes),
        )
        self._remember_names(result.values())
        return result

    def _hk_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        if self.moomoo is not None:
            try:
                moomoo_codes = [code for code in (to_moomoo_code(item) for item in codes) if code]
                if moomoo_codes:
                    quotes: Dict[str, Quote] = {}
                    for item in self.moomoo.snapshots(moomoo_codes):
                        quote = parse_snapshot_quote(item)
                        if quote is not None:
                            quotes[quote.symbol] = quote
                    if quotes:
                        self._remember_names(quotes.values())
                        return quotes
            except ProviderError as exc:
                logger.warning("港股报价：moomoo 失败（%s）", exc)
        # 降级：新浪 -> 腾讯（不经过东方财富，避免港股请求触发主源冷却）
        last_error: Optional[ProviderError] = None
        for provider in (self.third, self.fallback):
            try:
                quotes = provider.get_stock_quotes(codes)
                if quotes:
                    self._remember_names(quotes.values())
                    return quotes
            except ProviderError as exc:
                last_error = exc
        raise last_error or ProviderError("港股报价暂不可用")

    def get_index_quotes(self) -> List[Quote]:
        quotes: List[Quote] = []
        if self.tdx is not None:
            try:
                quotes = self.tdx.fetch_indices()
            except ProviderError as exc:
                logger.warning("大盘指数：通达信失败（%s）", exc)
        if not quotes:
            quotes = self._call(
                "大盘指数",
                self.primary.get_index_quotes,
                self.fallback.get_index_quotes,
                self.third.get_index_quotes,
            )
        # 环球指数（日经225 / 韩国综合）只有新浪公开源稳定可用：
        # moomoo 的 JP/KR/GI 权限为 NONE，东方财富全球指数接口当前被拒绝
        try:
            quotes = list(quotes) + self.third.get_global_indices()
        except ProviderError as exc:
            logger.warning("环球指数：新浪失败（%s）", exc)
        self._remember_names(quotes)
        return quotes

    def get_stock_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        hk_codes = [code for code in codes if is_hk_code(code)]
        a_codes = [code for code in codes if not is_hk_code(code)]
        result: Dict[str, Quote] = {}
        errors: List[str] = []
        if hk_codes:
            try:
                result.update(self._hk_quotes(hk_codes))
            except ProviderError as exc:
                errors.append(f"港股：{exc}")
        if a_codes:
            try:
                result.update(self._a_share_quotes(a_codes))
            except ProviderError as exc:
                errors.append(f"A股：{exc}")
        if not result:
            raise ProviderError("；".join(errors) or "自选股报价暂不可用", rate_limited=True)
        return result

    def get_intraday(self, code: str) -> IntradaySeries:
        if is_hk_code(code):
            if self.moomoo is not None:
                try:
                    return self.moomoo.rt_data(code)
                except ProviderError as exc:
                    logger.warning("%s 港股分时：moomoo 失败（%s）", code, exc)
        elif self.tdx is not None:
            try:
                name = self._names.get(normalize_code(code) or "", "")
                return self.tdx.fetch_minute(code, name)
            except ProviderError as exc:
                logger.warning("%s 分时：通达信失败（%s）", code, exc)
        return self._call(
            f"{code} 分时",
            lambda: self.primary.get_intraday(code),
            lambda: self.fallback.get_intraday(code),
            lambda: self.third.get_intraday(code),
        )

    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        result: Dict[str, IntradaySeries] = {}
        a_secids = [secid for secid in secids if str(secid) not in GLOBAL_INDEX_SECIDS]
        g_secids = [secid for secid in secids if str(secid) in GLOBAL_INDEX_SECIDS]

        if self.tdx is not None and a_secids:
            for secid in a_secids:
                symbol = str(secid).split(".")[-1]
                name = self._names.get(symbol) or ""
                try:
                    result[secid] = self.tdx.fetch_minute(symbol, name)
                except ProviderError:
                    continue
        missing = [secid for secid in a_secids if secid not in result]
        if missing:
            try:
                result.update(
                    self._call(
                        "指数分时",
                        lambda: self.primary.get_index_intraday(missing),
                        lambda: self.fallback.get_index_intraday(missing),
                        lambda: self.third.get_index_intraday(missing),
                    )
                )
            except ProviderError as exc:
                logger.warning("指数分时：备用源失败（%s）", exc)

        # 环球指数只有 Yahoo 提供分钟走势；失败时仅缺少迷你图，不影响报价
        for secid in g_secids:
            symbol = str(secid).split(".")[-1]
            try:
                result[secid] = self.yahoo.get_intraday(symbol)
            except ProviderError as exc:
                logger.warning("环球指数分时：Yahoo 失败（%s）", exc)

        if not result:
            raise ProviderError("指数分时暂不可用")
        return result

    # ------------------------------------------------------------------ 日/周 K 线
    def get_kline(self, code: str, period: str = "day", count: int = 120) -> KLineSeries:
        if self.tdx is not None and not is_hk_code(code):
            try:
                return self.tdx.fetch_kline(code, period, count)
            except ProviderError as exc:
                logger.warning("%s K线：通达信失败（%s）", code, exc)
        return self._call(
            f"{code} {'周' if str(period).startswith('w') else '日'}K",
            lambda: self.primary.get_kline(code, period, count),
            lambda: self.fallback.get_kline(code, period, count),
            lambda: self.third.get_kline(code, period, count),
        )

    # ------------------------------------------------------------------ 资金流（主源 + 新浪备用）
    def get_stock_money_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        if is_hk_code(code) and self.moomoo is not None:
            try:
                flow, daily = self.moomoo.stock_money_flow(code)
                if not flow.name:
                    flow.name = self._names.get(normalize_code(code) or "", "")
                return flow, daily
            except ProviderError as exc:
                logger.warning("%s 港股资金流：moomoo 失败（%s）", code, exc)
        error: Optional[ProviderError] = None
        if self._primary_available():
            try:
                return self.primary.get_stock_money_flow(code)
            except ProviderError as exc:
                self._mark_primary_down()
                error = exc
                logger.warning("%s 东方财富资金流不可用：%s", code, exc)
        else:
            error = ProviderError("东方财富资金流接口暂不可用")
        try:
            return self.third.get_stock_money_flow(code)
        except ProviderError as exc:
            logger.warning("%s 新浪资金流不可用：%s", code, exc)
        raise error

    def get_market_money_flow(self) -> MarketFlowSnapshot:
        # 资金流有独立的多主机降级，且端口与行情不同，不随行情主源冷却而跳过
        try:
            return self.primary.get_market_money_flow()
        except ProviderError as exc:
            # 资金流端点失败不代表行情主源不可用；若在此标记冷却，
            # 会让涨跌家数、板块资金等只有东方财富提供的数据被一并拖垮。
            logger.warning("大盘资金流不可用：%s", exc)
            raise

    # ------------------------------------------------------------------ 市场情绪
    def get_market_sentiment(self) -> MarketSentiment:
        """东方财富涨跌家数/涨停池为主，失败时降级新浪涨跌停统计（无涨跌家数）。

        涨跌家数只有东方财富提供，因此不因其他接口的失败而跳过主源尝试。
        """
        errors: List[str] = []
        try:
            return self.primary.get_market_sentiment()
        except ProviderError as exc:
            errors.append(f"{self.primary.display_name}：{exc}")
            logger.warning("市场情绪：东方财富不可用（%s）", exc)
        try:
            return self.third.get_market_sentiment()
        except ProviderError as exc:
            errors.append(f"{self.third.display_name}：{exc}")
            logger.warning("市场情绪：新浪备用不可用（%s）", exc)
        raise ProviderError("；".join(errors) or "市场情绪数据暂不可用", rate_limited=True)

    # ------------------------------------------------------------------ 板块资金
    def get_sector_flows(
        self, kind: str = "industry", limit: int = 20, ascending: bool = False
    ) -> List[SectorFlow]:
        """仅东方财富提供板块资金；失败时如实报错，不误伤行情主源冷却。

        板块资金端点与行情不同，不因行情主源冷却而跳过，否则会长期显示暂无。
        """
        try:
            return self.primary.get_sector_flows(kind, limit, ascending)
        except ProviderError as exc:
            logger.warning("板块资金不可用：%s", exc)
            raise

    def get_sector_flow_overview(
        self, kind: str = "industry", limit: int = 5
    ) -> Tuple[List[SectorFlow], List[SectorFlow]]:
        try:
            return self.primary.get_sector_flow_overview(kind, limit)
        except ProviderError as exc:
            logger.warning("板块资金速览不可用：%s", exc)
            raise

    # ------------------------------------------------------------------ 搜索
    def search_stocks(self, keyword: str) -> List[Dict[str, str]]:
        """合并主源本地列表与腾讯在线搜索，补足 ETF 与港股结果。"""
        text = (keyword or "").strip()
        if not text:
            return []
        merged: List[Dict[str, str]] = []
        seen = set()
        errors: List[str] = []
        providers = []
        if self._primary_available():
            providers.append(self.primary)
        providers.append(self.fallback)
        for provider in providers:
            try:
                items = provider.search_stocks(text)
            except ProviderError as exc:
                errors.append(f"{provider.display_name}：{exc}")
                if provider is self.primary:
                    self._mark_primary_down()
                continue
            for item in items or []:
                code = str(item.get("code") or "")
                if not code or code in seen:
                    continue
                seen.add(code)
                merged.append(item)
        if not merged:
            if errors:
                raise ProviderError("；".join(errors))
            return []

        needle = text.upper()

        def rank(item: Dict[str, str]) -> int:
            code = str(item.get("code") or "")
            name = str(item.get("name") or "")
            if code == text or name == text:
                return 0
            if code.startswith(text) or name.upper().startswith(needle):
                return 1
            if text in name or needle in code:
                return 2
            return 3

        merged.sort(key=rank)
        return merged[:20]

    def ensure_stock_list(self, force: bool = False) -> int:
        try:
            return self.primary.ensure_stock_list(force=force)
        except ProviderError as exc:
            logger.warning("股票列表主源不可用：%s", exc)
            return 0

    # ------------------------------------------------------------------ 状态
    def get_provider_status(self) -> ProviderStatus:
        checked = datetime.now()
        start = datetime.now()
        primary_status = self.primary.get_provider_status()
        latency = int((datetime.now() - start).total_seconds() * 1000)

        if primary_status.ok:
            self._primary_down_until = 0.0
            self._last_active = self.primary.name
            return ProviderStatus(
                provider=self.name,
                display_name=self.display_name,
                ok=True,
                checked_at=checked,
                latency_ms=primary_status.latency_ms or latency,
                message="东方财富连接正常；接口异常时自动切换腾讯备用源",
                capabilities=dict(primary_status.capabilities),
                notes=COMPOSITE_NOTES,
            )

        fallback_status = self.fallback.get_provider_status()
        if fallback_status.ok:
            self._mark_primary_down()
            self._last_active = self.fallback.name
            capabilities = dict(primary_status.capabilities)
            capabilities.update(
                {
                    "index_quotes": True,
                    "stock_quotes": True,
                    "intraday": True,
                    "kline": True,
                    "stock_money_flow": False,
                    "market_money_flow": False,
                    "search": True,
                    "realtime": True,
                }
            )
            return ProviderStatus(
                provider=self.name,
                display_name=self.display_name,
                ok=True,
                checked_at=checked,
                latency_ms=fallback_status.latency_ms,
                message=(
                    "东方财富暂不可用，已切换腾讯备用源；"
                    "资金流暂无数据，行情/分时/搜索正常"
                ),
                capabilities=capabilities,
                notes=COMPOSITE_NOTES + " 当前使用备用源：" + TENCENT_NOTES,
            )

        third_status = self.third.get_provider_status()
        if third_status.ok:
            self._mark_primary_down()
            self._last_active = self.third.name
            return ProviderStatus(
                provider=self.name,
                display_name=self.display_name,
                ok=True,
                checked_at=checked,
                latency_ms=third_status.latency_ms,
                message=(
                    "东方财富与腾讯均不可用，已切换新浪第三备用源；"
                    "资金流暂无数据，行情/分时正常"
                ),
                capabilities={
                    "index_quotes": True,
                    "stock_quotes": True,
                    "intraday": True,
                    "kline": True,
                    "stock_money_flow": False,
                    "market_money_flow": False,
                    "search": False,
                    "realtime": True,
                },
                notes=COMPOSITE_NOTES + " 当前使用第三备用源：" + SINA_NOTES,
            )

        return ProviderStatus(
            provider=self.name,
            display_name=self.display_name,
            ok=False,
            checked_at=checked,
            latency_ms=latency,
            message=(
                f"东方财富：{primary_status.message}；腾讯备用：{fallback_status.message}；"
                f"新浪备用：{third_status.message}"
            ),
            capabilities={
                "index_quotes": False,
                "stock_quotes": False,
                "intraday": False,
                "kline": False,
                "stock_money_flow": False,
                "market_money_flow": False,
                "search": False,
                "realtime": False,
            },
            notes=COMPOSITE_NOTES + " " + EASTMONEY_NOTES,
        )

    def close(self) -> None:
        for provider in (self.primary, self.fallback, self.third):
            try:
                provider.close()
            except Exception:  # pragma: no cover - 防御性
                pass
        if self.tdx is not None:
            try:
                self.tdx.close()
            except Exception:  # pragma: no cover - 防御性
                pass
        try:
            self.yahoo.close()
        except Exception:  # pragma: no cover - 防御性
            pass
