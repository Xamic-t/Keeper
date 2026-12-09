"""关系温度与需求感知（v3.9，`ARCHITECTURE` §23.12）。

对应文档：`docs/03` §5.4（五维因子 + 公式 + 误报控制）、`docs/01` §6.2（2×2）

**温度不是模型打的分**，是五维加权算出来的——可复现、可解释、可答辩。
三条硬规矩：
  ① 频率相对**自己的基线**算，不算绝对值（否则所有人都被判成冷的）
  ② 冷启动（互动 < 2 次）不评分，不给编出来的分
  ③ 温度只用于排序和提示，**不用于自动发消息**（第一阶段连提醒都不改）

「互动」的唯一口径（写在 ARCHITECTURE §23.12，别处不许另立一套）：
  一次互动 = 一条挂到这个人的 `raw_inputs`（截图 / 一句话，status='done'）
  轮次     = 该材料的 `chat_segments` 条数
  他主动   = 该材料第一条 segment 的 `speaker='other'`
  金额     = `ledger`（status='confirmed'）
"""

import logging
import math
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import select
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
# 冷启动：互动少于这么多次不评分
COLD_START_INTERACTIONS = 2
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


async def _turn_stats(session: AsyncSession, raw_input_ids: list[int]) -> tuple[int, int]:
    """返回 (总轮次, 他主动发起的材料数)。按 (raw_input_id, seq) 取每份材料的第一句。"""
    if not raw_input_ids:
        return 0, 0
    rows = (
        await session.execute(
            select(ChatSegment.raw_input_id, ChatSegment.seq, ChatSegment.speaker)
            .where(ChatSegment.raw_input_id.in_(raw_input_ids))
            .order_by(ChatSegment.raw_input_id, ChatSegment.seq)
        )
    ).all()
    total = len(rows)
    first_speaker: dict[int, str] = {}
    for raw_input_id, _seq, speaker in rows:
        first_speaker.setdefault(raw_input_id, speaker)
    proactive = sum(1 for speaker in first_speaker.values() if speaker == "other")
    return total, proactive


async def _amount(session: AsyncSession, person_id: int, since: date | None) -> float:
    stmt = select(Ledger.amount).where(
        Ledger.person_id == person_id,
        Ledger.status == "confirmed",
    )
    if since is not None:
        stmt = stmt.where(Ledger.occurred_at >= since)
    return float(sum((await session.execute(stmt)).scalars().all() or [0]))


async def _has_scenario(session: AsyncSession, person_id: int, today: date) -> bool:
    """场景信号：近 60 天内有已确认的 situation 类事实（孩子高考 / 装修 / 生病…）。"""
    since = datetime.combine(today - timedelta(days=SCENARIO_WINDOW_DAYS), datetime.min.time())
    row = (
        await session.execute(
            select(Fact.id)
            .where(
                Fact.person_id == person_id,
                Fact.status == "confirmed",
                Fact.category == "situation",
                Fact.created_at >= since,
            )
            .limit(1)
        )
    ).first()
    return row is not None


async def compute(
    session: AsyncSession, person_id: int, today: date | None = None
) -> TemperatureReading:
    """算一次温度（不落库）。数据不足时返回 `insufficient=True` + `score=None`。"""
    reference = today or local_today()
    rows = await _interactions(session, person_id)
    count = len(rows)
    if count < COLD_START_INTERACTIONS:
        return TemperatureReading(
            score=None,
            insufficient=True,
            interactions=count,
            factors={"reason": f"互动只有 {count} 次，至少 {COLD_START_INTERACTIONS} 次才评分"},
            quadrant="unknown",
            quadrant_label=QUADRANT_LABELS["unknown"],
            computed_at=datetime.now(UTC),
        )

    first_at = rows[0].created_at.date()
    last_at = rows[-1].created_at.date()
    days_since = max(0, (reference - last_at).days)
    history_months = max(MIN_HISTORY_MONTHS, (reference - first_at).days / 30.0)
    recent_count = sum(
        1 for row in rows if row.created_at.date() >= reference - timedelta(days=RECENT_WINDOW_DAYS)
    )
    baseline = count / history_months

    turns, proactive = await _turn_stats(session, [row.id for row in rows if row.id is not None])
    avg_turns = turns / count if count else 0.0
    proactive_ratio = proactive / count if count else 0.0

    total_amount = await _amount(session, person_id, None)
    recent_amount = await _amount(
        session, person_id, reference - timedelta(days=VALUE_WINDOW_DAYS)
    )
    monthly_amount = total_amount / history_months

    raw_factors = {
        "recency": days_since,
        "frequency": recent_count,
        "quality": avg_turns,
        "value": recent_amount,
        "initiative": proactive_ratio,
    }
    normalized = {
        # 指数衰减：30 天没联系掉到 ~37%
        "recency": _normalize(math.exp(-days_since / 30.0)),
        # 相对自己的基线：达到基线就是 1.0，超过也封顶
        "frequency": _normalize(recent_count / baseline) if baseline > 0 else 0.0,
        "quality": _normalize(0.5 * min(1.0, avg_turns / 10.0) + 0.5 * proactive_ratio),
        # 没有历史金额时给中性 0.5：有金额但没趋势可比的阶段不该被判成"没价值"
        "value": _normalize(recent_amount / (monthly_amount * 3)) if monthly_amount > 0 else 0.5,
        "initiative": _normalize(proactive_ratio),
    }
    score = round(100 * sum(WEIGHTS[name] * normalized[name] for name in WEIGHTS))

    factors = {
        name: {
            "label": FACTOR_LABELS[name],
            "raw": raw_factors[name],
            "normalized": round(normalized[name], 4),
            "weight": WEIGHTS[name],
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
        for name, detail in reading.factors.items():
            old = (previous.factors or {}).get(name)
            if isinstance(old, dict) and old.get("normalized") is not None:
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
        )
    ).scalar_one_or_none()


async def snapshot_all(session: AsyncSession, user_id: int, today: date | None = None) -> int:
    """给这个用户的所有已确认的人各算一条快照。返回算了几个。"""
    reference = today or local_today()
    person_ids = list(
        (
            await session.execute(
                select(Person.id).where(Person.status == "confirmed").order_by(Person.id)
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


async def read(session: AsyncSession, person_id: int, today: date | None = None) -> dict[str, Any]:
    """给接口用：今天有快照就读快照，没有就现算一条并落库（档案页打开时补算）。"""
    reference = today or local_today()
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed":
        from app.core.errors import AppError, ErrorCode

        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    row = await latest(session, person_id, reference)
    if row is None or row.day != reference:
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

