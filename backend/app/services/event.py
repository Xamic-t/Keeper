"""日历事件：查询时展开重复规则与农历生日。

对应文档：specs/08-events.md

要点：
  · 库里一条 `rrule` 事件可能在范围内出现多次，展开在**读**的时候做
  · 农历生日每年公历日期不同，只能逐年算（见 festival.py）
  · 节日是公共的，不属于任何用户，直接合并进结果
"""

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import festival as festival_service
from app.services import recurrence

logger = logging.getLogger(__name__)

EVENT_TYPES = {"birthday", "festival", "payment_due", "custom"}
# 单次查询最多展开多少条，防一个 frec=DAILY 的事件把响应撑爆
MAX_ITEMS = 500


def default_rrule(event_type: str) -> str | None:
    """按事件类型给一个默认重复规则。

    目前只有生日是天然的"每年一次"。其它类型（结款、自定义）默认不重复，
    让用户自己设 —— 猜错了会凭空多出一堆事件，比没有更烦人。
    """
    return "FREQ=YEARLY" if event_type == "birthday" else None


@dataclass(frozen=True, slots=True)
class CalendarItem:
    """日历上的一格。前端按 date 分组渲染。"""

    day: date
    title: str
    type: str
    person_id: int | None = None
    event_id: int | None = None
    lunar: bool = False
    rrule: str | None = None


def _expand_rrule(event: Event, start: date, end: date) -> list[date]:
    """把 rrule 有界展开到 [start, end]。规则非法就当没有，不让整页挂掉。"""
    if not event.rrule:
        return [event.occurs_on] if start <= event.occurs_on <= end else []

    try:
        return recurrence.expand_occurrences(
            event.rrule,
            event.occurs_on,
            start,
            end,
            max_items=MAX_ITEMS,
        )
    except AppError as exc:
        logger.warning("bad rrule event_id=%s code=%s", event.id, exc.code)
        return []


async def expand_events(session: AsyncSession, start: date, end: date) -> list[CalendarItem]:
    """范围内的事件 + 农历生日 + 节日，按日期排序。"""
    # D-16：日历只画已确认且未软删除的事件（同时排除软删除父联系人名下的事件）
    stmt = (
        select(Event)
        .outerjoin(Person, Person.id == Event.person_id)
        .where(
            (Event.occurs_on.between(start, end)) | (Event.rrule.is_not(None)),
            Event.status == "confirmed",
            Event.deleted_at.is_(None),
            or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
        )
    )
    events = list((await session.execute(stmt)).scalars().all())

    items: list[CalendarItem] = []
    for event in events:
        if event.type == "birthday" and event.lunar:
            items.extend(_expand_lunar_birthday(event, start, end))
            continue

        for day in _expand_rrule(event, start, end):
            if start <= day <= end:
                items.append(
                    CalendarItem(
                        day=day,
                        title=event.title,
                        type=event.type,
                        person_id=event.person_id,
                        event_id=event.id,
                        lunar=bool(event.lunar),
                        rrule=event.rrule,
                    )
                )

    # 已经有生日事件的人，别再靠关系表重复生成（不分农历/公历，否则同一天两条）
    covered = {event.person_id for event in events if event.type == "birthday" and event.person_id}
    # 关系表里存了生日、但用户没手动建事件的，补进私人日历
    items.extend(await _relationship_birthdays(session, start, end, covered))

    for item in festival_service.get_festivals(start.year):
        if start <= item.day <= end:
            items.append(CalendarItem(day=item.day, title=item.name, type="festival"))
    if end.year != start.year:
        for item in festival_service.get_festivals(end.year):
            if start <= item.day <= end:
                items.append(CalendarItem(day=item.day, title=item.name, type="festival"))

    items.sort(key=lambda entry: (entry.day, entry.type, entry.title))
    return items[:MAX_ITEMS]


