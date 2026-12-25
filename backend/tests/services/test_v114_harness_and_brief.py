"""Keeper v1.1.4 服务层单测：复合简报、真流式增量 token、优雅取消、3x 熔断器、v4/v5 提示词。"""

from __future__ import annotations

import asyncio
import json
import signal
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.core.errors import AppError, ErrorCode
from app.models.fact import Fact
from app.services import assistant_stream, conversation, harness, ledger, person, turn_budget
from eval_engine.suites import harness_suite
from tests.conftest import Account, rls_session

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"


# ── 1. Prompt 版本与不可原地改红线 ──────────────────────────────────


def test_v114_prompt_versions_and_old_files_preserved() -> None:
    """v4_harness_task / v5_assistant 均新建落地，旧版 v3/v4 保留不动。"""
    assert assistant_stream.PROMPT_VERSION == "v4"
    assert conversation.PROMPT_VERSION == "v5"

    assert (PROMPTS_DIR / "v3_harness_task.md").is_file()
    assert (PROMPTS_DIR / "v4_harness_task.md").is_file()
    assert (PROMPTS_DIR / "v4_assistant.md").is_file()
    assert (PROMPTS_DIR / "v5_assistant.md").is_file()

    v4_text = (PROMPTS_DIR / "v4_harness_task.md").read_text(encoding="utf-8")
    for keyword in ("keeper_person_brief", "养猫", "备孕", "乳糖不耐", "消费金额对比"):
        assert keyword in v4_text, f"v4_harness_task.md 缺少关键约束：{keyword}"

    v5_text = (PROMPTS_DIR / "v5_assistant.md").read_text(encoding="utf-8")
    assert "{snapshot}" in v5_text
    for keyword in ("养猫", "备孕", "乳糖不耐", "消费金额对比"):
        assert keyword in v5_text, f"v5_assistant.md 缺少关键约束：{keyword}"


# ── 2. ToolCircuitBreaker 纯逻辑单测 ─────────────────────────────────


def test_tool_circuit_breaker_trips_at_3_and_resets_on_success() -> None:
    breaker = turn_budget.ToolCircuitBreaker(threshold=3)

    assert breaker.record_failure("keeper_person_brief", {"person_id": 1}) == (False, 1)
    assert breaker.record_failure("keeper_person_brief", {"person_id": 1}) == (False, 2)
    # 不同参数独立计数，不影响原签名
    assert breaker.record_failure("keeper_person_brief", {"person_id": 2}) == (False, 1)
    # 相同参数第 3 次连续失败 → 触发熔断
    assert breaker.record_failure("keeper_person_brief", {"person_id": 1}) == (True, 3)

    # 成功后清零计数，再次失败重新从 1 开始
    breaker.record_success("keeper_person_brief", {"person_id": 2})
    assert breaker.record_failure("keeper_person_brief", {"person_id": 2}) == (False, 1)


def test_harness_tool_labels_and_brief_summary() -> None:
    assert harness.TOOL_LABELS["keeper_person_brief"] == "读完整档案"
    raw = json.dumps(
        {
            "profile": {"nickname": "林姐"},
            "taboos": ["坚果过敏", "控糖"],
            "facts": [{"content": "爱喝白茶"}],
            "temperature": {"score": 82},
        },
        ensure_ascii=False,
    )
    summary = harness._summary("keeper_person_brief", raw)
    assert "林姐" in summary
    assert "2 条禁忌" in summary
    assert "1 条事实" in summary
    assert "82" in summary


# ── 3. 真流式 token-by-token、3x 熔断与优雅取消（离线 Mock dsh）────────


class _FakeProc:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.signals: list[int] = []
        self.killed = False
        self.pid = 99999

    def send_signal(self, sig: int) -> None:
        self.signals.append(sig)

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int:
        return self.returncode or 0


