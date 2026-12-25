"""待办：把"要做的事"记下来，勾掉。

对应文档：specs/10-todos.md、`docs/06` §5.12

五条规则：
  ① 待办可以不挂人（"回复昨天的私信"不属于任何人）
  ② 删人不删任务——todos.person_id 是唯一用 SET NULL 的外键
  ③ 待办不设确认队列：错了删掉就行（宪法原则三的例外）
  ④ 模板不硬编码（v3.8）：默认 3 条只在"这个用户一条模板都没有"时播种，
     之后可改/可停用，**停用不删除**（docs/50 B2）
  ⑤ 提醒策略落计划表（v3.8）：`todo_reminders` 的
     `UNIQUE (user_id, todo_id, remind_on)` 保证同一天只推一次（docs/50 E2/E3）
"""

import calendar
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import BUSINESS_TZ, local_today
from app.core.errors import AppError, ErrorCode
from app.models.person import Person
from app.models.todo import Todo
from app.models.todo_reminder import TodoReminder
from app.models.todo_template import TodoTemplate
from app.services import notify, recurrence

STATUSES = {"open", "done", "dropped"}
REMIND_POLICIES = {"none", "once", "daily", "weekly", "custom"}
UPDATE_SCOPES = {"single", "all"}
_DUE_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
# 偏移上限：一次待办最多 5 个提醒点、最多提前 60 天。防手滑建出几百条计划。
MAX_OFFSETS = 5
MAX_OFFSET_DAYS = 60
# 每日策略最多铺多少天（含当天）
MAX_DAILY_SPAN = 60

# 默认每日模板：只在用户一条模板都没有时播种（通用私域商英语境，用户可自由编辑或导入场景包）
DEFAULT_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("复盘今日跟进", "看一遍今天的重点对话、成交与待办"),
    ("回复未读消息", "把还没回的客户私信清一遍，别过夜"),
    ("随手记录客户动态", "客户的新近况、喜好或禁忌，顺手投喂"),
)


def normalize_remind(policy: str | None, offsets: list[int] | None) -> tuple[str, list[int]]:
    """校验并归一化提醒策略。写错值当场 400，不静默存进去。

    `roles` 那种"写错不报错、库里没 CHECK"的坑在这里不重演：
    策略有 CHECK，偏移也在服务层卡死范围。
    """
    resolved = policy or "once"
    if resolved not in REMIND_POLICIES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "提醒策略不合法", status_code=400)

    if resolved == "none":
        return resolved, []

    values = [int(item) for item in (offsets or [0])]
    if not values:
        values = [0]
    if len(values) > MAX_OFFSETS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, f"最多 {MAX_OFFSETS} 个提醒点", status_code=400
        )
    for value in values:
        if value < 0 or value > MAX_OFFSET_DAYS:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"提前天数只能是 0–{MAX_OFFSET_DAYS}",
                status_code=400,
            )
    # 去重保序：{3,3,0} 只留一条 3
    deduped = list(dict.fromkeys(values))
    # once/custom 尊重用户填的；daily/weekly 的偏移由系统算，这里只做占位
    return resolved, deduped


def _offsets_for(policy: str, offsets: list[int], due_date: date | None, today: date) -> list[int]:
    """把策略翻译成"提前几天"的列表。所有策略最终都归约成偏移。"""
    if due_date is None or policy == "none":
        return []
    if policy == "daily":
        span = (due_date - today).days
        if span < 0:
            span = 0
        span = min(span, MAX_DAILY_SPAN)
        return list(range(0, span + 1))
    if policy == "weekly":
        return [0, 7, 14, 21]
    return list(offsets)


def plan_reminders(
    *, policy: str, offsets: list[int], due_date: date | None, today: date
) -> list[tuple[date, int]]:
    """算出这条待办该在哪些天提醒。返回 [(提醒日, 提前天数)]，按日期升序。

    只保留今天及以后的：创建得晚，错过的"提前 3 天"不该补发（补发只会更晚）。
    """
    days = _offsets_for(policy, offsets, due_date, today)
    if not days or due_date is None:
        return []
    # 已经逾期的待办：所有偏移都落在过去，仍要今天再提一次——否则逾期任务
    # 从"提醒计划"里彻底消失，只能靠用户自己翻列表（与 reminder 的 pending 同思路）
    if due_date < today:
        return [(today, 0)]
    pairs: dict[date, int] = {}
    for offset in sorted(set(days)):
        remind_on = due_date - timedelta(days=offset)
        if remind_on < today:
            continue
        pairs.setdefault(remind_on, offset)
    return sorted(pairs.items())


