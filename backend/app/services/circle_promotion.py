"""Batch M1：泛客池升格提示引擎（docs/67 §3.4）。

只对 `circle='pool'` 的已确认联系人检测三条信号，**严禁静默自动升级**：
  ① 大额消费信号：单笔已确认收款 ≥ 500 元，或近 30 天累计已确认收款 ≥ 1,000 元
  ② 高频升温信号：近 14 天内发生 ≥ 3 次独立有效会话（按 6 小时切分，防同天碎话误判）
  ③ 大单意向信号：高置信（>= 0.7）已确认事实含企业团购 / 茶歇 / 批量礼盒 / 长期定制意向

冷却规则：
  用户点「暂不关注」后 30 天内不再因同等信号重复提示；
  仅当出现新的单笔已确认收款 >= 500 且严格高于忽略时记录的最高单笔收款额才重新提醒。
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship

SINGLE_PAYMENT_THRESHOLD = Decimal("500")
RECENT_30D_PAYMENT_THRESHOLD = Decimal("1000")
RECENT_14D_SESSIONS_THRESHOLD = 3
SESSION_GAP_HOURS = 6
DISMISS_COOLDOWN_DAYS = 30
INTENT_MIN_CONFIDENCE = 0.7

INTENT_KEYWORDS: tuple[str, ...] = (
    "企业团购",
    "团购",
    "茶歇",
    "批量礼盒",
    "定制礼盒",
    "礼盒定制",
    "长期定制",
    "企业采购",
    "公司团建",
    "伴手礼定制",
    "活动茶歇",
    "企业定制",
)


@dataclass(slots=True)
class PromotionCandidate:
    person_id: int
    nickname: str
    reasons: list[str]
    max_single_amount: Decimal
    last_interaction_at: datetime | None = None


def _to_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _format_yuan(amount: Decimal) -> str:
    if amount == amount.to_integral_value():
        return f"¥{amount:,.0f}"
    return f"¥{amount:,.2f}"


def _count_distinct_sessions(timestamps: list[datetime]) -> int:
    """按 6 小时静默间隔切分独立会话。"""
    if not timestamps:
        return 0
    ordered = sorted(_to_utc(ts) for ts in timestamps)
    gap = timedelta(hours=SESSION_GAP_HOURS)
    sessions = 1
    anchor = ordered[0]
    for ts in ordered[1:]:
        if ts - anchor >= gap:
            sessions += 1
        anchor = ts
    return sessions


def _cooldown_active(
    relationship: Relationship,
    max_single_amount: Decimal,
    now_utc: datetime,
) -> bool:
    """判断 30 天冷却是否仍在生效。出现更高额单笔收款（>=500）可打破冷却。"""
    if relationship.promote_dismissed_at is None:
        return False
    dismissed_at = _to_utc(relationship.promote_dismissed_at)
    if (now_utc - dismissed_at) >= timedelta(days=DISMISS_COOLDOWN_DAYS):
        return False
    prev_max = relationship.promote_dismissed_max_amount or Decimal("0")
    return not (max_single_amount >= SINGLE_PAYMENT_THRESHOLD and max_single_amount > prev_max)


async def list_promotion_candidates(
    session: AsyncSession, *, now: datetime | None = None
) -> list[PromotionCandidate]:
    """扫描泛客池中触发升格信号的已确认联系人，带 30 天防打扰冷却。"""
    now_utc = _to_utc(now) if now is not None else datetime.now(UTC)

    pool_rows = (
        await session.execute(
            select(Person, Relationship)
            .join(Relationship, Relationship.person_id == Person.id)
            .where(Person.status == "confirmed", Relationship.circle == "pool")
            .order_by(Relationship.last_interaction_at.desc().nulls_last(), Person.id.desc())
        )
    ).all()
    if not pool_rows:
        return []

    person_ids = [person.id for person, _ in pool_rows if person.id is not None]
    cutoff_30d_date = (now_utc - timedelta(days=30)).date()
    cutoff_14d = now_utc - timedelta(days=14)

    # 1) 往来收款信号（单笔 >= 500 或近 30 天累计 >= 1000）
    ledger_rows = (
        await session.execute(
            select(Ledger.person_id, Ledger.amount, Ledger.occurred_at).where(
                Ledger.person_id.in_(person_ids),
                Ledger.status == "confirmed",
                Ledger.direction == "in",
            )
        )
    ).all()
    max_single: dict[int, Decimal] = {}
    recent_30d: dict[int, Decimal] = {}
    for pid, amount, occurred_at in ledger_rows:
        amt = Decimal(amount)
        if amt > max_single.get(pid, Decimal("0")):
            max_single[pid] = amt
        if occurred_at >= cutoff_30d_date:
            recent_30d[pid] = recent_30d.get(pid, Decimal("0")) + amt

    # 2) 近 14 天独立会话数（按 6h 窗口聚合 raw_inputs / chat_segments）
    raw_rows = (
        await session.execute(
            select(RawInput.id, RawInput.person_id, RawInput.created_at).where(
                RawInput.person_id.in_(person_ids),
                RawInput.status == "done",
                RawInput.created_at >= cutoff_14d,
            )
        )
    ).all()
    raw_ids = [row[0] for row in raw_rows if row[0] is not None]
    seg_times_by_raw: dict[int, datetime] = {}
    if raw_ids:
        seg_rows = (
            await session.execute(
                select(ChatSegment.raw_input_id, func.max(ChatSegment.said_at))
                .where(
                    ChatSegment.raw_input_id.in_(raw_ids),
                    ChatSegment.said_at.is_not(None),
                )
                .group_by(ChatSegment.raw_input_id)
            )
        ).all()
        for rid, max_said in seg_rows:
            if max_said is not None:
                seg_times_by_raw[rid] = max_said

    times_by_person: dict[int, list[datetime]] = {}
    for rid, pid, created_at in raw_rows:
        if pid is None:
            continue
        ts = seg_times_by_raw.get(rid) or created_at
        if ts is not None and _to_utc(ts) >= cutoff_14d:
            times_by_person.setdefault(pid, []).append(ts)

    # 3) 大单意向事实（已确认且高置信）
    fact_rows = (
        await session.execute(
            select(Fact.person_id, Fact.content).where(
                Fact.person_id.in_(person_ids),
                Fact.status == "confirmed",
                Fact.confidence >= INTENT_MIN_CONFIDENCE,
            )
        )
    ).all()
    intent_by_person: dict[int, str] = {}
    for pid, content in fact_rows:
        if pid in intent_by_person or not content:
            continue
        cleaned = content.strip()
        if any(kw in cleaned for kw in INTENT_KEYWORDS):
            intent_by_person[pid] = cleaned[:40]

    candidates: list[PromotionCandidate] = []
    for person, rel in pool_rows:
        pid = person.id
        if pid is None:
            continue
        single_amt = max_single.get(pid, Decimal("0"))
        sum_30d = recent_30d.get(pid, Decimal("0"))
        sessions_14d = _count_distinct_sessions(times_by_person.get(pid, []))
        intent = intent_by_person.get(pid)

        reasons: list[str] = []
        if single_amt >= SINGLE_PAYMENT_THRESHOLD:
            reasons.append(f"单笔收款 {_format_yuan(single_amt)}")
        if sum_30d >= RECENT_30D_PAYMENT_THRESHOLD:
            reasons.append(f"近 30 天累计收款 {_format_yuan(sum_30d)}")
        if sessions_14d >= RECENT_14D_SESSIONS_THRESHOLD:
            reasons.append(f"近 14 天互动 {sessions_14d} 次")
        if intent:
            reasons.append(f"大单意向：{intent}")

        if not reasons:
            continue
        if _cooldown_active(rel, single_amt, now_utc):
            continue

        candidates.append(
            PromotionCandidate(
                person_id=pid,
                nickname=person.nickname,
                reasons=reasons,
                max_single_amount=single_amt,
                last_interaction_at=rel.last_interaction_at,
            )
        )

    candidates.sort(
        key=lambda c: (
            -len(c.reasons),
            -c.max_single_amount,
            -(c.last_interaction_at.timestamp() if c.last_interaction_at else 0.0),
        )
    )
    return candidates


async def dismiss_promotion(
    session: AsyncSession, person_id: int, *, now: datetime | None = None
) -> Relationship:
    """对某泛客点「暂不关注」：写 30 天冷却与当前最高单笔已确认收款额。"""
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    rel = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    if rel is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人的关系档案", status_code=404)

    max_amt = (
        await session.execute(
            select(func.max(Ledger.amount)).where(
                Ledger.person_id == person_id,
                Ledger.status == "confirmed",
                Ledger.direction == "in",
            )
        )
    ).scalar_one_or_none()

    rel.promote_dismissed_at = _to_utc(now) if now is not None else datetime.now(UTC)
    rel.promote_dismissed_max_amount = Decimal(max_amt) if max_amt is not None else Decimal("0")
    session.add(rel)
    await session.commit()
    return rel
