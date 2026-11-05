"""`/api/assistant/actions`：Harness 路径上的写操作。

为什么这个接口值得单独一套用例：它是"模型能改数据"的**唯一入口**，
比只读接口危险一个量级。三条必须钉死：
  ① 白名单之外的动作一律拒绝（不让模型删人、改别人数据）
  ② 认不出人就不建（宁可反问，不要建一条挂在空气上的待办）
  ③ 记事实只落 pending（AI 不许直接写档案）
"""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.config import settings
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.todo import Todo
from app.services import idempotency
from app.services.person import create_person
from tests.conftest import Account, rls_session

TOKEN = "test-assistant-token-actions"


@pytest.fixture
def assistant_as(single_user: Account) -> Iterator[Account]:
    original_token = settings.assistant_token
    original_name = settings.assistant_username
    settings.assistant_token = SecretStr(TOKEN)
    settings.assistant_username = single_user.username
    yield single_user
    settings.assistant_token = original_token
    settings.assistant_username = original_name


async def _person(user: Account, nickname: str) -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["ge_jie"])
    assert summary.person.id is not None
    return summary.person.id


def _headers() -> dict[str, str]:
    return {"X-Assistant-Token": TOKEN}


async def test_create_todo(client: httpx.AsyncClient, assistant_as: Account) -> None:
    await _person(assistant_as, "王姐")

    response = await client.post(
        "/api/assistant/actions",
        json={
            "type": "create_todo",
            "title": "给王姐准备生日礼物",
            "person": "王姐",
            "due_on": "2026-11-05",
        },
        headers=_headers(),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is True
    assert "给王姐准备生日礼物" in data["summary"]
    async with rls_session(assistant_as.id) as session:
        todos = list((await session.execute(select(Todo))).scalars().all())
    assert len(todos) == 1
    assert todos[0].source == "ai"


async def test_unknown_person_does_not_create(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """认不出人就 ok=false + 原因——模型据此反问，而不是建一条挂空的待办。"""
    response = await client.post(
        "/api/assistant/actions",
        json={"type": "create_todo", "title": "寄样品", "person": "查无此人"},
        headers=_headers(),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is False
    assert data["reason"]
    async with rls_session(assistant_as.id) as session:
        assert list((await session.execute(select(Todo))).scalars().all()) == []


async def test_fact_goes_to_pending(client: httpx.AsyncClient, assistant_as: Account) -> None:
    """ "记事实"只能进待确认队列——AI 不许直接写档案（§19.7.10）。"""
    await _person(assistant_as, "小雨")

    response = await client.post(
        "/api/assistant/actions",
        json={
            "type": "add_fact",
            "person": "小雨",
            "content": "最近在装修新店",
            "category": "situation",
        },
        headers=_headers(),
    )

    assert response.status_code == 200
    assert response.json()["data"]["ok"] is True
    async with rls_session(assistant_as.id) as session:
        facts = list((await session.execute(select(Fact))).scalars().all())
    assert len(facts) == 1
    assert facts[0].status == "pending"


async def test_action_outside_whitelist_is_rejected(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """模型说得出"删掉这个人"，但接口不做。"""
    response = await client.post(
        "/api/assistant/actions",
        json={"type": "delete_person", "person": "王姐"},
        headers=_headers(),
    )

    assert response.status_code == 400


async def test_actions_require_token(client: httpx.AsyncClient, assistant_as: Account) -> None:
    response = await client.post(
        "/api/assistant/actions", json={"type": "create_todo", "title": "x"}
    )
    assert response.status_code == 401


async def test_person_from_other_account_is_not_visible(
    client: httpx.AsyncClient, two_users: tuple[Account, Account]
) -> None:
    """拿别人的昵称建待办 → 认不出（RLS 让他根本看不到那个人）。"""
    owner, other = two_users
    await _person(other, "别人家的人")

    original_token = settings.assistant_token
    original_name = settings.assistant_username
    settings.assistant_token = SecretStr(TOKEN)
    settings.assistant_username = owner.username
    try:
        response = await client.post(
            "/api/assistant/actions",
            json={"type": "create_todo", "title": "寄样品", "person": "别人家的人"},
            headers=_headers(),
        )
    finally:
        settings.assistant_token = original_token
        settings.assistant_username = original_name

    assert response.status_code == 200
    assert response.json()["data"]["ok"] is False


# ── create_ledger（2026-11-05 补 A3 的第 4 个写工具）──────────


async def test_create_ledger(client: httpx.AsyncClient, assistant_as: Account) -> None:
    """口述收付款能进往来页：认出人 + 金额正 + 类型合法才落库。"""
    await _person(assistant_as, "王姐")

    response = await client.post(
        "/api/assistant/actions",
        json={
            "type": "create_ledger",
            "person": "王姐",
            "direction": "in",
            "amount": 500,
            "kind": "order",
            "occurred_on": "2026-11-05",
            "note": "定金",
        },
        headers=_headers(),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is True
    assert "王姐" in data["summary"]
    async with rls_session(assistant_as.id) as session:
        rows = list((await session.execute(select(Ledger))).scalars().all())
    assert len(rows) == 1
    assert rows[0].direction == "in"
    assert rows[0].amount == Decimal("500")
    assert rows[0].kind == "order"
    assert rows[0].note == "定金"


async def test_create_ledger_unknown_person_does_not_write(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """认不出人就不记账——账本里绝不能出现挂在空气上的一笔钱。"""
    response = await client.post(
        "/api/assistant/actions",
        json={
            "type": "create_ledger",
            "person": "查无此人",
            "direction": "in",
            "amount": 500,
            "kind": "order",
        },
        headers=_headers(),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is False
    assert data["reason"]
    async with rls_session(assistant_as.id) as session:
        assert list((await session.execute(select(Ledger))).scalars().all()) == []


@pytest.mark.parametrize("bad_amount", [0, -5, "看不懂"])
async def test_create_ledger_rejects_bad_amount(
    client: httpx.AsyncClient, assistant_as: Account, bad_amount: object
) -> None:
    """金额非正或解析不出来 → ok=false + 原因，不落库。"""
    await _person(assistant_as, "王姐")

    response = await client.post(
        "/api/assistant/actions",
        json={
            "type": "create_ledger",
            "person": "王姐",
            "direction": "in",
            "amount": bad_amount,
            "kind": "order",
        },
        headers=_headers(),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is False
    assert data["reason"]
    async with rls_session(assistant_as.id) as session:
        assert list((await session.execute(select(Ledger))).scalars().all()) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [("direction", "sideways"), ("kind", "不明类型"), ("direction", "")],
)
async def test_create_ledger_rejects_bad_direction_or_kind(
    client: httpx.AsyncClient, assistant_as: Account, field: str, value: str
) -> None:
    """方向 / 类型不在白名单 → ok=false + 原因，不落库。"""
    await _person(assistant_as, "王姐")
    payload: dict[str, object] = {
        "type": "create_ledger",
        "person": "王姐",
        "direction": "in",
        "amount": 500,
        "kind": "order",
    }
    payload[field] = value

    response = await client.post("/api/assistant/actions", json=payload, headers=_headers())

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["ok"] is False
    assert data["reason"]
    async with rls_session(assistant_as.id) as session:
        assert list((await session.execute(select(Ledger))).scalars().all()) == []


# ── 幂等 / 人名模糊（docs/37 T2/T4/T5，2026-11-05）──────────


async def _action(client: httpx.AsyncClient, payload: dict[str, Any]) -> dict[str, Any]:
    response = await client.post("/api/assistant/actions", json=payload, headers=_headers())
    assert response.status_code == 200
    return response.json()["data"]


async def test_repeated_action_is_idempotent(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """同一句话手抖重发：只落一条，第二次明确说"未重复创建"。"""
    await _person(assistant_as, "王姐")
    payload = {"type": "create_todo", "title": "寄样品", "person": "王姐"}

    first = await _action(client, payload)
    second = await _action(client, payload)

    assert first["ok"] is True
    assert second["ok"] is True
    assert "未重复创建" in second["summary"]
    async with rls_session(assistant_as.id) as session:
        assert len(list((await session.execute(select(Todo))).scalars().all())) == 1


async def test_failed_action_is_not_cached(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """失败不进缓存：用户把人建好后，原样重发要能成功。"""
    payload = {"type": "create_todo", "title": "寄样品", "person": "王姐"}

    failed = await _action(client, payload)
    assert failed["ok"] is False
    assert failed["reason"]

    await _person(assistant_as, "王姐")
    retried = await _action(client, payload)
    assert retried["ok"] is True
    async with rls_session(assistant_as.id) as session:
        assert len(list((await session.execute(select(Todo))).scalars().all())) == 1


async def test_different_args_are_not_deduplicated(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """参数不同就是两件事，不能被幂等误拦。"""
    await _person(assistant_as, "王姐")
    await _action(client, {"type": "create_todo", "title": "寄样品", "person": "王姐"})
    await _action(client, {"type": "create_todo", "title": "寄合同", "person": "王姐"})
    async with rls_session(assistant_as.id) as session:
        assert len(list((await session.execute(select(Todo))).scalars().all())) == 2


async def test_idempotency_window_expires(
    client: httpx.AsyncClient, assistant_as: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    """窗口过了就当新请求：10 分钟是上限，不是永久去重。"""
    await _person(assistant_as, "王姐")
    monkeypatch.setattr(idempotency, "_WINDOW_S", 0.0)
    payload = {"type": "create_todo", "title": "寄样品", "person": "王姐"}
    await _action(client, payload)
    await _action(client, payload)
    async with rls_session(assistant_as.id) as session:
        assert len(list((await session.execute(select(Todo))).scalars().all())) == 2


async def test_fuzzy_person_unique_match(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """用户写简称"王姐"，库里是"王姐（抖音）"——唯一命中就认出来。"""
    await _person(assistant_as, "王姐（抖音）")
    data = await _action(client, {"type": "create_todo", "title": "寄样品", "person": "王姐"})
    assert data["ok"] is True
    async with rls_session(assistant_as.id) as session:
        todos = list((await session.execute(select(Todo))).scalars().all())
    assert len(todos) == 1
    assert todos[0].person_id is not None


async def test_ambiguous_person_returns_candidates(
    client: httpx.AsyncClient, assistant_as: Account
) -> None:
    """模糊命中多个人不替用户猜，reason 把候选摆出来让他改一句。"""
    await _person(assistant_as, "王姐（抖音）")
    await _person(assistant_as, "王姐（快手）")
    data = await _action(client, {"type": "create_todo", "title": "寄样品", "person": "王姐"})
    assert data["ok"] is False
    assert "王姐（抖音）" in data["reason"]
    assert "王姐（快手）" in data["reason"]
    async with rls_session(assistant_as.id) as session:
        assert list((await session.execute(select(Todo))).scalars().all()) == []