async def list_todos(
    session: AsyncSession,
    *,
    status: str | None = "open",
    due_before: date | None = None,
    person_id: int | None = None,
) -> list[Todo]:
    """查待办。空结果返回空列表（200），不是 404。"""
    stmt = select(Todo).where(Todo.deleted_at.is_(None))
    if status and status != "all":
        stmt = stmt.where(Todo.status == status)
    if due_before is not None:
        stmt = stmt.where(Todo.due_date.is_not(None), Todo.due_date <= due_before)
    if person_id is not None:
        stmt = stmt.where(Todo.person_id == person_id)

    # 没有截止日的排最后
    stmt = stmt.order_by(Todo.due_date.asc().nulls_last(), Todo.created_at.desc())
    return list((await session.execute(stmt)).scalars().all())


def validate_due_time(due_time: str | None) -> str | None:
    """校验当日时间 `"HH:MM"`（00:00–23:59）。"""
    if due_time is None:
        return None
    if not isinstance(due_time, str) or _DUE_TIME_RE.match(due_time) is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "时间格式应为 HH:MM（00:00–23:59）",
            status_code=400,
        )
    return due_time


async def create_todo(
    session: AsyncSession,
    user_id: int,
    *,
    title: str,
    detail: str | None = None,
    due_date: date | None = None,
    person_id: int | None = None,
    source: str = "manual",
    source_id: int | None = None,
    ai_reason: str | None = None,
    remind_policy: str | None = None,
    remind_offsets: list[int] | None = None,
    rrule: str | None = None,
    lunar: bool = False,
    recur_end_on: date | None = None,
    due_time: str | None = None,
    parent_todo_id: int | None = None,
) -> Todo:
    """新增一条待办。顺带校验重复规则/时间并把提醒计划铺好。"""
    if source not in {"template", "ai", "reminder", "manual"}:
        raise AppError(ErrorCode.VALIDATION_ERROR, "待办来源不合法", status_code=400)
    if person_id is not None:
        target_person = await session.get(Person, person_id)
        if target_person is None or target_person.deleted_at is not None:
            raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    normalized_rrule = recurrence.validate_rrule(rrule) if rrule is not None else None
    normalized_due_time = validate_due_time(due_time)
    if normalized_rrule is None:
        normalized_lunar = False
        normalized_recur_end_on = None
    else:
        parsed_rule = recurrence.parse_rrule(normalized_rrule)
        normalized_lunar = bool(lunar) if parsed_rule.freq == "YEARLY" else False
        normalized_recur_end_on = recur_end_on

    policy, offsets = normalize_remind(remind_policy, remind_offsets)
    # 模板类待办默认不提醒：它每天都生成，再推一次纯属打扰
    if source == "template":
        policy, offsets = "none", []

    todo = Todo(
        user_id=user_id,
        person_id=person_id,
        title=title.strip(),
        detail=detail,
        source=source,
        source_id=source_id,
        ai_reason=ai_reason,
        due_date=due_date,
        due_time=normalized_due_time,
        status="open",
        remind_policy=policy,
        remind_offsets=offsets,
        rrule=normalized_rrule,
        lunar=normalized_lunar,
        recur_end_on=normalized_recur_end_on,
        parent_todo_id=parent_todo_id,
    )
    session.add(todo)
    await session.flush()
    await _replace_plans(session, todo, policy, offsets)
    await session.commit()
    return todo


_SERIES_PROPAGATE_FIELDS = (
    "title",
    "detail",
    "rrule",
    "lunar",
    "recur_end_on",
    "due_time",
    "person_id",
    "remind_policy",
    "remind_offsets",
)


