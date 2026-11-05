"""上下文快照：按本轮点名的人动态加载事实（docs/37 F4）。

两条要钉住：
  · 点名王姐 → 王姐多给（5 条上限），没点名的李哥只留名字
  · 泛问没点名 → 不掏空上下文，保持每人 3 条
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fact import Fact
from app.models.person import Person
from app.services import conversation as conversation_service
from tests.conftest import Account, rls_session


async def _seed(session: AsyncSession, user_id: int, nickname: str, facts: list[str]) -> None:
    person = Person(user_id=user_id, nickname=nickname)
    session.add(person)
    await session.flush()
    for content in facts:
        session.add(
            Fact(
                user_id=user_id,
                person_id=int(person.id),
                content=content,
                category="preference",
                confidence=0.9,
                source_type="manual",
                status="confirmed",
            )
        )
    await session.commit()


async def test_snapshot_focuses_mentioned_person(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        await _seed(session, single_user.id, "王姐", [f"王姐事实{i}" for i in range(6)])
        await _seed(session, single_user.id, "李哥", [f"李哥事实{i}" for i in range(6)])
        snapshot = await conversation_service.build_snapshot(session, focus_text="王姐喜欢什么")

    people = {item["昵称"]: item for item in snapshot["人物"]}
    assert len(people["王姐"]["事实"]) == 5, "点名的人多给到 5 条上限"
    assert people["李哥"]["事实"] == [], "没点名的人只留名字"
    assert people["李哥"]["标签"] == []


async def test_snapshot_without_mention_keeps_everyone(single_user: Account) -> None:
    """泛问没点名 → 不掏空上下文，保持每人 3 条。"""
    async with rls_session(single_user.id) as session:
        await _seed(session, single_user.id, "王姐", [f"王姐事实{i}" for i in range(6)])
        await _seed(session, single_user.id, "李哥", [f"李哥事实{i}" for i in range(6)])
        snapshot = await conversation_service.build_snapshot(session, focus_text="大家最近怎么样")

    people = {item["昵称"]: item for item in snapshot["人物"]}
    assert len(people["王姐"]["事实"]) == 3
    assert len(people["李哥"]["事实"]) == 3
