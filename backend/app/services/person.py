"""人的业务逻辑：列表、档案、建人、改人、改关系、删人。

对应文档：specs/02-persons.md 5.1

三条不能动的规则：
  ① 列表和对象是两个东西（不同返回结构，别混用）
  ② 建人必须同时建关系，两个 insert 在同一事务
  ③ 删人是真删：级联 10 张表 + 删文件，唯一例外是待办（person_id 置 NULL）

查询一律不写 where user_id —— RLS 会加（ARCHITECTURE 15.5）。
"""

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any

from sqlalchemy import String, cast, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.event import Event
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.ledger import Ledger
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.relationship import Relationship
from app.models.todo import Todo
from app.services import person_tag as person_tag_service

logger = logging.getLogger(__name__)

# PATCH 允许改的字段白名单。user_id 故意不在里面——所有权不能改。
PERSON_EDITABLE = (
    "nickname",
    "aliases",
    "platform_ids",
    "contact",
    "note",
    "subject_type",
    "profile",
    "persona_tags",
)
# v1.1.0 模块 2：常见人物身份/人群小标签预设（档案页一键选用，也允许自定义）
PERSONA_TAG_PRESETS: tuple[str, ...] = (
    "公司老板娘",
    "企业老板",
    "企业高管",
    "公务员",
    "医生",
    "教师",
    "宝妈",
    "全职太太",
    "长辈",
    "投资人",
    "律师",
    "金融从业",
    "创业者",
    "个体店主",
    "自由职业",
    "主播同行",
    "技术专家",
    "设计师",
)
MAX_PERSONA_TAGS = 12
MAX_PERSONA_TAG_LENGTH = 20


def normalize_persona_tags(
    values: list[str] | tuple[str, ...] | None,
    *,
    max_tags: int = MAX_PERSONA_TAGS,
    max_length: int = MAX_PERSONA_TAG_LENGTH,
) -> list[str]:
    """清洗人物身份/人群小标签：trim、去空、限长、保序去重、限数量。"""
    if not values:
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        tag = str(raw or "").strip()
        if not tag:
            continue
        tag = tag[:max_length].strip()
        key = tag.lower()
        if tag and key not in seen:
            seen.add(key)
            cleaned.append(tag)
        if len(cleaned) >= max_tags:
            break
    return cleaned


def merge_persona_tags(
    existing: list[str] | None,
    incoming: list[str] | None,
    *,
    max_tags: int = MAX_PERSONA_TAGS,
) -> tuple[list[str], list[str]]:
    """无损合并抽取到的人群标签，返回 (合并后完整列表, 本次新增的标签列表)。"""
    base = normalize_persona_tags(existing, max_tags=max_tags)
    existing_keys = {item.lower() for item in base}
    added: list[str] = []
    for raw in normalize_persona_tags(incoming, max_tags=max_tags):
        if len(base) >= max_tags:
            break
        key = raw.lower()
        if key in existing_keys:
            continue
        existing_keys.add(key)
        base.append(raw)
        added.append(raw)
    return base, added
RELATIONSHIP_EDITABLE = (
    "roles",
    "stage",
    "birthday_solar",
    "birthday_lunar",
    "birthday_type",
    "gift_budget_min",
    "gift_budget_max",
    "taboo",
    "is_active",
)


@dataclass(frozen=True, slots=True)
class PersonSummary:
    """列表一行需要的东西：人的身份 + 关系状态 + 标签值。"""

    person: Person
    relationship: Relationship
    tags: list[str]


@dataclass(frozen=True, slots=True)
class PersonDetailData:
    """档案页需要的全部数据。"""

    person: Person
    relationship: Relationship
    tags: list[str]
    counts: dict[str, int]
    # v3.8：人设标签（人工维护），档案页要能增删改 / 置顶
    person_tags: list[PersonTag] = field(default_factory=list)


