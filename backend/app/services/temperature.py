"""关系温度与需求感知（v3.9，`ARCHITECTURE` §23.12）。

对应文档：`docs/03` §5.4（五维因子 + 公式 + 误报控制）、`docs/01` §6.2（2×2）、
`docs/58-需求感知-算法与代码缺陷记录.md`（C-01～C-08 纯代码修复）

**温度不是模型打的分**，是五维加权算出来的——可复现、可解释、可答辩。
三条硬规矩：
  ① 频率相对**自己的基线**算，不算绝对值（短历史/样本不足时降权，不送满分 1.0）
  ② 冷启动（会话数 < 2 次）不评分，不给编出来的分
  ③ 温度只用于排序和提示，**不用于自动发消息**（第一阶段连提醒都不改）

「互动」的唯一口径（内存级 6 小时会话聚合，不新建表）：
  一次互动 = 一个 6 小时会话窗口内的 `raw_inputs`（同日连传多张同段截图合为 1 次）
  时间锚点 = 优先取 `chat_segments.said_at`，缺失时回退 `raw_inputs.created_at`
  轮次     = 按会话取 `chat_segments` 条数的中位数（避免单次长聊天拉偏均值）
  他主动   = 该会话最早一条 segment 的 `speaker='other'`
  金额     = `ledger`（status='confirmed'）
"""

import logging
import math
import statistics
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from app.models.temperature import TemperatureSnapshot

logger = logging.getLogger(__name__)

# docs/03 §5.4：五维权重（合计 1.0）
WEIGHTS: dict[str, float] = {
    "recency": 0.30,
    "frequency": 0.25,
    "quality": 0.20,
    "value": 0.15,
    "initiative": 0.10,
}
FACTOR_LABELS: dict[str, str] = {
    "recency": "新近度",
    "frequency": "频率",
    "quality": "质量",
    "value": "价值",
    "initiative": "主动性",
}
# 冷启动：会话数少于这么多次不评分
COLD_START_INTERACTIONS = 2
# 同段聊天连传多张截图的聚合窗口（C-04，6 小时内归为同一会话）
SESSION_GAP_HOURS = 6
# 频率基线最小门槛（C-03）：历史跨度 ≥30 天且至少 5 次会话，否则该维度降权不送满分
MIN_FREQUENCY_SESSIONS = 5
MIN_FREQUENCY_SPAN_DAYS = 30
# 价值趋势最小门槛（C-07）：历史跨度 ≥90 天且有历史金额，否则降权
MIN_VALUE_SPAN_DAYS = 90
# 趋势阈值：±5 分以内算「平」，避免把噪声当信号
TREND_THRESHOLD = 5
# 场景信号窗口：近 60 天内有 situation 类事实
SCENARIO_WINDOW_DAYS = 60
# 降温提示门槛（docs/03 误报控制）：至少 3 个因子同降 + 降幅超过 20 分
ALERT_MIN_DECLINING_FACTORS = 3
ALERT_MIN_DROP = 20
# 历史基线最少按 1 个月算，否则新关系会被自己的"高频"骗
MIN_HISTORY_MONTHS = 1.0
RECENT_WINDOW_DAYS = 30
VALUE_WINDOW_DAYS = 90

QUADRANT_LABELS: dict[str, str] = {
    "act": "该出手：有场景、关系在升温",
    "hold": "别打扰：他正遇上事，关系在降温",
    "maintain": "正常维护：按节奏走",
    "care": "去关心一句：没场景信号，但可能在变凉",
    "unknown": "还没有基线：再互动几次才能判断",
}


@dataclass(slots=True)
class TemperatureReading:
    """一次温度计算的结果。`score=None` 表示数据不足。"""

    score: int | None
    insufficient: bool
    factors: dict[str, Any] = field(default_factory=dict)
    trend: int | None = None
    direction: str = "unknown"
    scenario: bool = False
    quadrant: str = "unknown"
    quadrant_label: str = QUADRANT_LABELS["unknown"]
    declining_factors: int = 0
    alert_allowed: bool = False
    interactions: int = 0
    computed_at: datetime | None = None


@dataclass(slots=True)
class _SessionEvent:
    """内存级会话聚合结果（C-01/C-04/C-08），不建表。"""

    started_at: datetime
    ended_at: datetime
    turns: int
    initiated_by_other: bool
    raw_input_ids: list[int] = field(default_factory=list)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _normalize(value: float) -> float:
    return max(0.0, min(1.0, value))