def _shift_rrule_for_due_move(rrule_str: str, old_due: date, new_due: date) -> str:
    """scope='all' 改期且未显式传 rrule 时，将单值 BYDAY / BYMONTHDAY 同步调整到新日期。"""
    parsed = recurrence.parse_rrule(rrule_str)
    if parsed.freq == "WEEKLY" and len(parsed.byday) == 1:
        old_wd = recurrence.WEEKDAY_ORDER[old_due.weekday()]
        if parsed.byday[0] == old_wd:
            new_wd = recurrence.WEEKDAY_ORDER[new_due.weekday()]
            return recurrence.ParsedRrule(
                freq=parsed.freq,
                interval=parsed.interval,
                byday=(new_wd,),
                bymonthday=parsed.bymonthday,
                count=parsed.count,
                until=parsed.until,
            ).canonical()
    if parsed.freq == "MONTHLY" and len(parsed.bymonthday) == 1:
        old_last = calendar.monthrange(old_due.year, old_due.month)[1]
        cur_md = parsed.bymonthday[0]
        if cur_md == old_due.day or (old_due.day == old_last and cur_md >= old_due.day):
            return recurrence.ParsedRrule(
                freq=parsed.freq,
                interval=parsed.interval,
                byday=parsed.byday,
                bymonthday=(new_due.day,),
                count=parsed.count,
                until=parsed.until,
            ).canonical()
    return rrule_str


