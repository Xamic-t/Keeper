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
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.db import scoped_session
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.product import Product
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import embedding, rag
from app.services import product as product_service
from app.services import profile as profile_service
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v2"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

# 由 backend/scripts/calibrate_cluster_tau.py 在 BAAI/bge-m3 上实测确定：
# 正样本 22 对中位数 0.6569 / 均值 0.6697，负样本 22 对中位数 0.5236 / 均值 0.5274，
# 抗干扰 F0.5 最优阈值 τ = 0.63（P=0.8889, R=0.7273, F0.5=0.8511）。
DEFAULT_CLUSTER_TAU = 0.63
MIN_EFF_WEIGHT = 0.15
MIN_PREFERENCE_FACTS = 3
MIN_CLUSTER_SIZE = 2
DISMISS_SIMILARITY_THRESHOLD = 0.85
MAX_PRODUCT_SUGGESTIONS = 3
MAX_ACTIVE_SUGGESTIONS = 5
MANUAL_REFRESH_COOLDOWN_S = 300.0
AUTO_REFRESH_DELTA = 2
BUDGET_OVERFLOW_RATIO = Decimal("1.5")

_TABOO_PREFIXES = (
    "绝对不吃",
    "千万别",
    "绝对不要",
    "不能吃",
    "不能喝",
    "闻不得",
    "受不了",
    "不吃",
    "不喝",
    "不养",
    "不要",
    "忌口",
    "讨厌",
    "过敏",
    "忌",
)

# 商品成分/禁忌标签与客户档案隐性禁忌的确定性硬碰撞映射（Batch M4，宁严勿漏）
_IMPLICIT_TABOO_RULES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("含坚果", "坚果", "含花生", "花生", "杏仁", "核桃", "腰果", "夏威夷果"),
     ("坚果过敏", "花生过敏", "不吃坚果", "忌坚果", "对坚果过敏")),
    (("高糖", "重糖", "多糖", "全糖", "含蔗糖", "甜腻"),
     ("控糖", "戒糖", "糖尿病", "血糖高", "不吃甜", "低糖饮食", "减糖")),
    (("含乳制品", "乳制品", "含奶", "奶油", "芝士", "牛奶"),
     ("乳糖不耐", "牛奶过敏", "不喝奶", "不吃乳制品", "忌奶")),
    (("含麸质", "小麦麸质"), ("麸质过敏", "无麸质")),
    (("含酒精", "酒精", "朗姆酒", "红酒", "白酒"),
     ("不喝酒", "酒精过敏", "备孕", "怀孕", "孕妇", "哺乳", "戒酒")),
    (("含咖啡因", "咖啡因", "浓茶"), ("不喝咖啡", "咖啡因敏感", "忌咖啡因")),
    (("含精油", "精油", "香薰精油"), ("养猫", "有猫", "家里养猫", "孕妇", "婴儿")),
    (("含海鲜", "海鲜", "虾", "蟹"), ("海鲜过敏", "不吃海鲜", "忌海鲜")),
    (("偏辣", "重辣", "麻辣"), ("不吃辣", "忌辣", "吃不了辣")),
)

# 手动刷新冷却时间记录与后台增量刷新去重表，key=(user_id, person_id)
_LAST_REFRESH_AT: dict[tuple[int, int], float] = {}
_PREF_REFRESH_TASKS: dict[tuple[int, int], asyncio.Task[None]] = {}


def clear_refresh_cooldowns() -> None:
    """清空刷新冷却缓存（供单测隔离用例状态）。"""
    _LAST_REFRESH_AT.clear()


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    """计算两个向量的余弦相似度；零向量返回 0.0。"""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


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


def _format_num(val: Decimal) -> str:
    txt = f"{val:.2f}".rstrip("0").rstrip(".")
    return txt or "0"


def format_price_label(price_min: Decimal | None, price_max: Decimal | None) -> str | None:
    """把价格区间格式化为紧凑的中文标价（如 ¥68 / ¥88–128）。"""
    if price_min is None and price_max is None:
        return None
    if price_min is not None and (price_max is None or price_min == price_max):
        return f"¥{_format_num(price_min)}"
    if price_min is None and price_max is not None:
        return f"≤¥{_format_num(price_max)}"
    assert price_min is not None and price_max is not None
    return f"¥{_format_num(price_min)}–{_format_num(price_max)}"


async def search_catalog(
    session: AsyncSession,
    centroid: Sequence[float],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """用簇质心在公共只读知识库 `catalog_chunks` 检索 Top-K 礼赠/生活方式知识卡。"""
    if not centroid:
        return []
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
            {"vector": literal, "limit": limit},
        )
    ).mappings()
    return [dict(row) for row in rows]