async def _interactions(session: AsyncSession, person_id: int) -> list[RawInput]:
    return list(
        (
            await session.execute(
                select(RawInput)
                .where(RawInput.person_id == person_id, RawInput.status == "done")
                .order_by(RawInput.created_at)
            )
        )
        .scalars()
        .all()
    )


async def _aggregate_sessions(
    session: AsyncSession, rows: list[RawInput], reference: date
) -> list[_SessionEvent]:
    """把 raw_inputs 聚合成会话（C-01 时间锚点 + C-04 6h 窗口聚合 + C-08 轮次统计）。"""
    raw_ids = [row.id for row in rows if row.id is not None]
    segs_by_input: dict[int, list[tuple[int, str, datetime | None]]] = {}
    if raw_ids:
        seg_rows = (
            await session.execute(
                select(
                    ChatSegment.raw_input_id,
                    ChatSegment.seq,
                    ChatSegment.speaker,
                    ChatSegment.said_at,
                )
                .where(ChatSegment.raw_input_id.in_(raw_ids))
                .order_by(ChatSegment.raw_input_id, ChatSegment.seq)
            )
        ).all()
        for raw_input_id, seq, speaker, said_at in seg_rows:
            segs_by_input.setdefault(raw_input_id, []).append((seq, speaker, said_at))

    items: list[tuple[datetime, datetime, int, int, bool]] = []
    for row in rows:
        if row.id is None:
            continue
        segs = segs_by_input.get(row.id, [])
        said_times = [_to_utc(said_at) for _, _, said_at in segs if said_at is not None]
        if said_times:
            started_at = min(said_times)
            ended_at = max(said_times)
        else:
            created = _to_utc(row.created_at)
            started_at = created
            ended_at = created
        if started_at.date() > reference:
            continue
        initiated = bool(segs and segs[0][1] == "other")
        items.append((started_at, ended_at, row.id, len(segs), initiated))

    items.sort(key=lambda item: (item[0], item[1], item[2]))
    gap = timedelta(hours=SESSION_GAP_HOURS)
    sessions: list[_SessionEvent] = []
    for started_at, ended_at, raw_id, turns, initiated in items:
        if not sessions or (started_at - sessions[-1].ended_at) > gap:
            sessions.append(
                _SessionEvent(
                    started_at=started_at,
                    ended_at=ended_at,
                    turns=turns,
                    initiated_by_other=initiated,
                    raw_input_ids=[raw_id],
                )
            )
        else:
            current = sessions[-1]
            if ended_at > current.ended_at:
                current.ended_at = ended_at
            current.turns += turns
            current.raw_input_ids.append(raw_id)
    return sessions


async def _amounts(
    session: AsyncSession, person_id: int, recent_since: date, until: date
) -> tuple[float, float]:
    """一次 SQL 聚合同时算出历史总金额与近窗口金额，避免把所有往来行拉回内存。"""
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(Ledger.amount), 0),
                func.coalesce(
                    func.sum(case((Ledger.occurred_at >= recent_since, Ledger.amount), else_=0)),
                    0,
                ),
            ).where(
                Ledger.person_id == person_id,
                Ledger.status == "confirmed",
                Ledger.occurred_at <= until,
            )
        )
    ).one()
    return float(row[0] or 0), float(row[1] or 0)


async def _has_scenario(session: AsyncSession, person_id: int, today: date) -> bool:
    """场景信号：近 60 天内有已确认的 situation 类事实（优先用 chat_segments.said_at 锚定）。"""
    rows = (
        await session.execute(
            select(
                Fact.id,
                Fact.source_type,
                Fact.source_id,
                Fact.captured_at,
                Fact.created_at,
            ).where(
                Fact.person_id == person_id,
                Fact.status == "confirmed",
                Fact.category == "situation",
            )
        )
    ).all()
    if not rows:
        return False

    source_ids = [
        source_id
        for _, source_type, source_id, _, _ in rows
        if source_type in {"screenshot", "text"} and source_id is not None
    ]
    said_by_input: dict[int, datetime] = {}
    if source_ids:
        seg_rows = (
            await session.execute(
                select(ChatSegment.raw_input_id, func.min(ChatSegment.said_at))
                .where(
                    ChatSegment.raw_input_id.in_(source_ids),
                    ChatSegment.said_at.is_not(None),
                )
                .group_by(ChatSegment.raw_input_id)
            )
        ).all()
        for raw_input_id, min_said in seg_rows:
            if min_said is not None:
                said_by_input[raw_input_id] = _to_utc(min_said)

    for _, source_type, source_id, captured_at, created_at in rows:
        anchor_dt: datetime | None = None
        if source_type in {"screenshot", "text"} and source_id is not None:
            anchor_dt = said_by_input.get(source_id)
        if anchor_dt is None:
            anchor_dt = _to_utc(captured_at) if captured_at is not None else _to_utc(created_at)
        age_days = (today - anchor_dt.date()).days
        if 0 <= age_days <= SCENARIO_WINDOW_DAYS:
            return True
    return False


