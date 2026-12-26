# PR Acceptance Record — Keeper `v1.2.2`

- **Branch**: `feat/v1.2.2-eval-tune-r2` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 【评测驱动 `v1.2.0` 第 2 轮调优 · 第二纪元收官】需求感知 EU 边界校准 + `v5_reminder.md` + Harness 2.0 多意图路由精调

## 1. Thinking-Layer Diagnosis & Strict Review (`Gemini Neon High`) + Execution Zeroing (`Gemini Helium High`)
- **Diagnosis (`v122-diagnostician`, `#110`)**: 定位 Horvitz EU `c_ask` 未随推送疲劳缩放与 `harness_v2` 路由/前缀稳定性问题并由 `v122-executor` (`d756b67`) 落地。
- **Independent Review (`v122-reviewer`, `#114`) & Debug (`v122-debugger`, `d0daeba`)**:
  - **P0**: `0`
  - **P1 (3/3 resolved + regression tests)**:
    1. `harness_v2.py`：写操作正则跨标点 `.{0,16}` 改为 `[^，。？！；\n]{0,16}` 并要求显式写动词，送礼正则改为 `送[^，。？！]{1,3}礼(?!金)` 防止误触 `建议`/`忘记`/`送礼金`。
    2. `sensing_suite.py` & `replay_sensing.py`：夹紧 `salience`/`hazard ∈ [0,1]` 与 `recent_pushes >= 0`，杜绝负推送或越界概率翻转决策。
    3. `harness_v2.py`：`route_model_tier` 对未在定价表的 `settings.vision_model` 安全回退 `FAST_TIER_MODEL_DEFAULT`。
  - **P2 (3/3 resolved)**: `replay_agent_runs.py` 补齐 `general` 映射与 `system_prompt_tokens` 使 `multi_intent_tool_orchestration` 真实生效；`harness_v2.py` 修复 `query=None` `AttributeError`；`v5_reminder.md` 对固定日历事件豁免忙事清空。

## 2. 7/7 Golden Eval Suites & Final Full Gates
- **7/7 Golden Suites (PG runs #110–#124, Taboo Veto `0.0%` across all)**:
  - `rag`: **`1.0000`** · `sensing`: **`0.9062 → 1.0000`** · `harness`: **`1.0000`** · `extraction`: **`1.0000`** · `preference`: **`1.0000`** · `memory_conflict`: **`1.0000`** · `knowledge_rag`: **`1.0000`**
- **Replay**: `replay_agent_runs.py --builtin-sample` (`4/4`, `taboo_violations=0`, `cache_hit=83.11%`, `savings_ratio=26.85%`).
- **Full Repo Gates**:
  - **DB**: `0037 (head)` on `keeper` & `keeper_test`
  - **Backend**: `ruff` (0 errors) · `check_api_docs.py` (**197/197 zero drift**) · `pytest -q` (**1171 passed**)
  - **Frontend**: `vue-tsc` (0 errors) · `vitest` (**31 files / 177 passed**) · `vite build` (PWA 73 entries, 3.14s)
  - **Desktop-Sync**: `pytest -q` (**21 passed**)