def _escape_like(keyword: str) -> str:
    """转义 LIKE 通配符，避免用户输入 % 或 _ 时把全表搜出来。"""
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def _tags_of(session: AsyncSession, person_ids: list[int]) -> dict[int, list[str]]:
    """列表页的标签（v3.8，`docs/50` C1）：人设标签在前（置顶优先），
    再补**最多 2 个** preference 派生标签。

    为什么不再直接用派生标签：派生出来的是「最近睡得晚」这类短期状态，
    挂在人列表上会被用户当成画像。用户原话：「列表上挂的标签是最近记的事实，不对」。
    """
    if not person_ids:
        return {}

    grouped: dict[int, list[str]] = {}
    persona = await person_tag_service.tags_of_many(session, person_ids)
    for person_id, rows in persona.items():
        grouped[person_id] = [row.label for row in rows]

    now = datetime.now(UTC)
    derived = (
        await session.execute(
            select(Tag.person_id, Tag.value)
            .where(
                Tag.person_id.in_(person_ids),
                Tag.key == "preference",
                or_(Tag.expires_at.is_(None), Tag.expires_at > now),
            )
            .order_by(Tag.person_id, Tag.created_at.desc())
        )
    ).all()
    counts: dict[int, int] = {}
    for person_id, value in derived:
        if counts.get(person_id, 0) >= 2:
            continue
        counts[person_id] = counts.get(person_id, 0) + 1
        grouped.setdefault(person_id, []).append(value)
    return grouped