def _effective_weights(ready: dict[str, bool]) -> dict[str, float]:
    """未满足基线门槛的维度降权为 0，剩余权重按原比例归一化至 1.0（C-03 / C-07）。"""
    active_total = sum(WEIGHTS[name] for name in WEIGHTS if ready.get(name, True))
    if active_total <= 0:
        return dict(WEIGHTS)
    return {
        name: round(WEIGHTS[name] / active_total, 4) if ready.get(name, True) else 0.0
        for name in WEIGHTS
    }


async def compute(
    session: AsyncSession, person_id: int, today: date | None = None
) -> TemperatureReading:
    """算一次温度（不落库）。数据不足时返回 `insufficient=True` + `score=None`。"""
    reference = today or local_today()
    rows = await _interactions(session, person_id)
    sessions = await _aggregate_sessions(session, rows, reference)
    count = len(sessions)
    if count < COLD_START_INTERACTIONS:
        return TemperatureReading(
            score=None,
            insufficient=True,
            interactions=count,
            factors={"reason": f"有效会话只有 {count} 次，至少 {COLD_START_INTERACTIONS} 次才评分"},
            quadrant="unknown",
            quadrant_label=QUADRANT_LABELS["unknown"],
            computed_at=datetime.now(UTC),
        )

    first_at = sessions[0].started_at.date()
    last_at = sessions[-1].ended_at.date()
    days_since = max(0, (reference - last_at).days)
    span_days = max(0, (reference - first_at).days)
    history_months = max(MIN_HISTORY_MONTHS, span_days / 30.0)
    recent_cutoff = reference - timedelta(days=RECENT_WINDOW_DAYS)
    recent_count = sum(1 for item in sessions if item.ended_at.date() >= recent_cutoff)

    # C-08：按会话取轮次中位数，避免长聊天拉偏平均值
    median_turns = float(statistics.median(item.turns for item in sessions))
    proactive_ratio = sum(1 for item in sessions if item.initiated_by_other) / count

    total_amount, recent_amount = await _amounts(
        session, person_id, reference - timedelta(days=VALUE_WINDOW_DAYS), reference
    )
    monthly_amount = total_amount / history_months

    # C-03 / C-07：短历史或低样本量时不对 frequency / value 编造满分，降权并给中性 0.5 展示值
    freq_ready = span_days >= MIN_FREQUENCY_SPAN_DAYS and count >= MIN_FREQUENCY_SESSIONS
    value_ready = total_amount > 0 and span_days >= MIN_VALUE_SPAN_DAYS
    baseline = count / history_months
    ready = {
        "recency": True,
        "frequency": freq_ready,
        "quality": True,
        "value": value_ready,
        "initiative": True,
    }
    eff_weights = _effective_weights(ready)

    raw_factors = {
        "recency": days_since,
        "frequency": recent_count,
        "quality": median_turns,
        "value": recent_amount,
        "initiative": proactive_ratio,
    }
    normalized = {
        # 指数衰减：30 天没联系掉到 ~37%
        "recency": _normalize(math.exp(-days_since / 30.0)),
        # 相对自己的基线：仅在满足样本门槛时计算，否则中性 0.5 且降权
        "frequency": _normalize(recent_count / baseline) if (freq_ready and baseline > 0) else 0.5,
        "quality": _normalize(0.5 * min(1.0, median_turns / 10.0) + 0.5 * proactive_ratio),
        # 短历史或无金额时给中性 0.5 且降权，不误判为"没价值"或虚高
        "value": (
            _normalize(recent_amount / (monthly_amount * 3))
            if (value_ready and monthly_amount > 0)
            else 0.5
        ),
        "initiative": _normalize(proactive_ratio),
    }
    score = round(100 * sum(eff_weights[name] * normalized[name] for name in WEIGHTS))

    factors = {
        name: {
            "label": FACTOR_LABELS[name],
            "raw": raw_factors[name],
            "normalized": round(normalized[name], 4),
            "weight": eff_weights[name],
            "baseline_ready": ready[name],
        }
        for name in WEIGHTS
    }
    return TemperatureReading(
        score=score,
        insufficient=False,
        factors=factors,
        interactions=count,
        scenario=await _has_scenario(session, person_id, reference),
        computed_at=datetime.now(UTC),
    )


