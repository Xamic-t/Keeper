"""Phase B + Batch M4：基于分簇质心 RAG 的抗干扰「以人找货」与偏好软建议引擎。

对应文档：`docs/63` §3、`docs/67` §5.4、`specs/12-rag.md`

四条不可妥协的红线：
  ① 推断产物只落独立软建议表 `inferred_preferences`，严禁写入 `facts` 或 `vector_chunks`
  ② 只对 `category='preference'` 的已确认事实聚类，作息习惯（behavior/structure）与禁忌绝不入簇
  ③ 使用纯 Python Average Linkage（τ=0.63，由 calibrate_cluster_tau.py 对 BAAI/bge-m3 实测），
     杜绝单链桥接塌缩；孤立单点（len == 1）不建质心，不拉偏核心簇
  ④ 四道硬拦截闸门：状态（仅 active/seasonal）、禁忌硬碰撞、预算上限（>1.5x 剔除）、
     近一年往来与已忽略同义词（cos>=0.85）防重；缺/跨簇 `evidence_fact_ids` 一律丢弃
"""

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.clock import local_today
from app.core.errors import AppError, ErrorCode
from app.db import get_bg_semaphore, scoped_session
from app.models.fact import Fact
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import embedding, festival, product_guard, rag, rerank
from app.services import product as product_service
from app.services import profile as profile_service
from app.services.product_guard import (
    BUDGET_OVERFLOW_RATIO as BUDGET_OVERFLOW_RATIO,
)
from app.services.product_guard import (
    DISMISS_SIMILARITY_THRESHOLD as DISMISS_SIMILARITY_THRESHOLD,
)
from app.services.product_guard import (
    cosine_similarity as cosine_similarity,
)
from app.services.product_guard import (
    format_price_label as format_price_label,
)
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v2"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

# 由 backend/scripts/calibrate_cluster_tau.py 在 BAAI/bge-m3 上实测确定：
# 原文向量 F0.5 最优阈值 τ = 0.63（F1=0.8235, gap=0.1333）；
# 去句式模板前缀 F0.5 最优阈值 τ = 0.46（F1=0.9565, F0.5=0.9322, gap=0.1810, R=1.0）。
DEFAULT_CLUSTER_TAU = 0.63
STRIPPED_CLUSTER_TAU = 0.46
MIN_EFF_WEIGHT = 0.15
MIN_PREFERENCE_FACTS = 3
MIN_CLUSTER_SIZE = 2
MAX_PRODUCT_SUGGESTIONS = 3
MAX_ACTIVE_SUGGESTIONS = 5
MANUAL_REFRESH_COOLDOWN_S = 300.0
AUTO_REFRESH_DELTA = 2

# 保持旧私有符号可导入，实际四道硬闸门统一收口在 services/product_guard.py
_strip_safe_negations = product_guard.strip_safe_negations
_violates_taboo = product_guard.violates_taboo
_product_matches_recent_ledger = product_guard.product_matches_recent_ledger
_collect_profile_constraints = product_guard.collect_profile_constraints
_load_recent_ledger_notes = product_guard.load_recent_ledger_notes
_filter_semantic_dismissed = product_guard.filter_semantic_dismissed

# 手动刷新冷却时间记录与后台增量刷新去重表，key=(user_id, person_id)
_LAST_REFRESH_AT: dict[tuple[int, int], float] = {}
_PREF_REFRESH_TASKS: dict[tuple[int, int], asyncio.Task[None]] = {}


def clear_refresh_cooldowns() -> None:
    """清空刷新冷却缓存（供单测隔离用例状态）。"""
    _LAST_REFRESH_AT.clear()


_TEMPLATE_PREFIXES: tuple[str, ...] = (
    "平时非常",
    "平时特别",
    "平时比较",
    "平时一般",
    "平时只喝",
    "平时只吃",
    "平时喜欢",
    "平时爱喝",
    "平时爱吃",
    "平时常用",
    "平时常喝",
    "平时常吃",
    "平时",
    "经常",
    "周末",
    "每天",
    "习惯",
    "非常",
    "特别",
    "比较",
    "一直",
    "一般",
    "总是",
    "家里",
    "喜欢吃",
    "喜欢喝",
    "喜欢用",
    "喜欢买",
    "喜欢看",
    "喜欢去",
    "喜欢",
    "很喜欢",
    "最喜欢",
    "爱吃",
    "爱喝",
    "爱用",
    "爱买",
    "爱看",
    "爱去",
    "偏爱",
    "偏好",
    "常用",
    "常喝",
    "常吃",
    "常买",
    "只喝",
    "只吃",
)

