"""agent_runs：运行审计的落库、隔离与"不许拖垮主流程"。

对应文档：docs/06 §5.17、ARCHITECTURE 19.3、docs/38 T7

四条钉死的行为：
  ① 工具事件和最终回复都被收集，且 `business_ok` / `reason` 单独留痕
  ② 落库一行，token 三列为 NULL（dsh 没回传用量，不填 0 假装统计到了）
  ③ RLS 在库层挡住：别人的运行记录查不到
  ④ 审计写失败只记日志，不抛给调用方
"""

import pytest
from sqlalchemy import select

from app.models.agent_run import AgentRun
from app.services import agent_runs
from tests.conftest import rls_session


def test_observe_collects_tool_and_final() -> None:
    tracker = agent_runs.TurnTracker(user_id=1, user_text="11 月 4 号王姐生日")
    tracker.observe({"type": "tool_call", "tool": "keeper_facts", "label": "读事实"})
    tracker.observe(
        {
            "type": "tool_result",
            "tool": "keeper_create_todo",
            "label": "建待办",
            "ok": True,
            "business_ok": False,
            "reason": "没认出「张三」",
            "summary": "建待办失败",
        }
    )
    tracker.observe({"type": "final", "text": "没认出是哪个人"})

    assert len(tracker.tool_calls) == 1
    assert tracker.tool_calls[0]["business_ok"] is False
    assert tracker.tool_calls[0]["reason"] == "没认出「张三」"
    assert tracker.assistant_text == "没认出是哪个人"
    assert tracker.status == "ok"


def test_degrade_and_fail_set_status() -> None:
    degraded = agent_runs.TurnTracker(user_id=1, user_text="在吗")
    degraded.degrade("Harness 挂了")
    assert degraded.channel == "native"
    assert degraded.status == "degraded"

    failed = agent_runs.TurnTracker(user_id=1, user_text="在吗")
    failed.fail(RuntimeError("boom"))
    assert failed.status == "failed"
    assert "boom" in (failed.error or "")


async def test_persist_writes_one_row_with_null_tokens(single_user) -> None:
    tracker = agent_runs.TurnTracker(
        user_id=single_user.id, user_text="王姐喜欢什么", prompt_version="v1"
    )
    tracker.observe(
        {
            "type": "tool_result",
            "tool": "keeper_facts",
            "label": "读事实",
            "ok": True,
            "business_ok": None,
            "summary": "王姐 的 2 条事实",
        }
    )
    tracker.observe({"type": "final", "text": "白茶"})
    await tracker.persist()

    async with rls_session(single_user.id) as session:
        rows = (await session.execute(select(AgentRun))).scalars().all()

    assert len(rows) == 1
    row = rows[0]
    assert row.run_id == tracker.run_id
    assert row.user_text == "王姐喜欢什么"
    assert row.assistant_text == "白茶"
    assert row.tool_count == 1
    assert row.tool_calls[0]["tool"] == "keeper_facts"
    assert row.status == "ok"
    assert row.latency_ms >= 0
    assert row.finished_at is not None
    # dsh 目前不回传用量 → 三列留 NULL，不许填 0
    assert row.prompt_tokens is None
    assert row.completion_tokens is None
    assert row.total_tokens is None


async def test_persist_is_isolated_by_rls(two_users) -> None:
    user_a, user_b = two_users
    await agent_runs.TurnTracker(user_id=user_a.id, user_text="A 的秘密").persist()

    # 先证明 A 视角确实落了一行：只从 B 视角断言「查不到」，
    # 写入被吞掉也会通过（docs/40 M10 假阳性）。
    async with rls_session(user_a.id) as session:
        own = (await session.execute(select(AgentRun))).scalars().all()
    assert len(own) == 1
    assert own[0].user_text == "A 的秘密"

    async with rls_session(user_b.id) as session:
        rows = (await session.execute(select(AgentRun))).scalars().all()
    assert rows == []


async def test_persist_failure_does_not_raise(
    monkeypatch: pytest.MonkeyPatch, single_user, caplog: pytest.LogCaptureFixture
) -> None:
    def broken_session(_user_id: int):
        raise RuntimeError("db down")

    # D-22 起 agent_runs 走 db.scoped_session，不再直接用 SessionLocal
    monkeypatch.setattr(agent_runs, "scoped_session", broken_session)
    tracker = agent_runs.TurnTracker(user_id=single_user.id, user_text="不会挂")
    with caplog.at_level("WARNING"):
        await tracker.persist()  # 只记日志，不抛

    # 可区分：「persist 根本没跑」与「跑了、失败、被兜住」不能长一个样。
    # 2026-12-07 起只记异常类型、不记 str(exc)：数据库异常的文本里带
    # `[parameters: (...)]`，那是人名、事实内容与金额（隐私红线 §14.3）。
    assert "RuntimeError" in caplog.text
    assert tracker.run_id in caplog.text
    assert "db down" not in caplog.text
