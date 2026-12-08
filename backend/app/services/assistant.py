"""助理接口用的读模型辅助。

2026-11-06 前这里还有 `resolve_user()`：把全局 `ASSISTANT_USERNAME` 映射到账号，
供静态 `ASSISTANT_TOKEN` 冒充 owner 的那条路径用。V2 评审（docs/40 H1）删掉了
全局 token 旁路，`assistant_session` 现在只认签名的用户级令牌、user_id 直接从
令牌里取，**不再需要查 users 表**，该函数与 `User` / `settings` 依赖一并移除。
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.models.event import Event


async def person_dates(
    session: AsyncSession, person_id: int, limit: int = 3
) -> list[dict[str, object]]:
    """这个人接下来的日子：生日 / 结款 / 自定义，按日期升序。

    为什么单独查 events 而不放进档案：档案是"这个人是谁"，日子是"什么时候要动"。
    模型回答"她生日是哪天"时必须能拿到日期，否则只能含糊说"没记着"——
    而用户明明在系统里记过。
    """
    today = local_today()
    rows = (
        (
            await session.execute(
                select(Event)
                .where(
                    Event.person_id == person_id,
                    Event.occurs_on >= today,
                    Event.status == "confirmed",
                )
                .order_by(Event.occurs_on)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "type": event.type,
            "title": event.title,
            "occurs_on": event.occurs_on.isoformat(),
            "in_days": (event.occurs_on - today).days,
        }
        for event in rows
    ]
