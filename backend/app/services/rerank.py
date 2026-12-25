"""可选轻量化 Cross-Encoder 二阶段重排与可插拔对比通道（specs/12-rag.md，ARCHITECTURE §23.13）。

默认 `RERANK_ENABLED=False`，零额外网络延迟；
开启时默认复用硅基流动 `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` 调 `BAAI/bge-reranker-v2-m3`。
v1.1.6 新增：
  - 可插拔 `RerankProvider`（`HttpCrossEncoderProvider` / `HeuristicRerankProvider` / 自定义注册）
  - 可配置对比通道 `compare_rerank_channels()`：支持主/候选 Cross-Encoder 平行打分、排位一致性对比
  - 任何未启用、缺端点/Key、超时或上游错误均优雅降级，零异常外泄、零隐私入日志。
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import math
import os
import re
import socket
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import httpx

from app.config import settings
from app.core.http import post_with_retry
from app.services import settings as settings_service

logger = logging.getLogger(__name__)

_BIGRAM_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$")
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}")
_BLOCKED_RERANK_HOSTS = frozenset(
    {"localhost", "metadata", "metadata.internal", "metadata.google.internal"}
)
_BLOCKED_RERANK_SUFFIXES = (".localhost", ".local", ".internal")
_MIN_TIMEOUT_S = 1.0
_MAX_TIMEOUT_S = 60.0
_DEFAULT_TIMEOUT_S = 8.0


def _clamp_timeout_s(raw_timeout: float) -> float:
    try:
        val = float(raw_timeout)
    except (TypeError, ValueError):
        return _DEFAULT_TIMEOUT_S
    if not math.isfinite(val):
        return _DEFAULT_TIMEOUT_S
    return max(_MIN_TIMEOUT_S, min(_MAX_TIMEOUT_S, val))


def _is_forbidden_rerank_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return settings_service._is_forbidden_ip(ip_obj)


def _validate_rerank_url(url: str) -> str | None:
    """校验 Rerank 目标 URL：仅放行 http/https，拦截凭证与内网/回环/链路本地/元数据地址。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return "invalid_scheme"
    if parsed.username or parsed.password:
        return "userinfo_not_allowed"
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return "missing_host"
    if host in _BLOCKED_RERANK_HOSTS or host.endswith(_BLOCKED_RERANK_SUFFIXES):
        return "blocked_host"
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        try:
            packed = socket.inet_aton(host)
        except OSError:
            return None
        ip_obj = ipaddress.IPv4Address(packed)
    if _is_forbidden_rerank_ip(ip_obj):
        return "blocked_private_ip"
    return None


@dataclass(frozen=True, slots=True)
class RerankProviderConfig:
    """单个 Cross-Encoder 重排通道配置。"""

    name: str
    model: str = "BAAI/bge-reranker-v2-m3"
    base_url: str | None = None
    api_key: str | None = None
    endpoint_path: str = "/rerank"
    timeout_s: float = 8.0
    provider_kind: Literal["http", "heuristic"] = "http"
    extra_headers: dict[str, str] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timeout_s", _clamp_timeout_s(self.timeout_s))


@dataclass(frozen=True, slots=True)
class RerankResult:
    """一次重排打分结果（含降级标记与排位）。"""

    provider: str
    model: str
    scores: list[float] | None
    ranking: list[int]
    latency_ms: int
    degraded: bool
    fallback_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "scores": list(self.scores) if self.scores is not None else None,
            "ranking": list(self.ranking),
            "latency_ms": self.latency_ms,
            "degraded": self.degraded,
            "fallback_reason": self.fallback_reason,
        }