def _direction(trend: int | None) -> str:
    if trend is None:
        return "unknown"
    if trend >= TREND_THRESHOLD:
        return "up"
    if trend <= -TREND_THRESHOLD:
        return "down"
    return "flat"


def _quadrant(direction: str, scenario: bool) -> str:
    """2×2（docs/01 §6.2）。没有基线时不落格。"""
    if direction not in {"up", "down"}:
        return "maintain" if direction == "flat" else "unknown"
    if direction == "up":
        return "act" if scenario else "maintain"
    return "hold" if scenario else "care"


async def snapshot(
    session: AsyncSession, user_id: int, person_id: int, today: date | None = None
) -> TemperatureSnapshot:
    """算一次并落一条快照（同一天重跑是覆盖，不是追加）。

    同时把最新值同步到 `relationships.temp_*`，供人列表排序使用。
    """
    reference = today or local_today()
    reading = await compute(session, person_id, reference)

    previous = (
        await session.execute(
            select(TemperatureSnapshot)
            .where(
                TemperatureSnapshot.person_id == person_id,
                TemperatureSnapshot.day < reference,
            )
            .order_by(TemperatureSnapshot.day.desc())
            .limit(1)
        )
    ).scalar_one_or_none()

    trend: int | None = None
    declining = 0
    if previous is not None and previous.score is not None and reading.score is not None:
        trend = reading.score - previous.score
        prev_factors = previous.factors or {}
        # C-06：只遍历 WEIGHTS 的五个维度，不混入 `_meta`；未达基线门槛的维度不计入下降
        for name in WEIGHTS:
            detail = reading.factors.get(name)
            old = prev_factors.get(name)
            if not (isinstance(detail, dict) and isinstance(old, dict)):
                continue
            if detail.get("baseline_ready") is False or old.get("baseline_ready") is False:
                continue
            if detail.get("normalized") is not None and old.get("normalized") is not None:
                if float(detail["normalized"]) < float(old["normalized"]) - 0.02:
                    declining += 1

    reading.trend = trend
    reading.direction = _direction(trend)
    reading.declining_factors = declining
    reading.quadrant = _quadrant(reading.direction, reading.scenario)
    reading.quadrant_label = QUADRANT_LABELS[reading.quadrant]
    # 误报控制：多因子同降 + 降幅够大，才允许界面提示"可能降温"
    reading.alert_allowed = bool(
        reading.direction == "down"
        and trend is not None
        and trend <= -ALERT_MIN_DROP
        and declining >= ALERT_MIN_DECLINING_FACTORS
    )

    # 判定元信息跟快照一起存：读接口时**不重新猜**（"几个因子在降"必须跟当时的对比一致）
    factors_payload = {
        **reading.factors,
        "_meta": {
            "interactions": reading.interactions,
            "scenario": reading.scenario,
            "direction": reading.direction,
            "declining_factors": declining,
            "alert_allowed": reading.alert_allowed,
        },
    }
    payload = {
        "user_id": user_id,
        "person_id": person_id,
        "day": reference,
        "score": reading.score,
        "factors": factors_payload,
        "trend": trend,
        "computed_at": datetime.now(UTC),
    }
    await session.execute(
        insert(TemperatureSnapshot)
        .values(**payload)
        .on_conflict_do_update(
            index_elements=["person_id", "day"],
            set_={key: payload[key] for key in ("score", "factors", "trend", "computed_at")},
        )
    )

    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    if relationship is not None:
        relationship.temp_score = reading.score
        relationship.temp_trend = trend
        relationship.temp_updated_at = datetime.now(UTC)
        session.add(relationship)

    await session.commit()
    return await latest(session, person_id, reference)  # type: ignore[return-value]


