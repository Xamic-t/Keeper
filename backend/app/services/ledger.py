"""往来：记清楚"我给他、他给我，多少钱，什么时候"。

对应文档：specs/07-ledger.md

三条规则：
  ① 金额永远正数，方向靠 direction（负数会让求和和比较都变复杂）
  ② 累计用 SUM 重算，绝不做增量加减（增量会漂）
  ③ 有结款日的往来同步成日历事件，结清就删掉事件
"""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import profile as profile_service

LEDGER_KINDS = {"tip", "order", "gift", "payment", "refund"}


def _apply_ledger_filters(
    stmt: Any,
    *,
    person_id: int | None = None,
    direction: str | None = None,
    kind: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    settled: bool | None = None,
) -> Any:
    stmt = stmt.where(
        Ledger.status == "confirmed",
        Ledger.deleted_at.is_(None),
        Person.deleted_at.is_(None),
    )
    if person_id is not None:
        stmt = stmt.where(Ledger.person_id == person_id)
    if direction is not None:
        stmt = stmt.where(Ledger.direction == direction)
    if kind is not None:
        stmt = stmt.where(Ledger.kind == kind)
    if date_from is not None:
        stmt = stmt.where(Ledger.occurred_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(Ledger.occurred_at <= date_to)
    if settled is True:
        stmt = stmt.where(Ledger.settled_at.is_not(None))
    elif settled is False:
        stmt = stmt.where(Ledger.due_date.is_not(None), Ledger.settled_at.is_(None))
    return stmt


async def list_all_ledger(
    session: AsyncSession,
    *,
    person_id: int | None = None,
    direction: str | None = None,
    kind: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    settled: bool | None = None,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[tuple[Ledger, str]], int, dict[str, Any]]:
    """跨人往来列表（批次 4 独立往来页），只含已确认记录，RLS 自动隔离用户。"""
    filters = {
        "person_id": person_id,
        "direction": direction,
        "kind": kind,
        "date_from": date_from,
        "date_to": date_to,
        "settled": settled,
    }
    unsettled_cond = (Ledger.due_date.is_not(None)) & (Ledger.settled_at.is_(None))
    agg_stmt = _apply_ledger_filters(
        select(
            func.count(Ledger.id),
            func.coalesce(
                func.sum(case((Ledger.direction == "in", Ledger.amount), else_=0)), 0
            ),
            func.coalesce(
                func.sum(case((Ledger.direction == "out", Ledger.amount), else_=0)), 0
            ),
            func.coalesce(func.sum(case((unsettled_cond, 1), else_=0)), 0),
            func.coalesce(func.sum(case((unsettled_cond, Ledger.amount), else_=0)), 0),
        ).select_from(Ledger).join(Person, Ledger.person_id == Person.id),
        **filters,
    )
    total, total_in, total_out, unsettled_count, unsettled_amount = (
        await session.execute(agg_stmt)
    ).one()

    rows_stmt = (
        _apply_ledger_filters(
            select(Ledger, Person.nickname).join(Person, Ledger.person_id == Person.id),
            **filters,
        )
        .order_by(Ledger.occurred_at.desc(), Ledger.id.desc())
        .offset(offset)
        .limit(limit)
    )
    raw_rows = (await session.execute(rows_stmt)).all()
    rows = [(ledger, str(nickname)) for ledger, nickname in raw_rows]
    summary = {
        "total_in": Decimal(total_in or 0),
        "total_out": Decimal(total_out or 0),
        "unsettled_count": int(unsettled_count or 0),
        "unsettled_amount": Decimal(unsettled_amount or 0),
    }
    return rows, int(total or 0), summary


async def list_ledger(
    session: AsyncSession,
    person_id: int,
    *,
    offset: int = 0,
    limit: int = 50,
) -> tuple[list[Ledger], int]:
    """某人的往来明细，按发生时间倒序。**只含已确认的**（D-16：pending 在确认队列里）。"""
    target_person = await session.get(Person, person_id)
    if target_person is None or target_person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    count_stmt = (
        select(func.count())
        .select_from(Ledger)
        .where(
            Ledger.person_id == person_id,
            Ledger.status == "confirmed",
            Ledger.deleted_at.is_(None),
        )
    )
    stmt = (
        select(Ledger)
        .where(
            Ledger.person_id == person_id,
            Ledger.status == "confirmed",
            Ledger.deleted_at.is_(None),
        )
        .order_by(Ledger.occurred_at.desc(), Ledger.id.desc())
        .offset(offset)
        .limit(limit)
    )
    total = (await session.execute(count_stmt)).scalar_one()
    rows = list((await session.execute(stmt)).scalars().all())
    return rows, total


async def recalc_totals(session: AsyncSession, person_id: int) -> None:
    """从 ledger 重算 total_in / total_out。**只实现这一份**，confirm 也调它。

    D-16：只统计 `confirmed`。待确认的金额不算进累计——抽错的金额不该出现在「他一共给过我多少」里。
    """
    stmt = (
        select(Ledger.direction, func.coalesce(func.sum(Ledger.amount), 0))
        .where(
            Ledger.person_id == person_id,
            Ledger.status == "confirmed",
            Ledger.deleted_at.is_(None),
        )
        .group_by(Ledger.direction)
    )
    totals = {"in": Decimal("0"), "out": Decimal("0")}
    for direction, amount in (await session.execute(stmt)).all():
        if direction in totals:
            totals[direction] = Decimal(amount or 0)

    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    if relationship is None:
        return  # 数据不一致交给读档案时报错，这里不重复抛

    relationship.total_in = totals["in"]
    relationship.total_out = totals["out"]
    session.add(relationship)


async def sync_due_event(session: AsyncSession, ledger: Ledger) -> None:
    """把结款日同步到日历。没有结款日或已结清 → 删事件。

    D-16：派生出来的结款事件**继承往来本身的确认态**——往来还在 pending 时，
    这条事件也必须是 pending，否则金额没确认就先把提醒发出去了。
    """
    stmt = select(Event).where(
        Event.source_type == "ledger",
        Event.source_id == ledger.id,
        Event.deleted_at.is_(None),
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()

    if ledger.due_date is None or ledger.settled_at is not None:
        if existing is not None:
            await session.execute(delete(Event).where(Event.id == existing.id))
        return

    person = await session.get(Person, ledger.person_id)
    title = f"{person.nickname if person else '某人'}的款到期"

    if existing is None:
        session.add(
            Event(
                user_id=ledger.user_id,
                person_id=ledger.person_id,
                type="payment_due",
                title=title,
                occurs_on=ledger.due_date,
                source_type="ledger",
                source_id=ledger.id,
                status=ledger.status,
                confirmed_at=ledger.confirmed_at,
            )
        )
        return

    existing.title = title
    existing.occurs_on = ledger.due_date
    existing.person_id = ledger.person_id
    existing.status = ledger.status
    existing.confirmed_at = ledger.confirmed_at
    session.add(existing)


async def create_ledger(
    session: AsyncSession,
    user_id: int,
    *,
    person_id: int,
    direction: str,
    kind: str,
    amount: Decimal,
    occurred_at: date,
    due_date: date | None = None,
    note: str | None = None,
) -> Ledger:
    """新增一笔往来，同步累计和日历事件。"""
    target_person = await session.get(Person, person_id)
    if target_person is None or target_person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
    if kind not in LEDGER_KINDS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "往来类型不合法", status_code=400)
    if amount <= 0:
        raise AppError(ErrorCode.VALIDATION_ERROR, "金额必须大于 0", status_code=400)
    if due_date is not None and due_date < occurred_at:
        raise AppError(ErrorCode.VALIDATION_ERROR, "结款日不能早于发生日", status_code=400)

    ledger = Ledger(
        user_id=user_id,
        person_id=person_id,
        direction=direction,
        kind=kind,
        amount=amount,
        occurred_at=occurred_at,
        due_date=due_date,
        note=note,
        source_type="manual",
    )
    session.add(ledger)
    await session.flush()

    await recalc_totals(session, person_id)
    await sync_due_event(session, ledger)
    await session.commit()
    # D2（docs/50）：新增往来后异步重写综述
    await profile_service.schedule_summary_refresh(user_id, person_id)
    return ledger


async def update_ledger(
    session: AsyncSession,
    ledger_id: int,
    changes: dict[str, Any],
) -> Ledger:
    """改一笔往来。改完重算累计、同步事件并记录纠偏审计。"""
    ledger = await session.get(Ledger, ledger_id)
    if ledger is None or ledger.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这笔往来", status_code=404)
    if ledger.status == "revoked":
        raise AppError(ErrorCode.INVALID_STATE, "已撤销的往来不能编辑", status_code=400)

    before = {
        "direction": ledger.direction,
        "kind": ledger.kind,
        "amount": ledger.amount,
        "occurred_at": ledger.occurred_at,
        "due_date": ledger.due_date,
        "settled_at": ledger.settled_at,
        "status": ledger.status,
    }
    allowed = {"direction", "kind", "amount", "occurred_at", "due_date", "settled_at", "note"}
    changed_fields: list[str] = []
    for key, value in changes.items():
        if key in allowed:
            if getattr(ledger, key) != value:
                changed_fields.append(key)
            setattr(ledger, key, value)
    if ledger.kind not in LEDGER_KINDS:
        raise AppError(ErrorCode.VALIDATION_ERROR, "往来类型不合法", status_code=400)
    if ledger.due_date is not None and ledger.due_date < ledger.occurred_at:
        raise AppError(ErrorCode.VALIDATION_ERROR, "结款日不能早于发生日", status_code=400)

    session.add(ledger)
    await recalc_totals(session, ledger.person_id)
    await sync_due_event(session, ledger)
    if changed_fields and (
        ledger.extraction_log_id is not None
        or (ledger.source_type in ("screenshot", "text") and ledger.source_id is not None)
    ):
        from app.services import confirm as confirm_service

        raw_id = ledger.source_id if ledger.source_type in ("screenshot", "text") else None
        await confirm_service.record_entity_edit_feedback(
            session,
            extraction_log_id=ledger.extraction_log_id,
            raw_input_id=raw_id,
            action="edit",
            entity_type="ledger",
            entity_id=ledger_id,
            before=before,
            after={
                "direction": ledger.direction,
                "kind": ledger.kind,
                "amount": ledger.amount,
                "occurred_at": ledger.occurred_at,
                "due_date": ledger.due_date,
                "settled_at": ledger.settled_at,
                "status": ledger.status,
                "changed_fields": changed_fields,
            },
            category=f"ledger:{ledger.kind}",
        )
    await session.commit()
    return ledger


async def delete_ledger(session: AsyncSession, ledger_id: int) -> None:
    """删一笔往来。删完重算累计，并连带删掉它的结款事件。"""
    ledger = await session.get(Ledger, ledger_id)
    if ledger is None or ledger.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这笔往来", status_code=404)

    person_id = ledger.person_id
    await session.execute(
        delete(Event).where(Event.source_type == "ledger", Event.source_id == ledger_id)
    )
    await session.execute(delete(Ledger).where(Ledger.id == ledger_id))
    await session.flush()
    await recalc_totals(session, person_id)
    await session.commit()
