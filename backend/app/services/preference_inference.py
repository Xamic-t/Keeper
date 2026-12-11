"""Phase B：基于分簇质心 RAG 的抗干扰偏好推断引擎（docs/63 §3）。

四条不可妥协的红线：
  ① 推断产物只落独立软建议表 `inferred_preferences`，严禁写入 `facts` 或 `vector_chunks`
  ② 只对 `category='preference'` 的已确认事实聚类，作息习惯（behavior/structure）与禁忌绝不入簇
  ③ 使用纯 Python Average Linkage（τ=0.63，由 calibrate_cluster_tau.py 对 BAAI/bge-m3 实测），
     杜绝单链桥接塌缩；孤立单点（len == 1）不建质心，不拉偏核心簇
  ④ 缺/跨簇 `evidence_fact_ids`、命中禁忌或 `avoid_taboos`、命中已忽略同义词（cos>=0.85）一律丢弃
"""

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.errors import AppError, ErrorCode
from app.db import scoped_session
from app.models.fact import Fact
from app.models.person import Person
from app.models.preference import InferredPreference
from app.models.relationship import Relationship
from app.models.vector import VectorChunk
from app.services import embedding, rag
from app.services.vision import vision

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v1"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"

# 由 backend/scripts/calibrate_cluster_tau.py 在 BAAI/bge-m3 上实测确定：
# 正样本 22 对中位数 0.6569 / 均值 0.6697，负样本 22 对中位数 0.5236 / 均值 0.5274，
# 抗干扰 F0.5 最优阈值 τ = 0.63（P=0.8889, R=0.7273, F0.5=0.8511）。
DEFAULT_CLUSTER_TAU = 0.63
MIN_EFF_WEIGHT = 0.15
MIN_PREFERENCE_FACTS = 3
MIN_CLUSTER_SIZE = 2
DISMISS_SIMILARITY_THRESHOLD = 0.85
MAX_ACTIVE_SUGGESTIONS = 5
MANUAL_REFRESH_COOLDOWN_S = 300.0
AUTO_REFRESH_DELTA = 2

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
    """计算时间衰减后的有效权重：eff_weight = weight * exp(-age_days / half_life)。"""
    anchor = fact.last_confirmed_at or fact.created_at
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=UTC)
    age_days = max((now - anchor).total_seconds() / 86400.0, 0.0)
    half_life = fact.half_life_days if (fact.half_life_days and fact.half_life_days > 0) else 180
    return float(fact.weight) * math.exp(-age_days / half_life)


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


def _violates_taboo(
    label: str,
    reason: str,
    catalog_meta: dict[str, Any],
    taboos: Sequence[str],
    confirmed_contents: Sequence[str],
) -> bool:
    """规则拦截：命中个人禁忌雷区或知识卡 avoid_taboos 条件冲突则返回 True。"""
    candidate_text = f"{label} {reason}".lower()
    for term in _extract_taboo_terms(taboos):
        if term.lower() in candidate_text:
            return True

    facts_blob = "\n".join(confirmed_contents).lower()
    taboos_blob = "\n".join(taboos).lower()
    combined_profile = f"{facts_blob}\n{taboos_blob}"

    for raw_rule in catalog_meta.get("avoid_taboos") or []:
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
        core = rule[:-2] if rule.endswith("过敏") and len(rule) > 2 else rule
        if rule in combined_profile or (len(core) >= 2 and core in taboos_blob):
            return True
    return False