class RerankProvider(Protocol):
    """可插拔 Cross-Encoder 重排提供方协议。"""

    name: str
    model: str

    def is_configured(self) -> bool: ...

    async def score(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> RerankResult: ...


def _rank_indices(scores: Sequence[float] | None, doc_count: int) -> list[int]:
    if not scores or len(scores) != doc_count:
        return list(range(doc_count))
    return sorted(range(doc_count), key=lambda idx: (-float(scores[idx]), idx))


def _parse_rerank_scores(body: dict[str, Any], doc_count: int) -> list[float] | None:
    """兼容 SiliconFlow / OpenAI / Cohere / Jina 返回结构。"""
    results = body.get("results")
    if not isinstance(results, list):
        results = body.get("data")
    if not isinstance(results, list):
        return None

    scores = [0.0] * doc_count
    matched = 0
    for item in results:
        if not isinstance(item, dict):
            continue
        raw_rel = item.get("relevance_score")
        if raw_rel is None:
            raw_rel = item.get("score")
        try:
            idx = int(item["index"])
            rel = float(raw_rel)
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= idx < doc_count and math.isfinite(rel):
            scores[idx] = max(0.0, min(rel, 1.0))
            matched += 1
    return scores if matched > 0 else None


class HttpCrossEncoderProvider:
    """基于 HTTP JSON `/rerank` 接口的通用 Cross-Encoder 提供方。"""

    def __init__(self, config: RerankProviderConfig) -> None:
        self.config = config
        self.name = config.name
        self.model = config.model

    def is_configured(self) -> bool:
        return bool((self.config.base_url or "").strip() and (self.config.api_key or "").strip())

    async def score(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> RerankResult:
        doc_count = len(documents)
        cleaned_query = (query or "").strip()
        if not cleaned_query or doc_count <= 1:
            return RerankResult(
                provider=self.name,
                model=self.model,
                scores=None,
                ranking=list(range(doc_count)),
                latency_ms=0,
                degraded=True,
                fallback_reason="insufficient_input",
            )
        if not self.is_configured():
            return RerankResult(
                provider=self.name,
                model=self.model,
                scores=None,
                ranking=list(range(doc_count)),
                latency_ms=0,
                degraded=True,
                fallback_reason="missing_endpoint_or_key",
            )

        base = (self.config.base_url or "").strip().rstrip("/")
        path = "/" + self.config.endpoint_path.lstrip("/")
        url = f"{base}{path}"
        block_reason = _validate_rerank_url(url)
        if block_reason is not None:
            logger.warning("rerank blocked provider=%s reason=%s", self.name, block_reason)
            return RerankResult(
                provider=self.name,
                model=self.model,
                scores=None,
                ranking=list(range(doc_count)),
                latency_ms=0,
                degraded=True,
                fallback_reason=block_reason,
            )
        headers = {"Authorization": f"Bearer {self.config.api_key}"}
        if self.config.extra_headers:
            headers.update(self.config.extra_headers)

        payload: dict[str, Any] = {
            "model": self.model,
            "query": cleaned_query,
            "documents": [str(doc)[:1000] for doc in documents],
            "return_documents": False,
        }
        if top_n is not None and top_n > 0:
            payload["top_n"] = min(top_n, doc_count)

        t0 = time.monotonic()
        try:
            response = await post_with_retry(
                url,
                headers=headers,
                json=payload,
                timeout=self.config.timeout_s,
                max_retries=1,
                base_delay_s=0.15,
                retry_on_timeout=False,
            )
            response.raise_for_status()
            body: dict[str, Any] = response.json()
        except httpx.HTTPStatusError as exc:
            elapsed = round((time.monotonic() - t0) * 1000)
            logger.warning(
                "rerank failed provider=%s error=HTTPStatusError status=%s",
                self.name,
                exc.response.status_code,
            )
            return RerankResult(
                provider=self.name,
                model=self.model,
                scores=None,
                ranking=list(range(doc_count)),
                latency_ms=elapsed,
                degraded=True,
                fallback_reason=f"http_status_{exc.response.status_code}",
            )
        except (httpx.HTTPError, ValueError) as exc:
            elapsed = round((time.monotonic() - t0) * 1000)
            logger.warning("rerank failed provider=%s error=%s", self.name, type(exc).__name__)
            return RerankResult(
                provider=self.name,
                model=self.model,
                scores=None,
                ranking=list(range(doc_count)),
                latency_ms=elapsed,
                degraded=True,
                fallback_reason=type(exc).__name__,
            )

        elapsed = round((time.monotonic() - t0) * 1000)
        scores = _parse_rerank_scores(body, doc_count)
        if scores is None:
            return RerankResult(
                provider=self.name,
                model=self.model,
                scores=None,
                ranking=list(range(doc_count)),
                latency_ms=elapsed,
                degraded=True,
                fallback_reason="invalid_response",
            )
        return RerankResult(
            provider=self.name,
            model=self.model,
            scores=scores,
            ranking=_rank_indices(scores, doc_count),
            latency_ms=elapsed,
            degraded=False,
            fallback_reason=None,
        )


class HeuristicRerankProvider:
    """离线确定性词面 + 2-gram 交叉重排兜底通道（零网络、零外部密钥）。"""

    def __init__(self, *, name: str = "heuristic", model: str = "heuristic-bigram-v1") -> None:
        self.name = name
        self.model = model

    def is_configured(self) -> bool:
        return True

    async def score(
        self,
        query: str,
        documents: Sequence[str],
        *,
        top_n: int | None = None,
    ) -> RerankResult:
        del top_n  # 全量打分保持与 documents 等长
        t0 = time.monotonic()
        q_low = (query or "").strip().lower()
        q_bigrams = {
            q_low[i : i + 2]
            for i in range(max(len(q_low) - 1, 0))
            if _BIGRAM_RE.match(q_low[i : i + 2])
        }
        q_tokens = set(_TOKEN_RE.findall(q_low))

        scores: list[float] = []
        for doc in documents:
            d_low = str(doc or "").lower()
            bg_hit = (
                sum(1 for bg in q_bigrams if bg in d_low) / len(q_bigrams)
                if q_bigrams
                else 0.0
            )
            tok_hit = (
                sum(1 for tok in q_tokens if tok in d_low) / len(q_tokens)
                if q_tokens
                else 0.0
            )
            combined = 0.65 * bg_hit + 0.35 * tok_hit
            scores.append(round(max(0.0, min(1.0, combined)), 4))

        elapsed = round((time.monotonic() - t0) * 1000)
        return RerankResult(
            provider=self.name,
            model=self.model,
            scores=scores,
            ranking=_rank_indices(scores, len(documents)),
            latency_ms=elapsed,
            degraded=False,
            fallback_reason=None,
        )


ProviderFactory = Callable[[RerankProviderConfig | None], RerankProvider]
_PROVIDER_REGISTRY: dict[str, ProviderFactory] = {}


def register_provider(name: str, factory: ProviderFactory) -> None:
    """注册自定义 Cross-Encoder 提供方工厂（便于扩展 Jina / Cohere / 本地推理服务）。"""
    _PROVIDER_REGISTRY[name.strip().lower()] = factory


def list_providers() -> list[str]:
    """列出全部已注册的提供方名称。"""
    return sorted({"http", "heuristic", *_PROVIDER_REGISTRY.keys()})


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


def resolve_primary_config() -> RerankProviderConfig:
    """解析主重排通道配置（遵循 settings.rerank_*）。"""
    return RerankProviderConfig(
        name="primary",
        model=settings.rerank_model,
        base_url=_base_url(),
        api_key=_api_key() if (settings.rag_enabled and settings.rerank_enabled) else None,
        timeout_s=settings.rerank_timeout_s,
        provider_kind="http",
    )


def resolve_comparison_config() -> RerankProviderConfig:
    """从可选环境变量解析对比重排通道配置（缺端点或 Key 时优雅降级）。"""
    name = (os.environ.get("RERANK_COMPARE_PROVIDER") or "compare").strip() or "compare"
    base_url = (os.environ.get("RERANK_COMPARE_BASE_URL") or "").strip() or None
    api_key = (os.environ.get("RERANK_COMPARE_API_KEY") or "").strip() or None
    model = (
        os.environ.get("RERANK_COMPARE_MODEL") or settings.rerank_model
    ).strip() or settings.rerank_model
    endpoint_path = (os.environ.get("RERANK_COMPARE_ENDPOINT_PATH") or "/rerank").strip()
    raw_timeout = (os.environ.get("RERANK_COMPARE_TIMEOUT_S") or "").strip()
    try:
        timeout_s = float(raw_timeout) if raw_timeout else settings.rerank_timeout_s
    except ValueError:
        timeout_s = settings.rerank_timeout_s
    kind: Literal["http", "heuristic"] = "heuristic" if name.lower() == "heuristic" else "http"
    return RerankProviderConfig(
        name=name,
        model=model,
        base_url=base_url,
        api_key=api_key,
        endpoint_path=endpoint_path or "/rerank",
        timeout_s=_clamp_timeout_s(timeout_s),
        provider_kind=kind,
    )


def build_provider(
    spec: RerankProvider | RerankProviderConfig | str | None = None,
) -> RerankProvider:
    """按实例 / 配置对象 / 注册名构造重排提供方。"""
    if spec is None:
        return HttpCrossEncoderProvider(resolve_primary_config())
    if isinstance(spec, str):
        key = spec.strip().lower()
        if key == "heuristic":
            return HeuristicRerankProvider()
        if key in _PROVIDER_REGISTRY:
            return _PROVIDER_REGISTRY[key](None)
        if key == "compare":
            return build_provider(resolve_comparison_config())
        return HttpCrossEncoderProvider(resolve_primary_config())
    if isinstance(spec, RerankProviderConfig):
        key = spec.name.strip().lower()
        if spec.provider_kind == "heuristic":
            return HeuristicRerankProvider(name=spec.name, model=spec.model)
        if key in _PROVIDER_REGISTRY:
            return _PROVIDER_REGISTRY[key](spec)
        return HttpCrossEncoderProvider(spec)
    return spec


def available() -> bool:
    """开关开着 + RAG 开着 + 有可用 Key 时才启用外部重排。"""
    return settings.rag_enabled and settings.rerank_enabled and _api_key() is not None


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    *,
    top_n: int | None = None,
    provider: RerankProvider | RerankProviderConfig | str | None = None,
) -> list[float] | None:
    """对候选文档计算交叉编码相关度分（与 documents 等长）；失败返回 None 静默回退。"""
    if provider is None and not available():
        return None
    cleaned_query = (query or "").strip()
    if not cleaned_query or len(documents) <= 1:
        return None

    resolved = build_provider(provider)
    result = await resolved.score(cleaned_query, documents, top_n=top_n)
    return result.scores


def _kendall_tau(rank_a: Sequence[int], rank_b: Sequence[int]) -> float | None:
    """计算两组全排列的 Kendall tau 排位相关性（[-1.0, 1.0]）。"""
    n = len(rank_a)
    if n < 2 or len(rank_b) != n:
        return None
    pos_a = {doc_idx: pos for pos, doc_idx in enumerate(rank_a)}
    pos_b = {doc_idx: pos for pos, doc_idx in enumerate(rank_b)}
    concordant = 0
    discordant = 0
    items = list(rank_a)
    for i in range(n):
        for j in range(i + 1, n):
            u, v = items[i], items[j]
            if u not in pos_b or v not in pos_b:
                continue
            da = pos_a[u] - pos_a[v]
            db = pos_b[u] - pos_b[v]
            if da * db > 0:
                concordant += 1
            elif da * db < 0:
                discordant += 1
    total = concordant + discordant
    return round((concordant - discordant) / total, 4) if total > 0 else None


async def _run_with_fallback(
    provider: RerankProvider,
    query: str,
    documents: Sequence[str],
    *,
    top_n: int | None,
    fallback_to_heuristic: bool,
) -> RerankResult:
    res = await provider.score(query, documents, top_n=top_n)
    if (
        res.scores is not None
        or not fallback_to_heuristic
        or res.fallback_reason == "insufficient_input"
    ):
        return res
    heuristic = HeuristicRerankProvider(
        name=f"{provider.name}:fallback",
        model="heuristic-bigram-v1",
    )
    h_res = await heuristic.score(query, documents, top_n=top_n)
    return RerankResult(
        provider=res.provider,
        model=f"{res.model} (fallback:{h_res.model})",
        scores=h_res.scores,
        ranking=h_res.ranking,
        latency_ms=res.latency_ms + h_res.latency_ms,
        degraded=True,
        fallback_reason=res.fallback_reason or "fallback_heuristic",
    )


async def compare_rerank_channels(
    query: str,
    documents: Sequence[str],
    *,
    primary: RerankProvider | RerankProviderConfig | str | None = None,
    candidate: RerankProvider | RerankProviderConfig | str | None = None,
    top_n: int | None = None,
    fallback_to_heuristic: bool = True,
) -> dict[str, Any]:
    """平行运行主重排通道与对比通道，输出排位一致性、Top-K 重合率与降级状态。"""
    primary_prov = build_provider(primary)
    candidate_prov = build_provider(candidate if candidate is not None else "compare")

    p_res, c_res = await asyncio.gather(
        _run_with_fallback(
            primary_prov,
            query,
            documents,
            top_n=top_n,
            fallback_to_heuristic=fallback_to_heuristic,
        ),
        _run_with_fallback(
            candidate_prov,
            query,
            documents,
            top_n=top_n,
            fallback_to_heuristic=fallback_to_heuristic,
        ),
    )

    k = min(3, len(documents))
    top1_agreed = bool(p_res.ranking and c_res.ranking and p_res.ranking[0] == c_res.ranking[0])
    top3_overlap = (
        round(len(set(p_res.ranking[:k]) & set(c_res.ranking[:k])) / k, 4) if k > 0 else 1.0
    )
    return {
        "doc_count": len(documents),
        "top1_agreed": top1_agreed,
        "top3_overlap": top3_overlap,
        "kendall_tau": _kendall_tau(p_res.ranking, c_res.ranking),
        "latency_delta_ms": c_res.latency_ms - p_res.latency_ms,
        "primary": p_res.to_dict(),
        "candidate": c_res.to_dict(),
    }
