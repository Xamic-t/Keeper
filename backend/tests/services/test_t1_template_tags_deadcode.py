"""T1 回归：D-18① 模板事务边界 + D-32 A 标签重算 + D-2 死代码清理。

- D-18①：`ensure_daily_template` 中间**不许 commit**（`pg_advisory_xact_lock` 是事务级的，
  中间提交会当场释放锁，两个并发请求各插一份今日模板）。
- D-32 A：改归属之后必须重算两个人的标签，原主人那边不能留过期标签。
"""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.clock import local_today
from app.models.fact import Fact, Tag
from app.models.todo import Todo
from app.services import confirm as confirm_service
from app.services import profile as profile_service
from app.services import todo as todo_service
from app.services.person import create_person
from tests.conftest import Account, rls_session


async def _person(user: Account, nickname: str) -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["ge_jie"])
    assert summary.person.id is not None
    return summary.person.id


async def _pending_fact(user: Account, person_id: int, content: str, category: str) -> int:
    async with rls_session(user.id) as session:
        fact = Fact(
            user_id=user.id,
            person_id=person_id,
            content=content,
            category=category,
            confidence=0.9,
            source_type="manual",
            status="pending",
        )
        session.add(fact)
        await session.commit()
        assert fact.id is not None
        return fact.id


# ── D-18① ───────────────────────────────────────────────────────────


async def test_concurrent_template_creation_inserts_once(single_user: Account) -> None:
    """两个并发请求同一天进来，只能生成一份模板。

    锁是事务级的：原来 stale 分支里那次 commit 会当场释放锁，
    随后的「查 + 插」裸奔，两个请求各插一份。
    """
    today = local_today()

    async def _run() -> int:
        async with rls_session(single_user.id) as session:
            return await todo_service.ensure_daily_template(session, single_user.id, today)

    await asyncio.gather(_run(), _run(), _run())

    async with rls_session(single_user.id) as session:
        rows = list(
            (
                await session.execute(
                    select(Todo).where(
                        Todo.user_id == single_user.id,
                        Todo.source == "template",
                        Todo.due_date == today,
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == len(todo_service.DEFAULT_TEMPLATES), (
        f"同一天的模板任务应该只有 {len(todo_service.DEFAULT_TEMPLATES)} 条，实际 {len(rows)} 条"
    )


async def test_stale_template_is_dropped_without_breaking_today(single_user: Account) -> None:
    """昨天的模板没做完 → 今天打开时被置 dropped，同时今天的模板照常生成。"""
    today = local_today()
    yesterday = today - timedelta(days=1)

    async with rls_session(single_user.id) as session:
        session.add(
            Todo(
                user_id=single_user.id,
                title="昨天复盘数据",
                source="template",
                due_date=yesterday,
                status="open",
            )
        )
        await session.commit()

    async with rls_session(single_user.id) as session:
        created = await todo_service.ensure_daily_template(session, single_user.id, today)
    assert created == len(todo_service.DEFAULT_TEMPLATES)

    async with rls_session(single_user.id) as session:
        stale = (
            await session.execute(
                select(Todo).where(Todo.user_id == single_user.id, Todo.due_date == yesterday)
            )
        ).scalar_one()
    assert stale.status == "dropped"


# ── D-32 A ──────────────────────────────────────────────────────────


async def test_reassign_rebuilds_tags_on_both_sides(single_user: Account) -> None:
    """改归属后：新人拿到标签，原主人那边**不许**留着过期标签。"""
    old_person = await _person(single_user, "王姐")
    new_person = await _person(single_user, "李哥")
    fact_id = await _pending_fact(single_user, old_person, "喜欢白茶", "preference")

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_fact(session, fact_id, single_user.id)

    async with rls_session(single_user.id) as session:
        await confirm_service.reassign_fact(
            session, fact_id, single_user.id, person_id=new_person
        )

    async with rls_session(single_user.id) as session:
        old_tags = list(
            (await session.execute(select(Tag).where(Tag.person_id == old_person)))
            .scalars()
            .all()
        )
        new_tags = list(
            (await session.execute(select(Tag).where(Tag.person_id == new_person)))
            .scalars()
            .all()
        )

    assert old_tags == [], "原主人那边不该留着已经不属于他的标签"
    assert len(new_tags) == 1, "新人应该拿到派生标签"


async def test_rebuild_tags_removes_tags_of_rejected_facts(single_user: Account) -> None:
    """事实后来变成 rejected（改库模拟），rebuild 要把它的派生标签清掉。"""
    person_id = await _person(single_user, "王姐")
    fact_id = await _pending_fact(single_user, person_id, "喜欢白茶", "preference")

    async with rls_session(single_user.id) as session:
        await confirm_service.confirm_fact(session, fact_id, single_user.id)
    async with rls_session(single_user.id) as session:
        fact = await session.get(Fact, fact_id)
        assert fact is not None
        fact.status = "rejected"
        session.add(fact)
        await session.commit()

    async with rls_session(single_user.id) as session:
        await profile_service.rebuild_tags(session, person_id=person_id, user_id=single_user.id)

    async with rls_session(single_user.id) as session:
        tags = list(
            (await session.execute(select(Tag).where(Tag.person_id == person_id))).scalars().all()
        )
    assert tags == [], "事实被驳回后，它派生的标签也要跟着清掉"


# ── D-2：死代码真的删掉了 ────────────────────────────────────────────


def test_dead_code_is_gone() -> None:
    from app.services import profile as p
    from app.services import reminder as r

    assert not hasattr(p, "WeightUpdate")
    assert not hasattr(p, "weight_hint")
    assert not hasattr(p, "summarize_facts_for_reminder")
    # v1.2.2：提醒模板升级为 v5_reminder.md（保留 v2/v3/v4 回滚）
    assert (r.PROMPTS_DIR / "v3_reminder.md").exists()
    assert (r.PROMPTS_DIR / "v4_reminder.md").exists()
    assert (r.PROMPTS_DIR / "v5_reminder.md").exists()
    assert r.PROMPT_VERSION == "v5"


def test_storage_delete_file_is_still_used() -> None:
    """决策清单里把 `storage.delete_file` 列为死代码是**过期的**：
    它在 ingest / extract / 测试里都有调用，所以不删。"""
    from app.services import storage

    assert callable(storage.delete_file)


def test_rebuild_tags_is_kept() -> None:
    from app.services import profile as p

    assert callable(p.rebuild_tags)


@pytest.mark.parametrize("name", ["today"])
def test_festival_today_symbol_absent(name: str) -> None:
    """`festival.today` 在当前代码里已经不存在（清单过期），确认一次免得以后误删。"""
    from app.services import festival

    assert not hasattr(festival, name)