def _render_infer_prompt(
    *,
    person: Person,
    relationship: Relationship | None,
    cluster_facts: list[Fact],
    catalog_candidates: list[dict[str, Any]],
    raw_contexts: list[dict[str, Any]],
    behavior_habits: list[str],
    taboos: list[str],
    dismissed_labels: list[str],
) -> str:
    template_path = PROMPTS_DIR / f"{PROMPT_VERSION}_infer_preference.md"
    try:
        template = template_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise AppError(ErrorCode.INTERNAL_ERROR, "偏好推断模板缺失", status_code=500) from exc

    values = {
        "nickname": person.nickname,
        "stage": relationship.stage if relationship else "new",
        "budget_min": str(relationship.gift_budget_min) if relationship else "",
        "budget_max": str(relationship.gift_budget_max) if relationship else "",
        "cluster_facts": json.dumps(
            [{"id": f.id, "content": f.content} for f in cluster_facts],
            ensure_ascii=False,
        ),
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
    """返回某人当前活跃的偏好软建议（按置信度降序）。"""
    if await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
    stmt = (
        select(InferredPreference)
        .where(
            InferredPreference.person_id == person_id,
            InferredPreference.status == "active",
        )
        .order_by(InferredPreference.confidence.desc(), InferredPreference.created_at.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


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


async def refresh_inferred_preferences(
    session: AsyncSession,
    user_id: int,
    person_id: int,
    *,
    respect_cooldown: bool = True,
    tau: float = DEFAULT_CLUSTER_TAU,
) -> list[InferredPreference]:
    """执行四步确定性偏好推断并将结果写入独立软建议表 `inferred_preferences`。"""
    person = await session.get(Person, person_id)
    if person is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    now_mono = time.monotonic()
    key = (user_id, person_id)
    if respect_cooldown:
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

    # 步骤 1 · 精准取数与冷启动门控（仅限 confirmed + preference + 非空向量）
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

    if len(valid_items) < MIN_PREFERENCE_FACTS:
        await _clear_active_preferences(session, person_id)
        _LAST_REFRESH_AT[key] = time.monotonic()
        return []

    # 拉取全量已确认事实、关系禁忌与历史已忽略词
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

    # 步骤 2 · Average Linkage 凝聚聚类，仅保留 len >= 2 的高内聚子簇
    clusters = cluster_embeddings([item[1] for item in valid_items], tau=tau)
    valid_clusters = [c for c in clusters if len(c) >= MIN_CLUSTER_SIZE]
    if not valid_clusters:
        await _clear_active_preferences(session, person_id)
        _LAST_REFRESH_AT[key] = time.monotonic()
        return []

    # 步骤 3 · 双路 RAG 召回 + LLM 精排 + 硬校验
    raw_candidates: list[dict[str, Any]] = []
    llm_failed_all = True
    for cluster in valid_clusters:
        cluster_facts = [valid_items[idx][0] for idx in cluster]
        cluster_vecs = [valid_items[idx][1] for idx in cluster]
        cluster_weights = [valid_items[idx][2] for idx in cluster]
        cluster_fact_id_set = {f.id for f in cluster_facts if f.id is not None}

        try:
            centroid = compute_weighted_centroid(cluster_vecs, cluster_weights)
        except ValueError:
            continue

        catalog_hits = await search_catalog(session, centroid, limit=5)
        catalog_by_code = {str(item["code"]): item for item in catalog_hits}
        raw_hits = await rag.search(
            session,
            "",
            limit=3,
            person_id=person_id,
            source_types=["raw_input"],
            query_vector=centroid,
        )

        prompt = _render_infer_prompt(
            person=person,
            relationship=relationship,
            cluster_facts=cluster_facts,
            catalog_candidates=catalog_hits,
            raw_contexts=raw_hits,
            behavior_habits=behavior_habits,
            taboos=taboos,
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
        for item in suggestions:
            if accepted_in_cluster >= 2 or not isinstance(item, dict):
                break
            label = str(item.get("label") or "").strip()[:80]
            reason = str(item.get("reason") or "").strip()
            if not label or not reason:
                continue
            if label.lower() in dismissed_lower:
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
                    "label": label,
                    "reason": reason,
                    "cluster_summary": cluster_summary,
                    "evidence_fact_ids": list(dict.fromkeys(eids)),
                    "catalog_code": catalog_code,
                    "confidence": confidence,
                }
            )
            accepted_in_cluster += 1

    if llm_failed_all and not raw_candidates:
        # 上游完全失败时保留当前活跃建议，不清空既有结果
        return await list_active_preferences(session, person_id)

    filtered = await _filter_semantic_dismissed(raw_candidates, dismissed_labels)
    deduped: dict[str, dict[str, Any]] = {}
    for cand in filtered:
        norm_key = cand["label"].lower()
        prev = deduped.get(norm_key)
        if prev is None or cand["confidence"] > prev["confidence"]:
            deduped[norm_key] = cand

    top_candidates = sorted(
        deduped.values(),
        key=lambda c: (-float(c["confidence"]), c["label"]),
    )[:MAX_ACTIVE_SUGGESTIONS]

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
            label=cand["label"],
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

    _LAST_REFRESH_AT[key] = time.monotonic()
    logger.info(
        "preference inference refreshed person_id=%s clusters=%s active=%s",
        person_id,
        len(valid_clusters),
        len(created_rows),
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
