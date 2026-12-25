"""待办模板：每天固定要做的几条（v3.8，`docs/50` B2）。

对应文档：`docs/06` §5.12.1

两条规则（与表定义一一对应）：
  ① **停用不删除**：`deactivate()` 只把 `is_active` 置 false，行保留。
     真删会让"清空模板 → 下次打开今日页又被种回默认 3 条"，等于关不掉。
  ② **只在零行时播种**：表里一条都没有才插默认 3 条（见 `todo.active_templates`）。
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.person import Person
from app.models.todo_template import TodoTemplate
from app.services import recurrence
from app.services import todo as todo_service

MAX_TEMPLATES = 20


async def list_templates(session: AsyncSession, user_id: int) -> list[TodoTemplate]:
    """列出全部模板（含停用的），停用的排后面。零行时先播种。"""
    # 借 todo 的播种逻辑：设置页第一次打开也要看到默认 3 条
    await todo_service.active_templates(session, user_id)
    await session.commit()

    return list(
        (
            await session.execute(
                select(TodoTemplate).order_by(
                    TodoTemplate.is_active.desc(),
                    TodoTemplate.position,
                    TodoTemplate.id,
                )
            )
        )
        .scalars()
        .all()
    )


async def create_template(
    session: AsyncSession,
    user_id: int,
    *,
    title: str,
    detail: str | None = None,
    position: int | None = None,
    rrule: str = "FREQ=DAILY",
    person_id: int | None = None,
) -> TodoTemplate:
    """新增一条模板。上限 20 条——模板是"按周期固定做的几件事"，不是任务清单。"""
    total = (await session.execute(select(func.count()).select_from(TodoTemplate))).scalar_one()
    if total >= MAX_TEMPLATES:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, f"最多 {MAX_TEMPLATES} 条模板", status_code=400
        )

    normalized_rrule = recurrence.validate_rrule(rrule)
    if person_id is not None and await session.get(Person, person_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)

    if position is None:
        position = (
            await session.execute(select(func.coalesce(func.max(TodoTemplate.position), -1)))
        ).scalar_one() + 1

    template = TodoTemplate(
        user_id=user_id,
        title=title.strip(),
        detail=detail,
        position=max(0, int(position)),
        is_active=True,
        rrule=normalized_rrule,
        person_id=person_id,
    )
    session.add(template)
    await session.commit()
    return template


async def update_template(
    session: AsyncSession, template_id: int, changes: dict[str, object]
) -> TodoTemplate:
    """改标题/备注/顺序/启停/重复规则/关联联系人。`is_active=false` 与 DELETE 等价。"""
    template = await session.get(TodoTemplate, template_id)
    if template is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条模板", status_code=404)

    for key in ("title", "detail", "position", "is_active", "rrule", "person_id"):
        if key not in changes:
            continue
        value = changes[key]
        if key == "title":
            if not isinstance(value, str) or not value.strip():
                raise AppError(ErrorCode.VALIDATION_ERROR, "标题不能为空", status_code=400)
            template.title = value.strip()
        elif key == "position":
            if not isinstance(value, int) or value < 0:
                raise AppError(ErrorCode.VALIDATION_ERROR, "顺序不合法", status_code=400)
            template.position = value
        elif key == "is_active":
            template.is_active = bool(value)
        elif key == "rrule":
            if not isinstance(value, str):
                raise AppError(ErrorCode.VALIDATION_ERROR, "重复规则不能为空", status_code=400)
            template.rrule = recurrence.validate_rrule(value)
        elif key == "person_id":
            if value is None:
                template.person_id = None
            elif isinstance(value, int):
                if await session.get(Person, value) is None:
                    raise AppError(ErrorCode.NOT_FOUND, "找不到这个人", status_code=404)
                template.person_id = value
            else:
                raise AppError(ErrorCode.VALIDATION_ERROR, "联系人 ID 不合法", status_code=400)
        else:
            template.detail = value if isinstance(value, str) else None

    session.add(template)
    await session.commit()
    return template


async def deactivate_template(session: AsyncSession, template_id: int) -> None:
    """停用（不是真删）。已经生成出来的今日待办不受影响。"""
    template = await session.get(TodoTemplate, template_id)
    if template is None:
        raise AppError(ErrorCode.NOT_FOUND, "找不到这条模板", status_code=404)
    template.is_active = False
    session.add(template)
    await session.commit()