async def latest(
    session: AsyncSession, person_id: int, today: date | None = None
) -> TemperatureSnapshot | None:
    reference = today or local_today()
    return (
        await session.execute(
            select(TemperatureSnapshot)
            .where(TemperatureSnapshot.person_id == person_id, TemperatureSnapshot.day <= reference)
            .order_by(TemperatureSnapshot.day.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def snapshot_all(session: AsyncSession, user_id: int, today: date | None = None) -> int:
    """给这个用户的所有核心圈已确认的人各算一条快照（泛客池不算温度，Batch M1）。"""
    reference = today or local_today()
    person_ids = list(
        (
            await session.execute(
                select(Person.id)
                .join(Relationship, Relationship.person_id == Person.id)
                .where(Person.status == "confirmed", Relationship.circle == "core")
                .order_by(Person.id)
            )
        ).scalars().all()
    )
    for person_id in person_ids:
        if person_id is None:
            continue
        try:
            await snapshot(session, user_id, person_id, reference)
        except Exception as exc:  # noqa: BLE001 — 一个人算崩不能连累其余
            logger.warning(
                "temperature failed person_id=%s error=%s", person_id, type(exc).__name__
            )
            await session.rollback()
    return len(person_ids)


async def history(
    session: AsyncSession, person_id: int, *, limit: int = 30
) -> list[TemperatureSnapshot]:
    return list(
        (
            await session.execute(
                select(TemperatureSnapshot)
                .where(TemperatureSnapshot.person_id == person_id)
                .order_by(TemperatureSnapshot.day.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def _is_stale(
    session: AsyncSession, person_id: int, computed_at: datetime | None
) -> bool:
    """C-05：单次 SQL 合并查 RawInput / Fact / Ledger 最新时间，判断当天快照是否过期。"""
    if computed_at is None:
        return True
    ref_ts = _to_utc(computed_at)
    latest_input, latest_fact, latest_ledger = (
        await session.execute(
            select(
                select(func.max(RawInput.created_at))
                .where(RawInput.person_id == person_id, RawInput.status == "done")
                .scalar_subquery(),
                select(func.max(Fact.last_confirmed_at))
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.category == "situation",
                )
                .scalar_subquery(),
                select(func.max(Ledger.created_at))
                .where(Ledger.person_id == person_id, Ledger.status == "confirmed")
                .scalar_subquery(),
            )
        )
    ).one()
    return any(
        ts is not None and _to_utc(ts) > ref_ts
        for ts in (latest_input, latest_fact, latest_ledger)
    )


async def read(session: AsyncSession, person_id: int, today: date | None = None) -> dict[str, Any]:
    """给接口用：今天有新鲜快照就读快照，缺失或过期（C-05）就现算一条并落库。"""
    reference = today or local_today()
    person_row = (
        await session.execute(
            select(Person, Relationship.circle)
            .outerjoin(Relationship, Relationship.person_id == Person.id)
            .where(Person.id == person_id)
        )
    ).first()
    if person_row is None or person_row[0].status != "confirmed":
        from app.core.errors import AppError, ErrorCode

        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    person, rel_circle = person_row
    if rel_circle == "pool":
        # Batch M1（docs/67 §3.2 / §3.5）：泛客池完全不计算温度，但保留历史快照可供追溯
        rows = await history(session, person_id, limit=30)
        return {
            "score": None,
            "insufficient": True,
            "trend": None,
            "direction": "unknown",
            "scenario": False,
            "quadrant": "unknown",
            "quadrant_label": QUADRANT_LABELS["unknown"],
            "declining_factors": 0,
            "alert_allowed": False,
            "factors": {},
            "history": [
                {"day": item.day.isoformat(), "score": item.score, "trend": item.trend}
                for item in reversed(rows)
            ],
            "computed_at": None,
        }

    row = await latest(session, person_id, reference)
    if row is None or row.day != reference or await _is_stale(session, person_id, row.computed_at):
        row = await snapshot(session, person.user_id, person_id, reference)
    if row is None:  # 理论上不会发生，兜底别让接口 500
        return {
            "score": None,
            "insufficient": True,
            "trend": None,
            "direction": "unknown",
            "scenario": False,
            "quadrant": "unknown",
            "quadrant_label": QUADRANT_LABELS["unknown"],
            "declining_factors": 0,
            "alert_allowed": False,
            "factors": {},
            "history": [],
            "computed_at": None,
        }

    raw_factors = dict(row.factors or {})
    meta = raw_factors.pop("_meta", {}) or {}
    factors = raw_factors
    direction = str(meta.get("direction") or _direction(row.trend))
    scenario = bool(meta.get("scenario", False))
    quadrant = _quadrant(direction, scenario)
    declining = int(meta.get("declining_factors", 0) or 0)
    alert_allowed = bool(meta.get("alert_allowed", False))
    rows = await history(session, person_id, limit=30)
    return {
        "score": row.score,
        "insufficient": row.score is None,
        "trend": row.trend,
        "direction": direction,
        "scenario": scenario,
        "quadrant": quadrant,
        "quadrant_label": QUADRANT_LABELS[quadrant],
        "declining_factors": declining,
        "alert_allowed": alert_allowed,
        "factors": factors,
        "history": [
            {"day": item.day.isoformat(), "score": item.score, "trend": item.trend}
            for item in reversed(rows)
        ],
        "computed_at": row.computed_at,
    }

