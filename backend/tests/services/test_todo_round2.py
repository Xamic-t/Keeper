"""第 2 轮回归：待办模板表化（`docs/50` B2）+ 提醒策略（E2/E3）。

钉住四件事：
  ① 模板**只在零行时播种**，停用之后不会又冒出默认 3 条（否则「关不掉」）；
  ② 提醒计划把五种策略都归约成"提前几天"，且**不补发已经过去的提醒日**；
  ③ 待办完成 → 剩余 pending 计划置 skipped；改截止日 → 重新铺；
  ④ 推送幂等：同一条计划推过一次就不会再推（重跑调度器不重复发）。
"""

from datetime import timedelta

import pytest

from app.core.clock import local_today
from app.services import todo as todo_service
from app.services import todo_template as template_service
from tests.conftest import Account, rls_session

# ── 纯函数：策略 → 提醒日 ───────────────────────────────────


def test_once_with_two_offsets() -> None:
    today = local_today()
    due = today + timedelta(days=5)
    plans = todo_service.plan_reminders(
        policy="once", offsets=[3, 0], due_date=due, today=today
    )
    assert plans == [(today + timedelta(days=2), 3), (due, 0)]


def test_past_reminder_days_are_not_backfilled() -> None:
    """创建得晚，错过的"提前 3 天"不补发——补发只会更晚，还多推一条。"""
    today = local_today()
    due = today + timedelta(days=1)
    plans = todo_service.plan_reminders(
        policy="once", offsets=[3, 0], due_date=due, today=today
    )
    assert plans == [(due, 0)]


def test_daily_covers_every_day_until_due() -> None:
    today = local_today()
    due = today + timedelta(days=3)
    plans = todo_service.plan_reminders(
        policy="daily", offsets=[], due_date=due, today=today
    )
    assert [offset for _day, offset in plans] == [3, 2, 1, 0]


def test_daily_on_overdue_todo_still_reminds_today() -> None:
    today = local_today()
    due = today - timedelta(days=2)
    plans = todo_service.plan_reminders(
        policy="daily", offsets=[], due_date=due, today=today
    )
    assert plans == [(today, 0)]


def test_weekly_is_at_most_four_points() -> None:
    today = local_today()
    due = today + timedelta(days=40)
    plans = todo_service.plan_reminders(
        policy="weekly", offsets=[], due_date=due, today=today
    )
    assert len(plans) == 4
    assert [offset for _day, offset in plans] == [21, 14, 7, 0]


def test_none_and_no_due_date_produce_nothing() -> None:
    today = local_today()
    assert todo_service.plan_reminders(
        policy="none", offsets=[3], due_date=today, today=today
    ) == []
    assert todo_service.plan_reminders(
        policy="once", offsets=[3], due_date=None, today=today
    ) == []


def test_offsets_are_deduplicated() -> None:
    today = local_today()
    due = today + timedelta(days=5)
    plans = todo_service.plan_reminders(
        policy="custom", offsets=[0, 0, 3], due_date=due, today=today
    )
    assert len(plans) == 2


def test_normalize_rejects_out_of_range() -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError):
        todo_service.normalize_remind("once", [0, 99])
    with pytest.raises(AppError):
        todo_service.normalize_remind("every-hour", [0])
    with pytest.raises(AppError):
        todo_service.normalize_remind("once", [0, 1, 2, 3, 4, 5])


# ── 模板 ───────────────────────────────────────────────────


async def test_templates_seeded_then_editable(single_user: Account) -> None:
    async with rls_session(single_user.id) as session:
        items = await template_service.list_templates(session, single_user.id)
    assert [item.title for item in items] == ["复盘今日跟进", "回复未读消息", "随手记录客户动态"]

    async with rls_session(single_user.id) as session:
        created = await template_service.create_template(
            session, single_user.id, title="看竞品直播间"
        )
    assert created.is_active is True
    assert created.position == 3


async def test_deactivated_template_is_not_reseeded(single_user: Account) -> None:
    """全停用之后再打开，不能又冒出默认 3 条——那就是「关不掉」。"""
    async with rls_session(single_user.id) as session:
        items = await template_service.list_templates(session, single_user.id)
    for item in items:
        async with rls_session(single_user.id) as session:
            await template_service.deactivate_template(session, item.id or 0)

    async with rls_session(single_user.id) as session:
        again = await template_service.list_templates(session, single_user.id)
    assert len(again) == 3
    assert all(item.is_active is False for item in again)


