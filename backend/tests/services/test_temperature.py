"""v3.9 回归：关系温度五维 + 需求感知 2×2（`ARCHITECTURE` §23.12 / `docs/03` §5.4）。

钉住五件事：
  ① 冷启动（互动 < 2 次）**不评分**，不给编出来的分；
  ② 频率相对**自己的基线**算：一个本来就一月聊一次的人，两周聊一次是升温不是降温；
  ③ 2×2 四格落点正确，尤其「降 × 有场景 = 别打扰」；
  ④ 快照幂等：同一天重跑是覆盖不是追加；
  ⑤ 误报控制：单因子下降不许报警（至少 3 个因子同降 + 降幅 > 20 分）。
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.clock import local_today
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.services import temperature as temp_service
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def _person(user: Account, nickname: str) -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["customer"])
    assert summary.person.id is not None
    return summary.person.id


async def _interaction(
    user: Account,
    person_id: int,
    *,
    days_ago: int,
    turns: int = 6,
    first_speaker: str = "other",
    amount: float | None = None,
) -> int:
    """造一次互动：一条 raw_input + turns 句对话（第一句的 speaker 决定"谁先开口"）。"""
    async with rls_session(user.id) as session:
        raw = RawInput(
            user_id=user.id,
            person_id=person_id,
            kind="screenshot",
            status="done",
            created_at=datetime.now(UTC) - timedelta(days=days_ago),
        )
        session.add(raw)
        await session.flush()
        assert raw.id is not None
        for seq in range(turns):
            session.add(
                ChatSegment(
                    user_id=user.id,
                    raw_input_id=raw.id,
                    person_id=person_id,
                    speaker=first_speaker if seq == 0 else ("me" if seq % 2 else "other"),
                    content=f"第 {seq} 句",
                    seq=seq,
                )
            )
        if amount is not None:
            session.add(
                Ledger(
                    user_id=user.id,
                    person_id=person_id,
                    direction="in",
                    kind="order",
                    amount=amount,
                    occurred_at=(datetime.now(UTC) - timedelta(days=days_ago)).date(),
                    source_type="manual",
                    status="confirmed",
                )
            )
        await session.commit()
        return raw.id


async def _situation_fact(user: Account, person_id: int) -> None:
    async with rls_session(user.id) as session:
        session.add(
            Fact(
                user_id=user.id,
                person_id=person_id,
                content="孩子今年高考",
                category="situation",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
            )
        )
        await session.commit()


# ── 冷启动 ────────────────────────────────────────────────


async def test_cold_start_returns_no_score(single_user: Account) -> None:
    person_id = await _person(single_user, "小赵")
    await _interaction(single_user, person_id, days_ago=3)

    async with rls_session(single_user.id) as session:
        reading = await temp_service.compute(session, person_id)

    assert reading.insufficient is True
    assert reading.score is None, "互动不足不许给编出来的分"


# ── 五维 ──────────────────────────────────────────────────


async def test_recent_contact_scores_higher_than_stale(single_user: Account) -> None:
    fresh = await _person(single_user, "常联系")
    stale = await _person(single_user, "久没联系")
    for days in (1, 5, 10):
        await _interaction(single_user, fresh, days_ago=days)
    for days in (60, 90, 120):
        await _interaction(single_user, stale, days_ago=days)

    async with rls_session(single_user.id) as session:
        a = await temp_service.compute(session, fresh)
        b = await temp_service.compute(session, stale)

    assert a.score is not None and b.score is not None
    assert a.score > b.score + 15, f"新近度占 30%，差距应该明显：{a.score} vs {b.score}"


async def test_frequency_is_relative_to_own_baseline(single_user: Account) -> None:
    """本来就一月聊一次的人，两周聊两次是**升温**；一周聊三次的人两周聊两次是降温。"""
    slow = await _person(single_user, "慢热")
    fast = await _person(single_user, "高频")
    # 慢热：半年 6 次，近两周 2 次 → 达到基线
    for days in (150, 120, 90, 60, 40, 10):
        await _interaction(single_user, slow, days_ago=days)
    await _interaction(single_user, slow, days_ago=5)
    # 高频：三个月 21 次，但近 30 天只有 1 次 → 明显低于自己的基线
    for index in range(20):
        await _interaction(single_user, fast, days_ago=90 - index * 2)
    await _interaction(single_user, fast, days_ago=12)

    async with rls_session(single_user.id) as session:
        slow_reading = await temp_service.compute(session, slow)
        fast_reading = await temp_service.compute(session, fast)

    assert slow_reading.factors["frequency"]["normalized"] == pytest.approx(1.0, abs=0.05)
    assert fast_reading.factors["frequency"]["normalized"] < 0.5


async def test_factors_are_explainable(single_user: Account) -> None:
    """每个因子都要带 label / raw / normalized / weight —— 答辩要能讲"78 分怎么来的"。"""
    person_id = await _person(single_user, "小赵")
    for days in (2, 9, 20):
        await _interaction(single_user, person_id, days_ago=days, turns=8, amount=500)

    async with rls_session(single_user.id) as session:
        reading = await temp_service.compute(session, person_id)

    assert set(reading.factors) == set(temp_service.WEIGHTS)
    for detail in reading.factors.values():
        assert {"label", "raw", "normalized", "weight"} <= set(detail)
        assert 0.0 <= detail["normalized"] <= 1.0


# ── 2×2 ───────────────────────────────────────────────────


async def test_quadrant_hold_when_cooling_with_scenario(single_user: Account) -> None:
    """降 × 有场景 = 别打扰（这一格是这个系统的灵魂）。"""
    person_id = await _person(single_user, "小赵")
    # 先攒一段高频历史（基线高），再让最近 30 天归零 → 降温
    for index in range(12):
        await _interaction(single_user, person_id, days_ago=120 - index * 5)
    await _situation_fact(single_user, person_id)

    today = local_today()
    async with rls_session(single_user.id) as session:
        await temp_service.snapshot(session, single_user.id, person_id, today - timedelta(days=30))
        await temp_service.snapshot(session, single_user.id, person_id, today)

    async with rls_session(single_user.id) as session:
        data = await temp_service.read(session, person_id, today)

    assert data["scenario"] is True
    assert data["quadrant"] == "hold"
    assert "别打扰" in data["quadrant_label"]


async def test_quadrant_care_when_cooling_without_scenario(single_user: Account) -> None:
    person_id = await _person(single_user, "小赵")
    for index in range(12):
        await _interaction(single_user, person_id, days_ago=120 - index * 5)

    today = local_today()
    async with rls_session(single_user.id) as session:
        await temp_service.snapshot(session, single_user.id, person_id, today - timedelta(days=30))
        await temp_service.snapshot(session, single_user.id, person_id, today)

    async with rls_session(single_user.id) as session:
        data = await temp_service.read(session, person_id, today)

    assert data["scenario"] is False
    assert data["quadrant"] == "care"


async def test_quadrant_unknown_without_baseline(single_user: Account) -> None:
    """只有今天一条快照 → 没有趋势，不许硬落格。"""
    person_id = await _person(single_user, "小赵")
    for days in (2, 8):
        await _interaction(single_user, person_id, days_ago=days)

    async with rls_session(single_user.id) as session:
        data = await temp_service.read(session, person_id)

    assert data["trend"] is None
    assert data["direction"] == "unknown"
    assert data["quadrant"] == "unknown"


# ── 幂等与误报控制 ────────────────────────────────────────


async def test_snapshot_is_idempotent_per_day(single_user: Account) -> None:
    person_id = await _person(single_user, "小赵")
    for days in (2, 8, 15):
        await _interaction(single_user, person_id, days_ago=days)
    today = local_today()

    async with rls_session(single_user.id) as session:
        await temp_service.snapshot(session, single_user.id, person_id, today)
        await temp_service.snapshot(session, single_user.id, person_id, today)
        rows = await temp_service.history(session, person_id, limit=10)

    assert len(rows) == 1, "同一天重跑只能是覆盖，不能追加"


async def test_single_factor_drop_does_not_alert(single_user: Account) -> None:
    """只有一个因子在降 → `alert_allowed` 必须是 False（docs/03 误报控制）。"""
    person_id = await _person(single_user, "小赵")
    for index in range(10):
        await _interaction(single_user, person_id, days_ago=90 - index * 6)
    today = local_today()

    async with rls_session(single_user.id) as session:
        await temp_service.snapshot(session, single_user.id, person_id, today - timedelta(days=30))
        data = await temp_service.read(session, person_id, today)

    assert data["alert_allowed"] is False


async def test_relationship_temp_fields_are_synced(single_user: Account) -> None:
    """人列表排序要用 relationships.temp_score，快照必须同步写。"""
    person_id = await _person(single_user, "小赵")
    for days in (1, 6, 12):
        await _interaction(single_user, person_id, days_ago=days)

    async with rls_session(single_user.id) as session:
        await temp_service.snapshot(session, single_user.id, person_id)

    from sqlalchemy import select

    from app.models.relationship import Relationship

    async with rls_session(single_user.id) as session:
        rel = (
            await session.execute(
                select(Relationship).where(Relationship.person_id == person_id)
            )
        ).scalar_one()
    assert rel.temp_score is not None
    assert rel.temp_updated_at is not None
