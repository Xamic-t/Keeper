"""重抽幂等：只清待确认的事实，不碰已确认的。

覆盖评审 P2-2（`extract.py:_clear_previous` 没过滤 status）。
这个 bug 在当前调用路径上不会触发（重复图在 ingest 阶段就被 sha256 拦住了），
但一旦加"手动重抽"，用户确认过的条目会被静默删掉——所以用测试把它钉住。
需要真实 Postgres。
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models.event import Event
from app.models.fact import Fact
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.services import extract as extract_service
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def _seed(user: Account) -> tuple[int, int]:
    """造一条材料：1 条已确认事实 + 1 条待确认事实 + 1 段对话。"""
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname="王姐", roles=["ge_jie"])
        person_id = summary.person.id
        assert person_id is not None

        raw = RawInput(user_id=user.id, kind="screenshot", status="done")
        session.add(raw)
        await session.flush()

        session.add_all(
            [
                Fact(
                    user_id=user.id,
                    person_id=person_id,
                    content="已确认：她只喝手冲",
                    category="preference",
                    confidence=0.9,
                    source_type="screenshot",
                    source_id=raw.id,
                    status="confirmed",
                ),
                Fact(
                    user_id=user.id,
                    person_id=person_id,
                    content="待确认：她可能养猫",
                    category="situation",
                    confidence=0.6,
                    source_type="screenshot",
                    source_id=raw.id,
                    status="pending",
                ),
                ChatSegment(
                    user_id=user.id,
                    raw_input_id=raw.id,
                    person_id=person_id,
                    speaker="me",
                    content="在吗",
                    seq=0,
                ),
            ]
        )
        await session.commit()
        return raw.id, person_id


async def test_clear_previous_keeps_confirmed_facts(single_user: Account) -> None:
    raw_id, _ = await _seed(single_user)

    async with rls_session(single_user.id) as session:
        await extract_service._clear_previous(session, raw_id)
        await session.commit()

    async with rls_session(single_user.id) as session:
        facts = (
            (await session.execute(select(Fact).where(Fact.source_id == raw_id).order_by(Fact.id)))
            .scalars()
            .all()
        )
        # 已确认的那条必须还在，待确认的那条必须清掉
        assert [fact.status for fact in facts] == ["confirmed"]
        assert facts[0].content == "已确认：她只喝手冲"

        segments = (
            await session.execute(select(ChatSegment).where(ChatSegment.raw_input_id == raw_id))
        ).all()
        # 对话片段没有确认态，整批清掉
        assert segments == []


async def test_clear_previous_keeps_confirmed_events_and_ledger(single_user: Account) -> None:
    """D-16 延伸：重抽只能清 pending 的事件与往来，不能删已确认记录。"""
    raw_id, person_id = await _seed(single_user)
    async with rls_session(single_user.id) as session:
        session.add_all(
            [
                Event(
                    user_id=single_user.id,
                    person_id=person_id,
                    type="birthday",
                    title="已确认生日",
                    occurs_on=date(2026, 6, 1),
                    source_type="screenshot",
                    source_id=raw_id,
                    status="confirmed",
                ),
                Event(
                    user_id=single_user.id,
                    person_id=person_id,
                    type="custom",
                    title="待确认事件",
                    occurs_on=date(2026, 6, 2),
                    source_type="screenshot",
                    source_id=raw_id,
                    status="pending",
                ),
                Ledger(
                    user_id=single_user.id,
                    person_id=person_id,
                    direction="in",
                    kind="order",
                    amount=Decimal("200.00"),
                    occurred_at=date(2026, 6, 1),
                    source_type="screenshot",
                    source_id=raw_id,
                    status="confirmed",
                ),
                Ledger(
                    user_id=single_user.id,
                    person_id=person_id,
                    direction="in",
                    kind="gift",
                    amount=Decimal("50.00"),
                    occurred_at=date(2026, 6, 2),
                    source_type="screenshot",
                    source_id=raw_id,
                    status="pending",
                ),
            ]
        )
        await session.commit()

    async with rls_session(single_user.id) as session:
        await extract_service._clear_previous(session, raw_id)
        await session.commit()

    async with rls_session(single_user.id) as session:
        events = (
            await session.execute(select(Event).where(Event.source_id == raw_id))
        ).scalars().all()
        ledgers = (
            await session.execute(select(Ledger).where(Ledger.source_id == raw_id))
        ).scalars().all()
        assert [event.status for event in events] == ["confirmed"]
        assert [ledger.status for ledger in ledgers] == ["confirmed"]


async def test_persist_candidates_deduplicates_fact_content_d34(single_user: Account) -> None:
    """D-34 B：落库按 (person_id, content) 去重，已确认/待确认/批内重复不再重复落库。"""
    raw_id, person_id = await _seed(single_user)
    async with rls_session(single_user.id) as session:
        raw2 = RawInput(
            user_id=single_user.id, person_id=person_id, kind="screenshot", status="done"
        )
        session.add(raw2)
        await session.flush()
        assert raw2.id is not None

        result = extract_service.ExtractionResult(
            person_id=person_id,
            facts=[
                # 与已有 confirmed 重复
                extract_service.FactDraft(" 已确认：她只喝手冲 ", "preference", 0.9, "ev", 180),
                # 与已有 pending 重复
                extract_service.FactDraft("待确认：她可能养猫", "situation", 0.7, "ev", 60),
                # 批内重复两条，只应落一条
                extract_service.FactDraft("小赵称呼我为脓脓", "permanent", 0.9, "ev1", None),
                extract_service.FactDraft("小赵称呼我为脓脓", "permanent", 0.85, "ev2", None),
            ],
        )
        await extract_service.persist_candidates(
            session,
            user_id=single_user.id,
            raw_input_id=raw2.id,
            person_id=person_id,
            result=result,
        )
        await session.commit()

        new_facts = (
            await session.execute(select(Fact).where(Fact.source_id == raw2.id))
        ).scalars().all()

    assert [fact.content for fact in new_facts] == ["小赵称呼我为脓脓"]
