"""今日页：一次请求拿全"今天该做什么"。

对应文档：specs/11-today.md

这是一个纯聚合板块：不产生数据，只把别处算好的拼起来。
两条规则：
  ① 一次请求拿全（手机上发 5 个请求拼页面太慢）
  ② 上限 20 条：今日页是要真的能勾完的待办清单，不是只给三条意思一下。
     真超过 20 条说明这一天该先删待办，不是继续往屏幕上堆
"""

import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.models.event import Event, Reminder
from app.models.fact import Fact
from app.models.ledger import Ledger
from app.models.notification import NotificationChannel
from app.models.person import Person
from app.models.todo import Todo
from app.services import todo as todo_service

logger = logging.getLogger(__name__)

TASK_LIMIT = 20
RECENT_LIMIT = 10  # docs/50 B4：默认 10 条，界面固定高度滚动 + 「查看全部」
TODO_WINDOW_DAYS = 3

# 提醒档位权重：T-0 最急
LEVEL_PRIORITY = {"d0": 0, "d3": 1, "d7": 2}


@dataclass(slots=True)
class TaskItem:
    """一条待办事项。提醒和待办合成同一个结构给前端。"""

    type: str  # reminder | todo
    title: str
    subtitle: str = ""
    person_id: int | None = None
    source_id: int | None = None
    due: date | None = None
    priority: int = 5
    amount: str | None = None
    # 提醒专用：内容备好了但没推出去（没配通道 / 通道失败）。
    # 界面要标出来，否则用户以为"没提醒就不用做"，实际生日就在明天。
    unsent: bool = False
    unsent_reason: str | None = None
    # v3.8：待办编辑抽屉要能直接带出备注与提醒策略，不额外打一次详情接口
    detail: str | None = None
    remind_policy: str | None = None
    remind_offsets: list[int] | None = None
    # v1.1.2：重复规则与当日时间直接随任务带出，供统一编辑面板使用
    rrule: str | None = None
    lunar: bool = False
    recur_end_on: date | None = None
    parent_todo_id: int | None = None
    due_time: str | None = None


@dataclass(slots=True)
class OnboardingStatus:
    """新付费账号（0 联系人）3 步开箱引导状态；老账号 show=False 自动隐身。"""

    show: bool = False
    confirmed_persons: int = 0
    confirmed_facts: int = 0
    has_channel: bool = False


@dataclass(slots=True)
class TodayView:
    date: date
    tasks: list[TaskItem] = field(default_factory=list)
    tasks_more: int = 0
    pending_count: int = 0
    pending_preview: dict[str, Any] | None = None
    recent: list[dict[str, Any]] = field(default_factory=list)
    onboarding: OnboardingStatus = field(default_factory=OnboardingStatus)
    degraded: bool = False


async def collect_tasks(session: AsyncSession, today: date) -> list[TaskItem]:
    """把提醒和待办合成统一的任务结构。"""
    tasks: list[TaskItem] = []

    reminder_rows = (
        await session.execute(
            select(Reminder, Event.title, Person.nickname)
            .join(Event, Event.id == Reminder.event_id)
            .outerjoin(Person, Person.id == Reminder.person_id)
            .where(
                # sent ∪ pending：只查 sent 会把"没配推送通道"的用户变成
                # 什么都看不到——提醒写了、内容生成了，却在今日页消失。
                Reminder.status.in_(("sent", "pending")),
                Reminder.remind_on >= today - timedelta(days=1),
                Reminder.remind_on <= today + timedelta(days=TODO_WINDOW_DAYS),
                # D-16：事件被驳回 / 还没确认 / 已软删除时，提醒不该继续出现在今日清单里
                Event.status == "confirmed",
                Event.deleted_at.is_(None),
                or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
            )
            .order_by(Reminder.remind_on)
        )
    ).all()

    for reminder, event_title, _nickname in reminder_rows:
        payload = reminder.payload or {}
        tasks.append(
            TaskItem(
                type="reminder",
                title=str(payload.get("headline") or event_title),
                subtitle=str(payload.get("suggestion") or event_title),
                person_id=reminder.person_id,
                source_id=reminder.id,
                due=reminder.remind_on,
                priority=LEVEL_PRIORITY.get(reminder.level, 4),
                unsent=reminder.status != "sent",
                unsent_reason=reminder.last_error if reminder.status != "sent" else None,
            )
        )

    todo_rows = (
        await session.execute(
            select(Todo, Person.nickname)
            .outerjoin(Person, Person.id == Todo.person_id)
            .where(
                Todo.status == "open",
                Todo.deleted_at.is_(None),
                or_(Todo.person_id.is_(None), Person.deleted_at.is_(None)),
                (Todo.due_date.is_(None))
                | (Todo.due_date <= today + timedelta(days=TODO_WINDOW_DAYS)),
            )
            .order_by(Todo.due_date.asc().nulls_last(), Todo.created_at.desc())
        )
    ).all()

    for todo, nickname in todo_rows:
        tasks.append(
            TaskItem(
                type="todo",
                title=todo.title,
                subtitle=nickname or (todo.detail or ""),
                person_id=todo.person_id,
                source_id=todo.id,
                due=todo.due_date,
                # 无截止日的排最后
                priority=6 if todo.due_date is None else 5,
                detail=todo.detail,
                remind_policy=todo.remind_policy,
                remind_offsets=list(todo.remind_offsets or []),
                rrule=todo.rrule,
                lunar=bool(todo.lunar),
                recur_end_on=todo.recur_end_on,
                parent_todo_id=todo.parent_todo_id,
                due_time=todo.due_time,
            )
        )

    return tasks


