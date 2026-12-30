"""助理这一轮的事件流：Harness 优先，失败回退内置对话。

为什么单独一个模块：路由函数有 30 行上限（ARCHITECTURE §11.2），
而"跑侧车 → 透传事件 → 失败降级 → 落库"本来就是业务编排，不该塞在 api/ 里。
这里产出的都是**普通 dict 事件**，变成 SSE 文本是 api 层的事。

事件契约（前端按这个渲染）：
  tool_call     {"tool","label","args","callId"}          调工具（callId 用来配对结果）
  tool_result   {"tool","label","ok","summary","ms",      工具返回
                 "business_ok"?,"reason"?,"callId"?}
  token         {"text": "..."}                           逐 token 增量文本（v1.1.4 真流式）
  error         {"code": "...", "message": "...",         显式错误（如 TOOL_CIRCUIT_OPEN 熔断）
                 "tool"?: "..."}
  final         {"text": "...", "degraded"?: true,  最终回复（degraded = 走了降级路径）
                 "truncated"?: true}                truncated = 撞到 token 上限（docs/50 A3）
  notice        {"text": "..."}                           降级提示（不是错误）
  done          {}                                        流结束

`ok` 只表示"工具这次 HTTP 调用通了"；写工具的业务结果看 `business_ok`
（例如"没认出张三"会 ok=true / business_ok=false / reason=人话原因）。
前端 2026-11-05 起按 business_ok 渲染，避免把失败动作显示成 ✓。

**没有 `thinking` 事件**（docs/40 M9 校正）：dsh 的 reasoning 是模型给自己看的，
不该显示给用户；早期契约里写过但全仓库从未产出，2026-11-06 删掉这条不实字段。
`ms` 由 `harness.py` 用 `callId` 配对 `tool/call` 与 `tool/result` 算出，
同时供前端时间线与 `agent_runs.tool_calls` 使用。

落进 `chat_messages.actions` 的 steps 是**已完成的一步**，形状为
`{type:"tool", tool, label, ok, business_ok, reason, summary, callId, ms, args}`：
`args` 由 `_harness_events` 按 `callId` 从 `tool_call` 事件暂存、在结果到达时合入，
这样刷新页面后时间线仍显示「给谁 / 多少钱 / 哪天」，而不只是一句摘要。
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.errors import AppError, ErrorCode
from app.services import agent_runs, chat_intent, harness, turn_budget
from app.services import conversation as conversation_service

logger = logging.getLogger(__name__)

PROMPT_VERSION = "v4"
PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"


@lru_cache(maxsize=4)
def _load_task_head(version: str = PROMPT_VERSION) -> str:
    """从版本化 prompt 文件加载 Harness 任务头（严禁原地改 prompt，改口径升 vN）。"""
    template_path = PROMPTS_DIR / f"{version}_harness_task.md"
    try:
        return template_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.error("harness task prompt missing version=%s", version)
        raise AppError(ErrorCode.INTERNAL_ERROR, "助理编排模板缺失", status_code=500) from exc


def build_task(text: str, dialogue: str, *, intent_hint: str | None = None) -> str:
    """拼成给侧车的任务：最近几轮 + 显式意图提示 + 本轮，并交代"用工具查、不要编"。"""
    parts = [_load_task_head(PROMPT_VERSION)]
    if intent_hint:
        parts.append(f"意图路由提示：{intent_hint}")
    if dialogue:
        parts.append(f"最近对话：\n{dialogue}")
    parts.append(f"本轮用户说：{text}")
    return "\n\n".join(parts)


_INTENT_HINTS: dict[str, str] = {
    "recommend_product": (
        "本轮属于【选礼/推品建议】，请优先用 keeper_person_brief(person_id) "
        "一次性查齐档案/禁忌/近12月往来/温度，"
        "再调 keeper_recommendations（带当下场景 q 或 realtime=true）或 "
        "keeper_search(include_products=true) 给带真实依据的建议。"
    ),
    "query": (
        "本轮属于【查人/查记录/查产品】，优先用 keeper_person_brief 或只读工具回源核查，"
        "不要误建写动作。"
    ),
    "general_chat": (
        "本轮属于【通用闲聊/礼仪/茶酒/人情世故咨询】，**绝不要强求先绑定联系人**。"
        "如涉及送礼礼仪、茶酒知识、节令讲究、沟通分寸或避雷常识，可直接调 keeper_general_knowledge "
        "自然流畅回答，不要误建任何写动作。"
    ),
    "write_action": "本轮可能包含【写动作】，仅执行用户明确指定的白名单动作，信息不全先反问。",
    "ack": "本轮是用户的简短确认/应答，**不要执行任何写动作**，只需简短礼貌回应即可。",
}


async def _harness_events(
    user_id: int, text: str, *, run_id: str, intent_hint: str | None = None
) -> AsyncIterator[dict[str, Any]]:
    """跑 Harness 并透传事件；这一轮结束时把消息落库。"""
    dialogue = await conversation_service.recent_dialogue(user_id)
    steps: list[dict[str, Any]] = []
    written_items: list[dict[str, Any]] = []
    # tool_call 先到、tool_result 后到：按 callId 把参数与耗时带进落库的时间线，
    # 历史回显时前端才能显示「给谁 / 多少钱」和这一步花了多久（docs/40 M5/M9）。
    pending_args: dict[str, Any] = {}
    final_text = ""

    inner = harness.stream_turn(
        user_id, build_task(text, dialogue, intent_hint=intent_hint), session_id=run_id
    )
    try:
        async for event in inner:
            if event["type"] == "tool_call":
                call_id = str(event.get("callId") or "")
                if call_id:
                    pending_args[call_id] = event.get("args") or {}
            elif event["type"] == "tool_result":
                call_id = str(event.get("callId") or "")
                step_written = event.get("written_items")
                if not isinstance(step_written, list):
                    raw_meta = event.get("meta")
                    step_written = (
                        raw_meta.get("written_items") if isinstance(raw_meta, dict) else []
                    )
                clean_written = (
                    [item for item in step_written if isinstance(item, dict)]
                    if isinstance(step_written, list)
                    else []
                )
                if clean_written:
                    written_items.extend(clean_written)
                step_record: dict[str, Any] = {
                    "type": "tool",
                    "tool": event["tool"],
                    "label": event["label"],
                    "ok": event["ok"],
                    "business_ok": event.get("business_ok"),
                    "reason": event.get("reason"),
                    "summary": event["summary"],
                    "callId": event.get("callId"),
                    "ms": event.get("ms"),
                    "args": pending_args.pop(call_id, {}),
                }
                if clean_written:
                    step_record["meta"] = {"written_items": clean_written}
                steps.append(step_record)
            elif event["type"] == "final":
                final_text = event["text"]
                event = {**event, "written_items": list(written_items)}
            yield event
    finally:
        with contextlib.suppress(Exception):
            await inner.aclose()

    if final_text:
        await conversation_service.record_exchange(
            user_id, user_text=text, assistant_text=final_text, steps=steps
        )


async def _native_events(user_id: int, text: str) -> AsyncIterator[dict[str, Any]]:
    """降级：走内置对话，把动作包装成同样的工具事件。

    这里的 `ok` 本来就是动作的业务结果（不是 HTTP 状态），
    所以 `business_ok` 直接取同一个值，前端不用分叉。
    """
    result = await conversation_service.run_turn_scoped(user_id, text=text)
    for action in result.actions:
        ok = bool(action.get("ok"))
        yield {
            "type": "tool_result",
            "tool": str(action.get("type") or ""),
            "label": str(action.get("summary") or ""),
            "ok": ok,
            "business_ok": ok,
            "reason": action.get("reason"),
            "summary": str(action.get("summary") or ""),
        }
    yield {
        "type": "final",
        "text": result.reply,
        "degraded": True,
        "truncated": result.truncated,
        "actions": result.actions,
        "intent": result.intent,
        "extraction_log_id": result.extraction_log_id,
        "written_items": result.written_items,
    }


async def _emit_routed_turn(
    tracker: agent_runs.TurnTracker,
    tool_name: str,
    label: str,
    result: conversation_service.TurnResult,
) -> AsyncIterator[dict[str, Any]]:
    call_id = f"intent-{tracker.run_id}"
    call_event = {
        "type": "tool_call",
        "tool": tool_name,
        "label": label,
        "args": {},
        "callId": call_id,
    }
    tracker.observe(call_event)
    yield call_event

    summary = result.actions[0]["summary"] if result.actions else label
    res_event = {
        "type": "tool_result",
        "tool": tool_name,
        "label": label,
        "ok": True,
        "business_ok": True,
        "summary": summary,
        "callId": call_id,
    }
    tracker.observe(res_event)
    yield res_event

    final_event = {
        "type": "final",
        "text": result.reply,
        "degraded": False,
        "truncated": False,
        "actions": result.actions,
        "intent": result.intent,
        "extraction_log_id": result.extraction_log_id,
        "written_items": result.written_items,
    }
    tracker.observe(final_event)
    yield final_event
    yield {"type": "done"}


async def stream_events(
    user_id: int,
    text: str,
    *,
    quota_warning: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """一轮的完整事件流：先走显式意图路由，再由 Harness 编排（失败自动降级）。

    全程用 `TurnTracker` 观测，结束时在 `finally` 里写一行 `agent_runs`。
    审计写失败只记日志（`agent_runs.persist` 内部兜住），不会把这一轮回答搞挂。
    """
    tracker = agent_runs.TurnTracker(
        user_id=user_id,
        user_text=text,
        prompt_version=PROMPT_VERSION,
    )
    decision = chat_intent.classify_chat_intent(text)
    completed = False
    try:
        if quota_warning:
            yield {"type": "notice", "text": quota_warning}
        # 显式意图前置分流：商品清单文本 → 暂存 pending；聊天记录投喂 → 抽取进确认队列
        if decision.intent == "ingest_product_text":
            staged_turn = await conversation_service.run_product_text_turn_scoped(
                user_id, text=text
            )
            if staged_turn is not None:
                async for event in _emit_routed_turn(
                    tracker, "product_import_stage", "识别商品清单并暂存待审核", staged_turn
                ):
                    if event.get("type") == "done":
                        completed = True
                    yield event
                return

        if decision.intent == "ingest_chat_material":
            ingest_turn = await conversation_service.run_chat_ingest_turn_scoped(
                user_id, text=text
            )
            async for event in _emit_routed_turn(
                tracker, "chat_ingest", "整理聊天材料并自动入档", ingest_turn
            ):
                if event.get("type") == "done":
                    completed = True
                yield event
            return

        if not harness.available():
            tracker.prompt_version = conversation_service.PROMPT_VERSION
            tracker.degrade("Harness 未启用")
            yield {"type": "notice", "text": "Harness 未启用，这一轮用内置对话"}
            async for event in _native_events(user_id, text):
                tracker.observe(event)
                yield event
            completed = True
            yield {"type": "done"}
            return

        # 进程已经预热过就不再提示；仅在极少数未命中预热时提示热身（ADR-015 后约 0.23s）
        if not harness.is_warm(user_id):
            yield {"type": "notice", "text": "助理引擎热身中（约 1 秒）…"}

        # 一轮写动作预算：纯应答词不给写动作预算，防止模型顺着上文重复建待办/往来
        if decision.intent != "ack":
            turn_budget.register(user_id, tracker.run_id)

        try:
            async for event in _harness_events(
                user_id,
                text,
                run_id=tracker.run_id,
                intent_hint=_INTENT_HINTS.get(decision.intent),
            ):
                tracker.observe(event)
                # 内部细粒度遥测事件只进 TurnTracker / 结构化日志，不透给前端 SSE
                if event.get("type") == "telemetry":
                    continue
                yield event
        except harness.CircuitBreakerError as exc:
            # 3x 熔断：不降级重试，直接向前端发出带稳定错误码的错误事件并收尾
            logger.warning(
                "harness circuit open user_id=%s tool=%s failures=%s",
                user_id,
                exc.tool,
                exc.failures,
            )
            tracker.stop_reason = "circuit_open"
            tracker.fail(exc)
            yield {
                "type": "error",
                "code": exc.code.value,
                "message": str(exc),
                "tool": exc.tool,
            }
            tracker.session_id = harness.session_id_for(user_id)
            completed = True
            yield {"type": "done"}
            return
        except harness.HarnessError as exc:
            # 侧车这一轮失败 → 不整页报错，退回内置对话（§19.7.3 第三条）
            logger.warning("harness turn failed user_id=%s reason=%s", user_id, exc)
            tracker.prompt_version = conversation_service.PROMPT_VERSION
            tracker.degrade(str(exc))
            yield {"type": "notice", "text": f"{exc}，这一轮改用内置对话"}
            async for event in _native_events(user_id, text):
                tracker.observe(event)
                yield event

        # dsh 可能因为 session id 撞车自己换过一个，取最终值记进审计
        tracker.session_id = harness.session_id_for(user_id)
        completed = True
        yield {"type": "done"}
    except (asyncio.CancelledError, GeneratorExit):
        tracker.stop_reason = "aborted"
        tracker.session_id = harness.session_id_for(user_id)
        raise
    except Exception as exc:
        tracker.fail(exc)
        raise
    finally:
        if not completed and tracker.stop_reason is None and tracker.status == "ok":
            tracker.stop_reason = "aborted"
        # 先收掉活跃轮再落审计：两个都是这一轮的收尾，顺序不影响用户看到的内容
        turn_budget.close(user_id, tracker.run_id)
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(tracker.persist())
