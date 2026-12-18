"""向量化：OpenAI 兼容 Embeddings 接口（默认硅基流动 `BAAI/bge-m3`，原生 1024 维）。

**没 key 就不工作，但不报错**——返回 None，上层自动降级成关键词检索。
为什么这样做而不是"启动就失败"：RAG 是增强，不是主流程（§19.7.3 第三条）；
用户今天没配 key，明天配上了，代码不用改一行。

注意：`BAAI/bge-m3` 原生输出固定 1024 维，不支持自定义截断参数 `dimensions`，
请求体只传 `model / input / encoding_format`，并在返回时校验维度等于 `EMBEDDING_DIM`。
"""

import logging
from typing import Any

import httpx

from app.config import settings
from app.core.http import post_with_retry

logger = logging.getLogger(__name__)

_TIMEOUT_S = 20.0
# 一次请求最多几条，避免单批 token 过大超时
_BATCH = 20


def _endpoint() -> str:
    return f"{settings.embedding_base_url.rstrip('/')}/embeddings"


def available() -> bool:
    """开关开着 + 配了 EMBEDDING_API_KEY，整条向量链路才启动。

    `RAG_ENABLED=False` 时连外部向量服务都不该调（省一次网络往返、也省额度）。
    """
    return settings.rag_enabled and settings.embedding_api_key is not None


async def embed(texts: list[str]) -> list[list[float]] | None:
    """把一批文本变成向量。没 key 或出错返回 None（调用方据此走关键词降级）。"""
    if not available() or not texts:
        return None

    key = settings.embedding_api_key
    assert key is not None
    url = _endpoint()
    vectors: list[list[float]] = []
    headers = {"Authorization": f"Bearer {key.get_secret_value()}"}
    for start in range(0, len(texts), _BATCH):
        batch = texts[start : start + _BATCH]
        try:
            response = await post_with_retry(
                url,
                headers=headers,
                json={
                    "model": settings.embedding_model,
                    "input": batch,
                    "encoding_format": "float",
                },
                timeout=_TIMEOUT_S,
                max_retries=2,
                base_delay_s=0.25,
                retry_on_timeout=False,
            )
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
            items = sorted(payload["data"], key=lambda item: int(item.get("index", 0)))
            for item in items:
                vec = item["embedding"]
                if len(vec) != settings.embedding_dim:
                    logger.warning(
                        "embedding dim mismatch expected=%s got=%s",
                        settings.embedding_dim,
                        len(vec),
                    )
                    return None
                vectors.append(vec)
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "embedding failed: HTTPStatusError status=%s", exc.response.status_code
            )
            return None
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            logger.warning("embedding failed: %s", type(exc).__name__)
            return None
    return vectors if len(vectors) == len(texts) else None
