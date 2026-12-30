"""Harness 编排：常驻 `dsh --profile sdk-minimal` 子进程，走 stdio JSON-RPC。

**两轮启动性能演进**：
  · 2026-11-04：从 headless（一轮一个进程 26–36s）换成常驻 sdk profile，
    并增加登录/进助理页预热，把冷启动移出首轮对话。
  · 2026-12-20（ADR-015）：定位到 `--profile sdk` 加载 ~90 个重型插件、旧 patch 语法失效、
    且 `initialize` 同步拉 `api.deepseek.com/models`；改为 `--profile sdk-minimal` 裁剪到
    19 个核心插件 + 静态模型清单（0 外网阻塞）+ Node 22 `NODE_COMPILE_CACHE` + 启动即预热，
    冷启动压至 ~0.23s（RSS 从 ~213MB 降至 ~96MB），热命中 0ms 等待。

**为什么一个用户一个进程**：keeper-tools 在模块加载时读 `KEEPER_ASSISTANT_TOKEN`
（`const TOKEN = process.env...`），一个进程只能有一个身份。多用户共进程就得改工具插件，
而工具插件是我们唯一不想让它感知"用户"这一层的地方。一个用户一个进程，隔离天然成立。

三条纪律（沿用 §19.7）：
  ① **每个进程带用户级令牌**（`assistant_token.issue`），绝不用全局 token 冒充别人
  ② 模型 key 只在本进程环境里传，不落盘、不写日志
  ③ 任何失败（没装 / 超时 / 崩）都只让这一轮失败，上层回退原生对话
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from app.config import settings
from app.core.errors import ErrorCode
from app.services import assistant_token, turn_budget

logger = logging.getLogger(__name__)

# 工具名 → 中文标签（前端拿去显示"读今日待办"而不是 keeper_today）
TOOL_LABELS = {
    "keeper_today": "读今日待办",
    "keeper_find_person": "找人",
    "keeper_person_brief": "读完整档案",
    "keeper_person": "读档案",
    "keeper_facts": "读事实",
    "keeper_ledger": "读往来",
    "keeper_search": "检索资料",
    "keeper_products": "查在售产品",
    "keeper_recommendations": "查推品建议",
    "keeper_temperature": "查关系温度",
    "keeper_general_knowledge": "查通用礼仪知识",
    "keeper_create_todo": "建待办",
    "keeper_create_event": "建事件",
    "keeper_add_fact": "记事实",
    "keeper_create_ledger": "记往来",
}

# 子进程环境的过滤规则（见 `_child_env`）。
_ENV_DENY_EXACT = frozenset(
    {
        "SECRET_KEY",
        "DB_PASSWORD",
        "APP_DB_PASSWORD",
        "DATABASE_URL",
        "DATABASE_URL_MIGRATE",
        "WECOM_WEBHOOK",
        "PUSHPLUS_TOKEN",
        "DASHSCOPE_API_KEY",
        "EMBEDDING_API_KEY",
        "RERANK_API_KEY",
        "ASR_API_KEY",
        "SILICONFLOW_API_KEY",
    }
)
# 兜底：任何名字里带这些词的键都不进子进程，防止以后新增配置时忘了加进黑名单。
_ENV_DENY_PATTERN = re.compile(r"(PASSWORD|SECRET|WEBHOOK|_TOKEN$)", re.IGNORECASE)
# 例外：这是我们自己签给子进程的用户级令牌，必须给它。
_ENV_ALLOW = frozenset({"KEEPER_ASSISTANT_TOKEN"})

# 这些工具返回的是"动作结果"（{type, ok, summary, reason}），不是查询数据。
# 它们的 HTTP 成功不等于业务成功，需要单独把 ok/reason 透给前端（2026-11-05）。
_WRITE_ACTION_TYPES = {"create_todo", "create_event", "add_fact", "create_ledger"}

# 常驻进程的令牌有效期。比单轮 180s 长得多：进程活着就一直用它调接口。
# 90 分钟强制重启一次（见 _RESTART_AFTER_S），所以令牌实际最长活 90 分钟。
_TOKEN_TTL_S = 7200
# 超过这个时长就重启进程，换一个新令牌（也顺手回收 Node 的内存）
_RESTART_AFTER_S = 5400.0
# 闲置多久回收进程（具体值由 settings.harness_idle_ttl_s 控制）
_IDLE_TTL_S = 900.0
# 轻量化 profile：仅加载 JSON-RPC 内核 + DeepSeek 适配器 + keeper-tools（实测冷启 ~0.23s）
_HARNESS_PROFILE = "sdk-minimal"
# 冷启动上限：优化后实测 ~0.23s，仍留 120s 兜底极端慢盘/弱机场景
_START_TIMEOUT_S = 120.0


class HarnessError(RuntimeError):
    """侧车不可用或这一轮失败。上层据此决定是否降级到原生对话。"""


class CircuitBreakerError(HarnessError):
    """同一失败工具调用连续触发 3 次熔断：中止本轮并返回稳定错误码，不再降级重试。"""

    def __init__(self, *, tool: str, failures: int) -> None:
        self.code = ErrorCode.TOOL_CIRCUIT_OPEN
        self.tool = tool
        self.failures = failures
        label = TOOL_LABELS.get(tool, tool or "工具")
        super().__init__(f"「{label}」连续失败 {failures} 次，已自动停止本次执行")


def dsh_binary() -> Path | None:
    """dsh 的可执行文件；没装就返回 None（不抛，调用方决定降级）。"""
    candidate = Path(settings.harness_dir) / "node_modules" / ".bin" / "dsh"
    return candidate if candidate.exists() else None


def available() -> bool:
    """能不能用 Harness：开关 + 可执行文件 + 覆盖层配置文件都在。"""
    if not settings.harness_enabled:
        return False
    patch = Path(settings.harness_dir) / "cordis.patch.yml"
    return dsh_binary() is not None and patch.exists()


def _child_env() -> dict[str, str]:
    """把当前进程环境过滤成「子进程该看到的那部分」。

    子进程是第三方 agent 运行时（dsh），它的工具能读自己的环境变量。原来的
    `dict(os.environ)` 把库口令、`SECRET_KEY`、推送 webhook 全给了它：库口令能直连
    数据库绕过 RLS，`SECRET_KEY` 能伪造登录 cookie，webhook 能往外部发东西。
    它真正需要的只有 `KEEPER_API` / `KEEPER_ASSISTANT_TOKEN` / `DEEPSEEK_API_KEY`，
    这三个在 `_env` 里显式设，所以这里按「黑名单 + 敏感词模式」剔除。
    """
    return {
        key: value
        for key, value in os.environ.items()
        if key not in _ENV_DENY_EXACT
        and (key in _ENV_ALLOW or not _ENV_DENY_PATTERN.search(key))
    }


def _env(user_id: int) -> dict[str, str]:
    """子进程环境。模型 key 与用户令牌都只在这里出现，不进日志。"""
    env = _child_env()
    env["KEEPER_API"] = env.get("KEEPER_API", "http://127.0.0.1:8000")
    env["KEEPER_ASSISTANT_TOKEN"] = assistant_token.issue(user_id, ttl_s=_TOKEN_TTL_S)
    key = settings.deepseek_api_key
    if key is not None:
        env["DEEPSEEK_API_KEY"] = key.get_secret_value()
    # 2核2G 小机限额：给 Node 子进程注入 V8 堆上限，防止单个 dsh 吃光物理内存
    if settings.harness_node_max_old_space_mb > 0:
        heap_flag = f"--max-old-space-size={settings.harness_node_max_old_space_mb}"
        prev_opts = env.get("NODE_OPTIONS", "").strip()
        if "--max-old-space-size" not in prev_opts:
            env["NODE_OPTIONS"] = f"{prev_opts} {heap_flag}".strip()
    # Node 22 V8 字节码编译缓存：优先复用镜像预热的 /harness/.compile-cache，否则落 data_dir
    if "NODE_COMPILE_CACHE" not in env:
        baked_cache = Path(settings.harness_dir) / ".compile-cache"
        if baked_cache.is_dir():
            env["NODE_COMPILE_CACHE"] = str(baked_cache)
        else:
            runtime_cache = Path(settings.data_dir) / "harness" / ".compile-cache"
            with contextlib.suppress(OSError):
                runtime_cache.mkdir(parents=True, exist_ok=True)
                env["NODE_COMPILE_CACHE"] = str(runtime_cache)
    # 本机工具是在 cordis.patch.yml 里按插件 id 关掉的（DSH_DISABLE_TOOLS 这个环境变量
    # 实测不生效，写了等于骗自己）。这里不再设它
    return env


def _workspace(user_id: int) -> Path:
    """这个用户的会话工作目录。空目录，模型就算越界也只能在这里写。"""
    folder = Path(settings.data_dir) / "harness" / f"u{user_id}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


# dsh 把会话文件落在 ~/.dsh/sessions，我们没有清理策略（`docs/29` D-10）。
# 只删**自己这一个**会话文件：一用户一进程、回收时机明确，误删风险最小。
# 不按 mtime 批量清：那个目录可能还有别的 dsh 项目的会话。
def _sessions_dir() -> Path:
    return Path(os.environ.get("DSH_SESSIONS_DIR") or (Path.home() / ".dsh" / "sessions"))


def _cleanup_session_files(session_id: str) -> int:
    """删掉属于这个 session_id 的会话文件，返回删了几个。

    找不到目录、没权限、文件正在被占用 —— 一律静默跳过：
    清理是收尾动作，不能因为它在回收进程时抛错。
    """
    folder = _sessions_dir()
    if not folder.is_dir():
        return 0
    removed = 0
    # 只按前缀匹配，不用 *{session_id}*：后者会把别人的会话也扫进来
    # （`keeper-1-...` 是 `keeper-11-...` 的子串）。
    for path in folder.glob(f"{session_id}*"):
        try:
            if path.is_file():
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def _summary(tool: str, result: Any, limit: int = 80) -> str:
    """把工具返回翻译成一行中文。

    直接把 JSON 塞进气泡最省事，但用户看到的是
    `{"total":1,"items":[{"id":5463,...` —— 既看不懂，也把内部字段漏出去了。
    所以按工具类型提炼一句：查到几个人、几条事实、几笔往来。
    """
    data = result
    if isinstance(result, str):
        try:
            data = json.loads(result)
        except json.JSONDecodeError:
            data = None

    if isinstance(data, dict):
        # 写操作返回的是 "动作结果"：{type, ok, summary, ref_id, reason}
        # 人话就在 summary 里，别再套一层 JSON
        if data.get("type") in _WRITE_ACTION_TYPES:
            # 失败时给人话的是 reason（"没认出「张三」"），成功时是 summary。
            # 都为空就退回"建待办失败"这种笼统说法——总比把整段 JSON 甩到脸上强。
            text = data.get("reason") if not data.get("ok") else data.get("summary")
            return str(text or data.get("summary") or "")[:limit]
        if tool == "keeper_find_person":
            items = data.get("items") or []
            names = "、".join(str(item.get("nickname") or "") for item in items[:3])
            return f"找到 {data.get('total', len(items))} 人" + (f"：{names}" if names else "")
        if tool == "keeper_facts":
            items = data.get("items") or []
            return f"{str(data.get('nickname') or '')} 的 {len(items)} 条事实"
        if tool == "keeper_today":
            return f"今天 {len(data.get('tasks') or [])} 件事"
        if tool == "keeper_ledger":
            return f"{len(data.get('items') or [])} 笔往来"
        if tool == "keeper_person_brief":
            profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
            nickname = str(profile.get("nickname") or "")
            taboo_cnt = len(data.get("taboos") or [])
            fact_cnt = len(data.get("facts") or [])
            temp = data.get("temperature") if isinstance(data.get("temperature"), dict) else {}
            score = temp.get("score")
            temp_part = f" · 温度 {score}" if score is not None else ""
            return f"{nickname}完整档案（{taboo_cnt} 条禁忌 · {fact_cnt} 条事实{temp_part}）"
        if tool == "keeper_person":
            return f"{data.get('nickname', '')} 的档案"
        if tool == "keeper_search":
            return f"检索到 {len(data.get('items') or [])} 段资料"
        if tool == "keeper_temperature":
            score = data.get("score")
            label = str(data.get("quadrant_label") or "").split("：")[0]
            return f"关系温度 {score} 分（{label}）" if score is not None else "关系温度：暂无基线"
        if tool == "keeper_general_knowledge":
            items = data.get("items") or []
            return f"参考 {len(items)} 条通用知识"

    text = json.dumps(data, ensure_ascii=False) if data is not None else str(result)
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _business_result(raw: str) -> tuple[bool | None, str | None]:
    """从写工具的返回里拆出"业务是否成功"和失败原因。

    `tool/result` 的 `isError` 只说明这次 HTTP 调用没炸；但 `/api/assistant/actions`
    对"没认出人""金额不对"会正常返回 200 + `{ok: false, reason: "..."}`。
    不拆这一层，前端会把失败动作显示成 ✓（2026-11-05 修）。
    非写工具返回 (None, None)，前端就退回按 `ok` 渲染。
    """
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None, None
    if not isinstance(data, dict) or data.get("type") not in _WRITE_ACTION_TYPES:
        return None, None
    ok = data.get("ok")
    reason = data.get("reason")
    return (
        bool(ok) if isinstance(ok, bool) else None,
        str(reason) if reason else None,
    )


def _written_items_from_result(raw: str) -> list[dict[str, Any]]:
    """从写工具 JSON 返回的 meta.written_items 中提取直写入档条目（供 SSE 摘要卡与秒撤）。"""
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if (
        not isinstance(data, dict)
        or data.get("type") not in _WRITE_ACTION_TYPES
        or data.get("ok") is not True
    ):
        return []
    meta = data.get("meta")
    if not isinstance(meta, dict):
        return []
    raw_items = meta.get("written_items")
    if not isinstance(raw_items, list):
        return []
    return [item for item in raw_items if isinstance(item, dict)]


class _Runtime:
    """一个用户的常驻 dsh 进程。对外只有 `turn()`，内部管收发与恢复。"""

    def __init__(self, user_id: int) -> None:
        self.user_id = user_id
        # 会话 id 带时间戳：dsh 的会话会落盘，跨进程复用同一个 id 会报 already exists。
        # 历史由我们自己管（conversation.recent_dialogue 拼进任务），不需要侧车续聊。
        self.session_id = f"keeper-{user_id}-{int(time.time())}"
        self.started_at = 0.0
        self.last_used = 0.0
        self.proc: asyncio.subprocess.Process | None = None

        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._pump: asyncio.Task[None] | None = None
        self._start_lock = asyncio.Lock()
        self._turn_lock = asyncio.Lock()
        self._stable = False
        self._cancel_requested = False
        self._turn_active = False
        self._turn_ended = asyncio.Event()
        self._turn_ended.set()

    # ---- 进程生命周期 ----

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    @property
    def ready(self) -> bool:
        """进程在、initialize 回了、也没到期——可以直接接活。"""
        return self.running and self._stable and not self.stale()

    def stale(self, now: float | None = None) -> bool:
        """该不该重启：跑太久了（换令牌）或闲置太久（回收内存）。"""
        moment = time.monotonic() if now is None else now
        if not self.running:
            return True
        if moment - self.started_at > _RESTART_AFTER_S:
            return True
        return moment - self.last_used > float(settings.harness_idle_ttl_s)

    async def ensure_started(self) -> None:
        """确保进程起来了、initialize 也回了。并发调用只会启动一次。"""
        async with self._start_lock:
            if self.running and self._stable:
                return
            await self._stop()
            await self._spawn()
            await self._handshake()

    async def _spawn(self) -> None:
        binary = dsh_binary()
        if binary is None or not available():
            raise HarnessError("Harness 不可用（没装或开关关闭）")

        harness_dir = Path(settings.harness_dir)
        self.proc = await asyncio.create_subprocess_exec(
            str(binary),
            "--profile",
            _HARNESS_PROFILE,
            "--patch",
            str(harness_dir / "cordis.patch.yml"),
            cwd=str(harness_dir),
            env=_env(self.user_id),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self.started_at = time.monotonic()
        self.last_used = self.started_at
        self._stable = False
        self._pump = asyncio.create_task(self._read_loop())
        logger.info("harness started user_id=%s pid=%s", self.user_id, self.proc.pid)

    async def _handshake(self) -> None:
        """initialize。返回后这个运行时才算能接活。

        采用 sdk-minimal + 静态 models 清单 + NODE_COMPILE_CACHE 后，实测约 0.23s 就绪。
        """
        result = await self._request(
            "initialize",
            {
                "cwd": str(_workspace(self.user_id)),
                "provider": "deepseek-official",
                "model": settings.vision_model,
            },
            timeout=_START_TIMEOUT_S,
        )
        if "error" in result:
            raise HarnessError(f"Harness 初始化失败：{result['error'].get('message', '')[:120]}")
        self._stable = True
        logger.info(
            "harness ready user_id=%s in %.1fs",
            self.user_id,
            time.monotonic() - self.started_at,
        )

    async def _stop(self) -> None:
        self._stable = False
        if self._pump is not None:
            self._pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pump
            self._pump = None
        if self.proc is not None and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.kill()
            with contextlib.suppress(Exception):
                await self.proc.wait()
        self.proc = None
        # D-10：进程回收后清掉自己的会话文件（文件不存在就跳过，绝不影响回收）
        removed = _cleanup_session_files(self.session_id)
        if removed:
            logger.info("harness session files cleaned user_id=%s count=%s", self.user_id, removed)
        for future in self._pending.values():
            if not future.done():
                future.set_exception(HarnessError("Harness 进程已退出"))
        self._pending.clear()

    def _rotate_session_id(self) -> str:
        """切换 session_id 前先回收旧会话落盘文件（D-10），避免泄漏。"""
        old_session_id = self.session_id
        next_session_id = f"keeper-{self.user_id}-{int(time.time() * 1000)}"
        if next_session_id == old_session_id:
            next_session_id = f"{next_session_id}-1"
        self.session_id = next_session_id
        removed = _cleanup_session_files(old_session_id)
        if removed:
            logger.info(
                "harness session files cleaned user_id=%s count=%s",
                self.user_id,
                removed,
            )
        return old_session_id

    async def _cancel_active_turn(
        self,
        *,
        grace_s: float = 1.5,
        _from_turn: bool = False,
    ) -> bool:
        """优雅中止当前运行中的轮次：优先 SIGUSR2 原地取消，超时回退 _stop 防止进程泄漏。"""
        if not self.running:
            return False
        self._cancel_requested = True
        proc = self.proc
        timeout = max(0.1, grace_s)
        if proc is not None and hasattr(signal, "SIGUSR2"):
            with contextlib.suppress(ProcessLookupError, OSError):
                proc.send_signal(signal.SIGUSR2)
            # 当 turn() 正在消费 self._events 时，外部取消不抢读队列也不中途改 session_id，
            # 统一等待 turn() 收到 turn/end 后自己清理并轮换会话。
            if self._turn_active and not _from_turn:
                try:
                    await asyncio.wait_for(self._turn_ended.wait(), timeout=timeout)
                    logger.info("harness.turn_cancelled user_id=%s mode=signal", self.user_id)
                    return True
                except TimeoutError:
                    pass
            else:
                deadline = time.monotonic() + timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        msg = await asyncio.wait_for(self._events.get(), timeout=remaining)
                    except TimeoutError:
                        break
                    if (
                        msg.get("method") == "session.event"
                        and (msg.get("params") or {}).get("sessionId") == self.session_id
                        and ((msg.get("params") or {}).get("event") or {}).get("type")
                        == "turn/end"
                    ):
                        self._drain_events()
                        self._rotate_session_id()
                        logger.info("harness.turn_cancelled user_id=%s mode=signal", self.user_id)
                        return True
        await self._stop()
        logger.info("harness.turn_cancelled user_id=%s mode=stop", self.user_id)
        return True

    # ---- stdio 收发 ----

    async def _read_loop(self) -> None:
        """读 stdout 的每一行：response 交给等待者，notification 进事件队列。

        stdout 只有 JSON-RPC 帧（stderr 才是日志），这是 sdk profile 的约定，
        所以这里不需要"过滤噪声"。
        """
        assert self.proc is not None and self.proc.stdout is not None
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            raw = line.decode("utf-8", errors="replace").strip()
            if not raw.startswith("{"):
                continue
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                continue

            message_id = message.get("id")
            if message_id is not None and message_id in self._pending:
                future = self._pending.pop(message_id)
                if not future.done():
                    future.set_result(message)
                continue
            if message.get("method"):
                await self._events.put(message)

        # 进程没了：让所有等待者立刻失败，而不是干等到超时
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(HarnessError("Harness 进程意外退出"))
        self._pending.clear()

    async def _request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self.proc is None or self.proc.stdin is None:
            raise HarnessError("Harness 进程没起来")
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        frame = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        self.proc.stdin.write((json.dumps(frame, ensure_ascii=False) + "\n").encode())
        with contextlib.suppress(Exception):
            await self.proc.stdin.drain()
        try:
            return await asyncio.wait_for(future, timeout=timeout or settings.harness_timeout_s)
        except TimeoutError as exc:
            self._pending.pop(request_id, None)
            raise HarnessError(f"Harness {method} 超时") from exc

    # ---- 一轮对话 ----

    async def turn(self, text: str) -> AsyncIterator[dict[str, Any]]:
        """跑一轮：发 prompt，边收事件边产出，直到 turn/end。

        产出的事件：
          {"type":"tool_call","tool":..,"label":..,"args":{..},"callId":..,"step":int}
          {"type":"tool_result","tool":..,"label":..,"ok":bool,"summary":"..",
           "business_ok":bool|None,"reason":str|None,"callId":..,"ms":int|None,
           "step":int,"arg_keys":[..],"result_chars":int}
          {"type":"telemetry", ...}  # 内部观测（真实 token/step/cache/耗时，不透前端 SSE）
          {"type":"final","text":".."}

        `ms` 用 `callId` 配对 `tool/call` 与 `tool/result` 的时间戳（docs/40 M5），
        前端也用同一个 `callId` 配对，避免并发工具把结果挂到错的步骤上。
        """
        async with self._turn_lock:
            was_warm = self.ready
            start_t0 = time.monotonic()
            await self.ensure_started()
            startup_ms = 0 if was_warm else max(0, int((time.monotonic() - start_t0) * 1000))
            turn_started = time.monotonic()
            self.last_used = turn_started
            self._cancel_requested = False
            self._turn_active = True
            self._turn_ended.clear()
            self._drain_events()
            turn_session_id = self.session_id

            try:
                accepted = await self._request(
                    "session/prompt",
                    {
                        "sessionId": self.session_id,
                        "contentBlocks": [{"type": "text", "text": text}],
                    },
                )
                if "error" in accepted:
                    # 会话被 dsh 侧拒绝（比如 id 撞了）：换一个 id 重来一次
                    logger.warning(
                        "harness prompt rejected user_id=%s error=%s",
                        self.user_id,
                        str(accepted["error"].get("message"))[:120],
                    )
                    self._rotate_session_id()
                    turn_session_id = self.session_id
                    accepted = await self._request(
                        "session/prompt",
                        {
                            "sessionId": self.session_id,
                            "contentBlocks": [{"type": "text", "text": text}],
                        },
                    )
                    if "error" in accepted:
                        raise HarnessError("Harness 没有接这一轮")

                deadline = time.monotonic() + settings.harness_timeout_s
                call_names: dict[str, str] = {}
                call_args: dict[str, dict[str, Any]] = {}
                call_arg_keys: dict[str, list[str]] = {}
                call_steps: dict[str, int] = {}
                # callId -> 工具调用开始时刻，用来给 tool/result 算耗时（docs/40 M5）
                call_times: dict[str, float] = {}
                usage_acc: dict[str, int] = {}
                breaker = turn_budget.ToolCircuitBreaker()
                current_step = 0
                llm_steps = 0
                step_started: float | None = None
                first_step_ms: int | None = None
                first_token_ms: int | None = None
                tool_count = 0
                stop_reason = "completed"
                answer = ""
                streamed_parts: list[str] = []
                last_token_step: int | None = None

                if self._cancel_requested:
                    stop_reason = "aborted"
                    await self._cancel_active_turn(_from_turn=True)
                while not self._cancel_requested:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if self._cancel_requested:
                            stop_reason = "aborted"
                            break
                        raise HarnessError("Harness 这一轮超时了")
                    try:
                        message = await asyncio.wait_for(self._events.get(), timeout=remaining)
                    except TimeoutError as exc:
                        if self._cancel_requested:
                            stop_reason = "aborted"
                            break
                        raise HarnessError("Harness 这一轮超时了") from exc

                    method = message.get("method")
                    params = message.get("params") or {}
                    if params.get("sessionId") != self.session_id:
                        continue

                    if method == "session.delta":
                        delta = str(params.get("text") or "")
                        if not delta:
                            continue
                        if first_token_ms is None:
                            first_token_ms = max(0, int((time.monotonic() - turn_started) * 1000))
                        if (
                            streamed_parts
                            and last_token_step is not None
                            and current_step > last_token_step
                        ):
                            streamed_parts.append("\n\n")
                            yield {"type": "token", "text": "\n\n"}
                        last_token_step = current_step
                        streamed_parts.append(delta)
                        yield {"type": "token", "text": delta}
                        continue

                    if method != "session.event":
                        continue
                    event = params.get("event") or {}
                    kind = event.get("type")
                    data = event.get("data") or {}

                    if kind == "step/start":
                        raw_step = data.get("step")
                        current_step = (
                            int(raw_step) if isinstance(raw_step, int) else current_step + 1
                        )
                        step_started = time.monotonic()
                    elif kind == "tool/call":
                        tool = str(data.get("name") or "")
                        if not tool.startswith("keeper_"):
                            # 工具白名单只认 keeper_*（见 TOOL_LABELS）。dsh 升级带来的新本机
                            # 工具不在 cordis.patch.yml 的 disable 名单里时，会在这里被看见：
                            # 不透给前端、不进审计步骤，只记一条 warning。
                            logger.warning(
                                "非白名单工具被调用 user_id=%s tool=%s", self.user_id, tool
                            )
                            continue
                        call_id = str(data.get("callId") or "")
                        parsed_args = _parse_args(data.get("arguments"))
                        arg_keys = sorted(parsed_args.keys())
                        raw_step = data.get("step")
                        step_no = int(raw_step) if isinstance(raw_step, int) else current_step
                        call_names[call_id] = tool
                        call_args[call_id] = parsed_args
                        call_arg_keys[call_id] = arg_keys
                        call_steps[call_id] = step_no
                        call_times[call_id] = time.monotonic()
                        tool_count += 1
                        logger.info(
                            "harness.tool_call user_id=%s session_id=%s step=%s tool=%s "
                            "call_id=%s arg_keys=%s",
                            self.user_id,
                            self.session_id,
                            step_no,
                            tool,
                            call_id,
                            ",".join(arg_keys) or "-",
                        )
                        yield {
                            "type": "tool_call",
                            "tool": tool,
                            "label": TOOL_LABELS.get(tool, tool),
                            "args": parsed_args,
                            "callId": call_id,
                            "step": step_no,
                        }
                    elif kind == "tool/result":
                        message_body = data.get("message") or {}
                        tool = ""
                        call_id = ""
                        source = message_body.get("source") or {}
                        if isinstance(source, dict) and source.get("callId"):
                            call_id = str(source["callId"])
                            tool = call_names.get(call_id, "")
                        if not call_id:
                            call_id = str(message_body.get("toolCallId") or "")
                            tool = call_names.get(call_id, "")
                        started = call_times.pop(call_id, None)
                        step_no = call_steps.pop(call_id, current_step)
                        arg_keys = call_arg_keys.pop(call_id, [])
                        tool_args = call_args.pop(call_id, {})
                        elapsed_ms = (
                            max(0, int((time.monotonic() - started) * 1000))
                            if started is not None
                            else None
                        )
                        raw_text = _first_text(message_body)
                        business_ok, reason = _business_result(raw_text)
                        written_items = _written_items_from_result(raw_text)
                        ok = not bool(message_body.get("isError"))
                        logger.info(
                            "harness.tool_result user_id=%s session_id=%s step=%s tool=%s "
                            "call_id=%s ok=%s business_ok=%s ms=%s result_chars=%s",
                            self.user_id,
                            self.session_id,
                            step_no,
                            tool,
                            call_id,
                            ok,
                            business_ok,
                            elapsed_ms,
                            len(raw_text),
                        )
                        tool_event: dict[str, Any] = {
                            "type": "tool_result",
                            "tool": tool,
                            "label": TOOL_LABELS.get(tool, tool),
                            "ok": ok,
                            "business_ok": business_ok,
                            "reason": reason,
                            "summary": _summary(tool, raw_text),
                            "callId": call_id,
                            "ms": elapsed_ms,
                            "step": step_no,
                            "arg_keys": arg_keys,
                            "result_chars": len(raw_text),
                        }
                        if written_items:
                            tool_event["written_items"] = written_items
                        yield tool_event
                        if not ok or business_ok is False:
                            tripped, failures = breaker.record_failure(tool, tool_args)
                            if tripped:
                                logger.warning(
                                    "harness.circuit_open user_id=%s session_id=%s tool=%s "
                                    "arg_keys=%s failures=%s",
                                    self.user_id,
                                    self.session_id,
                                    tool,
                                    ",".join(arg_keys) or "-",
                                    failures,
                                )
                                await self._cancel_active_turn()
                                raise CircuitBreakerError(tool=tool, failures=failures)
                        else:
                            breaker.record_success(tool, tool_args)
                    elif kind == "assistant/message":
                        llm_steps += 1
                        if first_step_ms is None:
                            first_step_ms = max(0, int((time.monotonic() - turn_started) * 1000))
                        step_ms = (
                            max(0, int((time.monotonic() - step_started) * 1000))
                            if step_started is not None
                            else None
                        )
                        raw_usage = data.get("usage")
                        step_usage = _accumulate_usage(usage_acc, raw_usage)
                        logger.info(
                            "harness.step_done user_id=%s session_id=%s step=%s step_ms=%s "
                            "input_tokens=%s output_tokens=%s cache_read_tokens=%s "
                            "reasoning_tokens=%s",
                            self.user_id,
                            self.session_id,
                            data.get("step", llm_steps),
                            step_ms,
                            step_usage.get("input_tokens"),
                            step_usage.get("output_tokens"),
                            step_usage.get("cache_read_tokens"),
                            step_usage.get("reasoning_tokens"),
                        )
                        text_now = _answer_text(data.get("message") or {})
                        if text_now:
                            answer = text_now
                    elif kind == "turn/end":
                        stop_reason = (
                            "aborted" if self._cancel_requested else _extract_stop_reason(data)
                        )
                        break
            except (asyncio.CancelledError, GeneratorExit):
                self._turn_active = False
                with contextlib.suppress(Exception):
                    await asyncio.shield(self._cancel_active_turn(_from_turn=True))
                raise
            finally:
                cancelled = self._cancel_requested or stop_reason == "aborted"
                if cancelled and self.running and self.session_id == turn_session_id:
                    self._drain_events()
                    self._rotate_session_id()
                self._turn_active = False
                self._turn_ended.set()

            cancelled = self._cancel_requested or stop_reason == "aborted"
            if cancelled:
                stop_reason = "aborted"
            if not answer and streamed_parts and not cancelled:
                answer = "".join(streamed_parts).strip()

            total_ms = max(0, int((time.monotonic() - turn_started) * 1000))
            self.last_used = time.monotonic()
            telemetry = _build_telemetry(
                usage_acc,
                warm=was_warm,
                startup_ms=startup_ms,
                llm_steps=llm_steps,
                tool_count=tool_count,
                first_step_ms=first_step_ms,
                first_token_ms=first_token_ms,
                total_ms=total_ms,
                stop_reason=stop_reason,
                answer_chars=len(answer),
            )
            logger.info(
                "harness.turn_summary user_id=%s session_id=%s warm=%s startup_ms=%s "
                "steps=%s tools=%s first_token_ms=%s first_step_ms=%s total_ms=%s "
                "stop_reason=%s prompt_tokens=%s completion_tokens=%s total_tokens=%s "
                "cache_read_tokens=%s reasoning_tokens=%s answer_chars=%s",
                self.user_id,
                turn_session_id,
                telemetry["warm"],
                telemetry["startup_ms"],
                telemetry["llm_steps"],
                telemetry["tool_count"],
                telemetry["first_token_ms"],
                telemetry["first_step_ms"],
                telemetry["total_ms"],
                telemetry["stop_reason"],
                telemetry["prompt_tokens"],
                telemetry["completion_tokens"],
                telemetry["total_tokens"],
                telemetry["cache_read_tokens"],
                telemetry["reasoning_tokens"],
                telemetry["answer_chars"],
            )
            yield {"type": "telemetry", **telemetry}
            if cancelled:
                # 已主动中止：不抛 HarnessError，不杀常驻进程，也不降级内置对话
                return
            if not answer:
                raise HarnessError("Harness 没有给出回复")
            yield {"type": "final", "text": answer}

    def _drain_events(self) -> None:
        """丢掉上一轮残留的事件，避免把旧 tool_result 当成这一轮的。"""
        while not self._events.empty():
            self._events.get_nowait()


def _accumulate_usage(acc: dict[str, int], raw_usage: Any) -> dict[str, int | None]:
    """从 dsh `assistant/message.usage` 解析并累加单步 token 用量（绝不伪造 0）。"""
    if not isinstance(raw_usage, dict):
        return {}
    mapping = {
        "inputTokens": "input_tokens",
        "outputTokens": "output_tokens",
        "totalTokens": "total_tokens",
        "cacheReadTokens": "cache_read_tokens",
        "cacheWriteTokens": "cache_write_tokens",
        "reasoningTokens": "reasoning_tokens",
    }
    step_out: dict[str, int | None] = {}
    for src, dst in mapping.items():
        val = raw_usage.get(src)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            step_out[dst] = val
            acc[dst] = acc.get(dst, 0) + val
    return step_out


def _extract_stop_reason(data: Any) -> str:
    """解析 dsh `turn/end.reason.kind`（如 completed / aborted / blocked / error）。"""
    if not isinstance(data, dict):
        return "completed"
    reason = data.get("reason")
    if isinstance(reason, dict) and reason.get("kind"):
        return str(reason["kind"])[:32]
    if isinstance(reason, str) and reason:
        return reason[:32]
    return "completed"


def _build_telemetry(
    usage_acc: dict[str, int],
    *,
    warm: bool,
    startup_ms: int,
    llm_steps: int,
    tool_count: int,
    first_step_ms: int | None,
    total_ms: int,
    stop_reason: str,
    answer_chars: int,
    first_token_ms: int | None = None,
) -> dict[str, Any]:
    """汇总一轮 Harness 细粒度遥测指标（供日志与 agent_runs 落库，不含客户隐私原文）。"""
    prompt_tokens = usage_acc.get("input_tokens")
    completion_tokens = usage_acc.get("output_tokens")
    total_tokens = usage_acc.get("total_tokens")
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens
    return {
        "warm": warm,
        "startup_ms": startup_ms,
        "llm_steps": llm_steps,
        "tool_count": tool_count,
        "first_token_ms": first_token_ms,
        "first_step_ms": first_step_ms,
        "total_ms": total_ms,
        "stop_reason": stop_reason,
        "answer_chars": answer_chars,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cache_read_tokens": usage_acc.get("cache_read_tokens"),
        "cache_write_tokens": usage_acc.get("cache_write_tokens"),
        "reasoning_tokens": usage_acc.get("reasoning_tokens"),
    }


def _parse_args(raw: Any) -> dict[str, Any]:
    """工具参数是 JSON 字符串（模型生成的），解析不成对象就当空参数。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _first_text(message: dict[str, Any]) -> str:
    """工具消息里的正文（通常是 JSON 字符串），只取第一段文本。"""
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            return str(block.get("text") or "")
    return ""