async def _propagate_series_changes(
    session: AsyncSession,
    todo: Todo,
    changes: dict[str, Any],
    old_due_date: date | None,
) -> None:
    """scope='all' 时同步同系列所有未完成（status='open'）兄弟实例，绝不篡改历史已完成记录。"""
    series_root_id = todo.parent_todo_id or todo.id
    if series_root_id is None:
        return

    siblings = list(
        (
            await session.execute(
                select(Todo).where(
                    (Todo.id == series_root_id) | (Todo.parent_todo_id == series_root_id),
                    Todo.id != todo.id,
                    Todo.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if not siblings:
        return

    due_delta: timedelta | None = None
    if (
        "due_date" in changes
        and old_due_date is not None
        and todo.due_date is not None
        and todo.due_date != old_due_date
    ):
        due_delta = todo.due_date - old_due_date

    fields_to_sync = [k for k in _SERIES_PROPAGATE_FIELDS if k in changes]
    remind_changed = "remind_policy" in changes or "remind_offsets" in changes

    for other in siblings:
        if other.status != "open":
            continue
        for field_name in fields_to_sync:
            val = getattr(todo, field_name)
            setattr(other, field_name, list(val) if isinstance(val, list) else val)
        shifted = False
        if due_delta is not None and other.due_date is not None:
            other.due_date = other.due_date + due_delta
            shifted = True
        if shifted or remind_changed:
            await _replace_plans(session, other, other.remind_policy, other.remind_offsets)
        session.add(other)


async def _spawn_next_recurring(session: AsyncSession, todo: Todo) -> Todo | None:
    """完成重复待办时幂等派生下一期，保留历史记录并遵守 COUNT / UNTIL / recur_end_on。"""
    if not todo.rrule or todo.id is None or todo.source == "template":
        return None

    series_root_id = todo.parent_todo_id or todo.id
    anchor_due = todo.due_date or local_today()

    series_rows = list(
        (
            await session.execute(
                select(Todo).where(
                    (Todo.id == series_root_id) | (Todo.parent_todo_id == series_root_id),
                    Todo.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    series_root = next((row for row in series_rows if row.id == series_root_id), None)
    root_anchor = (
        series_root.due_date
        if series_root is not None and series_root.due_date is not None
        else anchor_due
    )

    # 先按单步算出理论下一日期，若同系列已存在该日期实例（例如 done->open->done）则幂等跳过
    raw_next = recurrence.next_occurrence(
        todo.rrule,
        anchor_due,
        lunar=todo.lunar,
        recur_end_on=todo.recur_end_on,
        occurrence_count=1,
        anchor_date=root_anchor,
    )
    if raw_next is None:
        return None

    if any(row.id != todo.id and row.due_date == raw_next for row in series_rows):
        return None

    next_due = recurrence.next_occurrence(
        todo.rrule,
        anchor_due,
        lunar=todo.lunar,
        recur_end_on=todo.recur_end_on,
        occurrence_count=len(series_rows),
        anchor_date=root_anchor,
    )
    if next_due is None:
        return None

    next_todo = Todo(
        user_id=todo.user_id,
        person_id=todo.person_id,
        title=todo.title,
        detail=todo.detail,
        source=todo.source,
        source_id=None,
        ai_reason=todo.ai_reason,
        due_date=next_due,
        due_time=todo.due_time,
        status="open",
        remind_policy=todo.remind_policy,
        remind_offsets=list(todo.remind_offsets or []),
        rrule=todo.rrule,
        lunar=todo.lunar,
        recur_end_on=todo.recur_end_on,
        parent_todo_id=series_root_id,
    )
    session.add(next_todo)
    await session.flush()
    await _replace_plans(session, next_todo, next_todo.remind_policy, next_todo.remind_offsets)
    return next_todo


async def update_todo_with_next(
    session: AsyncSession,
    todo_id: int,
    changes: dict[str, Any],
    *,
    scope: str = "single",
) -> tuple[Todo, Todo | None]:
    """改内容或勾选（支持 scope='single'|'all'），完成重复待办时幂等派生下一期。"""
    if scope not in UPDATE_SCOPES:
        raise AppError(ErrorCode.VALIDATION_ERROR, "修改范围只能是 single 或 all", status_code=400)

    # 先按不可变的 series_root_id 串行化事务级 advisory lock，再 FOR UPDATE 读最新行，
    # 彻底防止双击并发完成派生重复 next_todo，同时避免锁顺序反转死锁。
    row_meta = (
        await session.execute(
            select(Todo.id, Todo.parent_todo_id).where(
                Todo.id == todo_id, Todo.deleted_at.is_(None)
            )
        )
    ).first()
    if row_meta is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待办", status_code=404)

    series_root_id = row_meta[1] or row_meta[0]
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtext("todo_recur"), series_root_id))
    )

    todo = (
        await session.execute(
            select(Todo).where(Todo.id == todo_id, Todo.deleted_at.is_(None)).with_for_update()
        )
    ).scalar_one_or_none()
    if todo is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待办", status_code=404)

    was_done = todo.status == "done"
    old_due_date = todo.due_date

    allowed = {
        "title",
        "detail",
        "due_date",
        "due_time",
        "person_id",
        "status",
        "ai_reason",
        "remind_policy",
        "remind_offsets",
        "rrule",
        "lunar",
        "recur_end_on",
    }
    nullable = {"detail", "due_date", "due_time", "person_id", "ai_reason", "rrule", "recur_end_on"}

    replan = False
    for key, value in changes.items():
        if key not in allowed:
            continue
        if value is None and key not in nullable:
            continue
        if key == "status":
            if value not in STATUSES:
                raise AppError(ErrorCode.VALIDATION_ERROR, "状态不合法", status_code=400)
            todo.status = value
            todo.done_at = datetime.now(UTC) if value == "done" else None
            continue
        if key == "person_id" and value is not None:
            next_person = await session.get(Person, value)
            if next_person is None or next_person.deleted_at is not None:
                raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
        if key == "rrule":
            value = recurrence.validate_rrule(value) if value is not None else None
        if key == "due_time":
            value = validate_due_time(value)
        if key == "lunar":
            value = bool(value)
        if key in {"remind_policy", "remind_offsets", "due_date"}:
            replan = True
        setattr(todo, key, value)

    effective_changes = dict(changes)
    if (
        scope == "all"
        and "rrule" not in changes
        and "due_date" in changes
        and old_due_date is not None
        and todo.due_date is not None
        and todo.due_date != old_due_date
        and todo.rrule
    ):
        shifted_rrule = _shift_rrule_for_due_move(todo.rrule, old_due_date, todo.due_date)
        if shifted_rrule != todo.rrule:
            todo.rrule = shifted_rrule
            effective_changes["rrule"] = shifted_rrule

    # 清除 rrule 时同步清理悬挂的 lunar / recur_end_on；非 YEARLY 规则强制 lunar=False
    if todo.rrule is None:
        if todo.lunar:
            todo.lunar = False
            effective_changes["lunar"] = False
        if todo.recur_end_on is not None:
            todo.recur_end_on = None
            effective_changes["recur_end_on"] = None
        if "rrule" in changes:
            effective_changes.setdefault("lunar", False)
            effective_changes.setdefault("recur_end_on", None)
    elif recurrence.parse_rrule(todo.rrule).freq != "YEARLY":
        if todo.lunar:
            todo.lunar = False
            effective_changes["lunar"] = False
        if "rrule" in changes:
            effective_changes.setdefault("lunar", False)

    policy, offsets = normalize_remind(todo.remind_policy, todo.remind_offsets)
    todo.remind_policy = policy
    todo.remind_offsets = offsets

    if todo.status in {"done", "dropped"} and todo.id is not None:
        await _skip_pending(session, todo.id)
    elif replan:
        await _replace_plans(session, todo, policy, offsets)

    if scope == "all":
        await _propagate_series_changes(session, todo, effective_changes, old_due_date)

    next_todo: Todo | None = None
    if changes.get("status") == "done" and not was_done:
        next_todo = await _spawn_next_recurring(session, todo)

    session.add(todo)
    await session.commit()
    return todo, next_todo


async def update_todo(
    session: AsyncSession,
    todo_id: int,
    changes: dict[str, Any],
    *,
    scope: str = "single",
) -> Todo:
    """改内容或勾选（返回更新后的 Todo，兼容存量 service 调用）。"""
    todo, _next_todo = await update_todo_with_next(session, todo_id, changes, scope=scope)
    return todo


async def delete_todo(session: AsyncSession, todo_id: int) -> None:
    """删待办。计划表是 ON DELETE CASCADE，跟着一起走。"""
    todo = await session.get(Todo, todo_id)
    if todo is None or todo.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待办", status_code=404)
    await session.delete(todo)
    await session.commit()


# ── 提醒计划 ─────────────────────────────────────────────


async def _replace_plans(
    session: AsyncSession, todo: Todo, policy: str, offsets: list[int]
) -> None:
    """删掉未发出的计划，按当前策略重铺。已 sent/skipped 的日期跳过防撞唯一约束（B-05）。"""
    if todo.id is None:
        return
    await session.execute(
        delete(TodoReminder).where(
            TodoReminder.todo_id == todo.id, TodoReminder.status == "pending"
        )
    )
    existing_days = set(
        (
            await session.execute(
                select(TodoReminder.remind_on).where(TodoReminder.todo_id == todo.id)
            )
        )
        .scalars()
        .all()
    )
    today = local_today()
    for remind_on, offset in plan_reminders(
        policy=policy, offsets=offsets, due_date=todo.due_date, today=today
    ):
        if remind_on in existing_days:
            continue
        session.add(
            TodoReminder(
                user_id=todo.user_id,
                todo_id=todo.id,
                remind_on=remind_on,
                offset_days=offset,
                status="pending",
            )
        )


async def _skip_pending(session: AsyncSession, todo_id: int) -> None:
    """待办完成后，剩余未发的提醒置 skipped。"""
    rows = (
        (
            await session.execute(
                select(TodoReminder).where(
                    TodoReminder.todo_id == todo_id, TodoReminder.status == "pending"
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        row.status = "skipped"
        session.add(row)


async def list_reminders(session: AsyncSession, todo_id: int) -> list[TodoReminder]:
    """一条待办的提醒计划（按日期升序）。找不到待办返回 404。"""
    todo = await session.get(Todo, todo_id)
    if todo is None or todo.deleted_at is not None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条待办", status_code=404)
    return list(
        (
            await session.execute(
                select(TodoReminder)
                .where(TodoReminder.todo_id == todo_id)
                .order_by(TodoReminder.remind_on)
            )
        )
        .scalars()
        .all()
    )


async def send_due_reminders(session: AsyncSession, today: date | None = None) -> tuple[int, int]:
    """把今天（含逾期未发）该推的待办提醒推出去。返回 (sent, pending)。

    幂等靠计划表：同一条 `(todo, remind_on)` 只有一行，推成功置 `sent`，
    进程重启 / 重跑都不会再推一次。推失败**留 pending**——和 `reminders`
    一个口径：没推出去不等于不用提醒，明天还会再试。
    """
    reference = today or local_today()
    rows = (
        await session.execute(
            select(TodoReminder, Todo)
            .join(Todo, Todo.id == TodoReminder.todo_id)
            .where(
                TodoReminder.status == "pending",
                TodoReminder.remind_on <= reference,
                Todo.status == "open",
                Todo.deleted_at.is_(None),
            )
            .order_by(TodoReminder.remind_on)
        )
    ).all()

    sent = 0
    pending = 0
    for reminder, todo in rows:
        when = todo.due_date.isoformat() if todo.due_date else "未定"
        offset_text = "当天" if reminder.offset_days == 0 else f"还剩 {reminder.offset_days} 天"
        message = notify.Outgoing(
            title=f"待办提醒：{todo.title}",
            markdown=f"**{todo.title}**\n截止 {when}（{offset_text}）",
            text=f"{todo.title}\n截止 {when}（{offset_text}）",
        )
        channel = await notify.push(session, reminder.user_id, message)
        if channel:
            reminder.status = "sent"
            reminder.sent_at = datetime.now(UTC)
            session.add(reminder)
            sent += 1
        else:
            pending += 1
    if sent:
        await session.commit()
    return sent, pending


async def ensure_daily_template(session: AsyncSession, user_id: int, today: date) -> int:
    """今天的固定模板任务没生成过就补上。幂等——同一天多次打开今日页只有一份。

    幂等的判据是 (source='template', due_date=今天)，不是 created_at：
    后者带时区，跨时区跑会漏判。

    同时把**以前没做完的模板任务**置为 dropped：
    "今天复盘数据"这种事昨天没做就算了，不能今天还在今日页挂一条昨天的，
    否则几天不打开就堆出十条一模一样的，清单就没法看了。

    v3.8：模板来自 `todo_templates`（用户可改/可停用）；一条模板都没有时播种默认 3 条。
    """
    # 并发保护（评审 P2-4）：先查后插之间有窗口，两个请求同时进来会各插一遍。
    # 用事务级 advisory lock 把"这个人这一天"锁住，第二个请求会等第一个提交，
    # 再查就能看到已存在。
    #
    # 为什么不用唯一索引：模板一天本来就是 3 条，
    # (user_id, source, due_date) 会把 3 条压成 1 条；
    # 把 title 也加进唯一键，又会让"把待办改名成另一个模板标题"这句用户操作直接报错。
    # 锁的范围只有这一天，代价可以忽略。
    await session.execute(select(func.pg_advisory_xact_lock(user_id, today.toordinal())))

    stale = (
        (
            await session.execute(
                select(Todo).where(
                    Todo.source == "template",
                    Todo.status == "open",
                    Todo.deleted_at.is_(None),
                    Todo.due_date.is_not(None),
                    Todo.due_date < today,
                )
            )
        )
        .scalars()
        .all()
    )
    for todo in stale:
        todo.status = "dropped"
        session.add(todo)
    # D-18①：**这里不许 commit**。`pg_advisory_xact_lock` 是事务级的，
    # 中间 commit 会当场释放锁，随后的「查 + 插」完全裸奔，
    # 两个并发请求会各插一份今日模板。stale 与插入必须同一个事务，
    # 在函数末尾统一提交。

    existing = (
        (
            await session.execute(
                select(Todo).where(
                    Todo.source == "template",
                    Todo.due_date == today,
                    Todo.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        # 模板已存在：只有 stale 需要落库时才提交（此时已不再需要锁）
        if stale:
            await session.commit()
        return 0

    templates = await active_templates(session, user_id)
    created_count = 0
    for template in templates:
        if template.created_at is not None:
            created_at = template.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            created_day = created_at.astimezone(BUSINESS_TZ).date()
        else:
            created_day = today
        if today >= created_day:
            anchor = created_day
        else:
            days_back = (created_day - today).days
            weeks_back = (days_back + 6) // 7
            anchor = created_day - timedelta(days=weeks_back * 7)
        tpl_rrule = template.rrule or "FREQ=DAILY"
        if not recurrence.matches_date(tpl_rrule, today, anchor):
            continue
        session.add(
            Todo(
                user_id=user_id,
                person_id=template.person_id,
                title=template.title,
                detail=template.detail,
                source="template",
                source_id=None,
                due_date=today,
                status="open",
                rrule=tpl_rrule,
                # 模板每天都有，不单独推提醒
                remind_policy="none",
                remind_offsets=[],
            )
        )
        created_count += 1
    if created_count or stale:
        await session.commit()
    return created_count


async def active_templates(session: AsyncSession, user_id: int) -> list[TodoTemplate]:
    """这个用户启用的模板；一条模板都没有时播种默认 3 条（不提交，由调用方提交）。"""
    rows = list(
        (
            await session.execute(
                select(TodoTemplate)
                .where(TodoTemplate.is_active.is_(True))
                .order_by(TodoTemplate.position, TodoTemplate.id)
            )
        )
        .scalars()
        .all()
    )
    if rows:
        return rows

    total = (await session.execute(select(func.count()).select_from(TodoTemplate))).scalar_one()
    # 有行但全停用 → 用户主动关掉了，不再种回来
    if total:
        return []

    seeded: list[TodoTemplate] = []
    for index, (title, detail) in enumerate(DEFAULT_TEMPLATES):
        template = TodoTemplate(
            user_id=user_id, title=title, detail=detail, position=index, is_active=True
        )
        session.add(template)
        seeded.append(template)
    await session.flush()
    return seeded
