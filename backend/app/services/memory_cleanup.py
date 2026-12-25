"""记忆清洗与归并服务（v1.1.5，specs/04-extract.md）。

核心职责：
  1. 语义与词面事实去重：合并同一联系人同类别下的同义冗余事实，
     软撤销冗余条并清理其 `vector_chunks`；
  2. 半衰期相关性衰减归并：按类别半衰期刷新非受保护事实的 `weight`，对跌破阈值的过期短期事实
     （`mood` / `situation`）做软归档（`status='revoked'`）并清理失效索引切片。

硬红线（不可违背）：
  - 全链路依赖 PostgreSQL RLS 隔离，查询一律不写 `where user_id`；
  - 绝不 import fastapi；日志只记 `person_id` 与计数，绝不输出人名、事实原文或证据；
  - **永不衰减、永不删除、永不自动归档**：
      ① 活跃禁忌（`category == 'taboo'`）；
      ② 永久属性（`category == 'permanent'` 或 `half_life_days IS NULL`）；
      ③ 用户手工录入事实（`captured_by == 'manual'`）；
      ④ 含高风险关键信息（生日/过敏/忌口/金额账期/预算/孕哺/健康病史/养猫忌精油等）的已确认事实。
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.models.fact import Fact
from app.models.person import Person
from app.models.vector import VectorChunk
from app.services import denoise, product_guard, profile

logger = logging.getLogger(__name__)

# 永不衰减、永不被自动去重撤销或归档的类别
PROTECTED_CATEGORIES: frozenset[str] = frozenset({"taboo", "permanent"})
# 允许在低权重过期后自动软归档的短期类别
ARCHIVABLE_CATEGORIES: frozenset[str] = frozenset({"mood", "situation"})

SEMANTIC_DEDUP_THRESHOLD = 0.90
BIGRAM_DEDUP_THRESHOLD = 0.78
ARCHIVE_WEIGHT_THRESHOLD = 0.15
WEIGHT_EPSILON = 0.005
_CN_FILLER_PARTICLES = ("的", "了", "着", "呢", "吧", "啊", "呀")

# 高风险字段关键词：已确认事实命中任意词时受保护，不自动衰减归档也不被自动合并抹除
_HIGH_STAKES_MARKERS: tuple[str, ...] = (
    "生日",
    "农历",
    "阴历",
    "过敏",
    "忌口",
    "禁忌",
    "不能吃",
    "不能喝",
    "不吃",
    "不喝",
    "乳糖",
    "控糖",
    "糖尿病",
    "血糖",
    "痛风",
    "高血压",
    "怀孕",
    "备孕",
    "哺乳",
    "手术",
    "住院",
    "欠款",
    "尾款",
    "结款",
    "定金",
    "账期",
    "预算",
    "专票",
    "公账",
    "合同",
    "养猫",
    "忌精油",
)


@dataclass(slots=True)
class MemoryConsolidationReport:
    """单用户记忆清洗汇总（零 PII）。"""

    persons_scanned: int = 0
    duplicates_merged: int = 0
    weights_decayed: int = 0
    stale_archived: int = 0
    protected_skipped: int = 0
    chunks_cleaned: int = 0
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_protected_fact(fact: Fact) -> bool:
    """判定一条已确认事实是否属于受保护高风险记忆（永不衰减/自动删除）。"""
    if fact.category in PROTECTED_CATEGORIES:
        return True
    if fact.half_life_days is None:
        return True
    if fact.captured_by == "manual":
        return True
    content = (fact.content or "").strip()
    if any(marker in content for marker in _HIGH_STAKES_MARKERS):
        return True
    return False


def _char_bigram_jaccard(norm_a: str, norm_b: str) -> float:
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    if len(norm_a) < 4 or len(norm_b) < 4:
        return 0.0
    bi_a = {norm_a[i : i + 2] for i in range(len(norm_a) - 1)}
    bi_b = {norm_b[i : i + 2] for i in range(len(norm_b) - 1)}
    union = len(bi_a | bi_b)
    return (len(bi_a & bi_b) / union) if union else 0.0


def _strip_cn_particles(norm: str) -> str:
    out = norm
    for p in _CN_FILLER_PARTICLES:
        out = out.replace(p, "")
    return out


def _facts_are_semantic_duplicates(
    cand_text: str,
    ref_text: str,
    cand_vec: list[float] | None,
    ref_vec: list[float] | None,
    *,
    similarity_threshold: float = SEMANTIC_DEDUP_THRESHOLD,
    bigram_threshold: float = BIGRAM_DEDUP_THRESHOLD,
) -> bool:
    """判断同人同类别两条非受保护事实是否为同义冗余（严格避开数值/年级更新）。"""
    norm_cand = _strip_cn_particles(denoise.normalize_fact_text(cand_text))
    norm_ref = _strip_cn_particles(denoise.normalize_fact_text(ref_text))
    if not norm_cand or not norm_ref:
        return False

    # 数值或年级不同（如「预算200→500」「高二→高三」）属于状态更新而非冗余重复
    cand_vals = denoise._extract_value_tokens(cand_text)
    ref_vals = denoise._extract_value_tokens(ref_text)
    if cand_vals and ref_vals and cand_vals != ref_vals:
        return False

    if norm_cand == norm_ref:
        return True
    if _char_bigram_jaccard(norm_cand, norm_ref) >= bigram_threshold:
        return True
    if cand_vec and ref_vec:
        if product_guard.cosine_similarity(cand_vec, ref_vec) >= similarity_threshold:
            return True
    return False


def _fact_priority_key(fact: Fact) -> tuple[int, int, float, float, float, int, int]:
    """决定重复簇内保留哪条作为主事实：受保护/手工 > 权重高 > 置信度高 > 更新近 > 描述更完整。"""
    anchor = fact.last_confirmed_at or fact.created_at
    ts = anchor.timestamp() if isinstance(anchor, datetime) else 0.0
    return (
        1 if is_protected_fact(fact) else 0,
        1 if fact.captured_by == "manual" else 0,
        float(fact.weight or 0.0),
        float(fact.confidence or 0.0),
        ts,
        len((fact.content or "").strip()),
        -(fact.id or 0),
    )


async def _load_fact_vectors(
    session: AsyncSession, fact_ids: list[int]
) -> dict[int, list[float]]:
    if not fact_ids:
        return {}
    rows = (
        await session.execute(
            select(VectorChunk.source_id, VectorChunk.embedding).where(
                VectorChunk.source_type == "fact",
                VectorChunk.source_id.in_(fact_ids),
                VectorChunk.embedding.is_not(None),
            )
        )
    ).all()
    vec_map: dict[int, list[float]] = {}
    for sid, vec in rows:
        if sid is not None and vec and int(sid) not in vec_map:
            vec_map[int(sid)] = [float(v) for v in vec]
    return vec_map


async def deduplicate_person_facts(
    session: AsyncSession,
    person_id: int,
    *,
    similarity_threshold: float = SEMANTIC_DEDUP_THRESHOLD,
    bigram_threshold: float = BIGRAM_DEDUP_THRESHOLD,
    dry_run: bool = False,
) -> tuple[int, int, int]:
    """对单人已确认的非受保护事实执行语义/词面去重。

    返回 `(duplicates_merged, protected_skipped, chunks_cleaned)`。
    """
    facts = list(
        (
            await session.execute(
                select(Fact).where(Fact.person_id == person_id, Fact.status == "confirmed")
            )
        )
        .scalars()
        .all()
    )
    if len(facts) < 2:
        protected_count = sum(1 for f in facts if is_protected_fact(f))
        return 0, protected_count, 0

    fact_ids = [int(f.id) for f in facts if f.id is not None]
    vec_map = await _load_fact_vectors(session, fact_ids)

    by_category: dict[str, list[Fact]] = {}
    protected_skipped = 0
    for fact in facts:
        if fact.category in PROTECTED_CATEGORIES:
            protected_skipped += 1
            continue
        by_category.setdefault(fact.category, []).append(fact)

    revoked_ids: list[int] = []
    merged_count = 0

    for _category, group in by_category.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=_fact_priority_key, reverse=True)
        canonicals: list[Fact] = []
        for cand in ordered:
            # 高风险/手工确认事实永不被自动撤销
            if is_protected_fact(cand):
                protected_skipped += 1
                canonicals.append(cand)
                continue

            cand_vec = vec_map.get(int(cand.id)) if cand.id is not None else None
            matched_winner: Fact | None = None
            for winner in canonicals:
                win_vec = vec_map.get(int(winner.id)) if winner.id is not None else None
                if _facts_are_semantic_duplicates(
                    cand.content,
                    winner.content,
                    cand_vec,
                    win_vec,
                    similarity_threshold=similarity_threshold,
                    bigram_threshold=bigram_threshold,
                ):
                    matched_winner = winner
                    break

            if matched_winner is None:
                canonicals.append(cand)
                continue

            merged_count += 1
            if not dry_run:
                # 合并增益：主事实保留最高置信度与最高权重
                matched_winner.confidence = max(
                    float(matched_winner.confidence or 0.0), float(cand.confidence or 0.0)
                )
                matched_winner.weight = max(
                    float(matched_winner.weight or 0.0), float(cand.weight or 0.0)
                )
                cand.status = "revoked"
                session.add(matched_winner)
                session.add(cand)
                if cand.id is not None:
                    revoked_ids.append(int(cand.id))

    chunks_cleaned = 0
    if revoked_ids and not dry_run:
        res = await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == "fact",
                VectorChunk.source_id.in_(revoked_ids),
            )
        )
        chunks_cleaned = int(res.rowcount or 0)

    return merged_count, protected_skipped, chunks_cleaned


async def consolidate_relevance_decay(
    session: AsyncSession,
    *,
    person_id: int | None = None,
    today: date | None = None,
    archive_threshold: float = ARCHIVE_WEIGHT_THRESHOLD,
    dry_run: bool = False,
) -> tuple[int, int, int, int, set[int]]:
    """按类别半衰期重算非受保护事实权重，并对跌破阈值的过期短期事实做软归档。

    返回 `(weights_decayed, stale_archived, protected_skipped, chunks_cleaned, dirty_person_ids)`。
    """
    reference = today or local_today()
    stmt = select(Fact).where(Fact.status == "confirmed")
    if person_id is not None:
        stmt = stmt.where(Fact.person_id == person_id)
    facts = list((await session.execute(stmt)).scalars().all())

    weights_decayed = 0
    stale_archived = 0
    protected_skipped = 0
    archived_ids: list[int] = []
    dirty_persons: set[int] = set()

    for fact in facts:
        if is_protected_fact(fact):
            protected_skipped += 1
            continue

        half_life = fact.half_life_days or profile.HALF_LIFE.get(fact.category)
        if half_life is None or half_life <= 0:
            protected_skipped += 1
            continue

        anchor = fact.last_confirmed_at or fact.created_at
        new_weight = profile.compute_weight(half_life, anchor, today=reference)

        # 短期低风险类别（mood / situation）且已过结束日、权重跌破阈值 → 软归档清理噪声
        past_end = fact.ends_at is None or fact.ends_at < reference
        if (
            fact.category in ARCHIVABLE_CATEGORIES
            and new_weight <= archive_threshold
            and past_end
        ):
            stale_archived += 1
            if not dry_run:
                fact.weight = new_weight
                fact.status = "revoked"
                session.add(fact)
                if fact.id is not None:
                    archived_ids.append(int(fact.id))
                dirty_persons.add(fact.person_id)
            continue

        if abs(new_weight - float(fact.weight)) >= WEIGHT_EPSILON:
            weights_decayed += 1
            if not dry_run:
                fact.weight = new_weight
                session.add(fact)
                dirty_persons.add(fact.person_id)

    chunks_cleaned = 0
    if archived_ids and not dry_run:
        res = await session.execute(
            delete(VectorChunk).where(
                VectorChunk.source_type == "fact",
                VectorChunk.source_id.in_(archived_ids),
            )
        )
        chunks_cleaned = int(res.rowcount or 0)

    return weights_decayed, stale_archived, protected_skipped, chunks_cleaned, dirty_persons


async def consolidate_user_memory(
    session: AsyncSession,
    *,
    today: date | None = None,
    dry_run: bool = False,
) -> MemoryConsolidationReport:
    """单用户 RLS 安全记忆清洗总入口：逐人语义去重 + 全量半衰期衰减归并。"""
    person_ids = list(
        (
            await session.execute(
                select(Fact.person_id).where(Fact.status == "confirmed").distinct()
            )
        )
        .scalars()
        .all()
    )
    report = MemoryConsolidationReport(persons_scanned=len(person_ids), dry_run=dry_run)
    dirty_persons: set[int] = set()

    for pid in person_ids:
        merged, _prot_dedup, cleaned = await deduplicate_person_facts(
            session, int(pid), dry_run=dry_run
        )
        report.duplicates_merged += merged
        report.chunks_cleaned += cleaned
        if merged > 0:
            dirty_persons.add(int(pid))

    if not dry_run and report.duplicates_merged > 0:
        await session.flush()

    decayed, archived, prot_decay, decay_chunks, decay_dirty = (
        await consolidate_relevance_decay(session, today=today, dry_run=dry_run)
    )
    report.weights_decayed += decayed
    report.stale_archived += archived
    report.protected_skipped += prot_decay
    report.chunks_cleaned += decay_chunks
    dirty_persons.update(decay_dirty)

    if not dry_run and dirty_persons:
        persons = list(
            (await session.execute(select(Person).where(Person.id.in_(dirty_persons))))
            .scalars()
            .all()
        )
        for person in persons:
            person.summary_stale = True
            session.add(person)

    if not dry_run and (
        report.duplicates_merged or report.weights_decayed or report.stale_archived
    ):
        await session.commit()

    logger.info(
        "memory consolidation persons=%s merged=%s decayed=%s "
        "archived=%s protected=%s chunks=%s dry_run=%s",
        report.persons_scanned,
        report.duplicates_merged,
        report.weights_decayed,
        report.stale_archived,
        report.protected_skipped,
        report.chunks_cleaned,
        dry_run,
    )
    return report
