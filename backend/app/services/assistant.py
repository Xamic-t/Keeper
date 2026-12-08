"""助理接口用的读模型辅助。

2026-11-06 前这里还有 `resolve_user()`：把全局 `ASSISTANT_USERNAME` 映射到账号，
供静态 `ASSISTANT_TOKEN` 冒充 owner 的那条路径用。V2 评审（docs/40 H1）删掉了
全局 token 旁路，`assistant_session` 现在只认签名的用户级令牌、user_id 直接从
令牌里取，**不再需要查 users 表**，该函数与 `User` / `settings` 依赖一并移除。
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import local_today
from app.models.event import Event
from app.services import turn_budget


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


async def run_action_with_budget(
    session: AsyncSession, user_id: int, payload: dict[str, Any]
) -> Any:
    """执行一条写动作，**先扣一轮预算**（D-22②）。

    原来「扣预算 + 超额就返回 ok=false」这两件事写在 `api/assistant.py` 里，
    属于业务规则写在路由层。现在收进 service：路由只把结果映射成响应，
    不再自己判断「这一轮还能不能写」。
    """
    # 循环导入：conversation 依赖面很广，放在函数里 import
    from app.services import conversation as conversation_service

    allowed, reason = turn_budget.consume(user_id)
    if not allowed:
        return conversation_service.ActionResult(
            type=str(payload.get("type") or ""),
            ok=False,
            summary="这一轮动作已达上限",
            reason=reason,
        )
    return await conversation_service.run_single_action(session, user_id, payload)
