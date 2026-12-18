"""可选轻量化 Cross-Encoder 二阶段重排（specs/12-rag.md，ARCHITECTURE §23.13）。

默认 `RERANK_ENABLED=False`，零额外网络延迟；
开启时默认复用硅基流动 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` 调 `BAAI/bge-reranker-v2-m3`。
任何未启用、缺 Key、超时或上游错误均静默返回 `None`，由调用方无缝回退到混合融合排序。
"""

import logging
from collections.abc import Sequence
from typing import Any

import httpx

from app.config import settings
from app.core.http import post_with_retry

logger = logging.getLogger(__name__)


def _base_url() -> str:
    return (settings.rerank_base_url or settings.embedding_base_url).rstrip("/")


def _api_key() -> str | None:
    if settings.rerank_api_key is not None:
        return settings.rerank_api_key.get_secret_value()
    # 未单独配 RERANK_API_KEY 且与 Embedding 同源时自动复用
    if (
        settings.embedding_api_key is not None
        and _base_url() == settings.embedding_base_url.rstrip("/")
    ):
        return settings.embedding_api_key.get_secret_value()
    return None


def available() -> bool:
    """开关开着 + RAG 开着 + 有可用 Key 时才启用外部重排。"""
    return settings.rag_enabled and settings.rerank_enabled and _api_key() is not None


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    *,
    top_n: int | None = None,
) -> list[float] | None:
    """对候选文档计算交叉编码相关度分（与 documents 等长）；失败返回 None 静默回退。"""
    if not available():
        return None
    cleaned_query = (query or "").strip()
    if not cleaned_query or len(documents) <= 1:
        return None

    key = _api_key()
    if not key:
        return None

    url = f"{_base_url()}/rerank"
    payload: dict[str, Any] = {
        "model": settings.rerank_model,
        "query": cleaned_query,
        "documents": [str(doc)[:1000] for doc in documents],
        "return_documents": False,
    }
    if top_n is not None and top_n > 0:
        payload["top_n"] = min(top_n, len(documents))

    try:
        response = await post_with_retry(
            url,
            headers={"Authorization": f"Bearer {key}"},
            json=payload,
            timeout=settings.rerank_timeout_s,
            max_retries=1,
            base_delay_s=0.15,
            retry_on_timeout=False,
        )
        response.raise_for_status()
        body: dict[str, Any] = response.json()
    except httpx.HTTPStatusError as exc:
        logger.warning("rerank failed: HTTPStatusError status=%s", exc.response.status_code)
        return None
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("rerank failed: %s", type(exc).__name__)
        return None

    results = body.get("results")
    if not isinstance(results, list):
        return None

    scores = [0.0] * len(documents)
    matched = 0
    for item in results:
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item["index"])
            rel = float(item["relevance_score"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= idx < len(documents):
            scores[idx] = max(0.0, min(rel, 1.0))
            matched += 1
    return scores if matched > 0 else None