def _answer_text(message: dict[str, Any]) -> str:
    """assistant 消息里的可见正文。

    一份消息可能同时带 reasoning 和 text；reasoning 是给自己看的，
    不该显示给用户，所以只取 `type == "text"` 的块。
    """
    parts = [
        str(block.get("text") or "")
        for block in message.get("content") or []
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "\n".join(part for part in parts if part.strip()).strip()


# ── 进程池：一个用户一个运行时 ─────────────────────────────

_runtimes: dict[int, _Runtime] = {}
_pool_lock = asyncio.Lock()


async def _evict_lru_if_needed(incoming_user_id: int) -> None:
    """进程池达到 HARNESS_MAX_PROCS 时，按 LRU 回收最久未用的空闲进程，防生产机 OOM。"""
    max_procs = max(1, int(settings.harness_max_procs))
    while len(_runtimes) >= max_procs:
        candidates = [
            (uid, rt)
            for uid, rt in _runtimes.items()
            if uid != incoming_user_id and not rt._turn_lock.locked()
        ]
        if not candidates:
            break
        evict_uid, evict_rt = min(candidates, key=lambda item: (item[1].last_used, item[0]))
        await evict_rt._stop()
        _runtimes.pop(evict_uid, None)
        logger.info(
            "harness evicted lru user_id=%s max_procs=%s",
            evict_uid,
            max_procs,
        )


async def _get(user_id: int) -> _Runtime:
    """取（必要时创建）这个用户的运行时。顺手回收别人的闲置进程并守住池上限。"""
    async with _pool_lock:
        now = time.monotonic()
        for other_id, runtime in list(_runtimes.items()):
            if other_id != user_id and runtime.stale(now) and not runtime._turn_lock.locked():
                await runtime._stop()
                _runtimes.pop(other_id, None)

        runtime = _runtimes.get(user_id)
        if runtime is None or runtime.stale(now):
            if runtime is not None:
                await runtime._stop()
                _runtimes.pop(user_id, None)
            await _evict_lru_if_needed(user_id)
            runtime = _Runtime(user_id)
            _runtimes[user_id] = runtime
        return runtime


async def stream_turn(
    user_id: int,
    task: str,
    *,
    session_id: str | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """跑一轮，产出规范化事件。

    `session_id` 由上层生成（= `agent_runs.run_id`），这样审计表里的 session
    和这一轮真正发给 dsh 的 `sessionId` 是同一个值，不用事后去猜属于哪一轮。
    `_Runtime.turn()` 里若被 dsh 拒绝会自己换 id，所以上层收尾时还要用
    `session_id_for()` 取一次最终值。
    """
    runtime = await _get(user_id)
    if session_id:
        runtime.session_id = session_id
    inner = runtime.turn(task)
    try:
        async for event in inner:
            yield event
    except CircuitBreakerError:
        # 熔断内部已优雅取消本轮，不强杀常驻进程，直接向上透传稳定错误码
        raise
    except HarnessError:
        # 这一轮失败就把进程丢掉，下一轮重新起（可能只是进程卡死了）
        await runtime._stop()
        raise
    finally:
        with contextlib.suppress(Exception):
            await inner.aclose()


async def cancel_turn(user_id: int) -> bool:
    """取消指定用户正在执行的 Harness 轮次（无泄漏回收，优先保活常驻进程）。"""
    runtime = _runtimes.get(user_id)
    if runtime is None or not runtime.running:
        return False
    return await runtime._cancel_active_turn()


def session_id_for(user_id: int) -> str | None:
    """这个用户当前运行时的会话 id（可能已被 dsh 拒绝后换过）。"""
    runtime = _runtimes.get(user_id)
    return runtime.session_id if runtime is not None else None


def is_warm(user_id: int) -> bool:
    """这个用户的进程是不是已经在等着了（前端据此决定要不要提示"启动中"）。"""
    runtime = _runtimes.get(user_id)
    return runtime is not None and runtime.ready


async def prewarm(user_id: int) -> None:
    """服务启动/登录/打开助理页时预热：让 Harness 一直保持热启动，用户首轮 0ms 等待。

    失败只记日志，不影响主流程——预热是优化，不是前置条件。
    """
    if not available():
        return
    try:
        runtime = await _get(user_id)
        await runtime.ensure_started()
    except Exception as exc:  # noqa: BLE001 - 预热不许影响主流程
        logger.info("harness prewarm skipped user_id=%s reason=%s", user_id, type(exc).__name__)


def schedule_prewarm(user_id: int) -> None:
    """后台预热，不阻塞当前请求。"""
    if not available() or not settings.harness_prewarm:
        return
    asyncio.create_task(prewarm(user_id))


async def shutdown_all() -> None:
    """应用退出时收掉所有进程，别留下孤儿 Node。"""
    async with _pool_lock:
        for runtime in list(_runtimes.values()):
            await runtime._stop()
        _runtimes.clear()
