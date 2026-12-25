"""Keeper v1.1.4 助理复合简报接口测试：GET /api/assistant/persons/{id}/brief + 双账号 RLS 隔离。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import httpx

from app.models.fact import Fact
from app.services import assistant_token, ledger, person
from tests.conftest import Account, rls_session


def _headers(user_id: int) -> dict[str, str]:
    return {"X-Assistant-Token": assistant_token.issue(user_id)}


async def test_assistant_person_brief_endpoint_and_rls_isolation(
    client: httpx.AsyncClient,
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    async with rls_session(user_a.id) as session:
        summary = await person.create_person(
            session,
            user_a.id,
            nickname="周姐",
            roles=["customer"],
            persona_tags=["公司老板娘"],
        )
        pid = summary.person.id
        assert pid is not None
        await person.update_relationship(session, pid, {"taboo": ["乳糖不耐"]})
        session.add(
            Fact(
                user_id=user_a.id,
                person_id=pid,
                content="偏爱清淡雅致礼盒",
                category="preference",
                status="confirmed",
                weight=0.9,
                confidence=0.9,
                source_type="manual",
            )
        )
        await session.commit()
        await ledger.create_ledger(
            session,
            user_a.id,
            person_id=pid,
            direction="out",
            kind="gift",
            amount=Decimal("268.00"),
            occurred_at=date.today() - timedelta(days=10),
            note="中秋茶礼回馈",
        )

    # 1. 无令牌 → 401
    unauth = await client.get(f"/api/assistant/persons/{pid}/brief")
    assert unauth.status_code == 401

    # 2. 本人令牌 → 200 完整复合结构
    resp = await client.get(
        f"/api/assistant/persons/{pid}/brief",
        headers=_headers(user_a.id),
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["person_id"] == pid
    assert data["profile"]["nickname"] == "周姐"
    assert data["persona_tags"] == ["公司老板娘"]
    assert "乳糖不耐" in data["taboos"]
    assert any(f["content"] == "偏爱清淡雅致礼盒" for f in data["facts"])
    assert data["ledger_12m"]["count_12m"] == 1
    assert data["ledger_12m"]["recent"][0]["note"] == "中秋茶礼回馈"
    assert "temperature" in data and "interactions" in data

    # 3. 第二账号令牌越权查 → 404（RLS 严格拦截，不暴露存在性）
    cross = await client.get(
        f"/api/assistant/persons/{pid}/brief",
        headers=_headers(user_b.id),
    )
    assert cross.status_code == 404
    assert cross.json()["error"]["code"] == "NOT_FOUND"