def rank_tasks(tasks: list[TaskItem], limit: int = TASK_LIMIT) -> tuple[list[TaskItem], int]:
    """排序并截断。提醒 > 待办；同档有金额的优先；稳定排序。"""
    ordered = sorted(
        tasks,
        key=lambda item: (item.priority, 0 if item.amount else 1, item.due or date.max),
    )
    return ordered[:limit], max(len(ordered) - limit, 0)


async def _pending_block(session: AsyncSession) -> tuple[int, dict[str, Any] | None]:
    """待确认数量（单次 SQL 合并统计 Fact + Event + Ledger + Person 四类）+ 第一条预览。"""
    fact_count, event_count, ledger_count, person_count = (
        await session.execute(
            select(
                select(func.count())
                .select_from(Fact)
                .join(Person, Person.id == Fact.person_id)
                .where(
                    Fact.status == "pending",
                    Fact.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(Event)
                .outerjoin(Person, Person.id == Event.person_id)
                .where(
                    Event.status == "pending",
                    Event.deleted_at.is_(None),
                    or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(Ledger)
                .join(Person, Person.id == Ledger.person_id)
                .where(
                    Ledger.status == "pending",
                    Ledger.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(Person)
                .where(Person.status == "pending", Person.deleted_at.is_(None))
                .scalar_subquery(),
            )
        )
    ).one()

    count = int(fact_count + event_count + ledger_count + person_count)
    if count == 0:
        return 0, None

    if fact_count > 0:
        preview = (
            await session.execute(
                select(Fact, Person.nickname)
                .join(Person, Person.id == Fact.person_id)
                .where(
                    Fact.status == "pending",
                    Fact.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .order_by(Fact.created_at.desc())
                .limit(1)
            )
        ).first()
        if preview is not None:
            fact, nickname = preview
            return count, {"fact_id": fact.id, "nickname": nickname, "content": fact.content}

    if person_count > 0:
        pending_person = (
            await session.execute(
                select(Person)
                .where(Person.status == "pending", Person.deleted_at.is_(None))
                .order_by(Person.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if pending_person is not None:
            return count, {
                "fact_id": 0,
                "nickname": pending_person.nickname,
                "content": f"新联系人：{pending_person.nickname}",
            }

    if event_count > 0:
        ev_row = (
            await session.execute(
                select(Event, Person.nickname)
                .outerjoin(Person, Person.id == Event.person_id)
                .where(
                    Event.status == "pending",
                    Event.deleted_at.is_(None),
                    or_(Event.person_id.is_(None), Person.deleted_at.is_(None)),
                )
                .order_by(Event.created_at.desc())
                .limit(1)
            )
        ).first()
        if ev_row is not None:
            ev, nickname = ev_row
            return count, {
                "fact_id": 0,
                "nickname": nickname or "日历事件",
                "content": f"{ev.title}（{ev.occurs_on.isoformat()}）",
            }

    if ledger_count > 0:
        ld_row = (
            await session.execute(
                select(Ledger, Person.nickname)
                .join(Person, Person.id == Ledger.person_id)
                .where(
                    Ledger.status == "pending",
                    Ledger.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .order_by(Ledger.created_at.desc())
                .limit(1)
            )
        ).first()
        if ld_row is not None:
            ld, nickname = ld_row
            direction = "他给我" if ld.direction == "in" else "我给他"
            return count, {
                "fact_id": 0,
                "nickname": nickname,
                "content": f"{direction} {ld.kind} {ld.amount} 元",
            }

    return count, None


async def _recent_block(session: AsyncSession) -> list[dict[str, Any]]:
    """最近 10 条动态：分别取最新确认事实与最新确认往来合并按时间倒序（B-06 防饿死往来）。"""
    facts = (
        await session.execute(
            select(Fact, Person.nickname)
            .join(Person, Person.id == Fact.person_id)
            .where(
                Fact.status == "confirmed",
                Fact.deleted_at.is_(None),
                Person.deleted_at.is_(None),
            )
            .order_by(Fact.created_at.desc())
            .limit(RECENT_LIMIT)
        )
    ).all()

    ledgers = (
        await session.execute(
            select(Ledger, Person.nickname)
            .join(Person, Person.id == Ledger.person_id)
            .where(
                Ledger.status == "confirmed",
                Ledger.deleted_at.is_(None),
                Person.deleted_at.is_(None),
            )
            .order_by(Ledger.created_at.desc())
            .limit(RECENT_LIMIT)
        )
    ).all()

    items = [
        {
            "kind": "fact",
            "person_id": fact.person_id,
            "nickname": nickname,
            "content": fact.content,
            "at": fact.created_at,
        }
        for fact, nickname in facts
    ]
    items.extend(
        {
            "kind": "ledger",
            "person_id": ledger.person_id,
            "nickname": nickname,
            "content": f"{'收' if ledger.direction == 'in' else '付'} {ledger.amount} 元",
            "at": ledger.created_at,
        }
        for ledger, nickname in ledgers
    )

    items.sort(key=lambda entry: entry["at"], reverse=True)
    return items[:RECENT_LIMIT]


async def _onboarding_block(session: AsyncSession) -> OnboardingStatus:
    """一次查询拿到新账号开箱引导状态（已确认人数 / 已确认事实数 / 活跃推送通道数）。"""
    persons_cnt, facts_cnt, channels_cnt = (
        await session.execute(
            select(
                select(func.count())
                .select_from(Person)
                .where(Person.status == "confirmed", Person.deleted_at.is_(None))
                .scalar_subquery(),
                select(func.count())
                .select_from(Fact)
                .join(Person, Person.id == Fact.person_id)
                .where(
                    Fact.status == "confirmed",
                    Fact.deleted_at.is_(None),
                    Person.deleted_at.is_(None),
                )
                .scalar_subquery(),
                select(func.count())
                .select_from(NotificationChannel)
                .where(NotificationChannel.is_active.is_(True))
                .scalar_subquery(),
            )
        )
    ).one()
    p_cnt = int(persons_cnt or 0)
    f_cnt = int(facts_cnt or 0)
    c_cnt = int(channels_cnt or 0)
    return OnboardingStatus(
        show=p_cnt == 0,
        confirmed_persons=p_cnt,
        confirmed_facts=f_cnt,
        has_channel=c_cnt > 0,
    )


async def get_today(session: AsyncSession, user_id: int, today: date | None = None) -> TodayView:
    """组装今日页。任何一块失败都不让整页崩，只标 degraded。"""
    reference = today or local_today()
    view = TodayView(date=reference)

    try:
        await todo_service.ensure_daily_template(session, user_id, reference)
    except Exception as exc:  # noqa: BLE001 — 模板任务失败不该挡住整页
        logger.warning("daily template failed kind=%s", type(exc).__name__)
        # 事务可能已经 aborted：不回滚的话后面几块会在坏事务上再炸一次，
        # 用户看到的是「整页 degraded + 零任务」（2026-12-07，R2-04）。
        await session.rollback()
        view.degraded = True

    try:
        tasks = await collect_tasks(session, reference)
        view.tasks, view.tasks_more = rank_tasks(tasks)
    except Exception as exc:  # noqa: BLE001
        logger.warning("collect tasks failed kind=%s", type(exc).__name__)
        # 事务可能已经 aborted：不回滚的话后面几块会在坏事务上再炸一次，
        # 用户看到的是「整页 degraded + 零任务」（2026-12-07，R2-04）。
        await session.rollback()
        view.degraded = True

    try:
        view.pending_count, view.pending_preview = await _pending_block(session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("pending block failed kind=%s", type(exc).__name__)
        # 事务可能已经 aborted：不回滚的话后面几块会在坏事务上再炸一次，
        # 用户看到的是「整页 degraded + 零任务」（2026-12-07，R2-04）。
        await session.rollback()
        view.degraded = True

    try:
        view.recent = await _recent_block(session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("recent block failed kind=%s", type(exc).__name__)
        # 事务可能已经 aborted：不回滚的话后面几块会在坏事务上再炸一次，
        # 用户看到的是「整页 degraded + 零任务」（2026-12-07，R2-04）。
        await session.rollback()
        view.degraded = True

    try:
        view.onboarding = await _onboarding_block(session)
    except Exception as exc:  # noqa: BLE001
        logger.warning("onboarding block failed kind=%s", type(exc).__name__)
        await session.rollback()

    return view