def _expand_lunar_birthday(event: Event, start: date, end: date) -> list[CalendarItem]:
    """农历生日：范围内的每一年都换算一次。"""
    lunar = event.lunar or {}
    month = int(lunar.get("month") or 0)
    day = int(lunar.get("day") or 0)
    is_leap = bool(lunar.get("is_leap", False))
    if not month or not day:
        return []

    items: list[CalendarItem] = []
    for year in range(start.year, end.year + 1):
        converted = festival_service.lunar_to_solar(month, day, is_leap, year)
        if converted is not None and start <= converted <= end:
            items.append(
                CalendarItem(
                    day=converted,
                    title=event.title,
                    type="birthday",
                    person_id=event.person_id,
                    event_id=event.id,
                    lunar=True,
                    rrule=event.rrule,
                )
            )
    return items


async def _relationship_birthdays(
    session: AsyncSession, start: date, end: date, covered: set[int] | None = None
) -> list[CalendarItem]:
    """关系里存了生日、但用户没手动建事件时，也要出现在日历上。

    公历和农历都算：以前只认农历，导致"抽到了公历生日"的人在日历上根本看不到，
    要等用户自己新建一条事件才出现 —— 而用户不会知道要做这件事。
    """
    covered = covered or set()
    stmt = (
        select(Relationship, Person.nickname)
        .join(Person, Person.id == Relationship.person_id)
        .where(
            Person.deleted_at.is_(None),
            (Relationship.birthday_solar.is_not(None)) | (Relationship.birthday_lunar.is_not(None)),
        )
    )
    rows = (await session.execute(stmt)).all()

    items: list[CalendarItem] = []
    for relationship, nickname in rows:
        if relationship.person_id in covered:
            continue

        days: set[date] = set()

        # 公历：每年同月同日。2 月 29 日在平年退化成 2 月 28 日
        # （很多日历都这么做；跳过不显示更糟 —— 用户会以为漏了）
        if relationship.birthday_solar and relationship.birthday_type != "lunar":
            solar = relationship.birthday_solar
            for year in range(start.year, end.year + 1):
                try:
                    candidate = solar.replace(year=year)
                except ValueError:
                    candidate = date(year, 2, 28)
                if start <= candidate <= end:
                    days.add(candidate)

        # 农历：每年换算一次
        lunar = relationship.birthday_lunar
        if lunar and relationship.birthday_type != "solar":
            month = int(lunar.get("month") or 0)
            day = int(lunar.get("day") or 0)
            if month and day:
                for year in range(start.year, end.year + 1):
                    converted = festival_service.lunar_to_solar(
                        month, day, bool(lunar.get("is_leap", False)), year
                    )
                    if converted is not None and start <= converted <= end:
                        days.add(converted)

        for day in sorted(days):
            items.append(
                CalendarItem(
                    day=day,
                    title=f"{nickname}生日",
                    type="birthday",
                    person_id=relationship.person_id,
                    lunar=bool(relationship.birthday_lunar),
                )
            )
    return items


async def list_events(session: AsyncSession, start: date, end: date) -> list[CalendarItem]:
    """日历查询。空范围返回空列表（200），不是 404。"""
    if end < start:
        raise AppError(ErrorCode.VALIDATION_ERROR, "结束日期不能早于开始日期", status_code=400)
    if (end - start).days > 366:
        raise AppError(ErrorCode.VALIDATION_ERROR, "一次最多查一年", status_code=400)
    return await expand_events(session, start, end)


def _validate_rrule(rrule_value: str | None) -> str | None:
    """用统一 recurrence 引擎校验并规范化 RRULE，拦截高频 DoS 与非法规则（400）。"""
    if not rrule_value:
        return None
    return recurrence.validate_rrule(rrule_value)


async def _sync_lunar_birthday(
    session: AsyncSession, person_id: int | None, event_type: str, lunar: dict[str, Any] | None
) -> None:
    if event_type != "birthday" or person_id is None or not lunar:
        return
    relationship = (
        await session.execute(select(Relationship).where(Relationship.person_id == person_id))
    ).scalar_one_or_none()
    if relationship is not None:
        relationship.birthday_lunar = lunar
        relationship.birthday_type = "lunar"
        session.add(relationship)


