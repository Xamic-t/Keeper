# PR Acceptance Record — Keeper `v1.1.6`

- **Branch**: `feat/v1.1.6-flywheel-scripts` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 评测飞轮自动化 + 一键双风格跟进话术

## 1. Independent Strict Code Review (`v116-reviewer`, Gemini Helium High) & Debug Zeroing (`v116-debugger`, `2f7fbd9`)
- **P0**: `0`
- **P1 (6/6 resolved + regression tests)**:
  1. `followup_script.py` & `product_guard.py`：剥离 `对于`/`对`/`于` 前缀提取 `过敏` 词干，彻底封堵 `"对花生过敏"` 漏判。
  2. `data_hub.py`：`_clean_enum_token()` 限制为严格 ASCII `^[a-z0-9_-]+$`，杜绝中文 PII 进入全局 `eval_cases`。
  3. `data_hub.py`：`cluster_eval_candidates()` 仅投影 `user_edits`/`prompt_version`/`model_name`/`created_at`，避免加载 `raw_output`/`parsed_output`。
  4. `rerank.py`：`_validate_rerank_url()` 阻断私网/回环/链路本地/元数据 IP 与非 `http(s)`，夹紧 `timeout_s` 至 `[1.0, 60.0]`。
  5. `data_hub.py`：`promote_eval_candidate()` 服务端派生并校验 `candidate_key`，Savepoint 捕获并发 `IntegrityError`。
  6. `FollowupScriptSheet.vue`：引入 `requestSeq` 防切换人物并发覆盖，文本编辑重置复制/采纳态。
- **P2 (5/5 resolved)**: `record_followup_adoption` 改原子 `jsonb_set`、`rerank.py` 过滤非有限分数、`run_eval.py` 安全转义 Markdown 单元格、`/admin` 面板透出错误态与中文标题、补齐 4 条接口文档与 `TodayView.vue` 待联系卡双风格话术入口。

## 2. Automated Gates
- **Backend**: `ruff` (0 errors) · `check_api_docs.py` (**174/174 zero drift**) · `pytest -q` (**1022 passed**).
- **Frontend**: `vue-tsc --noEmit` (0 errors) · `vitest` (**26/26 files / 163 passed**) · `vite build` (PWA 70 entries, 3.16s).
