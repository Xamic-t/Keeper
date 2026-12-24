"""助理运行审计的写入端（agent_runs）。

对应文档：docs/06 §5.17、ARCHITECTURE 19.3、docs/38 T7

为什么单独一个模块：`assistant_stream.py` 已经负责"编排事件流"，再塞一段
建对象/开 session/写库进去就变成两件事了（§11.2 的分层纪律）。

三条纪律：
  ① **审计不许影响主流程**：写失败只记日志，绝不让"记日志"把用户这一轮搞挂
  ② **token 不造假**：dsh sdk 目前不回传用量，三列留 NULL，不填 0
  ③ **走 RLS**：自己开 session 并设 `rls_user_id`，不绕过隔离
"""

import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.config import settings
from app.db import scoped_session
from app.models.agent_run import AgentRun

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class TurnTracker:
    """一轮对话的观测器：收集事件，结束时落一行。

    用 `asyncio` 无关的普通 dataclass，方便单测直接喂事件、不跑事件循环。
    """

    user_id: int
    user_text: str
    prompt_version: str | None = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    channel: str = "harness"
    session_id: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    assistant_text: str = ""
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cache_read_tokens: int | None = None
    llm_steps: int | None = None
    first_step_ms: int | None = None
    stop_reason: str | None = None
    status: str = "ok"
    error: str | None = None

    def observe(self, event: dict[str, Any]) -> None:
        """从 SSE/内部遥测事件里挑出要留痕的东西。不认识的字段一律忽略。"""
        kind = event.get("type")
        if kind == "tool_result":
            entry: dict[str, Any] = {
                "tool": str(event.get("tool") or ""),
                "label": str(event.get("label") or ""),
                "ok": bool(event.get("ok")),
                # 写工具的 HTTP 调用可能成功、业务却失败（没认出人）。
                # 两者分开记，否则以后查"为什么没建成"会把锅甩给网络。
                "business_ok": event.get("business_ok"),
                "summary": str(event.get("summary") or ""),
                "reason": event.get("reason"),
                # 由 harness.py 用 callId 配对算出；没有配对（降级路径）留 NULL
                "ms": event.get("ms"),
            }
            if event.get("step") is not None:
                entry["step"] = event["step"]
            if event.get("arg_keys"):
                entry["arg_keys"] = list(event["arg_keys"])
            if event.get("result_chars") is not None:
                entry["result_chars"] = int(event["result_chars"])
            self.tool_calls.append(entry)
        elif kind == "telemetry":
            for attr in (
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "cache_read_tokens",
                "llm_steps",
                "first_step_ms",
            ):
                val = event.get(attr)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
                    setattr(self, attr, val)
            raw_stop = event.get("stop_reason")
            if isinstance(raw_stop, str) and raw_stop.strip():
                self.stop_reason = raw_stop.strip()[:32]
        elif kind == "final":
            self.assistant_text = str(event.get("text") or "")
            if event.get("degraded"):
                self.status = "degraded"

    def degrade(self, reason: str) -> None:
        """这一轮从 Harness 退回内置对话。"""
        self.channel = "native"
        self.status = "degraded"
        self.error = reason[:500]

    def fail(self, exc: BaseException) -> None:
        self.status = "failed"
        self.error = f"{type(exc).__name__}: {exc}"[:500]

    async def persist(self) -> None:
        """落一行。失败只记日志——审计永远不能反过来拖垮主流程。"""
        latency_ms = max(0, int((time.monotonic() - self.started) * 1000))
        try:
            async with scoped_session(self.user_id) as session:
                session.add(
                    AgentRun(
                        user_id=self.user_id,
                        run_id=self.run_id,
                        session_id=self.session_id,
                        channel=self.channel,
                        model=settings.vision_model,
                        prompt_version=self.prompt_version,
                        user_text=self.user_text,
                        assistant_text=self.assistant_text,
                        tool_calls=self.tool_calls,
                        tool_count=len(self.tool_calls),
                        latency_ms=latency_ms,
                        prompt_tokens=self.prompt_tokens,
                        completion_tokens=self.completion_tokens,
                        total_tokens=self.total_tokens,
                        cache_read_tokens=self.cache_read_tokens,
                        llm_steps=self.llm_steps,
                        first_step_ms=self.first_step_ms,
                        stop_reason=self.stop_reason,
                        status=self.status,
                        error=self.error,
                        finished_at=datetime.now(UTC),
                    )
                )
                await session.commit()
            logger.info(
                "agent_run.persisted run_id=%s user_id=%s channel=%s prompt_version=%s "
                "status=%s tool_count=%s latency_ms=%s prompt_tokens=%s completion_tokens=%s "
                "total_tokens=%s",
                self.run_id,
                self.user_id,
                self.channel,
                self.prompt_version,
                self.status,
                len(self.tool_calls),
                latency_ms,
                self.prompt_tokens,
                self.completion_tokens,
                self.total_tokens,
            )
        except Exception as exc:  # noqa: BLE001 - 审计失败不影响这一轮回答
            # 只记异常类型：str(exc) 在数据库异常里带 `[parameters: (...)]`，
            # 那是人名、事实内容与金额（隐私红线 §14.3）。
            # 持续丢全部审计行 vs 偶发抖动，靠 error_type + 是否每轮都出现来区分。
            logger.warning(
                "agent_run persist failed run_id=%s error_type=%s", self.run_id, type(exc).__name__
            )
