"""助理这一轮的事件流：Harness 优先，失败回退内置对话。

为什么单独一个模块：路由函数有 30 行上限（ARCHITECTURE §11.2），
而"跑侧车 → 透传事件 → 失败降级 → 落库"本来就是业务编排，不该塞在 api/ 里。
这里产出的都是**普通 dict 事件**，变成 SSE 文本是 api 层的事。

事件契约（前端按这个渲染）：
  tool_call     {"tool","label","args","callId"}          调工具（callId 用来配对结果）
  tool_result   {"tool","label","ok","summary","ms",      工具返回
                 "business_ok"?,"reason"?,"callId"?}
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

import logging
from collections.abc import AsyncIterator
from typing import Any

from app.services import agent_runs, harness, turn_budget
from app.services import conversation as conversation_service

logger = logging.getLogger(__name__)

_TASK_HEAD = (
    "你是 Keeper 的私人助理。用中文说话，平时简短（≤3 句）。"
    "需要数据时调用 keeper_* 工具，不要凭空回答；查不到就说没记着。"
    # Batch M4（docs/67 §5.5 触点三）：选礼/推品固定核查 SOP
    "当用户问「适合推什么 / 给某人送什么 / 店里哪款适合 TA」时，必须严格按顺序核查："
    "① 先调 keeper_person 查预算与圈层；② 调 keeper_facts 查全量禁忌与已确认偏好；"
    "③ 调 keeper_ledger 查近一年往来避免重复；④ 调 keeper_recommendations 或 keeper_products 选品，"
    "绝不推荐触碰禁忌或已下架商品，每条推荐必须附真实档案依据，语气像私人备忘而非硬广。"
    # 口径与 prompts/v2_assistant.md 的「方案类回答规范」一致（docs/50 A3）：
    # 侧车这条才是文字回答的主路径，只改 prompt 文件的话用户仍然看到一句结论。
    "用户问「怎么办 / 给个建议 / 出个方案 / 该不该」时不要只给一句结论："
    "先给结论，再给 2–3 个方案并各写好处与代价，说明为什么推荐它，"
    "最后给一个能立刻做的下一步（能建成待办就直接建）。"
    "回答正文可以用 Markdown（加粗、有序列表、表格），不要用 # 大标题。"
)


def build_task(text: str, dialogue: str) -> str:
    """拼成给侧车的任务：最近几轮 + 本轮，并交代"用工具查、不要编"。"""
    parts = [_TASK_HEAD]
    if dialogue:
        parts.append(f"最近对话：\n{dialogue}")
    parts.append(f"本轮用户说：{text}")
    return "\n\n".join(parts)


async def _harness_events(
    user_id: int, text: str, *, run_id: str
) -> AsyncIterator[dict[str, Any]]:
    """跑 Harness 并透传事件；这一轮结束时把消息落库。"""
    dialogue = await conversation_service.recent_dialogue(user_id)
    steps: list[dict[str, Any]] = []
    # tool_call 先到、tool_result 后到：按 callId 把参数与耗时带进落库的时间线，
    # 历史回显时前端才能显示「给谁 / 多少钱」和这一步花了多久（docs/40 M5/M9）。
    pending_args: dict[str, Any] = {}
    final_text = ""

    async for event in harness.stream_turn(
        user_id, build_task(text, dialogue), session_id=run_id
    ):
        if event["type"] == "tool_call":
            call_id = str(event.get("callId") or "")
            if call_id:
                pending_args[call_id] = event.get("args") or {}
        elif event["type"] == "tool_result":
            call_id = str(event.get("callId") or "")
            steps.append(
                {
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
            )
        elif event["type"] == "final":
            final_text = event["text"]
        yield event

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
    yield {"type": "final", "text": result.reply, "degraded": True, "truncated": result.truncated}


async def stream_events(user_id: int, text: str) -> AsyncIterator[dict[str, Any]]:
    """一轮的完整事件流。Harness 不可用 / 这一轮失败都自动降级。

    全程用 `TurnTracker` 观测，结束时在 `finally` 里写一行 `agent_runs`。
    审计写失败只记日志（`agent_runs.persist` 内部兜住），不会把这一轮回答搞挂。
    """
    tracker = agent_runs.TurnTracker(
        user_id=user_id,
        user_text=text,
        prompt_version=conversation_service.PROMPT_VERSION,
    )
    try:
        if not harness.available():
            tracker.degrade("Harness 未启用")
            yield {"type": "notice", "text": "Harness 未启用，这一轮用内置对话"}
            async for event in _native_events(user_id, text):
                tracker.observe(event)
                yield event
            yield {"type": "done"}
            return

        # 进程已经预热过就别再吓用户。只有真的要冷启动（26 秒）才提示——
        # 这段时间一个事件都没有，界面会像卡死，与其让人怀疑坏了，不如直说。
        if not harness.is_warm(user_id):
            yield {"type": "notice", "text": "Harness 启动中，首次约 26 秒（之后就快了）…"}

        # 一轮写动作预算：`/api/assistant/actions` 由侧车在这一轮内逐个调用，
        # 这里登记活跃轮，API 落库前 `consume()` 才拦得住连发的写工具（docs/40 H2）。
        # 降级路径不经过 /actions，由 execute_actions[:3] 自己管，不注册。
        turn_budget.register(user_id, tracker.run_id)

        try:
            async for event in _harness_events(user_id, text, run_id=tracker.run_id):
                tracker.observe(event)
                yield event
        except harness.HarnessError as exc:
            # 侧车这一轮失败 → 不整页报错，退回内置对话（§19.7.3 第三条）
            logger.warning("harness turn failed user_id=%s reason=%s", user_id, exc)
            tracker.degrade(str(exc))
            yield {"type": "notice", "text": f"{exc}，这一轮改用内置对话"}
            async for event in _native_events(user_id, text):
                tracker.observe(event)
                yield event

        # dsh 可能因为 session id 撞车自己换过一个，取最终值记进审计
        tracker.session_id = harness.session_id_for(user_id)
        yield {"type": "done"}
    except Exception as exc:
        tracker.fail(exc)
        raise
    finally:
        # 先收掉活跃轮再落审计：两个都是这一轮的收尾，顺序不影响用户看到的内容
        turn_budget.close(user_id, tracker.run_id)
        await tracker.persist()