async def events_of(session: AsyncSession, person_id: int, *, limit: int = 200) -> list[Event]:
    """这个人的全部事件，按发生日倒序（v3.8，`docs/50` D9：档案页要能看全、能滚）。

    只返回 `confirmed`：待确认的事件（抽取产物）不该出现在档案时间线里（D-16 红线）。
    """
    return list(
        (
            await session.execute(
                select(Event)
                .where(
                    Event.person_id == person_id,
                    Event.status == "confirmed",
                    Event.deleted_at.is_(None),
                )
                .order_by(Event.occurs_on.desc(), Event.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def derived_tags(session: AsyncSession, person_id: int) -> list[str]:
    """这个人的**事实派生标签**（只读，只做检索）。过期的不返回。

    v3.8 起 `derive_tags` 只从 structure / preference 派生，短期状态不再是标签。
    """
    now = datetime.now(UTC)
    rows = (
        await session.execute(
            select(Tag.value)
            .where(
                Tag.person_id == person_id,
                or_(Tag.expires_at.is_(None), Tag.expires_at > now),
            )
            .order_by(Tag.created_at)
        )
    ).scalars().all()
    return list(rows)


async def _relationship_of(session: AsyncSession, person_id: int) -> Relationship:
    """取关系记录。1:1 是设计保证，缺了说明数据坏了，直接报错不静默补。"""
    stmt = select(Relationship).where(Relationship.person_id == person_id)
    relationship = (await session.execute(stmt)).scalar_one_or_none()
    if relationship is None:
        logger.error("relationship missing person_id=%s", person_id)
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "档案数据不一致，请联系管理员",
            status_code=500,
        )
    return relationship


CIRCLES = ("core", "pool")


async def count_circles(session: AsyncSession) -> tuple[int, int]:
    """统计已确认联系人的 (core_count, pool_count)。"""
    rows = (
        await session.execute(
            select(Relationship.circle, func.count())
            .join(Person, Person.id == Relationship.person_id)
            .where(Person.status == "confirmed", Person.deleted_at.is_(None))
            .group_by(Relationship.circle)
        )
    ).all()
    counts = {circle: int(cnt) for circle, cnt in rows}
    return counts.get("core", 0), counts.get("pool", 0)


async def list_persons(
    session: AsyncSession,
    *,
    offset: int,
    limit: int,
    keyword: str | None = None,
    circle: str | None = None,
    persona_tag: str | None = None,
) -> tuple[list[PersonSummary], int]:
    """分页查人，关键词默认跨两层全局搜索；无关键词时按 circle / persona_tag 筛选。"""
    rows_stmt = select(Person, Relationship).join(Relationship, Relationship.person_id == Person.id)
    count_stmt = (
        select(func.count())
        .select_from(Person)
        .join(Relationship, Relationship.person_id == Person.id)
    )
    # D-11：待确认的新人不出现在人列表里 —— 它们只在确认队列里等用户点头
    rows_stmt = rows_stmt.where(Person.status == "confirmed", Person.deleted_at.is_(None))
    count_stmt = count_stmt.where(Person.status == "confirmed", Person.deleted_at.is_(None))

    text_keyword = (keyword or "").strip()
    if text_keyword:
        pattern = f"%{_escape_like(text_keyword)}%"
        condition = or_(
            Person.nickname.ilike(pattern, escape="\\"),
            cast(Person.aliases, String).ilike(pattern, escape="\\"),
            cast(Person.persona_tags, String).ilike(pattern, escape="\\"),
        )
        rows_stmt = rows_stmt.where(condition)
        count_stmt = count_stmt.where(condition)
    elif circle in CIRCLES:
        rows_stmt = rows_stmt.where(Relationship.circle == circle)
        count_stmt = count_stmt.where(Relationship.circle == circle)

    cleaned_persona_tag = (persona_tag or "").strip()
    if cleaned_persona_tag:
        rows_stmt = rows_stmt.where(Person.persona_tags.contains([cleaned_persona_tag]))
        count_stmt = count_stmt.where(Person.persona_tags.contains([cleaned_persona_tag]))

    rows_stmt = (
        rows_stmt.order_by(Person.updated_at.desc(), Person.id.desc()).offset(offset).limit(limit)
    )
    rows = (await session.execute(rows_stmt)).all()
    # 首页且未满页时总数即为当前行数，省去一次冗余 COUNT(*) 查询
    if offset == 0 and len(rows) < limit:
        total = len(rows)
    else:
        total = (await session.execute(count_stmt)).scalar_one()

    tag_map = await _tags_of(session, [person.id for person, _ in rows if person.id is not None])
    items = [
        PersonSummary(
            person=person,
            relationship=relationship,
            tags=tag_map.get(person.id or 0, []),
        )
        for person, relationship in rows
    ]
    return items, total


async def resolve_by_name(session: AsyncSession, name: str) -> int | None:
    """按昵称 / 别名找一个**已确认**的人（D-11 熟人自动合并）。

    只认 confirmed：pending 的人还没被用户确认，不能再拿它去合并下一条截图，
    否则同一个人会被合并到一个「还没确认」的壳上。
    """
    keyword = (name or "").strip()
    if not keyword:
        return None
    stmt = (
        select(Person.id)
        .where(
            Person.status == "confirmed",
            Person.deleted_at.is_(None),
            or_(
                func.lower(Person.nickname) == keyword.lower(),
                Person.aliases.contains([keyword]),
            ),
        )
        .order_by(Person.id)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_person_detail(session: AsyncSession, person_id: int) -> PersonDetailData:
    """一次拿齐档案页数据：身份 + 关系 + 标签 + 四类计数（合并冗余查询，9 SQL → 4 SQL）。"""
    row = (
        await session.execute(
            select(Person, Relationship)
            .outerjoin(Relationship, Relationship.person_id == Person.id)
            .where(Person.id == person_id)
        )
    ).first()
    # D-11：不存在、越权、**还没确认**三种情况统一 404——
    # 待确认的人只在确认队列里出现，档案页 / 助理都不该看到它。
    if row is None or row[0].status != "confirmed" or row[0].deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    person, relationship = row
    if relationship is None:
        logger.error("relationship missing person_id=%s", person_id)
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "档案数据不一致，请联系管理员",
            status_code=500,
        )

    person_tags = await person_tag_service.list_tags(session, person_id)
    now = datetime.now(UTC)
    derived_values = list(
        (
            await session.execute(
                select(Tag.value)
                .where(
                    Tag.person_id == person_id,
                    Tag.key == "preference",
                    or_(Tag.expires_at.is_(None), Tag.expires_at > now),
                )
                .order_by(Tag.created_at.desc())
                .limit(2)
            )
        )
        .scalars()
        .all()
    )
    tags = [tag.label for tag in person_tags] + derived_values

    facts_cnt, ledger_cnt, events_cnt, todos_cnt = (
        await session.execute(
            select(
                select(func.count())
                .select_from(Fact)
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.deleted_at.is_(None),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(Ledger)
                .where(
                    Ledger.person_id == person_id,
                    Ledger.status == "confirmed",
                    Ledger.deleted_at.is_(None),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(Event)
                .where(
                    Event.person_id == person_id,
                    Event.status == "confirmed",
                    Event.deleted_at.is_(None),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(Todo)
                .where(Todo.person_id == person_id, Todo.deleted_at.is_(None))
                .scalar_subquery(),
            )
        )
    ).one()

    return PersonDetailData(
        person=person,
        relationship=relationship,
        tags=tags,
        counts={
            "facts": int(facts_cnt),
            "ledger": int(ledger_cnt),
            "events": int(events_cnt),
            "todos": int(todos_cnt),
        },
        person_tags=person_tags,
    )


async def create_person(
    session: AsyncSession,
    user_id: int,
    *,
    nickname: str,
    roles: list[str],
    aliases: list[str] | None = None,
    platform_ids: dict[str, Any] | None = None,
    note: str | None = None,
    status: str = "confirmed",
    detected_name_confidence: float | None = None,
    subject_type: str = "personal",
    profile: dict[str, Any] | None = None,
    persona_tags: list[str] | None = None,
    circle: str = "core",
) -> PersonSummary:
    """建人 + 建关系。两个 insert 在同一事务里，第二个失败要回滚第一个。

    `status="pending"` 只给抽取链路用（D-11）：AI 从截图里读出一个候选名单里
    没有的名字时，先建 pending，人确认后才进档案。
    """
    if circle not in CIRCLES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "圈层只能是 core 或 pool", status_code=400)

    person = Person(
        user_id=user_id,
        nickname=nickname.strip(),
        aliases=aliases or [],
        platform_ids=platform_ids or {},
        note=note,
        status=status,
        detected_name_confidence=detected_name_confidence,
        subject_type=subject_type,
        profile=profile or {},
        persona_tags=normalize_persona_tags(persona_tags),
    )
    session.add(person)
    await session.flush()  # 拿到自增 id，关系记录要用

    relationship = Relationship(user_id=user_id, person_id=person.id, roles=roles, circle=circle)
    session.add(relationship)

    # 一次提交让两条记录同时生效。注意：提交后 RLS 变量失效，不能再查库
    await session.commit()

    return PersonSummary(person=person, relationship=relationship, tags=[])


async def update_person(
    session: AsyncSession,
    person_id: int,
    changes: dict[str, Any],
) -> PersonSummary:
    """改身份信息。只改 changes 里出现过的字段（PATCH 语义）。"""
    person = await session.get(Person, person_id)
    if person is None or person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    values = {
        key: value
        for key, value in changes.items()
        if key in PERSON_EDITABLE and (value is not None or key == "note")
    }
    if not values:
        # 空 PATCH 不报错，原样返回
        tags = (await _tags_of(session, [person_id])).get(person_id, [])
        return PersonSummary(
            person=person,
            relationship=await _relationship_of(session, person_id),
            tags=tags,
        )

    if "nickname" in values:
        values["nickname"] = str(values["nickname"]).strip()
    if "persona_tags" in values:
        values["persona_tags"] = normalize_persona_tags(values["persona_tags"])

    # RETURNING 拿回数据库生成的 updated_at，避免提交后再查（提交后 RLS 变量已失效）
    stmt = update(Person).where(Person.id == person_id).values(**values).returning(Person)
    updated = (await session.execute(stmt)).scalar_one()

    tags = (await _tags_of(session, [person_id])).get(person_id, [])
    relationship = await _relationship_of(session, person_id)
    await session.commit()

    return PersonSummary(person=updated, relationship=relationship, tags=tags)


async def set_persona_tags(
    session: AsyncSession,
    person_id: int,
    persona_tags: list[str],
) -> PersonSummary:
    """整体更新联系人的身份/人群小标签（去重、trim、限长、限数量）。"""
    return await update_person(session, person_id, {"persona_tags": persona_tags})


async def update_relationship(
    session: AsyncSession,
    person_id: int,
    changes: dict[str, Any],
) -> Relationship:
    """改关系状态。手改了 stage 就打上 manual 标记，自动算法以后不再覆盖。"""
    # 先确认这个人存在（RLS 会过滤别人的人），否则会把"查不到人"误报成 500
    person_chk = await session.get(Person, person_id)
    if person_chk is None or person_chk.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    relationship = await _relationship_of(session, person_id)

    # 显式传 None 表示「清空这个字段」。接口层用 `model_dump(exclude_unset=True)`，
    # 没传的字段根本不会出现在 changes 里，所以这里不能再按 `value is not None` 过滤——
    # 那样前端清空生日后点保存会假成功（2026-12-07，R4-01）。
    values = {key: value for key, value in changes.items() if key in RELATIONSHIP_EDITABLE}
    if not values:
        return relationship

    if "stage" in values:
        values["stage_source"] = "manual"
        values["stage_updated_at"] = datetime.now(UTC)

    stmt = (
        update(Relationship)
        .where(Relationship.person_id == person_id)
        .values(**values)
        .returning(Relationship)
    )
    updated = (await session.execute(stmt)).scalar_one()
    await session.commit()
    return updated


async def update_circle(session: AsyncSession, person_id: int, circle: str) -> Relationship:
    """切换已确认联系人的圈层（core <-> pool）。移入核心圈时顺手清掉升格冷却。"""
    if circle not in CIRCLES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "圈层只能是 core 或 pool", status_code=400)
    person = await session.get(Person, person_id)
    if person is None or person.status != "confirmed" or person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    relationship = await _relationship_of(session, person_id)
    relationship.circle = circle
    if circle == "core":
        relationship.promote_dismissed_at = None
        relationship.promote_dismissed_max_amount = None
    session.add(relationship)
    await session.commit()
    return relationship


async def advance_last_interaction(
    session: AsyncSession, person_id: int, interaction_at: datetime | None
) -> None:
    """推进某人的最近联系时间：只在更晚或原值为空时更新（不提交，由调用方统一 commit）。"""
    if interaction_at is None:
        return
    ts = (
        interaction_at.replace(tzinfo=UTC)
        if interaction_at.tzinfo is None
        else interaction_at.astimezone(UTC)
    )
    await session.execute(
        update(Relationship)
        .where(
            Relationship.person_id == person_id,
            or_(
                Relationship.last_interaction_at.is_(None),
                Relationship.last_interaction_at < ts,
            ),
        )
        .values(last_interaction_at=ts)
    )


async def delete_person(session: AsyncSession, person_id: int) -> None:
    """真删一个人：级联 10 张表，最后删磁盘文件。

    顺序不能反：先查文件路径（删完就查不到了）→ 删库并提交 → 删文件。
    文件在事务外删——文件系统不支持回滚。
    """
    person = await session.get(Person, person_id)
    if person is None or person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    file_stmt = select(RawInput.file_path).where(
        RawInput.person_id == person_id,
        RawInput.file_path.is_not(None),
    )
    file_paths = [row for row in (await session.execute(file_stmt)).scalars().all() if row]

    # 数据库级联：relationships / facts / tags / ledger / events / reminders /
    # raw_inputs / chat_segments；todos.person_id 由外键 SET NULL 置空
    await session.execute(delete(Person).where(Person.id == person_id))
    await session.commit()

    for file_path in file_paths:
        try:
            Path(file_path).unlink(missing_ok=True)
        except OSError as exc:
            # 数据已删，孤儿文件可后续清理；不回滚
            logger.warning(
                "delete file failed person_id=%s error=%s", person_id, type(exc).__name__
            )


async def build_timeline(
    session: AsyncSession, person_id: int, *, limit: int = 50
) -> list[dict[str, Any]]:
    """事实、往来、事件混排的时间线，新的在前。

    时间精度分三档，前端按 precision 决定显示成「今天 14:32」还是「10月28日」：
      minute —— 事实：优先用截图里那句对话的真实时间（chat_segments.said_at），
                没有就用入库时间。用户看时间线是想回忆"那天几点聊的"，
                入库时间对他没意义
      day    —— 往来 / 事件：表里只有日期，没有时分，不编造
    """
    timeline_person = await session.get(Person, person_id)
    if timeline_person is None or timeline_person.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    items: list[dict[str, Any]] = []

    facts = (
        (
            await session.execute(
                select(Fact)
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.deleted_at.is_(None),
                )
                .order_by(Fact.created_at.desc())
            )
        )
        .scalars()
        .all()
    )

    # 一次查出这些截图里最早的对话时间，避免逐条查
    raw_ids = {fact.source_id for fact in facts if fact.source_id is not None}
    chat_at: dict[int, datetime] = {}
    if raw_ids:
        rows = (
            await session.execute(
                select(ChatSegment.raw_input_id, func.min(ChatSegment.said_at))
                .where(
                    ChatSegment.raw_input_id.in_(raw_ids),
                    ChatSegment.said_at.is_not(None),
                )
                .group_by(ChatSegment.raw_input_id)
            )
        ).all()
        chat_at = {raw_id: at for raw_id, at in rows if at is not None}

    for fact in facts:
        said = chat_at.get(fact.source_id) if fact.source_id is not None else None
        at = said or fact.created_at
        items.append(
            {
                "at": at,
                "precision": "minute",
                "kind": "fact",
                "title": fact.content,
                "detail": fact.evidence,
                "amount": None,
                "direction": None,
            }
        )

    ledgers = (
        (
            await session.execute(
                select(Ledger)
                .where(
                    Ledger.person_id == person_id,
                    Ledger.status == "confirmed",
                    Ledger.deleted_at.is_(None),
                )
                .order_by(Ledger.occurred_at.desc())
            )
        )
        .scalars()
        .all()
    )
    for ledger in ledgers:
        items.append(
            {
                "at": datetime.combine(ledger.occurred_at, time.min),
                "precision": "day",
                "kind": "ledger",
                "title": f"{'收到' if ledger.direction == 'in' else '付出'} {ledger.amount} 元",
                "detail": ledger.note,
                "amount": str(ledger.amount),
                "direction": ledger.direction,
            }
        )

    events = (
        (
            await session.execute(
                select(Event)
                .where(
                    Event.person_id == person_id,
                    Event.status == "confirmed",
                    Event.deleted_at.is_(None),
                )
                .order_by(Event.occurs_on.desc())
            )
        )
        .scalars()
        .all()
    )
    for event in events:
        items.append(
            {
                "at": datetime.combine(event.occurs_on, time.min),
                "precision": "day",
                "kind": "event",
                "title": event.title,
                "detail": event.type,
                "amount": None,
                "direction": None,
            }
        )

    # 带时区的和只有日期的混在一起，排序前统一成 UTC 再比
    def _sort_key(entry: dict[str, Any]) -> datetime:
        at = entry["at"]
        return at if at.tzinfo is not None else at.replace(tzinfo=UTC)

    items.sort(key=_sort_key, reverse=True)
    return items[:limit]


async def export_person(session: AsyncSession, person_id: int) -> dict[str, Any]:
    """把一个人的全部数据导成 JSON（自己看 / 迁移用）。"""
    detail = await get_person_detail(session, person_id)

    facts = (
        (
            await session.execute(
                select(Fact)
                .where(
                    Fact.person_id == person_id,
                    Fact.status == "confirmed",
                    Fact.deleted_at.is_(None),
                )
                .order_by(Fact.weight.desc())
            )
        )
        .scalars()
        .all()
    )
    tags = (await session.execute(select(Tag).where(Tag.person_id == person_id))).scalars().all()
    ledgers = (
        (
            await session.execute(
                select(Ledger)
                .where(
                    Ledger.person_id == person_id,
                    Ledger.status == "confirmed",
                    Ledger.deleted_at.is_(None),
                )
                .order_by(Ledger.occurred_at.desc())
            )
        )
        .scalars()
        .all()
    )
    events = (
        (
            await session.execute(
                select(Event)
                .where(
                    Event.person_id == person_id,
                    Event.status == "confirmed",
                    Event.deleted_at.is_(None),
                )
                .order_by(Event.occurs_on)
            )
        )
        .scalars()
        .all()
    )

    person_tags = (
        (
            await session.execute(
                select(PersonTag)
                .where(PersonTag.person_id == person_id)
                .order_by(PersonTag.category, PersonTag.id)
            )
        )
        .scalars()
        .all()
    )
    from app.models.preference import InferredPreference

    inferred_prefs = (
        (
            await session.execute(
                select(InferredPreference)
                .where(
                    InferredPreference.person_id == person_id,
                    InferredPreference.status == "active",
                )
                .order_by(InferredPreference.confidence.desc())
            )
        )
        .scalars()
        .all()
    )

    return {
        "person": {
            "id": detail.person.id,
            "nickname": detail.person.nickname,
            "aliases": detail.person.aliases,
            "platform_ids": detail.person.platform_ids,
            "contact": detail.person.contact,
            "subject_type": detail.person.subject_type,
            "profile": detail.person.profile,
            "note": detail.person.note,
            "summary": detail.person.summary,
            "created_at": detail.person.created_at.isoformat(),
        },
        "relationship": {
            "circle": detail.relationship.circle,
            "roles": detail.relationship.roles,
            "stage": detail.relationship.stage,
            "stage_source": detail.relationship.stage_source,
            "birthday_type": detail.relationship.birthday_type,
            "birthday_solar": (
                detail.relationship.birthday_solar.isoformat()
                if detail.relationship.birthday_solar
                else None
            ),
            "birthday_lunar": detail.relationship.birthday_lunar,
            "gift_budget_min": (
                str(detail.relationship.gift_budget_min)
                if detail.relationship.gift_budget_min is not None
                else None
            ),
            "gift_budget_max": (
                str(detail.relationship.gift_budget_max)
                if detail.relationship.gift_budget_max is not None
                else None
            ),
            "taboo": detail.relationship.taboo,
            "temp_score": detail.relationship.temp_score,
            "temp_trend": detail.relationship.temp_trend,
            "last_interaction_at": (
                detail.relationship.last_interaction_at.isoformat()
                if detail.relationship.last_interaction_at
                else None
            ),
            "total_in": str(detail.relationship.total_in),
            "total_out": str(detail.relationship.total_out),
        },
        "facts": [
            {
                "id": fact.id,
                "content": fact.content,
                "category": fact.category,
                "layer": fact.layer,
                "weight": fact.weight,
                "confidence": fact.confidence,
                "evidence": fact.evidence,
                "captured_by": fact.captured_by,
                "captured_at": fact.captured_at.isoformat() if fact.captured_at else None,
                "created_at": fact.created_at.isoformat(),
            }
            for fact in facts
        ],
        "tags": [{"key": tag.key, "value": tag.value} for tag in tags],
        "person_tags": [
            {"category": pt.category, "label": pt.label} for pt in person_tags
        ],
        "inferred_preferences": [
            {
                "kind": ip.kind,
                "product_id": ip.product_id,
                "label": ip.label,
                "price_label": ip.price_label,
                "reason": ip.reason,
                "evidence_fact_ids": ip.evidence_fact_ids,
                "confidence": ip.confidence,
            }
            for ip in inferred_prefs
        ],
        "ledger": [
            {
                "direction": ledger.direction,
                "kind": ledger.kind,
                "amount": str(ledger.amount),
                "occurred_at": ledger.occurred_at.isoformat(),
                "note": ledger.note,
            }
            for ledger in ledgers
        ],
        "events": [
            {
                "type": event.type,
                "title": event.title,
                "occurs_on": event.occurs_on.isoformat(),
                "rrule": event.rrule,
                "lunar": event.lunar,
            }
            for event in events
        ],
    }