def _extract_taboo_terms(taboos: Sequence[str]) -> list[str]:
    terms: list[str] = []
    for raw in taboos:
        text_val = raw.strip()
        if not text_val:
            continue
        for seg in re.split(r"[，,、；;\s]+", text_val):
            seg = seg.strip()
            if not seg:
                continue
            stripped = seg
            for prefix in _TABOO_PREFIXES:
                if stripped.startswith(prefix) and len(stripped) > len(prefix):
                    stripped = stripped[len(prefix) :].strip()
                    break
            if len(stripped) >= 2:
                terms.append(stripped)
            elif len(seg) >= 2:
                terms.append(seg)
    return list(dict.fromkeys(terms))


_SAFE_NEGATION_RE = re.compile(
    r"(无|不含|零|0|非|去|免|低)(坚果|花生|蔗糖|糖|乳制品|乳糖|奶油|麸质|酒精|咖啡因|精油|海鲜|香菜|辣)"
)


def _strip_safe_negations(text_val: str) -> str:
    """剔除「无坚果 / 不含乳制品 / 0蔗糖」等安全否定词，避免误杀合规商品的推荐理由。"""
    return _SAFE_NEGATION_RE.sub("", text_val)


def _violates_taboo(
    label: str,
    reason: str,
    catalog_meta: dict[str, Any] | Sequence[str],
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
    *,
    extra_text: str = "",
) -> bool:
    """规则拦截：命中个人禁忌雷区、商品 avoid_taboos 或隐性冲突返回 True。"""
    avoid_list = (
        list(catalog_meta.get("avoid_taboos") or [])
        if isinstance(catalog_meta, dict)
        else list(catalog_meta)
    )
    avoid_blob = " ".join(str(x).strip() for x in avoid_list if str(x).strip())
    # 对正文剥离「无坚果/0蔗糖」安全否定词，显式 avoid_taboos 原样保留做硬碰撞
    cleaned_body = _strip_safe_negations(f"{label} {reason} {extra_text}".lower())
    candidate_text = f"{cleaned_body} {avoid_blob.lower()}"

    for term in _extract_taboo_terms(taboos):
        t_low = term.lower()
        if t_low in candidate_text:
            return True
        if t_low.endswith("过敏") and len(t_low) > 2 and t_low[:-2] in candidate_text:
            return True

    facts_blob = "\n".join(confirmed_contents).lower()
    taboos_blob = "\n".join(taboos).lower()
    combined_profile = f"{facts_blob}\n{taboos_blob}"

    # 隐性禁忌硬碰撞（如产品标「含坚果/高糖」× 档案有「坚果过敏/控糖」）
    for product_markers, profile_markers in _IMPLICIT_TABOO_RULES:
        if any(m in candidate_text for m in product_markers) and any(
            pm in combined_profile for pm in profile_markers
        ):
            return True

    for raw_rule in avoid_list:
        rule = str(raw_rule).strip().lower()
        if not rule:
            continue
        if "忌" in rule:
            condition, banned = rule.split("忌", 1)
            cond = condition.strip()
            if cond and cond in combined_profile:
                return True
            if banned.strip() and banned.strip() in taboos_blob:
                return True
            continue
        if rule.startswith("含") and len(rule) >= 2:
            ingredient = rule[1:]
            if ingredient in taboos_blob or f"{ingredient}过敏" in combined_profile:
                return True
        core = rule[:-2] if rule.endswith("过敏") and len(rule) > 2 else rule
        if rule in combined_profile or (len(core) >= 2 and core in taboos_blob):
            return True
    return False


def _product_matches_recent_ledger(product_name: str, recent_ledger_notes: Sequence[str]) -> bool:
    name_low = product_name.strip().lower()
    if len(name_low) < 2:
        return False
    for note in recent_ledger_notes:
        note_low = note.strip().lower()
        if not note_low:
            continue
        if name_low in note_low:
            return True
    return False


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
    dismissed_lower = {lbl.strip().lower() for lbl in dismissed_labels if lbl.strip()}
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

    passed: list[dict[str, Any]] = []
    for prod, score in scored_products:
        if prod.id is None:
            continue
        # 闸门 1：状态（双重兜底）
        if prod.status not in ("active", "seasonal"):
            continue
        # 闸门 3：预算上限过滤（起售价 > budget_max * 1.5 直接剔除）
        if (
            budget_max is not None
            and budget_max > 0
            and prod.price_min is not None
            and prod.price_min > budget_max * BUDGET_OVERFLOW_RATIO
        ):
            continue
        # 闸门 4：近 1 年往来去重 + 已忽略精确防重
        if prod.name.strip().lower() in dismissed_lower:
            continue
        if _product_matches_recent_ledger(prod.name, recent_ledger_notes):
            continue
        # 闸门 2：禁忌硬碰撞（最高优先级）
        if _violates_taboo(
            prod.name,
            prod.selling_points or "",
            prod.avoid_taboos or [],
            taboos,
            confirmed_contents,
            extra_text=f"{prod.category} {prod.target_audience or ''}",
        ):
            continue

        passed.append(
            {
                "id": prod.id,
                "name": prod.name,
                "category": prod.category,
                "price_label": format_price_label(prod.price_min, prod.price_max),
                "is_seasonal": prod.status == "seasonal",
                "selling_points": prod.selling_points or "",
                "scene_tags": list(prod.scene_tags or []),
                "target_audience": prod.target_audience or "",
                "avoid_taboos": list(prod.avoid_taboos or []),
                "score": round(float(score), 4),
            }
        )
        if len(passed) >= limit:
            break
    return passed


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


