"""一轮助理对话的写动作预算（ARCHITECTURE 19.7.10 / `docs/40` H2）。

为什么需要单独模块：`conversation.execute_actions` 里的 `actions[:3]` 截的是
「一次传入的动作数组」，而 Harness 每个写工具调用只送 1 条 —— 切片恒为长度 1，
一轮里模型能连发 N 个写工具。要在主路径上真防住「一口气建 20 条待办」，
得**跨 HTTP 请求**按「轮」计数。

做法：`assistant_stream.stream_events` 开一轮时 `register(user_id, run_id)`，
`POST /api/assistant/actions` 落库前 `consume(user_id)` 占一个名额，
一轮结束 `close(...)`。降级路径（内置对话）不走 `/actions`，仍由
`execute_actions[:3]` 管 —— 一处预算、两处生效才成立。

**单进程方案**（与 `idempotency` 一致）：一用户一进程、一轮一把 `_turn_lock`，
进程内同一用户同时只有一轮在跑，所以活跃轮用 (user_id → run_id) 覆盖式登记就够。
多 worker / 多机必须换共享存储（Redis / Postgres），见 ARCHITECTURE 19.7.12。
"""

import json
import threading
from typing import Any

# 一轮最多 3 个动作（§19.7.10）。直接引用 conversation 的常量，不各写一份：
# 原来两处各写一个 3，只靠注释「保持同一个口径」，改一处另一处不会跟着变
# （2026-12-07，R2-19）。
from app.services.conversation import MAX_ACTIONS_PER_TURN  # noqa: E402

# v1.1.4 熔断阈值：同一工具同参数连续失败 3 次即触发熔断中止本轮
CIRCUIT_BREAKER_THRESHOLD = 3


class ToolCircuitBreaker:
    """单轮工具调用熔断器（v1.1.4）：防模型对同一个失败调用死循环重试。

    仅按 `(tool, canonical_args)` 计数，不把参数值写日志；成功一次即清零对应签名计数。
    """

    def __init__(self, threshold: int = CIRCUIT_BREAKER_THRESHOLD) -> None:
        self.threshold = max(1, int(threshold))
        self._failures: dict[tuple[str, str], int] = {}

    @staticmethod
    def _signature(tool: str, args: dict[str, Any] | None) -> tuple[str, str]:
        try:
            canonical = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
        except TypeError:
            canonical = str(args or {})
        return (str(tool or ""), canonical)

    def record_failure(self, tool: str, args: dict[str, Any] | None = None) -> tuple[bool, int]:
        """记录一次工具失败，返回 `(is_tripped, consecutive_failures)`。"""
        sig = self._signature(tool, args)
        count = self._failures.get(sig, 0) + 1
        self._failures[sig] = count
        return count >= self.threshold, count

    def record_success(self, tool: str, args: dict[str, Any] | None = None) -> None:
        """同签名工具调用成功后重置计数，避免偶发抖动累积误熔断。"""
        self._failures.pop(self._signature(tool, args), None)

    def reset(self) -> None:
        self._failures.clear()

_lock = threading.Lock()
# user_id -> 当前活跃轮的 run_id
_active: dict[int, str] = {}
# (user_id, run_id) -> 这一轮已用掉的名额
_counts: dict[tuple[int, str], int] = {}


def register(user_id: int, run_id: str) -> None:
    """开一轮：把这个用户的活跃轮换成 run_id，计数从 0 开始。

    覆盖式登记：上一轮若没来得及 close（超时 / 异常），新轮直接顶掉它，
    不会让旧轮的计数一直卡着新请求。
    """
    with _lock:
        old = _active.get(user_id)
        if old is not None and old != run_id:
            _counts.pop((user_id, old), None)
        _active[user_id] = run_id
        _counts[(user_id, run_id)] = 0


def consume(user_id: int) -> tuple[bool, str]:
    """占一个写动作名额。返回 (是否允许, 超额时给模型看的人话原因)。

    没有活跃轮也拒绝：`/actions` 只应该在 SSE 一轮内被侧车调用，
    离开一轮的调用（脚本、手抖重放）不该能绕过预算。
    """
    with _lock:
        run_id = _active.get(user_id)
        if run_id is None:
            return False, "这次调用不属于任何一轮对话，已拒绝（请重新发一句话）"
        key = (user_id, run_id)
        used = _counts.get(key, 0)
        if used >= MAX_ACTIONS_PER_TURN:
            return False, f"这一轮最多记 {MAX_ACTIONS_PER_TURN} 件事，剩下的下一轮再说"
        _counts[key] = used + 1
        return True, ""


def close(user_id: int, run_id: str) -> None:
    """一轮结束：只清自己那一轮，别误伤后续轮。"""
    with _lock:
        if _active.get(user_id) == run_id:
            _active.pop(user_id, None)
        _counts.pop((user_id, run_id), None)


def clear() -> None:
    """测试用：清空全部状态，避免用例之间互相串。"""
    with _lock:
        _active.clear()
        _counts.clear()
