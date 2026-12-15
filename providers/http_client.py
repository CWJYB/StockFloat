"""HTTP 客户端：超时、有限重试、退避、限流冷却与 JSONP 解析。"""
from __future__ import annotations

import json
import random
import threading
import time
from typing import Any, Dict, Optional

import requests

from providers.base import ProviderError
from utils.logger import get_logger

logger = get_logger(__name__)

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
DEFAULT_REFERER = "https://quote.eastmoney.com/"


class HttpClient:
    def __init__(
        self,
        timeout: float = 8.0,
        retries: int = 2,
        use_system_proxy: bool = False,
        user_agent: str = DEFAULT_UA,
        max_concurrency: int = 0,
    ) -> None:
        self.timeout = max(2.0, float(timeout))
        self.retries = max(0, int(retries))
        self.use_system_proxy = bool(use_system_proxy)
        self.user_agent = user_agent
        self._local = threading.local()
        self._cooldown_until = 0.0
        self._lock = threading.Lock()
        # 部分公开接口对同一 IP 的并发连接很敏感，超过阈值会直接断开连接；
        # 用信号量把在途请求限制在固定数量内，牺牲少量并发换取成功率。
        self.max_concurrency = max(0, int(max_concurrency))
        self._gate = (
            threading.Semaphore(self.max_concurrency) if self.max_concurrency else None
        )

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            session.trust_env = self.use_system_proxy
            session.headers.update(
                {
                    "User-Agent": self.user_agent,
                    "Referer": DEFAULT_REFERER,
                    "Accept": "*/*",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                }
            )
            self._local.session = session
        return session

    @property
    def cooldown_remaining(self) -> float:
        return max(0.0, self._cooldown_until - time.time())

    def _set_cooldown(self, seconds: float) -> None:
        with self._lock:
            self._cooldown_until = max(self._cooldown_until, time.time() + seconds)

    def get_text(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        referer: Optional[str] = None,
        encoding: Optional[str] = None,
        retries: Optional[int] = None,
    ) -> str:
        if self.cooldown_remaining > 0:
            raise ProviderError(
                f"数据源限流冷却中，剩余 {self.cooldown_remaining:.0f} 秒",
                rate_limited=True,
            )

        last_error: Optional[Exception] = None
        base_retries = self.retries if retries is None else max(0, int(retries))
        attempts = base_retries + 1
        safe_url = url.split("?")[0]
        for attempt in range(attempts):
            try:
                headers = {"Referer": referer} if referer else None
                if self._gate is not None:
                    self._gate.acquire()
                try:
                    response = self._session().get(
                        url, params=params, timeout=self.timeout, headers=headers
                    )
                finally:
                    if self._gate is not None:
                        self._gate.release()
                status = response.status_code
                if status in (403, 429):
                    self._set_cooldown(30)
                    raise ProviderError(
                        f"数据源返回 {status}，可能触发限流", status_code=status, rate_limited=True
                    )
                if status >= 500:
                    raise ProviderError(f"数据源服务异常 HTTP {status}", status_code=status)
                if status >= 400:
                    raise ProviderError(f"请求失败 HTTP {status}", status_code=status)
                if encoding:
                    response.encoding = encoding
                return response.text
            except ProviderError as exc:
                last_error = exc
                if exc.rate_limited:
                    break
            except requests.RequestException as exc:
                last_error = exc
                logger.debug("请求失败(%s/%s) %s: %s", attempt + 1, attempts, safe_url, exc)
            except Exception as exc:  # pragma: no cover - 防御性
                last_error = exc
                logger.debug("请求异常(%s/%s) %s: %s", attempt + 1, attempts, safe_url, exc)

            if attempt < attempts - 1:
                time.sleep(min(4.0, 0.5 * (2 ** attempt)) + random.uniform(0.0, 0.2))

        if isinstance(last_error, ProviderError):
            raise last_error
        raise ProviderError(f"网络请求失败：{last_error}")

    def get_json(
        self,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        referer: str = "",
        retries: Optional[int] = None,
    ) -> Any:
        text = self.get_text(
            url, params=params, referer=referer, retries=retries
        ).strip()
        if not text:
            raise ProviderError("数据源返回空响应")
        if text[0] not in "[{":
            start = text.find("(")
            end = text.rfind(")")
            if start >= 0 and end > start:
                text = text[start + 1 : end].strip()
        try:
            return json.loads(text)
        except ValueError as exc:
            raise ProviderError(f"数据格式错误：{exc}") from exc

    def close(self) -> None:
        session = getattr(self._local, "session", None)
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
            self._local.session = None
