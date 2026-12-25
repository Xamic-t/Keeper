# PR Acceptance Record — Keeper `v1.1.4`

- **Branch**: `feat/v1.1.4-harness-speed` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 【评测驱动第 1 轮】Harness 提速翻倍 + Prompt 精准度迭代

## 1. Independent Strict Code Review (`v114-reviewer`, Gemini Helium High) & Debug Zeroing (`v114-debugger`, `37d606d`)
- **P0**: `0`
- **P1 (3/3 resolved + 4 regression tests)**:
  1. `services/harness.py`：引入 `_cancel_requested`/`_turn_active`/`_turn_ended` 协同取消机制，消除 `cancel_turn()` 与 `turn()` 竞争 `self._events.get()`，取消时正常返回 `stop_reason="aborted"` 不误杀 `dsh` 或降级。
  2. `services/harness.py`：新增 `_rotate_session_id()`，在替换 `session_id` 前清理旧会话磁盘文件，消除 D-10 磁盘泄漏。
  3. `services/assistant_stream.py`：显式跟踪 `completed` 并捕获 `CancelledError`/`GeneratorExit`，确保客户端断开时准确落库 `stop_reason="aborted"`。
- **P2 (4/4 resolved)**: `conversation.py` 近 12 个月 `ledger_12m` 改由 SQL 精确聚合+业务时区日期差；`AssistantChatView.vue` 按请求 `WeakSet<AbortController>` 隔离停止态并展示 `event.message`；`harness_suite.py` 统一 `status` 默认 `confirmed`；`v4_harness_task.md`/`v5_assistant.md` 明确无宠物禁忌限定。
- **Docs & Legacy Pins**: 同步 `GET /api/assistant/persons/{person_id}/brief`、`TOOL_CIRCUIT_OPEN` 至接口文档与响应规范，更新旧单测版本断言。

## 2. Live Eval & Automated Gates
- **Eval (`docs/评测记录/AI引擎迭代实验台账.md`, PG runs #37–#39, spend ¥0.58)**:
  - `harness-v4-live`: **pass@1 `0.7857 → 1.0000` (28/28)** · **Judge `3.54 → 4.59`** · p95 `-19.8%` · warm **TTFT `682ms` (< 1s)** · **Taboo Veto `0.0%`**.
- **Gates**: `ruff` (0 errors) · `check_api_docs.py` (**170/170 zero drift**) · `node --check` OK · `pytest -q` (**975 passed**) · Frontend `vue-tsc` + `vitest` (**159 passed**) + `vite build` green.