async def _filter_semantic_dismissed(
    candidates: list[dict[str, Any]],
    dismissed_labels: list[str],
) -> list[dict[str, Any]]:
    """对通过规则拦截的候选做已忽略同义词语义防重（余弦 >= 0.85 拦截）。"""
    if not candidates or not dismissed_labels:
        return candidates
    if not embedding.available():
        return candidates

    cand_labels = [str(c["label"]) for c in candidates]
    vectors = await embedding.embed(cand_labels + dismissed_labels)
    if not vectors or len(vectors) != len(cand_labels) + len(dismissed_labels):
        return candidates

    cand_vecs = vectors[: len(cand_labels)]
    dis_vecs = vectors[len(cand_labels) :]
    kept: list[dict[str, Any]] = []
    for cand, cvec in zip(candidates, cand_vecs, strict=True):
        if any(
            cosine_similarity(cvec, dvec) >= DISMISS_SIMILARITY_THRESHOLD for dvec in dis_vecs
        ):
            continue
        kept.append(cand)
    return kept


async def _load_recent_ledger_notes(session: AsyncSession, person_id: int) -> list[str]:
    cutoff = datetime.now(UTC).date() - timedelta(days=365)
    rows = (
        await session.execute(
            select(Ledger.note)
            .where(
                Ledger.person_id == person_id,
                Ledger.status == "confirmed",
                Ledger.occurred_at >= cutoff,
                Ledger.note.is_not(None),
            )
            .order_by(Ledger.occurred_at.desc())
            .limit(50)
        )
    ).scalars().all()
    return [str(n).strip() for n in rows if n and str(n).strip()]


def _collect_profile_constraints(
    all_confirmed: list[Fact], relationship: Relationship | None
) -> tuple[list[str], list[str], list[str]]:
    behavior_habits = [
        f.content.strip()
        for f in all_confirmed
        if (f.layer == "behavior" or f.category == "structure")
        and f.category not in ("preference", "taboo")
        and (f.content or "").strip()
    ][:8]

    taboos: list[str] = []
    seen_taboos: set[str] = set()
    for t in relationship.taboo if relationship and relationship.taboo else []:
        cleaned = str(t).strip()
        if cleaned and cleaned not in seen_taboos:
            seen_taboos.add(cleaned)
            taboos.append(cleaned)
    for f in all_confirmed:
        if f.category == "taboo" and (f.content or "").strip():
            cleaned = f.content.strip()
            if cleaned not in seen_taboos:
                seen_taboos.add(cleaned)
                taboos.append(cleaned)
    confirmed_contents = [f.content.strip() for f in all_confirmed if (f.content or "").strip()]
    return behavior_habits, taboos, confirmed_contents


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
        clusters = cluster_embeddings([item[1] for item in valid_items], tau=tau)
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
            catalog_hits = await search_catalog(session, centroid or [], limit=5)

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
    deduped: dict[str, dict[str, Any]] = {}
    for cand in filtered:
        norm_key = cand["label"].lower()
        prev = deduped.get(norm_key)
        if prev is None or cand["confidence"] > prev["confidence"]:
            deduped[norm_key] = cand

    max_keep = MAX_PRODUCT_SUGGESTIONS if has_product_candidate else MAX_ACTIVE_SUGGESTIONS
    top_candidates = sorted(
        deduped.values(),
        key=lambda c: (0 if c["kind"] == "product" else 1, -float(c["confidence"]), c["label"]),
    )[:max_keep]

    # 步骤 4 · 仅替换活跃软建议，绝不写 facts / vector_chunks，绝不覆盖 dismissed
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
            async with scoped_session(user_id) as session:
                if await session.get(Person, person_id) is None:
                    return
                # Batch M1（docs/67 §3.2）：泛客池不自动刷新偏好推断，仅核心圈自动触发
                rel_circle = (
                    await session.execute(
                        select(Relationship.circle).where(Relationship.person_id == person_id)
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
