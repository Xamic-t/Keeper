"""跨人往来列表接口回归（批次 4 · 独立往来页 `GET /api/ledger`）。

覆盖：
  ① 多人往来合并倒序返回，附带 person_nickname 与收/付/待结清汇总；
  ② 方向 / 类型 / 日期区间 / 未结清筛选；
  ③ pending 往来不进列表与汇总（D-16）；
  ④ 第二账号 RLS 交叉验证：跨用户拿不到任何记录与金额汇总。
"""

from datetime import date
from decimal import Decimal

import httpx

from app.models.ledger import Ledger
from app.services import ledger as ledger_service
from app.services.person import create_person
from tests.conftest import Account, login, rls_session


async def _seed_ledger(user: Account) -> tuple[int, int]:
    async with rls_session(user.id) as session:
        a = await create_person(session, user.id, nickname="王姐", roles=["customer"])
        b = await create_person(session, user.id, nickname="陈哥", roles=["customer"])
        assert a.person.id is not None and b.person.id is not None
        pid_a, pid_b = a.person.id, b.person.id

        await ledger_service.create_ledger(
            session,
            user.id,
            person_id=pid_a,
            direction="in",
            kind="order",
            amount=Decimal("520.00"),
            occurred_at=date(2026, 12, 1),
            due_date=date(2026, 12, 20),
            note="白茶礼盒尾款",
        )
        await ledger_service.create_ledger(
            session,
            user.id,
            person_id=pid_b,
            direction="out",
            kind="gift",
            amount=Decimal("180.50"),
            occurred_at=date(2026, 12, 5),
            note="回礼水果",
        )
        # 待确认往来（D-16）：绝不进列表与汇总
        session.add(
            Ledger(
                user_id=user.id,
                person_id=pid_a,
                direction="in",
                kind="payment",
                amount=Decimal("9999.00"),
                occurred_at=date(2026, 12, 6),
                source_type="screenshot",
                status="pending",
            )
        )
        await session.commit()
    return pid_a, pid_b


async def test_list_all_ledger_filters_and_summary(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    pid_a, _pid_b = await _seed_ledger(single_user)
    await login(client, single_user)

    res = await client.get("/api/ledger")
    assert res.status_code == 200
    body = res.json()
    assert len(body["data"]) == 2
    # 按 occurred_at 倒序：陈哥 12-05 在前，王姐 12-01 在后
    assert [row["person_nickname"] for row in body["data"]] == ["陈哥", "王姐"]
    summary = body["meta"]["summary"]
    assert Decimal(str(summary["total_in"])) == Decimal("520.00")
    assert Decimal(str(summary["total_out"])) == Decimal("180.50")
    assert summary["unsettled_count"] == 1
    assert Decimal(str(summary["unsettled_amount"])) == Decimal("520.00")

    # 筛选：仅未结清
    unsettled_res = await client.get("/api/ledger", params={"settled": "false"})
    assert unsettled_res.status_code == 200
    unsettled_rows = unsettled_res.json()["data"]
    assert len(unsettled_rows) == 1
    assert unsettled_rows[0]["person_id"] == pid_a

    # 筛选：方向 + 类型 + 日期区间
    out_res = await client.get(
        "/api/ledger",
        params={"direction": "out", "kind": "gift", "date_from": "2026-12-02"},
    )
    assert out_res.status_code == 200
    out_body = out_res.json()
    assert len(out_body["data"]) == 1
    assert out_body["data"][0]["person_nickname"] == "陈哥"
    assert Decimal(str(out_body["meta"]["summary"]["total_out"])) == Decimal("180.50")
    assert Decimal(str(out_body["meta"]["summary"]["total_in"])) == Decimal("0")


async def test_list_all_ledger_isolated_by_rls(
    client: httpx.AsyncClient, two_users: tuple[Account, Account]
) -> None:
    """第二账号交叉验证 RLS：B 账号看不到 A 的任何往来或汇总金额。"""
    first, second = two_users
    await _seed_ledger(first)

    await login(client, second)
    res = await client.get("/api/ledger")
    assert res.status_code == 200
    body = res.json()
    assert body["data"] == []
    assert body["meta"]["total"] == 0
    assert Decimal(str(body["meta"]["summary"]["total_in"])) == Decimal("0")
    assert Decimal(str(body["meta"]["summary"]["total_out"])) == Decimal("0")
