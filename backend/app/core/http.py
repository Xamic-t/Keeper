"""全局复用外部 HTTP 连接池（LLM / Embedding / Rerank）。

避免每次请求重新做 DNS + TCP + TLS 握手（单次可省 150–400ms），
并对 429 / 5xx 补上带抖动的指数退避重试，在 FastAPI lifespan 退出时统一关闭。
"""

import asyncio
import importlib.util
import logging
import random
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_REAL_ASYNC_CLIENT = httpx.AsyncClient
_HTTP2_AVAILABLE = importlib.util.find_spec("h2") is not None
_DEFAULT_LIMITS = httpx.Limits(
    max_connections=40,
    max_keepalive_connections=20,
    keepalive_expiry=30.0,
)
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

_client: httpx.AsyncClient | None = None


def get_http_client() -> httpx.AsyncClient:
    """返回进程级复用的 `httpx.AsyncClient`（长连接池 + 自动探测 HTTP/2）。

    若单测 monkeypatch 了 `httpx.AsyncClient`，则按测试桩实例化以便无缝拦截。
    """
    global _client
    if httpx.AsyncClient is not _REAL_ASYNC_CLIENT:
        return httpx.AsyncClient(limits=_DEFAULT_LIMITS, http2=_HTTP2_AVAILABLE)
    if _client is None or _client.is_closed:
        _client = _REAL_ASYNC_CLIENT(limits=_DEFAULT_LIMITS, http2=_HTTP2_AVAILABLE)
    return _client


async def close_http_client() -> None:
    """优雅关闭全局 HTTP 连接池（在 FastAPI lifespan 退出时调用）。"""
    global _client
    if _client is not None:
        client = _client
        _client = None
        if not client.is_closed:
            await client.aclose()


def _backoff_seconds(attempt: int, base_delay_s: float) -> float:
    """带随机抖动的指数退避（防止高并发重试风暴齐刷刷撞墙）。"""
    return base_delay_s * (2**attempt) + random.uniform(0.0, base_delay_s * 0.5)


async def post_with_retry(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json: dict[str, Any] | None = None,
    timeout: float = 20.0,
    max_retries: int = 2,
    base_delay_s: float = 0.25,
    retry_on_timeout: bool = False,
) -> httpx.Response:
    """复用连接池发起 POST 请求，并在 429 / 5xx（或瞬时连接错误）时抖动退避重试。"""
    is_mocked = httpx.AsyncClient is not _REAL_ASYNC_CLIENT

    async def _send_once() -> httpx.Response:
        if is_mocked:
            async with httpx.AsyncClient(timeout=timeout) as mocked_client:
                return await mocked_client.post(url, headers=headers, json=json)
        client = get_http_client()
        return await client.post(url, headers=headers, json=json, timeout=timeout)

    for attempt in range(max_retries + 1):
        try:
            response = await _send_once()
        except httpx.TimeoutException:
            if not retry_on_timeout or attempt >= max_retries:
                raise
            delay = _backoff_seconds(attempt, base_delay_s)
            logger.warning(
                "http post timeout retry=%s/%s delay=%.2fs", attempt + 1, max_retries, delay
            )
            await asyncio.sleep(delay)
            continue
        except httpx.TransportError as exc:
            if attempt >= max_retries:
                raise
            delay = _backoff_seconds(attempt, base_delay_s)
            logger.warning(
                "http post transport error kind=%s retry=%s/%s delay=%.2fs",
                type(exc).__name__,
                attempt + 1,
                max_retries,
                delay,
            )
            await asyncio.sleep(delay)
            continue

        status_code = getattr(response, "status_code", 200)
        if status_code in _RETRYABLE_STATUS_CODES and attempt < max_retries:
            delay = _backoff_seconds(attempt, base_delay_s)
            logger.warning(
                "http post retryable status=%s retry=%s/%s delay=%.2fs",
                status_code,
                attempt + 1,
                max_retries,
                delay,
            )
            await asyncio.sleep(delay)
            continue
        return response

    raise AssertionError("unreachable")
