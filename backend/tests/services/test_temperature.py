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


# ── docs/58 缺陷修复回归（C-01 / C-03 / C-04 / C-05 / C-06 / C-07 / C-08）──────


async def test_c01_old_screenshot_uses_said_at_anchor(single_user: Account) -> None:
    """C-01：今天补录两个月前的旧截图，recency 必须按 said_at 算，不按 created_at 拿满分。"""
    person_id = await _person(single_user, "刘总")
    now = datetime.now(UTC)
    async with rls_session(single_user.id) as session:
        for offset_days in (90, 70):
            raw = RawInput(
                user_id=single_user.id,
                person_id=person_id,
                kind="screenshot",
                status="done",
                created_at=now,  # 今天才上传
            )
            session.add(raw)
            await session.flush()
            assert raw.id is not None
            session.add(
                ChatSegment(
                    user_id=single_user.id,
                    raw_input_id=raw.id,
                    person_id=person_id,
                    speaker="other",
                    content="两个月前在装修",
                    said_at=now - timedelta(days=offset_days),
                    seq=0,
                )
            )
            # C-02(said_at)：来源是两个月前旧截图的 situation 事实不算近 60 天场景
            if offset_days == 70:
                session.add(
                    Fact(
                        user_id=single_user.id,
                        person_id=person_id,
                        content="正在装修",
                        category="situation",
                        confidence=0.9,
                        source_type="screenshot",
                        source_id=raw.id,
                        status="confirmed",
                    )
                )
        await session.commit()

    async with rls_session(single_user.id) as session:
        reading = await temp_service.compute(session, person_id)

    assert reading.insufficient is False
    assert reading.factors["recency"]["raw"] >= 69
    assert reading.factors["recency"]["normalized"] < 0.15
    assert reading.scenario is False


async def test_c03_c07_short_history_downweights_frequency_and_value(
    single_user: Account,
) -> None:
    """C-03/C-07：新人跨度不足 30/90 天时，frequency 不再恒等于 1.0，而是降权为 0。"""
    person_id = await _person(single_user, "新朋友")
    for days in (1, 5, 10):
        await _interaction(single_user, person_id, days_ago=days, amount=300)

    async with rls_session(single_user.id) as session:
        reading = await temp_service.compute(session, person_id)

    assert reading.factors["frequency"]["baseline_ready"] is False
    assert reading.factors["frequency"]["weight"] == 0.0
    assert reading.factors["frequency"]["normalized"] == 0.5
    assert reading.factors["value"]["baseline_ready"] is False
    assert reading.factors["value"]["weight"] == 0.0
    assert sum(detail["weight"] for detail in reading.factors.values()) == pytest.approx(
        1.0, abs=0.01
    )


async def test_c04_same_day_multiple_screenshots_merge_into_one_session(
    single_user: Account,
) -> None:
    """C-04：6 小时内连传 5 张同段聊天截图只算 1 次会话（仍为冷启动），不算 5 次互动。"""
    person_id = await _person(single_user, "连传图")
    base = datetime.now(UTC) - timedelta(days=2)
    async with rls_session(single_user.id) as session:
        for idx in range(5):
            raw = RawInput(
                user_id=single_user.id,
                person_id=person_id,
                kind="screenshot",
                status="done",
                created_at=base + timedelta(minutes=idx * 5),
            )
            session.add(raw)
            await session.flush()
            assert raw.id is not None
            session.add(
                ChatSegment(
                    user_id=single_user.id,
                    raw_input_id=raw.id,
                    person_id=person_id,
                    speaker="other",
                    content=f"截图片段 {idx}",
                    said_at=base + timedelta(minutes=idx * 5),
                    seq=0,
                )
            )
        await session.commit()

    async with rls_session(single_user.id) as session:
        reading = await temp_service.compute(session, person_id)

    assert reading.interactions == 1
    assert reading.insufficient is True
    assert reading.score is None


async def test_c05_read_recomputes_when_new_input_arrives_same_day(
    single_user: Account,
) -> None:
    """C-05：当天已有快照后又新投喂了材料，read() 必须识别过期并立刻重算。"""
    person_id = await _person(single_user, "当天新投喂")
    await _interaction(single_user, person_id, days_ago=40)
    await _interaction(single_user, person_id, days_ago=35)
    today = local_today()

    async with rls_session(single_user.id) as session:
        before = await temp_service.read(session, person_id, today)

    # 当天新投喂一条最近互动（created_at > before.computed_at）
    await _interaction(single_user, person_id, days_ago=0)

    async with rls_session(single_user.id) as session:
        after = await temp_service.read(session, person_id, today)

    assert before["score"] is not None and after["score"] is not None
    assert after["score"] > before["score"]


async def test_c08_quality_uses_median_turns_per_session(single_user: Account) -> None:
    """C-08：单次超长聊天不应把所有会话的平均轮次拉爆，按会话取中位数。"""
    person_id = await _person(single_user, "长短不一")
    await _interaction(single_user, person_id, days_ago=20, turns=2)
    await _interaction(single_user, person_id, days_ago=10, turns=2)
    await _interaction(single_user, person_id, days_ago=2, turns=40)

    async with rls_session(single_user.id) as session:
        reading = await temp_service.compute(session, person_id)

    # 中位数是 2.0，而不是均值 (2+2+40)/3 = 14.67
    assert reading.factors["quality"]["raw"] == pytest.approx(2.0)
