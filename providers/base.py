"""数据源抽象接口：界面与服务层只依赖这里的方法。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Tuple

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


class ProviderError(Exception):
    """数据源请求失败。"""

    def __init__(self, message: str, status_code: int = None, rate_limited: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.rate_limited = rate_limited


class MarketDataProvider(ABC):
    name = "base"
    display_name = "未命名数据源"

    @abstractmethod
    def get_index_quotes(self) -> List[Quote]:
        raise NotImplementedError

    @abstractmethod
    def get_stock_quotes(self, codes: List[str]) -> Dict[str, Quote]:
        raise NotImplementedError

    @abstractmethod
    def get_intraday(self, code: str) -> IntradaySeries:
        raise NotImplementedError

    @abstractmethod
    def get_index_intraday(self, secids: List[str]) -> Dict[str, IntradaySeries]:
        raise NotImplementedError

    def get_kline(self, code: str, period: str = "day", count: int = 120) -> KLineSeries:
        """日/周 K 线；未实现的源明确报错，交由组合数据源降级。"""
        raise ProviderError(f"{self.display_name}未提供日/周 K 线")

    @abstractmethod
    def get_stock_money_flow(self, code: str) -> Tuple[MoneyFlow, List[DailyFlow]]:
        raise NotImplementedError

    @abstractmethod
    def get_market_money_flow(self) -> MarketFlowSnapshot:
        raise NotImplementedError

    def get_market_sentiment(self) -> MarketSentiment:
        """涨跌家数、涨停/跌停家数；未实现的源明确报错，交由组合数据源降级。"""
        raise ProviderError(f"{self.display_name}未提供市场情绪数据")

    def get_sector_flows(
        self, kind: str = "industry", limit: int = 20, ascending: bool = False
    ) -> List[SectorFlow]:
        """板块资金流；仅东方财富提供，未实现的源明确报错。"""
        raise ProviderError(f"{self.display_name}未提供板块资金数据")

    def get_sector_flow_overview(
        self, kind: str = "industry", limit: int = 5
    ) -> Tuple[List[SectorFlow], List[SectorFlow]]:
        """板块资金速览：净流入前 N 与净流出前 N；默认源不提供。"""
        raise ProviderError(f"{self.display_name}未提供板块资金速览")

    @abstractmethod
    def search_stocks(self, keyword: str) -> List[Dict[str, str]]:
        raise NotImplementedError

    @abstractmethod
    def get_provider_status(self) -> ProviderStatus:
        raise NotImplementedError

    def ensure_stock_list(self, force: bool = False) -> int:
        """预热股票列表，返回可用条目数（可选实现）。"""
        return 0

    def close(self) -> None:
        pass
