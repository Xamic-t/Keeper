"""Batch C 回归测试：助理温度接口 + add_fact 三层 layer + Harness 进程池 LRU 上限。"""

import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.models.fact import Fact
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import assistant_token, turn_budget
from app.services import harness as harness_service
from tests.conftest import Account, create_user, delete_users, rls_session


@pytest.fixture
def two_accounts() -> tuple[Account, Account]:
    alice = create_user("batc_a")
    bob = create_user("batc_b")
    yield alice, bob
    delete_users(alice.id, bob.id)


async def test_assistant_temperature_and_add_fact_layer_with_rls(
    client: httpx.AsyncClient,
    two_accounts: tuple[Account, Account],
) -> None:
    alice, bob = two_accounts
    async with rls_session(alice.id) as session:
        p = Person(user_id=alice.id, nickname="赵总", status="confirmed")
        session.add(p)
        await session.flush()
        session.add(Relationship(user_id=alice.id, person_id=p.id, circle="core"))
        await session.commit()
        alice_pid = int(p.id or 0)

    alice_token = assistant_token.issue(alice.id)
    bob_token = assistant_token.issue(bob.id)

    # Alice 查自己的联系人温度：冷启动返回 insufficient=True，不编造分数
    res = await client.get(
        f"/api/assistant/persons/{alice_pid}/temperature",
        headers={"X-Assistant-Token": alice_token},
    )
    assert res.status_code == 200
    body = res.json()["data"]
    assert body["person_id"] == alice_pid
    assert body["insufficient"] is True
    assert body["score"] is None
    assert body["quadrant"] == "unknown"

    # Bob 持自己的助理令牌查 Alice 的联系人：RLS 拦住返回 404
    cross = await client.get(
        f"/api/assistant/persons/{alice_pid}/temperature",
        headers={"X-Assistant-Token": bob_token},
    )
    assert cross.status_code == 404

    # add_fact 透传 layer="attitude"（v1.1.0 直写 confirmed，仍带 captured_at 与 last_confirmed_at）
    turn_budget.register(alice.id, "batch-c-run")
    try:
        act = await client.post(
            "/api/assistant/actions",
            json={
                "type": "add_fact",
                "person": "赵总",
                "content": "对无糖茶饮接受度很高",
                "category": "preference",
                "layer": "attitude",
            },
            headers={"X-Assistant-Token": alice_token},
        )
    finally:
        turn_budget.close(alice.id, "batch-c-run")
    assert act.status_code == 200
    act_data = act.json()["data"]
    assert act_data["ok"] is True
    fact_id = act_data["ref_id"]

    async with rls_session(alice.id) as session:
        fact = (await session.execute(select(Fact).where(Fact.id == fact_id))).scalar_one()
        assert fact.status == "confirmed"
        assert fact.layer == "attitude"
        assert fact.captured_at is not None
        assert fact.last_confirmed_at is not None


async def test_harness_pool_lru_evicts_oldest_idle_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """进程池达到 HARNESS_MAX_PROCS 时，优先淘汰最久未用的空闲进程，跳过正在执行 turn 的进程。"""
    monkeypatch.setattr(settings, "harness_max_procs", 2)
    await harness_service.shutdown_all()

    stopped: list[int] = []

    def _fake_rt(uid: int, last_used: float, *, busy: bool = False) -> harness_service._Runtime:
        rt = harness_service._Runtime(uid)
        rt.started_at = 100.0
        rt.last_used = last_used

        async def _fake_stop() -> None:
            stopped.append(uid)

        monkeypatch.setattr(rt, "_stop", _fake_stop)
        monkeypatch.setattr(rt, "stale", lambda _now=None: False)
        if busy:
            # 模拟正在执行对话轮次
            monkeypatch.setattr(rt._turn_lock, "locked", lambda: True)
        return rt

    try:
        # uid=1 最旧但在忙，uid=2 次旧且空闲 -> 新来 uid=3 应淘汰 uid=2 而不是 uid=1
        harness_service._runtimes[1] = _fake_rt(1, 10.0, busy=True)
        harness_service._runtimes[2] = _fake_rt(2, 20.0, busy=False)

        rt3 = await harness_service._get(3)
        assert rt3.user_id == 3
        assert stopped == [2]
        assert set(harness_service._runtimes.keys()) == {1, 3}
    finally:
        harness_service._runtimes.clear()