# 簇级负反馈主题词簇（同类被用户连续忽略 >=2 次时对同品类做递进降权，不误杀跨品类）
_THEME_KEYWORDS: dict[str, tuple[str, ...]] = {
    "tea": ("茶", "普洱", "龙井", "乌龙", "岩茶", "茶具", "紫砂", "白茶"),
    "coffee": ("咖啡", "手冲", "拿铁", "美式", "挂耳", "冷萃"),
    "fragrance": ("香薰", "香水", "精油", "蜡烛", "护手霜", "扩香", "香氛"),
    "dessert": ("巧克力", "甜点", "蛋糕", "欧包", "吐司", "糕点", "饼干", "月饼"),
    "skincare": ("护肤", "面霜", "精华", "面膜", "眼罩", "防晒"),
    "alcohol": ("酒", "威士忌", "红酒", "精酿", "清酒", "白酒"),
    "outdoor": ("露营", "徒步", "登山", "滑雪", "羽毛球", "网球", "瑜伽"),
    "health_tonic": ("燕窝", "枸杞", "花胶", "阿胶", "滋补", "保健", "人参", "润燥"),
    "home_living": ("摆件", "茶盘", "保温杯", "餐具", "丝巾", "抱枕", "家居"),
    "fruits": ("车厘子", "草莓", "水果", "果篮", "柚子", "大闸蟹", "鲜果"),
}

# 农历重大节令窗口：(节日名, 提前天数, 节后宽限, 命中关键词, 加权幅度)
# 注意：绝不放“礼盒”这类泛词，避免把非应季日常礼盒误抬为节令商品
_FESTIVAL_BOOST_RULES: tuple[tuple[str, int, int, tuple[str, ...], float], ...] = (
    ("春节", 28, 3, ("春节", "年货", "新年", "拜年", "贺岁", "新春"), 0.08),
    ("中秋", 25, 2, ("中秋", "月饼", "秋茶", "桂花", "团圆", "大闸蟹"), 0.08),
    ("端午", 21, 2, ("端午", "粽", "艾草", "香囊", "初夏", "冷泡"), 0.08),
    ("七夕", 14, 1, ("七夕", "玫瑰", "情人节", "浪漫"), 0.06),
    ("重阳", 14, 1, ("重阳", "长辈", "润燥", "滋补", "养生"), 0.06),
)

_SEASON_TRANSITION_TERMS: dict[str, tuple[str, ...]] = {
    "立春": ("春茶", "春季", "樱花", "换季", "踏青"),
    "立夏": ("初夏", "冷泡", "冰饮", "消暑", "换季"),
    "立秋": ("秋茶", "润燥", "换季", "滋补", "桂花"),
    "立冬": ("秋冬", "保温", "润燥", "滋补", "暖饮", "换季"),
}

# 兜底确定性月度节令窗口（当不处于农历节日前夕时按月份匹配换季场景）
_SEASONAL_WINDOWS: tuple[tuple[frozenset[int], tuple[str, ...]], ...] = (
    (frozenset({1, 2}), ("春节", "年货", "新年", "拜年", "贺岁")),
    (frozenset({3, 4}), ("春季", "春茶", "樱花", "明前", "龙井", "踏青")),
    (frozenset({5, 6}), ("端午", "粽", "母亲节", "520", "初夏", "冷泡")),
    (frozenset({8, 9}), ("中秋", "月饼", "秋茶", "桂花", "团圆")),
    (frozenset({10, 11, 12}), ("秋冬", "换季", "润燥", "滋补", "保温", "圣诞", "元旦")),
)


def strip_preference_template(text: str) -> str:
    """剥离中文偏好句式模板前缀（仅用于聚类向量化），避免「喜欢香水/喜欢吃土豆」因共享前缀拉近。"""
    cleaned = (text or "").strip()
    if len(cleaned) <= 2:
        return cleaned
    changed = True
    while changed and len(cleaned) > 2:
        changed = False
        for prefix in _TEMPLATE_PREFIXES:
            if cleaned.startswith(prefix) and len(cleaned) - len(prefix) >= 2:
                cleaned = cleaned[len(prefix) :].lstrip("：:，,、 的")
                changed = True
                break
    return cleaned or (text or "").strip()


def _detect_themes(text: str) -> set[str]:
    lower = (text or "").lower()
    return {
        theme
        for theme, kws in _THEME_KEYWORDS.items()
        if any(kw in lower for kw in kws)
    }


def active_seasonal_context(today: date | None = None) -> tuple[str | None, tuple[str, ...], float]:
    """基于农历真实节令（春节/端午/中秋/换季节气）计算当前生效的应季加权上下文。"""
    ref_date = today or local_today()
    upcoming = festival.get_festivals(ref_date.year)
    if ref_date.month == 12:
        upcoming.extend(festival.get_festivals(ref_date.year + 1))

    for fest_name, lead_days, lag_days, kws, boost in _FESTIVAL_BOOST_RULES:
        for item in upcoming:
            if item.kind != "festival" or item.name != fest_name:
                continue
            delta = (item.day - ref_date).days
            if -lag_days <= delta <= lead_days:
                return fest_name, kws, boost

    for item in upcoming:
        if item.kind == "solar_term" and item.name in _SEASON_TRANSITION_TERMS:
            delta = (item.day - ref_date).days
            if -5 <= delta <= 12:
                return item.name, _SEASON_TRANSITION_TERMS[item.name], 0.06

    for months, kws in _SEASONAL_WINDOWS:
        if ref_date.month in months:
            return f"month_{ref_date.month}", kws, 0.06
    return None, (), 0.0