async def create_event(
    session: AsyncSession,
    user_id: int,
    *,
    type: str,
    title: str,
    occurs_on: date,
    person_id: int | None = None,
    rrule: str | None = None,
    lunar: dict[str, Any] | None = None,
) -> Event:
    """新增事件。生日必须挂人，节日不能挂人。"""
    if type not in EVENT_TYPES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "事件类型不合法", status_code=400)
    if type == "birthday" and person_id is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "生日必须指定是谁", status_code=400)
    if type == "festival" and person_id is not None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "节日不能挂在人身上", status_code=400)
    if person_id is not None:
        target_person = await session.get(Person, person_id)
        if target_person is None or target_person.deleted_at is not None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    resolved_rrule = _validate_rrule(rrule if rrule is not None else default_rrule(type))

    event = Event(
        user_id=user_id,
        person_id=person_id,
        type=type,
        title=title,
        occurs_on=occurs_on,
        # 没显式给规则时按类型取默认值：生日一年一次，其余不重复
        rrule=resolved_rrule,
        lunar=lunar,
        source_type="manual",
    )
    session.add(event)

    # 农历生日顺手回写关系表，档案页和日历用同一份数据
    await _sync_lunar_birthday(session, person_id, type, lunar)

    await session.commit()
    return event


async def update_event(session: AsyncSession, event_id: int, changes: dict[str, Any]) -> Event:
    """改事件。只改传了的字段，支持拖拽改期与重复事件可选 scope('single'|'all')。"""
    event = await session.get(Event, event_id)
    if event is None or event.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个事件", status_code=404)
    if event.status == "revoked":
        raise AppError(ErrorCode.INVALID_STATE, "已撤销的事件不能编辑", status_code=400)

    scope = changes.get("scope")
    if scope is not None and scope not in {"single", "all"}:
        raise AppError(ErrorCode.VALIDATION_ERROR, "修改范围只能是 single 或 all", status_code=400)

    if scope == "single" and event.rrule:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "重复日程暂只支持修改整个系列，不支持仅改单次",
            status_code=400,
        )

    if "person_id" in changes and changes["person_id"] is not None:
        next_person = await session.get(Person, changes["person_id"])
        if next_person is None or next_person.deleted_at is not None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    before = {"type": event.type, "occurs_on": event.occurs_on, "status": event.status}
    allowed = {"type", "title", "occurs_on", "rrule", "lunar", "person_id", "is_done"}
    changed_fields: list[str] = []
    for key, value in changes.items():
        if key in allowed:
            if getattr(event, key) != value:
                changed_fields.append(key)
            setattr(event, key, value)
    if event.type not in EVENT_TYPES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "事件类型不合法", status_code=400)
    if event.type == "festival" and event.person_id is not None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "节日不能挂在人身上", status_code=400)
    if event.type == "birthday" and event.person_id is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "生日必须指定是谁", status_code=400)
    event.rrule = _validate_rrule(event.rrule)

    session.add(event)
    if "lunar" in changes or "type" in changes or "person_id" in changes:
        await _sync_lunar_birthday(session, event.person_id, event.type, event.lunar)
    if changed_fields and (
        event.extraction_log_id is not None
        or (event.source_type in ("screenshot", "text") and event.source_id is not None)
    ):
        from app.services import confirm as confirm_service

        raw_id = event.source_id if event.source_type in ("screenshot", "text") else None
        await confirm_service.record_entity_edit_feedback(
            session,
            extraction_log_id=event.extraction_log_id,
            raw_input_id=raw_id,
            action="edit",
            entity_type="event",
            entity_id=event_id,
            before=before,
            after={
                "type": event.type,
                "occurs_on": event.occurs_on,
                "status": event.status,
                "changed_fields": changed_fields,
            },
            category=f"event:{event.type}",
        )
    await session.commit()
    return event


async def delete_event(session: AsyncSession, event_id: int) -> None:
    """删事件。提醒靠外键级联一起删。"""
    event = await session.get(Event, event_id)
    if event is None or event.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个事件", status_code=404)
    await session.delete(event)
    await session.commit()


def month_range(anchor: date) -> tuple[date, date]:
    """给前端的默认范围：anchor 所在月的整月。"""
    first = anchor.replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    return first, next_month - timedelta(days=1)