async def test_daily_todos_follow_active_templates(single_user: Account) -> None:
    today = local_today()
    async with rls_session(single_user.id) as session:
        items = await template_service.list_templates(session, single_user.id)
        disabled = [item for item in items if item.title == "回复未读消息"][0]
        await template_service.deactivate_template(session, disabled.id or 0)

    async with rls_session(single_user.id) as session:
        created = await todo_service.ensure_daily_template(session, single_user.id, today)
    assert created == 2

    async with rls_session(single_user.id) as session:
        todos = await todo_service.list_todos(session, status="open", due_before=today)
    titles = sorted(item.title for item in todos if item.source == "template")
    assert titles == ["复盘今日跟进", "随手记录客户动态"]


# ── 提醒计划落库 ───────────────────────────────────────────


async def test_create_todo_plans_reminders(single_user: Account) -> None:
    today = local_today()
    async with rls_session(single_user.id) as session:
        todo = await todo_service.create_todo(
            session,
            single_user.id,
            title="给王姐寄茶叶",
            due_date=today + timedelta(days=5),
            remind_policy="once",
            remind_offsets=[3, 0],
        )
        todo_id = todo.id or 0

    async with rls_session(single_user.id) as session:
        plans = await todo_service.list_reminders(session, todo_id)
    assert [plan.offset_days for plan in plans] == [3, 0]


async def test_done_skips_pending_reminders(single_user: Account) -> None:
    today = local_today()
    async with rls_session(single_user.id) as session:
        todo = await todo_service.create_todo(
            session,
            single_user.id,
            title="回访老客户",
            due_date=today + timedelta(days=2),
            remind_policy="once",
            remind_offsets=[0],
        )
        todo_id = todo.id or 0

    async with rls_session(single_user.id) as session:
        await todo_service.update_todo(session, todo_id, {"status": "done"})

    async with rls_session(single_user.id) as session:
        plans = await todo_service.list_reminders(session, todo_id)
    assert [plan.status for plan in plans] == ["skipped"]


async def test_changing_due_date_replans(single_user: Account) -> None:
    today = local_today()
    async with rls_session(single_user.id) as session:
        todo = await todo_service.create_todo(
            session,
            single_user.id,
            title="催一下尾款",
            due_date=today + timedelta(days=2),
            remind_policy="once",
            remind_offsets=[0],
        )
        todo_id = todo.id or 0

    async with rls_session(single_user.id) as session:
        await todo_service.update_todo(
            session, todo_id, {"due_date": today + timedelta(days=9)}
        )

    async with rls_session(single_user.id) as session:
        plans = await todo_service.list_reminders(session, todo_id)
    assert [plan.remind_on for plan in plans] == [today + timedelta(days=9)]


async def test_send_due_reminders_is_idempotent(
    single_user: Account, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = local_today()
    pushed: list[str] = []

    async def _fake_push(session, user_id, message):  # noqa: ANN001, ANN201
        pushed.append(message.title)
        return "fake"

    monkeypatch.setattr("app.services.todo.notify.push", _fake_push)

    async with rls_session(single_user.id) as session:
        await todo_service.create_todo(
            session,
            single_user.id,
            title="今天要发的货",
            due_date=today,
            remind_policy="once",
            remind_offsets=[0],
        )

    async with rls_session(single_user.id) as session:
        sent, pending = await todo_service.send_due_reminders(session, today)
    assert (sent, pending) == (1, 0)

    async with rls_session(single_user.id) as session:
        again = await todo_service.send_due_reminders(session, today)
    assert again == (0, 0), "同一条计划不能推第二次"
    assert pushed == ["待办提醒：今天要发的货"]


async def test_template_todos_do_not_push(single_user: Account) -> None:
    """模板待办每天都生成，默认不提醒——否则每天固定 3 条推送。"""
    today = local_today()
    async with rls_session(single_user.id) as session:
        await todo_service.ensure_daily_template(session, single_user.id, today)
        todos = await todo_service.list_todos(session, status="open", due_before=today)

    assert all(item.remind_policy == "none" for item in todos if item.source == "template")
