"""D-16（P0 红线）：抽取出的事件 / 往来必须待确认，确认前不参与任何业务。

对应 `docs/29` D-16、`ARCHITECTURE` v3.6 §23.1、`docs/06` v1.3。

**为什么这条最重要**：抽错一个生日，reminder 就会给用户发一条假提醒；
抽错一笔金额，会计进「他一共给过我多少」。所以 pending 必须在
日历 / 提醒 / 往来列表 / 累计里**全部不可见**，只有人点了确认才生效。
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.clock import local_today
from app.core.errors import AppError
from app.models.event import Event
from app.models.ledger import Ledger
from app.models.relationship import Relationship
from app.services import confirm as confirm_service
from app.services import event as event_service
from app.services import ledger as ledger_service
from app.services import reminder as reminder_service
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def _person(user: Account, nickname: str = "王姐") -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["ge_jie"])
    assert summary.person.id is not None
    return summary.person.id


async def _seed_pending_event(user: Account, person_id: int, *, occurs_on: date) -> int:
    async with rls_session(user.id) as session:
        event = Event(
            user_id=user.id,
            person_id=person_id,
            type="birthday",
            title="王姐生日",
            occurs_on=occurs_on,
            rrule="FREQ=YEARLY",
            source_type="screenshot",
            source_id=1,
            status="pending",
        )
        session.add(event)
        await session.commit()
        assert event.id is not None
        return event.id


async def _seed_pending_ledger(user: Account, person_id: int) -> int:
    async with rls_session(user.id) as session:
        entry = Ledger(
            user_id=user.id,
            person_id=person_id,
            direction="in",
            kind="payment",
            amount=Decimal("520.00"),
            occurred_at=date(2026, 3, 1),
            source_type="screenshot",
            source_id=1,
            status="pending",
        )
        session.add(entry)
        await session.commit()
        assert entry.id is not None
        return entry.id


async def test_pending_event_is_invisible_to_calendar(single_user: Account) -> None:
    person_id = await _person(single_user)
    today = local_today()
    event_id = await _seed_pending_event(
        single_user, person_id, occurs_on=today + timedelta(days=2)
    )

    async with rls_session(single_user.id) as session:
        items = await event_service.list_events(session, today, today + timedelta(days=30))
    # 日历里本来就有系统节日（冬至等），所以判据是「这条事件不在里面」
    assert not [item for item in items if item.event_id == event_id], (
        "待确认的事件不该出现在日历里"
    )


async def test_pending_event_does_not_generate_reminder(single_user: Account) -> None:
    """这是 D-16 的核心：抽错的生日不能变成一条假提醒。"""
    person_id = await _person(single_user)
    today = local_today()
    event_id = await _seed_pending_event(
        single_user, person_id, occurs_on=today + timedelta(days=3)
    )

    async with rls_session(single_user.id) as session:
        drafts = await reminder_service.scan_due_events(session, today)
    assert not [draft for draft in drafts if draft.event_id == event_id], (
        "待确认事件不该生成提醒"
    )


async def test_confirm_event_makes_it_visible(single_user: Account) -> None:
    person_id = await _person(single_user)
    today = local_today()
    event_id = await _seed_pending_event(
        single_user, person_id, occurs_on=today + timedelta(days=2)
    )

    async with rls_session(single_user.id) as session:
        result = await confirm_service.confirm_event(session, event_id)
    assert result.status == "confirmed"

    async with rls_session(single_user.id) as session:
        items = await event_service.list_events(session, today, today + timedelta(days=30))
        event = await session.get(Event, event_id)
    assert [item for item in items if item.event_id == event_id], (
        "确认后事件应该出现在日历里"
    )
    assert event is not None
    assert event.status == "confirmed"
    assert event.confirmed_at is not None


async def test_confirm_event_twice_is_rejected(single_user: Account) -> None:
    person_id = await _person(single_user)
    event_id = await _seed_pending_event(single_user, person_id, occurs_on=local_today())

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_event(session, event_id)
    async with rls_session(single_user.id) as session:
        with pytest.raises(AppError):
            await confirm_service.confirm_event(session, event_id)


async def test_reject_event_keeps_row_but_hides_it(single_user: Account) -> None:
    person_id = await _person(single_user)
    today = local_today()
    event_id = await _seed_pending_event(
        single_user, person_id, occurs_on=today + timedelta(days=2)
    )

    async with rls_session(single_user.id) as session:
        await confirm_service.reject_event(session, event_id)

    async with rls_session(single_user.id) as session:
        event = await session.get(Event, event_id)
        items = await event_service.list_events(session, today, today + timedelta(days=30))
    assert event is not None and event.status == "rejected", "驳回要留痕（用于改进抽取）"
    assert not [item for item in items if item.event_id == event_id], (
        "驳回后不该出现在日历里"
    )


async def test_pending_ledger_is_invisible_and_not_counted(single_user: Account) -> None:
    person_id = await _person(single_user)
    await _seed_pending_ledger(single_user, person_id)

    async with rls_session(single_user.id) as session:
        rows, total = await ledger_service.list_ledger(session, person_id)
        relationship = (
            await session.execute(
                select(Relationship).where(Relationship.person_id == person_id)
            )
        ).scalar_one()
    assert rows == [] and total == 0, "待确认的往来不该出现在明细里"
    assert relationship.total_in == Decimal("0.00"), "待确认的金额不该算进累计"


async def test_confirm_ledger_recalculates_totals(single_user: Account) -> None:
    person_id = await _person(single_user)
    ledger_id = await _seed_pending_ledger(single_user, person_id)

    async with rls_session(single_user.id) as session:
        result = await confirm_service.confirm_ledger(session, ledger_id)
    assert result.status == "confirmed"

    async with rls_session(single_user.id) as session:
        rows, total = await ledger_service.list_ledger(session, person_id)
        relationship = (
            await session.execute(
                select(Relationship).where(Relationship.person_id == person_id)
            )
        ).scalar_one()
    assert total == 1 and len(rows) == 1
    assert relationship.total_in == Decimal("520.00")


async def test_pending_items_appear_in_confirmation_queue(single_user: Account) -> None:
    person_id = await _person(single_user)
    await _seed_pending_event(single_user, person_id, occurs_on=local_today())
    await _seed_pending_ledger(single_user, person_id)

    async with rls_session(single_user.id) as session:
        groups = await confirm_service.list_confirmations(session)

    kinds = {item.kind for group in groups for item in group.items}
    assert "event" in kinds and "ledger" in kinds, "待确认的事件与往来必须出现在确认队列里"