def apply_seasonal_and_feedback_adjustments(
    candidates: list[dict[str, Any]],
    dismissed_labels: Sequence[str],
    *,
    today: date | None = None,
    dismissed_summaries: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """对候选软建议施加确定性簇级负反馈递进降权与农历节令轻加权（严守四道硬闸门不放宽）。"""
    if not candidates:
        return candidates

    theme_dismiss_counts: dict[str, int] = {}
    summary_dismiss_counts: dict[str, int] = {}
    for label in dismissed_labels:
        for theme in _detect_themes(label):
            theme_dismiss_counts[theme] = theme_dismiss_counts.get(theme, 0) + 1
    for summary in dismissed_summaries or ():
        clean_s = (summary or "").strip().lower()
        if clean_s:
            summary_dismiss_counts[clean_s] = summary_dismiss_counts.get(clean_s, 0) + 1
            for theme in _detect_themes(clean_s):
                theme_dismiss_counts[theme] = theme_dismiss_counts.get(theme, 0) + 1

    _season_name, active_season_kws, season_boost = active_seasonal_context(today)

    adjusted: list[dict[str, Any]] = []
    for cand in candidates:
        item = dict(cand)
        score = float(item.get("confidence", 0.7))
        blob = f"{item.get('label', '')} {item.get('reason', '')} {item.get('cluster_summary', '')}"

        # 簇级负反馈：同品类/同簇历史忽略 >=2 次下调 0.08，>=3 次下调 0.15（底线 0.15）
        cand_themes = _detect_themes(blob)
        max_dismiss = max((theme_dismiss_counts.get(t, 0) for t in cand_themes), default=0)
        cand_summary = str(item.get("cluster_summary") or "").strip().lower()
        if cand_summary:
            max_dismiss = max(max_dismiss, summary_dismiss_counts.get(cand_summary, 0))
        if max_dismiss >= 3:
            score = max(0.15, score - 0.15)
        elif max_dismiss >= 2:
            score = max(0.15, score - 0.08)

        # 农历节令 / 换季轻加权：命中季节限定或当前节令词时上浮 +0.06~0.08
        if active_season_kws and (
            bool(item.get("is_seasonal")) or any(kw in blob for kw in active_season_kws)
        ):
            score = min(0.99, score + season_boost)

        item["confidence"] = round(score, 4)
        adjusted.append(item)
    return adjusted


def cluster_embeddings(
    vectors: Sequence[Sequence[float]],
    *,
    tau: float = DEFAULT_CLUSTER_TAU,
) -> list[list[int]]:
    """纯 Python 层次凝聚聚类（Average Linkage），避免单桥句导致链式塌缩。

    返回按首元素下标升序排列的索引簇列表。
    """
    n = len(vectors)
    if n == 0:
        return []
    if n == 1:
        return [[0]]

    sim = [[cosine_similarity(vectors[i], vectors[j]) for j in range(n)] for i in range(n)]
    clusters: list[list[int]] = [[i] for i in range(n)]

    while len(clusters) > 1:
        best_avg = -1.0
        best_pair = (-1, -1)
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                pair_sum = sum(sim[a][b] for a in clusters[i] for b in clusters[j])
                avg = pair_sum / (len(clusters[i]) * len(clusters[j]))
                if avg > best_avg:
                    best_avg = avg
                    best_pair = (i, j)
        if best_avg < tau or best_pair[0] < 0:
            break
        left, right = best_pair
        merged = sorted(clusters[left] + clusters[right])
        clusters = [c for idx, c in enumerate(clusters) if idx not in (left, right)]
        clusters.append(merged)

    return sorted((sorted(c) for c in clusters), key=lambda c: c[0])


def compute_weighted_centroid(
    vectors: Sequence[Sequence[float]],
    weights: Sequence[float],
) -> list[float]:
    """计算衰减加权 L2 归一化质心向量。"""
    if not vectors or len(vectors) != len(weights):
        raise ValueError("vectors 与 weights 长度必须一致且非空")
    dim = len(vectors[0])
    acc = [0.0] * dim
    for vec, weight in zip(vectors, weights, strict=True):
        w = max(float(weight), 0.0)
        if w == 0.0:
            continue
        for idx in range(dim):
            acc[idx] += w * float(vec[idx])
    norm = math.sqrt(sum(v * v for v in acc))
    if norm == 0.0:
        raise ValueError("加权合向量范数为 0，无法归一化")
    return [v / norm for v in acc]


def _effective_weight(fact: Fact, now: datetime) -> float:
    """计算单次时间衰减后的有效权重，与 `profile.compute_weight` 同源。"""
    anchor = fact.last_confirmed_at or fact.created_at
    if anchor is not None:
        anchor = anchor.replace(tzinfo=UTC) if anchor.tzinfo is None else anchor.astimezone(UTC)
    now_utc = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    half_life = (
        fact.half_life_days
        if (fact.half_life_days is not None and fact.half_life_days > 0)
        else profile_service.HALF_LIFE.get(fact.category, 180)
    )
    decayed = profile_service.compute_weight(half_life, anchor, today=now_utc.date())
    return min(max(float(fact.weight), 0.0), decayed)


async def search_catalog(
    session: AsyncSession,
    centroid: Sequence[float],
    *,
    limit: int = 5,
    cluster_texts: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """用簇质心在 `catalog_chunks` 检索 Top-K 礼赠/生活方式知识卡（可选 Rerank 精排）。"""
    if not centroid:
        return []
    use_rerank = bool(cluster_texts) and rerank.available()
    fetch_limit = max(limit * 3, 15) if use_rerank else limit
    literal = "[" + ",".join(f"{float(v):.8f}" for v in centroid) + "]"
    rows = (
        await session.execute(
            text(
                """
                SELECT code, label, content, meta,
                       1 - (embedding <=> CAST(:vector AS vector)) AS score
                FROM catalog_chunks
                WHERE embedding IS NOT NULL
                ORDER BY embedding <=> CAST(:vector AS vector)
                LIMIT :limit
                """
            ),
            {"vector": literal, "limit": fetch_limit},
        )
    ).mappings()
    items = [dict(row) for row in rows]
    if use_rerank and len(items) > 1 and cluster_texts:
        query_text = "；".join(t.strip() for t in cluster_texts if t and t.strip())[:400]
        docs = [f"{it.get('label', '')}：{it.get('content', '')}" for it in items]
        rr_scores = await rerank.rerank_documents(query_text, docs, top_n=len(items))
        if rr_scores and len(rr_scores) == len(items):
            for it, rr in zip(items, rr_scores, strict=True):
                vec_s = float(it.get("score") or 0.0)
                it["score"] = round(0.65 * float(rr) + 0.35 * vec_s, 4)
            items.sort(key=lambda x: -float(x.get("score") or 0.0))
    # 节令轻量加权：临近传统节日或换季时对匹配应季关键词的 catalog_chunks 轻上浮 +0.05
    _season_name, active_kws, _boost = active_seasonal_context()
    if active_kws and items:
        for it in items:
            blob = f"{it.get('label', '')} {it.get('content', '')}"
            if any(kw in blob for kw in active_kws):
                it["score"] = round(min(1.0, float(it.get("score") or 0.0) + 0.05), 4)
        items.sort(key=lambda x: -float(x.get("score") or 0.0))
    return items[:limit]


def _keyword_product_score(product: Product, cluster_texts: Sequence[str]) -> float:
    """无向量时的轻量文本相关性打分（中文 2-gram + 关键词重叠）。"""
    query_blob = " ".join(cluster_texts).lower()
    prod_blob = " ".join(
        [
            product.name or "",
            product.category or "",
            product.selling_points or "",
            " ".join(product.scene_tags or []),
            product.target_audience or "",
        ]
    ).lower()
    # 取 2-gram 中文词片求交集，避免单字噪声
    q_tokens = {
        query_blob[i : i + 2]
        for i in range(len(query_blob) - 1)
        if re.match(r"^[\u4e00-\u9fffA-Za-z0-9]{2}$", query_blob[i : i + 2])
    }
    if not q_tokens:
        return 0.0
    hits = sum(1 for tok in q_tokens if tok in prod_blob)
    return round(min(hits / max(len(q_tokens), 4), 1.0), 4)


async def search_active_products(
    session: AsyncSession,
    centroid: Sequence[float] | None,
    *,
    cluster_texts: Sequence[str],
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
    budget_max: Decimal | None,
    recent_ledger_notes: Sequence[str],
    dismissed_labels: Sequence[str],
    limit: int = 5,
) -> list[dict[str, Any]]:
    """检索当前用户自有在售/限定产品并过 4 道硬拦截闸门（状态/禁忌/预算/防重）。"""
    scored_products: list[tuple[Product, float]] = []

    if centroid:
        literal = "[" + ",".join(f"{float(v):.8f}" for v in centroid) + "]"
        vec_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, 1 - (embedding <=> CAST(:vector AS vector)) AS score
                    FROM products
                    WHERE status IN ('active', 'seasonal')
                      AND embedding IS NOT NULL
                    ORDER BY embedding <=> CAST(:vector AS vector)
                    LIMIT :fetch_limit
                    """
                ),
                {"vector": literal, "fetch_limit": max(limit * 4, 20)},
            )
        ).mappings().all()
        if vec_rows:
            ids = [int(r["id"]) for r in vec_rows]
            score_map = {int(r["id"]): float(r["score"] or 0.0) for r in vec_rows}
            models = (
                await session.execute(select(Product).where(Product.id.in_(ids)))
            ).scalars().all()
            model_map = {m.id: m for m in models if m.id is not None}
            for pid in ids:
                if pid in model_map:
                    scored_products.append((model_map[pid], score_map[pid]))

    if not scored_products:
        # 向量未就绪时回落全量在售/限定品做本地相关性排序
        all_active = list(
            (
                await session.execute(
                    select(Product)
                    .where(Product.status.in_(("active", "seasonal")))
                    .order_by(Product.updated_at.desc())
                    .limit(100)
                )
            )
            .scalars()
            .all()
        )
        scored_products = [
            (p, _keyword_product_score(p, cluster_texts)) for p in all_active
        ]
        scored_products.sort(key=lambda pair: (-pair[1], pair[0].id or 0))

    passed, _stats = product_guard.filter_products_by_guards(
        scored_products,
        taboos=taboos,
        confirmed_contents=confirmed_contents,
        budget_max=budget_max,
        recent_ledger_notes=recent_ledger_notes,
        dismissed_labels=dismissed_labels,
        limit=max(limit * 2, 10),
    )
    # 严守 M4 四道硬闸门之后，再对应季自有商品做轻加权（+0.05），绝不绕过禁忌/预算/防重
    _season_name, active_kws, _boost = active_seasonal_context()
    if active_kws and passed:
        for item in passed:
            blob = " ".join(
                [
                    str(item.get("name") or ""),
                    str(item.get("category") or ""),
                    str(item.get("selling_points") or ""),
                    " ".join(str(t) for t in (item.get("scene_tags") or [])),
                ]
            )
            if bool(item.get("is_seasonal")) or any(kw in blob for kw in active_kws):
                item["score"] = round(min(1.0, float(item.get("score") or 0.0) + 0.05), 4)
        passed.sort(key=lambda x: -float(x.get("score") or 0.0))
    return passed[:limit]


def _render_infer_prompt(
    *,
    mode: str,
    person: Person,
    relationship: Relationship | None,
    cluster_facts: list[Fact],
    product_candidates: list[dict[str, Any]],
    catalog_candidates: list[dict[str, Any]],
    raw_contexts: list[dict[str, Any]],
    behavior_habits: list[str],
    taboos: list[str],
    recent_ledger: list[str],
    dismissed_labels: list[str],
) -> str:
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_infer_preference.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AppError(ErrorCode.INTERNAL_ERROR, "偏好推断模板缺失", status_code=500) from exc

    values = {
        "mode": mode,
        "nickname": person.nickname,
        "stage": relationship.stage if relationship else "new",
        "budget_min": str(relationship.gift_budget_min) if relationship else "",
        "budget_max": str(relationship.gift_budget_max) if relationship else "",
        "cluster_facts": json.dumps(
            [{"id": f.id, "content": f.content} for f in cluster_facts],
            ensure_ascii=False,
        ),
        "product_candidates": json.dumps(product_candidates, ensure_ascii=False),
        "catalog_candidates": json.dumps(
            [
                {
                    "code": c["code"],
                    "label": c["label"],
                    "scene_tags": (c.get("meta") or {}).get("scene_tags", []),
                    "budget_band": (c.get("meta") or {}).get("budget_band", ""),
                    "avoid_taboos": (c.get("meta") or {}).get("avoid_taboos", []),
                    "score": round(float(c.get("score") or 0.0), 4),
                }
                for c in catalog_candidates
            ],
            ensure_ascii=False,
        ),
        "raw_contexts": json.dumps(
            [str(item.get("content") or "") for item in raw_contexts],
            ensure_ascii=False,
        ),
        "behavior_habits": json.dumps(behavior_habits, ensure_ascii=False),
        "taboos": json.dumps(taboos, ensure_ascii=False),
        "recent_ledger": json.dumps(recent_ledger[:10], ensure_ascii=False),
        "dismissed_labels": json.dumps(dismissed_labels, ensure_ascii=False),
    }
    pattern = re.compile(r"\{(" + "|".join(re.escape(k) for k in values) + r")\}")
    return pattern.sub(lambda match: values[match.group(1)], template)


async def _clear_active_preferences(session: AsyncSession, person_id: int) -> None:
    """只清活跃软建议，绝不动已忽略（dismissed）记录以便持续防重。"""
    await session.execute(
        delete(InferredPreference).where(
            InferredPreference.person_id == person_id,
            InferredPreference.status == "active",
        )
    )
    await session.commit()


async def list_active_preferences(
    session: AsyncSession, person_id: int
) -> list[InferredPreference]:
    """返回某人当前活跃的软建议；自有产品若已下架（archived/pending）自动 1 秒止推过滤。"""
    if await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
    stmt = (
        select(InferredPreference, Product.status)
        .outerjoin(Product, Product.id == InferredPreference.product_id)
        .where(
            InferredPreference.person_id == person_id,
            InferredPreference.status == "active",
        )
        .order_by(InferredPreference.confidence.desc(), InferredPreference.created_at.desc())
    )
    rows = (await session.execute(stmt)).all()
    active_list: list[InferredPreference] = []
    for pref, prod_status in rows:
        if pref.kind == "product":
            if pref.product_id is None or prod_status not in ("active", "seasonal"):
                continue
        active_list.append(pref)
    return active_list


async def dismiss_preference(session: AsyncSession, pref_id: int) -> InferredPreference:
    """标记一条偏好软建议为已忽略，并记录时间用于后续语义防重。"""
    pref = await session.get(InferredPreference, pref_id)
    if pref is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条偏好建议", status_code=404)
    if pref.status != "dismissed":
        pref.status = "dismissed"
        pref.dismissed_at = datetime.now(UTC)
        session.add(pref)
        await session.commit()
    return pref


async def refresh_inferred_preferences(
    session: AsyncSession,
    user_id: int,
    person_id: int,
    *,
    respect_cooldown: bool = True,
    tau: float = DEFAULT_CLUSTER_TAU,
    temporary: bool = False,
) -> list[InferredPreference]:
    """执行抗干扰单客推品/偏好推断，并写入独立软建议表 `inferred_preferences`。"""
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    now_mono = time.monotonic()
    key = (user_id, person_id)
    if respect_cooldown and not temporary:
        last_at = _LAST_REFRESH_AT.get(key)
        if last_at is not None and (now_mono - last_at) < MANUAL_REFRESH_COOLDOWN_S:
            raise AppError(
                ErrorCode.RATE_LIMITED,
                "刷新太频繁，请 5 分钟后再试",
                status_code=429,
            )

    if not settings.rag_enabled:
        await _clear_active_preferences(session, person_id)
        return []

    active_product_count = await product_service.count_active_products(session)

    # 步骤 1 · 精准取数与冷启动门控（仅限 confirmed + preference）
    pref_rows = (
        await session.execute(
            select(Fact, VectorChunk.embedding)
            .join(
                VectorChunk,
                (VectorChunk.source_type == "fact") & (VectorChunk.source_id == Fact.id),
            )
            .where(
                Fact.person_id == person_id,
                Fact.status == "confirmed",
                Fact.category == "preference",
                VectorChunk.embedding.is_not(None),
            )
            .order_by(Fact.id.asc())
        )
    ).all()

    now = datetime.now(UTC)
    seen_fact_ids: set[int] = set()
    valid_items: list[tuple[Fact, list[float], float]] = []
    for fact, vec in pref_rows:
        if fact.id is None or fact.id in seen_fact_ids or not vec:
            continue
        seen_fact_ids.add(fact.id)
        eff = _effective_weight(fact, now)
        if eff < MIN_EFF_WEIGHT:
            continue
        valid_items.append((fact, [float(v) for v in vec], eff))

    # 无向量降级路径：仅当用户已有自有在售产品且无向量切片时，仍允许按已确认偏好做单簇文本匹配
    fallback_cluster_facts: list[Fact] | None = None
    if len(valid_items) < MIN_PREFERENCE_FACTS:
        if active_product_count > 0:
            plain_prefs = list(
                (
                    await session.execute(
                        select(Fact)
                        .where(
                            Fact.person_id == person_id,
                            Fact.status == "confirmed",
                            Fact.category == "preference",
                        )
                        .order_by(Fact.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            valid_plain = [f for f in plain_prefs if _effective_weight(f, now) >= MIN_EFF_WEIGHT]
            if len(valid_plain) >= MIN_PREFERENCE_FACTS:
                fallback_cluster_facts = valid_plain[:8]
        if fallback_cluster_facts is None:
            await _clear_active_preferences(session, person_id)
            if not temporary:
                _LAST_REFRESH_AT[key] = time.monotonic()
            return []

    # 拉取全量已确认事实、关系禁忌、近一年往来与历史已忽略词
    all_confirmed = list(
        (
            await session.execute(
                select(Fact).where(Fact.person_id == person_id, Fact.status == "confirmed")
            )
        )
        .scalars()
        .all()
    )
    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    dismissed_rows = list(
        (
            await session.execute(
                select(InferredPreference).where(
                    InferredPreference.person_id == person_id,
                    InferredPreference.status == "dismissed",
                )
            )
        )
        .scalars()
        .all()
    )
    dismissed_labels = [row.label for row in dismissed_rows]
    dismissed_summaries = [row.cluster_summary for row in dismissed_rows if row.cluster_summary]
    dismissed_lower = {row.label.strip().lower() for row in dismissed_rows}
    recent_ledger_notes = await _load_recent_ledger_notes(session, person_id)
    behavior_habits, taboos, confirmed_contents = _collect_profile_constraints(
        all_confirmed, relationship
    )
    budget_max = relationship.gift_budget_max if relationship else None

    # 步骤 2 · 组装簇（有向量走 Average Linkage，无向量走降级单簇）
    cluster_jobs: list[tuple[list[Fact], list[float] | None]] = []
    if fallback_cluster_facts is not None:
        cluster_jobs.append((fallback_cluster_facts, None))
    else:
        # 聚类前去句式模板前缀向量化（无外网/失败时无缝回退已存向量与原文阈值）
        cluster_vecs: list[list[float]] = [item[1] for item in valid_items]
        effective_tau = tau
        stripped_texts = [strip_preference_template(item[0].content) for item in valid_items]
        if embedding.available() and any(
            s != item[0].content.strip()
            for s, item in zip(stripped_texts, valid_items, strict=True)
        ):
            stripped_vecs = await embedding.embed(stripped_texts)
            if stripped_vecs and len(stripped_vecs) == len(valid_items):
                cluster_vecs = stripped_vecs
                if tau == DEFAULT_CLUSTER_TAU:
                    effective_tau = STRIPPED_CLUSTER_TAU
        clusters = cluster_embeddings(cluster_vecs, tau=effective_tau)
        valid_clusters = [c for c in clusters if len(c) >= MIN_CLUSTER_SIZE]
        if not valid_clusters:
            await _clear_active_preferences(session, person_id)
            if not temporary:
                _LAST_REFRESH_AT[key] = time.monotonic()
            return []
        for cluster in valid_clusters:
            c_facts = [valid_items[idx][0] for idx in cluster]
            c_vecs = [valid_items[idx][1] for idx in cluster]
            c_weights = [valid_items[idx][2] for idx in cluster]
            try:
                centroid = compute_weighted_centroid(c_vecs, c_weights)
            except ValueError:
                continue
            cluster_jobs.append((c_facts, centroid))

    # 步骤 3 · 自有产品优先召回（4 道硬闸门）→ 无命中回落 catalog_chunks → LLM 精排 → 后置硬校验
    raw_candidates: list[dict[str, Any]] = []
    llm_failed_all = True
    has_product_candidate = False

    for cluster_facts, centroid in cluster_jobs:
        cluster_fact_id_set = {f.id for f in cluster_facts if f.id is not None}
        cluster_texts = [f.content for f in cluster_facts if f.content]

        product_hits: list[dict[str, Any]] = []
        if active_product_count > 0:
            product_hits = await search_active_products(
                session,
                centroid,
                cluster_texts=cluster_texts,
                taboos=taboos,
                confirmed_contents=confirmed_contents,
                budget_max=budget_max,
                recent_ledger_notes=recent_ledger_notes,
                dismissed_labels=dismissed_labels,
                limit=5,
            )

        catalog_hits: list[dict[str, Any]] = []
        if product_hits:
            mode = "product"
            has_product_candidate = True
        else:
            mode = "gift"
            catalog_hits = await search_catalog(
                session, centroid or [], limit=5, cluster_texts=cluster_texts
            )

        product_by_id = {int(item["id"]): item for item in product_hits}
        catalog_by_code = {str(item["code"]): item for item in catalog_hits}
        raw_hits = (
            await rag.search(
                session,
                "",
                limit=3,
                person_id=person_id,
                source_types=["raw_input"],
                query_vector=centroid,
            )
            if centroid
            else []
        )

        prompt = _render_infer_prompt(
            mode=mode,
            person=person,
            relationship=relationship,
            cluster_facts=cluster_facts,
            product_candidates=product_hits,
            catalog_candidates=catalog_hits,
            raw_contexts=raw_hits,
            behavior_habits=behavior_habits,
            taboos=taboos,
            recent_ledger=recent_ledger_notes,
            dismissed_labels=dismissed_labels,
        )
        try:
            reply = await vision.extract(prompt=prompt, schema={"type": "object"})
            llm_failed_all = False
            parsed = reply.parsed if isinstance(reply.parsed, dict) else {}
        except AppError as exc:
            logger.warning(
                "preference inference upstream error person_id=%s code=%s",
                person_id,
                exc.code,
            )
            continue

        suggestions = parsed.get("suggestions")
        if not isinstance(suggestions, list):
            continue

        accepted_in_cluster = 0
        per_cluster_cap = MAX_PRODUCT_SUGGESTIONS if mode == "product" else 2
        for item in suggestions:
            if accepted_in_cluster >= per_cluster_cap or not isinstance(item, dict):
                break
            reason = str(item.get("reason") or "").strip()
            if not reason:
                continue

            raw_eids = item.get("evidence_fact_ids")
            if not isinstance(raw_eids, list) or not raw_eids:
                continue
            try:
                eids = [int(x) for x in raw_eids]
            except (TypeError, ValueError):
                continue
            if not eids or not set(eids).issubset(cluster_fact_id_set):
                continue

            raw_kind = str(item.get("kind") or mode).strip().lower()
            if raw_kind not in ("gift", "product"):
                raw_kind = mode

            product_id: int | None = None
            price_label: str | None = None
            is_seasonal = False
            catalog_code: str | None = None

            if raw_kind == "product":
                raw_pid = item.get("product_id")
                try:
                    pid = int(raw_pid) if raw_pid is not None else None
                except (TypeError, ValueError):
                    pid = None
                if pid is None or pid not in product_by_id:
                    continue
                prod_meta = product_by_id[pid]
                label = str(prod_meta["name"])[:80]
                if label.lower() in dismissed_lower:
                    continue
                if _violates_taboo(
                    label,
                    reason,
                    prod_meta.get("avoid_taboos") or [],
                    taboos,
                    confirmed_contents,
                    extra_text=str(prod_meta.get("selling_points") or ""),
                ):
                    continue
                product_id = pid
                price_label = prod_meta.get("price_label")
                is_seasonal = bool(prod_meta.get("is_seasonal"))
            else:
                label = str(item.get("label") or "").strip()[:80]
                if not label or label.lower() in dismissed_lower:
                    continue
                code_val = item.get("catalog_code")
                catalog_code = str(code_val).strip()[:64] if code_val else None
                catalog_meta = (
                    (catalog_by_code.get(catalog_code) or {}).get("meta") or {}
                    if catalog_code
                    else {}
                )
                if _violates_taboo(label, reason, catalog_meta, taboos, confirmed_contents):
                    continue

            try:
                confidence = float(item.get("confidence", 0.7))
            except (TypeError, ValueError):
                confidence = 0.7
            confidence = round(min(max(confidence, 0.0), 1.0), 4)
            cluster_summary = (
                str(item.get("cluster_summary")).strip()[:120]
                if item.get("cluster_summary")
                else None
            )

            raw_candidates.append(
                {
                    "kind": raw_kind,
                    "product_id": product_id,
                    "label": label,
                    "price_label": price_label,
                    "is_seasonal": is_seasonal,
                    "reason": reason,
                    "cluster_summary": cluster_summary,
                    "evidence_fact_ids": list(dict.fromkeys(eids)),
                    "catalog_code": catalog_code,
                    "confidence": confidence,
                }
            )
            accepted_in_cluster += 1

    if llm_failed_all and not raw_candidates:
        return await list_active_preferences(session, person_id)

    filtered = await _filter_semantic_dismissed(raw_candidates, dismissed_labels)
    adjusted = apply_seasonal_and_feedback_adjustments(
        filtered, dismissed_labels, dismissed_summaries=dismissed_summaries
    )
    deduped: dict[str, dict[str, Any]] = {}
    for cand in adjusted:
        norm_key = cand["label"].lower()
        prev = deduped.get(norm_key)
        if prev is None or cand["confidence"] > prev["confidence"]:
            deduped[norm_key] = cand

    max_keep = MAX_PRODUCT_SUGGESTIONS if has_product_candidate else MAX_ACTIVE_SUGGESTIONS
    top_candidates = sorted(
        deduped.values(),
        key=lambda c: (0 if c["kind"] == "product" else 1, -float(c["confidence"]), c["label"]),
    )[:max_keep]

    # 步骤 4 · 事务级咨询锁防并发刷新碰撞，仅替换活跃软建议，
    # 绝不写 facts / vector_chunks，绝不覆盖 dismissed
    lock_key = (int(user_id) << 32) ^ int(person_id)
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key}
    )
    await session.execute(
        delete(InferredPreference).where(
            InferredPreference.person_id == person_id,
            InferredPreference.status == "active",
        )
    )
    await session.flush()

    created_rows: list[InferredPreference] = []
    for cand in top_candidates:
        row = InferredPreference(
            user_id=user_id,
            person_id=person_id,
            kind=cand["kind"],
            product_id=cand["product_id"],
            label=cand["label"],
            price_label=cand["price_label"],
            is_seasonal=cand["is_seasonal"],
            reason=cand["reason"],
            cluster_summary=cand["cluster_summary"],
            evidence_fact_ids=cand["evidence_fact_ids"],
            catalog_code=cand["catalog_code"],
            confidence=cand["confidence"],
            status="active",
        )
        session.add(row)
        created_rows.append(row)

    await session.commit()
    for row in created_rows:
        await session.refresh(row)

    if not temporary:
        _LAST_REFRESH_AT[key] = time.monotonic()
    logger.info(
        "preference inference refreshed person_id=%s clusters=%s active=%s temporary=%s",
        person_id,
        len(cluster_jobs),
        len(created_rows),
        temporary,
    )
    return created_rows


async def schedule_preference_refresh(user_id: int, person_id: int) -> asyncio.Task[None] | None:
    """确认新 preference 事实时，若距上次推断新增确认偏好 >= 2 条，异步触发一次刷新。"""
    if not settings.rag_enabled or not embedding.available():
        return None

    key = (user_id, person_id)
    existing = _PREF_REFRESH_TASKS.get(key)
    if existing is not None and not existing.done():
        return existing

    async def _run() -> None:
        try:
            async with get_bg_semaphore():
                async with scoped_session(user_id) as session:
                    if await session.get(Person, person_id) is None:
                        return
                    # Batch M1（docs/67 §3.2）：泛客池不自动刷新偏好推断，仅核心圈自动触发
                    rel_circle = (
                        await session.execute(
                            select(Relationship.circle).where(
                                Relationship.person_id == person_id
                            )
                        )
                    ).scalar_one_or_none()
                    if rel_circle == "pool":
                        return
                    last_created = (
                        await session.execute(
                            select(InferredPreference.created_at)
                            .where(InferredPreference.person_id == person_id)
                            .order_by(InferredPreference.created_at.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()

                    pref_facts = list(
                        (
                            await session.execute(
                                select(Fact).where(
                                    Fact.person_id == person_id,
                                    Fact.status == "confirmed",
                                    Fact.category == "preference",
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if len(pref_facts) < MIN_PREFERENCE_FACTS:
                        return
                    if last_created is not None:
                        delta = sum(
                            1
                            for f in pref_facts
                            if (f.last_confirmed_at or f.created_at) > last_created
                        )
                        if delta < AUTO_REFRESH_DELTA:
                            return
                    await refresh_inferred_preferences(
                        session, user_id, person_id, respect_cooldown=False
                    )
        except Exception as exc:  # noqa: BLE001 — 后台增量刷新失败绝不影响主流程
            logger.warning(
                "preference auto refresh failed person_id=%s error=%s",
                person_id,
                type(exc).__name__,
            )
        finally:
            if _PREF_REFRESH_TASKS.get(key) is asyncio.current_task():
                _PREF_REFRESH_TASKS.pop(key, None)

    try:
        task = asyncio.create_task(_run())
    except RuntimeError:
        return None
    _PREF_REFRESH_TASKS[key] = task
    return task
