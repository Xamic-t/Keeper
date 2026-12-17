"""待确认新人合并到已有联系人（POST /api/confirmations/persons/{id}/merge）与双账号 RLS 隔离。"""

from datetime import date
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from app.models.event import Event
from app.models.fact import Fact
from app.models.input import RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from tests.conftest import (
    Account,
    create_user,
    csrf_headers,
    delete_users,
    login,
    rls_session,
)


@pytest.fixture
def two_accounts() -> tuple[Account, Account]:
    alice = create_user("mrg_a")
    bob = create_user("mrg_b")
    yield alice, bob
    delete_users(alice.id, bob.id)


async def _seed_pending_and_target(account: Account) -> tuple[int, int]:
    async with rls_session(account.id) as session:
        target = Person(user_id=account.id, nickname="王总", status="confirmed", aliases=["老王"])
        pending = Person(user_id=account.id, nickname="王哥", status="pending", aliases=["小王总"])
        session.add_all([target, pending])
        await session.flush()

        session.add(Relationship(user_id=account.id, person_id=target.id, circle="core"))
        session.add(Relationship(user_id=account.id, person_id=pending.id, circle="pool"))

        raw = RawInput(
            user_id=account.id,
            person_id=pending.id,
            kind="text",
            raw_text="王哥说最近喜欢白茶",
            status="done",
        )
        session.add(raw)
        await session.flush()

        session.add(
            Fact(
                user_id=account.id,
                person_id=pending.id,
                content="喜欢白茶",
                category="preference",
                confidence=0.85,
                source_type="text",
                source_id=raw.id,
                status="pending",
            )
        )
        session.add(
            Event(
                user_id=account.id,
                person_id=pending.id,
                type="custom",
                title="约喝茶",
                occurs_on=date.today(),
                status="pending",
            )
        )
        session.add(
            Ledger(
                user_id=account.id,
                person_id=pending.id,
                direction="in",
                kind="order",
                amount=Decimal("600.00"),
                occurred_at=date.today(),
                status="pending",
            )
        )
        await session.commit()
        return int(pending.id or 0), int(target.id or 0)


async def test_merge_pending_person_migrates_data_and_respects_rls(
    client: httpx.AsyncClient,
    two_accounts: tuple[Account, Account],
) -> None:
    alice, bob = two_accounts
    pending_id, target_id = await _seed_pending_and_target(alice)
    bob_pending_id, bob_target_id = await _seed_pending_and_target(bob)

    csrf = await login(client, alice)

    # 跨账号越权：Alice 不能把自己的新人合并进 Bob 的联系人（RLS 返回 404）
    cross_res = await client.post(
        f"/api/confirmations/persons/{pending_id}/merge",
        json={"target_person_id": bob_target_id},
        headers=csrf_headers(csrf),
    )
    assert cross_res.status_code == 404

    # 跨账号越权：Alice 也不能合并 Bob 的待确认新人（RLS 返回 404）
    cross_src = await client.post(
        f"/api/confirmations/persons/{bob_pending_id}/merge",
        json={"target_person_id": target_id},
        headers=csrf_headers(csrf),
    )
    assert cross_src.status_code == 404

    # 正常合并
    res = await client.post(
        f"/api/confirmations/persons/{pending_id}/merge",
        json={"target_person_id": target_id},
        headers=csrf_headers(csrf),
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["status"] == "merged"
    assert data["fact_id"] == target_id
    assert data["cascaded"]["moved_facts"] == 1
    assert data["cascaded"]["moved_events"] == 1
    assert data["cascaded"]["moved_ledgers"] == 1
    assert data["cascaded"]["moved_raw_inputs"] == 1
    assert "王哥" in data["cascaded"]["alias_added"]

    # 校验库内状态：pending 壳已删，别名已合并，事实仍保持 pending（不绕过人工确认闸门）
    async with rls_session(alice.id) as session:
        assert await session.get(Person, pending_id) is None
        target = await session.get(Person, target_id)
        assert target is not None
        assert "老王" in target.aliases
        assert "王哥" in target.aliases
        assert "小王总" in target.aliases
        assert target.summary_stale is True

        facts = (
            await session.execute(select(Fact).where(Fact.person_id == target_id))
        ).scalars().all()
        assert len(facts) == 1
        assert facts[0].status == "pending"

        events = (
            await session.execute(select(Event).where(Event.person_id == target_id))
        ).scalars().all()
        assert len(events) == 1
        assert events[0].status == "pending"

        ledgers = (
            await session.execute(select(Ledger).where(Ledger.person_id == target_id))
        ).scalars().all()
        assert len(ledgers) == 1
        assert ledgers[0].status == "pending"