async def test_runtime_streams_tokens_incrementally_and_records_ttft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = harness._Runtime(user_id=7)
    rt.session_id = "sess-stream-1"
    rt.proc = _FakeProc()  # type: ignore[assignment]
    rt._stable = True
    rt.started_at = 10**9
    rt.last_used = 10**9

    async def fake_ensure_started() -> None:
        return None

    async def fake_request(method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        assert method == "session/prompt"
        # 投递逐 token 增量帧 + assistant/message + turn/end
        await rt._events.put(
            {
                "method": "session.event",
                "params": {
                    "sessionId": rt.session_id,
                    "event": {"type": "step/start", "data": {"step": 1}},
                },
            }
        )
        await rt._events.put(
            {"method": "session.delta", "params": {"sessionId": rt.session_id, "text": "林姐"}}
        )
        await rt._events.put(
            {
                "method": "session.delta",
                "params": {"sessionId": rt.session_id, "text": "爱喝白茶。"},
            }
        )
        await rt._events.put(
            {
                "method": "session.event",
                "params": {
                    "sessionId": rt.session_id,
                    "event": {
                        "type": "assistant/message",
                        "data": {
                            "step": 1,
                            "message": {"content": [{"type": "text", "text": "林姐爱喝白茶。"}]},
                            "usage": {"inputTokens": 120, "outputTokens": 12},
                        },
                    },
                },
            }
        )
        await rt._events.put(
            {
                "method": "session.event",
                "params": {
                    "sessionId": rt.session_id,
                    "event": {"type": "turn/end", "data": {"reason": {"kind": "completed"}}},
                },
            }
        )
        return {"result": {"messageId": "m1"}}

    monkeypatch.setattr(rt, "ensure_started", fake_ensure_started)
    monkeypatch.setattr(rt, "_request", fake_request)

    events = [ev async for ev in rt.turn("林姐喜欢喝什么？")]
    token_events = [ev for ev in events if ev["type"] == "token"]
    assert [ev["text"] for ev in token_events] == ["林姐", "爱喝白茶。"]

    telemetry = next(ev for ev in events if ev["type"] == "telemetry")
    assert telemetry["first_token_ms"] is not None
    assert telemetry["first_token_ms"] >= 0

    final = next(ev for ev in events if ev["type"] == "final")
    assert final["text"] == "林姐爱喝白茶。"


async def test_runtime_circuit_breaker_aborts_on_3x_same_tool_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = harness._Runtime(user_id=8)
    rt.session_id = "sess-cb-1"
    fake_proc = _FakeProc()
    rt.proc = fake_proc  # type: ignore[assignment]
    rt._stable = True
    cancel_mock = AsyncMock(return_value=True)

    async def fake_ensure_started() -> None:
        return None

    async def fake_request(method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        for idx in range(1, 4):
            call_id = f"c-{idx}"
            await rt._events.put(
                {
                    "method": "session.event",
                    "params": {
                        "sessionId": rt.session_id,
                        "event": {
                            "type": "tool/call",
                            "data": {
                                "name": "keeper_person_brief",
                                "callId": call_id,
                                "arguments": json.dumps({"person_id": 999}),
                            },
                        },
                    },
                }
            )
            await rt._events.put(
                {
                    "method": "session.event",
                    "params": {
                        "sessionId": rt.session_id,
                        "event": {
                            "type": "tool/result",
                            "data": {
                                "message": {
                                    "source": {"callId": call_id},
                                    "isError": True,
                                    "content": [{"type": "text", "text": "Keeper API 404"}],
                                }
                            },
                        },
                    },
                }
            )
        return {"result": {"messageId": "m1"}}

    monkeypatch.setattr(rt, "ensure_started", fake_ensure_started)
    monkeypatch.setattr(rt, "_request", fake_request)
    monkeypatch.setattr(rt, "_cancel_active_turn", cancel_mock)

    seen: list[dict[str, Any]] = []
    with pytest.raises(harness.CircuitBreakerError) as exc_info:
        async for ev in rt.turn("查一下 999"):
            seen.append(ev)

    assert exc_info.value.code == ErrorCode.TOOL_CIRCUIT_OPEN
    assert exc_info.value.tool == "keeper_person_brief"
    assert exc_info.value.failures == 3
    cancel_mock.assert_awaited_once()
    assert len([ev for ev in seen if ev["type"] == "tool_result"]) == 3


async def test_stream_events_emits_stable_error_code_on_circuit_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(harness, "available", lambda: True)
    monkeypatch.setattr(harness, "is_warm", lambda _uid: True)
    monkeypatch.setattr(harness, "session_id_for", lambda _uid: "sess-cb")

    async def fake_harness_events(*args: Any, **kwargs: Any):
        yield {
            "type": "tool_call",
            "tool": "keeper_person_brief",
            "label": "读完整档案",
            "args": {},
            "callId": "1",
        }
        raise harness.CircuitBreakerError(tool="keeper_person_brief", failures=3)

    monkeypatch.setattr(assistant_stream, "_harness_events", fake_harness_events)
    monkeypatch.setattr(assistant_stream.agent_runs.TurnTracker, "persist", AsyncMock())

    events = [ev async for ev in assistant_stream.stream_events(user_id=99, text="查一下王姐")]
    error_ev = next(ev for ev in events if ev["type"] == "error")
    assert error_ev["code"] == ErrorCode.TOOL_CIRCUIT_OPEN.value
    assert error_ev["tool"] == "keeper_person_brief"
    assert events[-1] == {"type": "done"}
    # 不降级重试：没有 degraded final
    assert not any(ev.get("degraded") for ev in events)


async def test_cancel_active_turn_uses_sigusr2_and_falls_back_to_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = harness._Runtime(user_id=12)
    rt.session_id = "sess-cancel-1"
    fake_proc = _FakeProc()
    rt.proc = fake_proc  # type: ignore[assignment]
    rt._stable = True

    # 场景 1：收到 SIGUSR2 后 dsh 回发 turn/end → 保活进程、不 kill
    async def feed_turn_end() -> None:
        await asyncio.sleep(0.02)
        await rt._events.put(
            {
                "method": "session.event",
                "params": {
                    "sessionId": "sess-cancel-1",
                    "event": {"type": "turn/end", "data": {"reason": {"kind": "aborted"}}},
                },
            }
        )

    feeder = asyncio.create_task(feed_turn_end())
    ok = await rt._cancel_active_turn(grace_s=0.5)
    await feeder
    assert ok is True
    if hasattr(signal, "SIGUSR2"):
        assert signal.SIGUSR2 in fake_proc.signals
        assert fake_proc.killed is False
        assert rt.session_id != "sess-cancel-1"

    # 场景 2：dsh 卡死不回 turn/end → 超时后自动 _stop 清理，零进程泄漏
    ok2 = await rt._cancel_active_turn(grace_s=0.1)
    assert ok2 is True
    assert fake_proc.killed is True
    assert rt.proc is None


# ── 4. conversation.get_person_brief 服务层真库 RLS 校验 ─────────────


async def test_get_person_brief_aggregates_all_fields_and_filters_revoked_and_old_ledger(
    two_users: tuple[Account, Account],
) -> None:
    user_a, user_b = two_users
    async with rls_session(user_a.id) as session:
        summary = await person.create_person(
            session,
            user_a.id,
            nickname="林姐",
            roles=["customer"],
            persona_tags=["公司老板娘"],
        )
        pid = summary.person.id
        assert pid is not None
        await person.update_relationship(
            session,
            pid,
            {
                "taboo": ["坚果过敏"],
                "gift_budget_min": Decimal("200"),
                "gift_budget_max": Decimal("500"),
            },
        )
        session.add_all(
            [
                Fact(
                    user_id=user_a.id,
                    person_id=pid,
                    content="爱喝陈年白茶",
                    category="preference",
                    status="confirmed",
                    weight=0.95,
                    confidence=0.95,
                    source_type="manual",
                ),
                Fact(
                    user_id=user_a.id,
                    person_id=pid,
                    content="不吃蔗糖",
                    category="taboo",
                    status="confirmed",
                    weight=1.0,
                    confidence=1.0,
                    source_type="manual",
                ),
                Fact(
                    user_id=user_a.id,
                    person_id=pid,
                    content="喜欢重辣（已撤销）",
                    category="preference",
                    status="revoked",
                    weight=0.9,
                    confidence=0.9,
                    source_type="manual",
                ),
                Fact(
                    user_id=user_a.id,
                    person_id=pid,
                    content="未确认禁忌",
                    category="taboo",
                    status="pending",
                    weight=0.9,
                    confidence=0.9,
                    source_type="manual",
                ),
            ]
        )
        await session.commit()
        await ledger.create_ledger(
            session,
            user_a.id,
            person_id=pid,
            direction="in",
            kind="order",
            amount=Decimal("328.00"),
            occurred_at=date.today() - timedelta(days=20),
            note="近12月白茶订单",
        )
        await ledger.create_ledger(
            session,
            user_a.id,
            person_id=pid,
            direction="in",
            kind="order",
            amount=Decimal("999.00"),
            occurred_at=date.today() - timedelta(days=450),
            note="超过12月旧订单",
        )

    async with rls_session(user_a.id) as session:
        brief = await conversation.get_person_brief(session, pid)

    assert brief["person_id"] == pid
    assert brief["profile"]["nickname"] == "林姐"
    assert brief["persona_tags"] == ["公司老板娘"]
    assert "坚果过敏" in brief["taboos"]
    assert "不吃蔗糖" in brief["taboos"]
    assert "未确认禁忌" not in brief["taboos"]
    fact_contents = [f["content"] for f in brief["facts"]]
    assert "爱喝陈年白茶" in fact_contents
    assert "喜欢重辣（已撤销）" not in fact_contents
    assert brief["ledger_12m"]["count_12m"] == 1
    assert len(brief["ledger_12m"]["recent"]) == 1
    assert Decimal(brief["ledger_12m"]["total_in"]) == Decimal("328.00")
    assert Decimal(brief["ledger_12m"]["total_out"]) == Decimal("0")
    assert brief["ledger_12m"]["recent"][0]["note"] == "近12月白茶订单"
    assert "insufficient" in brief["temperature"]

    # 跨账号 RLS 隔离：User B 查 User A 的 person_id 必须 404
    async with rls_session(user_b.id) as session_b:
        with pytest.raises(AppError) as exc_info:
            await conversation.get_person_brief(session_b, pid)
        assert exc_info.value.code == ErrorCode.NOT_FOUND
        assert exc_info.value.status_code == 404


# ── 5. P1/P2 评审回归测试 ─────────────────────────────────────────────


async def test_cancel_turn_coordinates_with_active_turn_without_fallback_or_kill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发 cancel_turn() 不抢读事件队列、不杀 dsh、不抛 HarnessError，也不降级内置对话。"""
    cleaned: list[str] = []
    monkeypatch.setattr(
        harness, "_cleanup_session_files", lambda sid: cleaned.append(sid) or 1
    )

    rt = harness._Runtime(user_id=77)
    rt.session_id = "sess-race-1"
    fake_proc = _FakeProc()
    rt.proc = fake_proc  # type: ignore[assignment]
    rt._stable = True
    monkeypatch.setitem(harness._runtimes, 77, rt)

    prompt_sent = asyncio.Event()

    async def fake_ensure_started() -> None:
        return None

    async def fake_request(method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        prompt_sent.set()
        return {"result": {"messageId": "m1"}}

    monkeypatch.setattr(rt, "ensure_started", fake_ensure_started)
    monkeypatch.setattr(rt, "_request", fake_request)

    events: list[dict[str, Any]] = []

    async def run_turn() -> None:
        async for ev in rt.turn("先别回"):
            events.append(ev)

    turn_task = asyncio.create_task(run_turn())
    await prompt_sent.wait()
    await asyncio.sleep(0.01)

    cancel_task = asyncio.create_task(harness.cancel_turn(77))
    await asyncio.sleep(0.01)
    # 模拟 SIGUSR2 后 dsh 在零 token 情况下发出 turn/end(aborted)
    await rt._events.put(
        {
            "method": "session.event",
            "params": {
                "sessionId": "sess-race-1",
                "event": {"type": "turn/end", "data": {"reason": {"kind": "aborted"}}},
            },
        }
    )

    assert await cancel_task is True
    await turn_task
    assert fake_proc.killed is False
    if hasattr(signal, "SIGUSR2"):
        assert signal.SIGUSR2 in fake_proc.signals
    assert cleaned == ["sess-race-1"]
    assert rt.session_id != "sess-race-1"
    telemetry = next(ev for ev in events if ev["type"] == "telemetry")
    assert telemetry["stop_reason"] == "aborted"
    assert not any(ev["type"] == "final" for ev in events)
    harness._runtimes.pop(77, None)


async def test_stream_events_records_aborted_on_generator_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """客户端断开触发 GeneratorExit（aclose）时，agent_runs.stop_reason 必须落 aborted。"""
    monkeypatch.setattr(harness, "available", lambda: True)
    monkeypatch.setattr(harness, "is_warm", lambda _uid: True)
    monkeypatch.setattr(harness, "session_id_for", lambda _uid: "sess-abort")

    captured: list[str | None] = []

    async def fake_persist(self: assistant_stream.agent_runs.TurnTracker) -> None:
        captured.append(self.stop_reason)

    async def slow_harness_events(*args: Any, **kwargs: Any):
        yield {
            "type": "tool_call",
            "tool": "keeper_person_brief",
            "label": "读完整档案",
            "args": {},
            "callId": "c1",
        }
        yield {"type": "token", "text": "正在查询…"}
        yield {"type": "final", "text": "不该到达"}

    monkeypatch.setattr(assistant_stream, "_harness_events", slow_harness_events)
    monkeypatch.setattr(assistant_stream.agent_runs.TurnTracker, "persist", fake_persist)

    gen = assistant_stream.stream_events(user_id=88, text="查一下王姐")
    first = await anext(gen)
    assert first["type"] == "tool_call"
    await gen.aclose()

    assert captured == ["aborted"]


async def test_get_person_brief_unsettled_and_local_tz_days(
    single_user: Account,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """unsettled/total_in/total_out 走 12m SQL 聚合（不受 ledger_limit 截断），天数按北京时区算。"""
    # 北京时间 2026-12-26 01:00（UTC 2026-12-25 17:00）
    monkeypatch.setattr(conversation, "local_today", lambda: date(2026, 12, 26))
    async with rls_session(single_user.id) as session:
        summary = await person.create_person(
            session, single_user.id, nickname="陈总", roles=["customer"]
        )
        pid = summary.person.id
        assert pid is not None
        # 设为 UTC 2026-12-25 17:00 = 北京时间 2026-12-26 01:00（当天 → days_since_last 应为 0）
        summary.relationship.last_interaction_at = datetime(2026, 12, 25, 17, 0, tzinfo=UTC)
        session.add(summary.relationship)
        await session.commit()
        for idx in range(3):
            await ledger.create_ledger(
                session,
                single_user.id,
                person_id=pid,
                direction="in",
                kind="payment",
                amount=Decimal("100.00"),
                occurred_at=date(2026, 12, 10) - timedelta(days=idx),
                note=f"近12月未结 {idx}",
            )
        await ledger.create_ledger(
            session,
            single_user.id,
            person_id=pid,
            direction="out",
            kind="gift",
            amount=Decimal("50.00"),
            occurred_at=date(2026, 12, 5),
            note="近12月送礼",
        )
        # 超过 12 月的大额旧单不计入 12m 合计
        await ledger.create_ledger(
            session,
            single_user.id,
            person_id=pid,
            direction="in",
            kind="order",
            amount=Decimal("900.00"),
            occurred_at=date(2025, 1, 1),
            note="旧订单",
        )

    async with rls_session(single_user.id) as session:
        brief = await conversation.get_person_brief(session, pid, ledger_limit=1)

    assert len(brief["ledger_12m"]["recent"]) == 1
    assert brief["ledger_12m"]["count_12m"] == 4
    assert brief["ledger_12m"]["unsettled"] == 4
    assert Decimal(brief["ledger_12m"]["total_in"]) == Decimal("300.00")
    assert Decimal(brief["ledger_12m"]["total_out"]) == Decimal("50.00")
    assert brief["interactions"]["days_since_last"] == 0


def test_harness_suite_persons_facts_defaults_missing_status_to_confirmed() -> None:
    """persons[].facts 缺省 status 视为 confirmed，revoked 严格过滤。"""
    case = {
        "case_code": "TEST-FACTS",
        "input_payload": {"query": "推荐礼物"},
        "fixture_seed": {
            "persons": [
                {
                    "nickname": "林姐",
                    "facts": [
                        {"content": "爱喝白茶"},
                        {"content": "已确认禁忌", "status": "confirmed"},
                        {"content": "作废偏好", "status": "revoked"},
                    ],
                }
            ]
        },
    }
    prompt = harness_suite._build_live_user_prompt(case, [])
    assert "爱喝白茶" in prompt
    assert "已确认禁忌" in prompt
    assert "作废偏好" not in prompt
