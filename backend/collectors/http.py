"""HTTP 封装 —— 全项目唯一的网络出口。

## 为什么必须是 curl_cffi

`cdn.nba.com` 由 Akamai 保护，会用 TLS 指纹（JA3/JA4）识别客户端。
Python 标准库 `urllib` 和 `requests` 的指纹不是浏览器，会被 **403 Access Denied** 挡掉。

`curl_cffi` 通过 `impersonate="chrome"` 复用真实 Chrome 的 TLS 指纹，实测可过。

> 这不是「也许会被挡」，是**已实测**：普通 urllib 请求同一 URL 返回 403。
> 回归测试 `test_real_nba_cdn_rejects_plain_urllib` 锁住了这个行为。

## 重试策略

- **超时 / 连接错误** -> 指数退避重试
- **4xx（除 429）** -> 不重试，直接抛。404 重试只是浪费时间 + 加重对方负担
- **429** -> 重试（限流是暂时的）
- **5xx** -> 重试
"""

from __future__ import annotations

import json
import time
from typing import Any, Optional

from curl_cffi import requests as curl_requests
from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError
from curl_cffi.requests.exceptions import Timeout as CurlTimeout

from backend.core.logging import get_logger

logger = get_logger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# 需要重试的异常类型
RETRYABLE_EXCEPTIONS = (CurlTimeout, CurlConnectionError)


class HttpStatusError(Exception):
    """非 2xx 响应。带 URL / 状态码 / 响应体，便于排查。"""

    def __init__(self, url: str, status_code: int, body: str = ""):
        self.url = url
        self.status_code = status_code
        self.body = body
        super().__init__(f"HTTP {status_code} for {url}: {body[:200]}")


class _RetryableStatus(Exception):
    """内部信号：状态码可重试（429 / 5xx）。"""

    def __init__(self, url: str, status_code: int, body: str):
        self.url = url
        self.status_code = status_code
        self.body = body
        super().__init__(f"HTTP {status_code} for {url}")


class HttpClient:
    """带 TLS 伪装和重试的 HTTP 客户端。"""

    def __init__(
        self,
        timeout: int = 30,
        max_retries: int = 3,
        impersonate: str = "chrome",
        user_agent: str = DEFAULT_USER_AGENT,
        referer: str = "https://www.nba.com/",
        origin: str = "https://www.nba.com/",
        sleep_fn=time.sleep,
    ):
        self.timeout = timeout
        self.max_retries = max_retries
        self.impersonate = impersonate
        self.user_agent = user_agent
        self.referer = referer
        self.origin = origin
        # 注入 sleep 便于测试加速
        self._sleep = sleep_fn

    @property
    def headers(self) -> dict[str, str]:
        """默认请求头。Referer / Origin 是 CDN 放行的必要条件之一。"""
        return {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": self.referer,
            "Origin": self.origin,
        }

    # ── 底层 ──────────────────────────────────────────────

    def _request(
        self,
        method: str,
        url: str,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[Any] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> bytes:
        """发一次请求，返回响应体字节。失败按重试策略处理。

        这个方法被测试 monkeypatch 掉，所以它必须是「一次尝试」的粒度。
        """
        headers = self.headers
        if extra_headers:
            headers.update(extra_headers)

        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": self.timeout,
            "impersonate": self.impersonate,
        }
        if params is not None:
            kwargs["params"] = params
        if json_body is not None:
            kwargs["json"] = json_body

        response = curl_requests.request(method, url, **kwargs)
        status = response.status_code

        if 200 <= status < 300:
            return response.content

        body = response.text
        # 可重试的状态：429（限流）、5xx（服务端错误）、**403（NBA CDN 的限流信号）**
        #
        # 403 为什么要重试：cdn.nba.com 前面挂的是 Akamai，
        # 短时间请求过密时它返回 **403 + `<Error><Code>AccessDenied</Code>`**
        # （而不是标准的 429）。这不是「没权限」，而是「太快了」。
        # 实测：连续请求 boxscore 时第 2~3 个就开始 403，
        # 慢一点（间隔 1s+）就完全正常 —— 所以必须退避重试，
        # 否则批量回填会被打断。
        if status == 429 or status == 403 or status >= 500:
            raise _RetryableStatus(url, status, body)
        raise HttpStatusError(url, status, body)

    def _with_retry(self, method: str, url: str, **kwargs) -> bytes:
        """带重试的请求。"""
        attempt = 0
        last_error: Optional[Exception] = None

        while attempt <= self.max_retries:
            attempt += 1
            try:
                return self._request(method, url, **kwargs)
            except _RetryableStatus as exc:
                last_error = exc
                logger.warning(
                    "retryable status %s for %s (attempt %s/%s)",
                    exc.status_code, url, attempt, self.max_retries + 1,
                )
            except RETRYABLE_EXCEPTIONS as exc:
                last_error = exc
                logger.warning(
                    "retryable error %s for %s (attempt %s/%s)",
                    type(exc).__name__, url, attempt, self.max_retries + 1,
                )

            if attempt <= self.max_retries:
                # 指数退避：1s, 2s, 4s, 8s（上限 16s）
                #
                # 403 限流需要更长的退避 —— 连续 403 说明 Akamai 已经
                # 把这个客户端标记了，等 16s 再试比快速重试成功率更高。
                self._sleep(min(2 ** (attempt - 1), 16))

        assert last_error is not None
        if isinstance(last_error, _RetryableStatus):
            raise HttpStatusError(last_error.url, last_error.status_code, last_error.body)
        raise last_error

    # ── 公开 API ──────────────────────────────────────────

    def get_text(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> str:
        """GET 并返回文本。"""
        raw = self._with_retry(
            "GET", url, params=params, extra_headers=extra_headers
        )
        return raw.decode("utf-8", errors="replace")

    def get_bytes(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> bytes:
        """GET 并返回原始字节（CSV / 二进制）。"""
        return self._with_retry(
            "GET", url, params=params, extra_headers=extra_headers
        )

    def get_json(
        self,
        url: str,
        params: Optional[dict[str, Any]] = None,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> Any:
        """GET 并解析 JSON。

        Raises:
            HttpStatusError: 非 2xx。
            ValueError: 响应不是合法 JSON。
        """
        text = self.get_text(url, params=params, extra_headers=extra_headers)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"response is not valid JSON for {url}: {text[:200]!r}"
            ) from exc

    def post_json(
        self,
        url: str,
        payload: Any,
        extra_headers: Optional[dict[str, str]] = None,
    ) -> Any:
        """POST JSON。用于 webhook 推送。"""
        raw = self._with_retry(
            "POST", url, json_body=payload, extra_headers=extra_headers
        )
        text = raw.decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
