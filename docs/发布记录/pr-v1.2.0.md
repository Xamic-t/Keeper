# PR Acceptance Record — Keeper `v1.2.0`

- **Branch**: `feat/v1.2.0-ai-memory-v2` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: AI 记忆库 2.0 + 知识库 2.0 + Harness 2.0 + 实时计量配额引擎（Migration `0037`，零商业定价页）

## 1. Independent Strict Code Review (`v120-reviewer`) & Debug Zeroing (`v120-debugger` + `v120-integrator`)
- **P0 (2/2 resolved)**:
  1. `v120.ts` / `KnowledgeBasePanel.vue` / `api/knowledge_base.py`：100% 对齐 `doc_type`（`markdown|txt|csv|pdf`）、JSON + `multipart/form-data` 上传（≤20MB）、搜索参数 `limit` 与返回结构 `items`/`gate_stats.blocked_taboo`。
  2. `v120.ts` / `api/memory_v2.py`：100% 对齐 `semantic: {active_count, superseded_count, facts}`、`window_days` 与 `{consolidated_count, episodes}`。
- **P1 (7/7 resolved)**: `metering.py` 禁止负 `amount`、全量统计 `knowledge_docs.byte_size` 并对 `tenant_quotas` 加 `FOR UPDATE` 行锁防并发超限；`knowledge_base.py` 收紧 `_SAFE_SUITABILITY_RE` 防误删过敏/不耐条款并加 `begin_nested()` savepoint；`harness_v2.py` 封堵禁忌规避绕过并同步猫禁忌；`replay_agent_runs.py` 经 RLS 真实加载禁忌；`memory_v2.py` 禁止 `superseded_by` 成环与自动覆盖 `taboo`。
- **P2 (4/4 resolved)**: `episodic_memories` 增加 `UNIQUE(user_id, person_id, period_start, period_end)`、统一默认配额 `500k/10M`、挂载 3 组路由与 `/admin`「用量与配额」及 `/products`「私有知识库」面板。

## 2. Gates, 7-Suite Baseline & Real Browser QA
- **DB**: Migration `0037` verified `0036 → 0037 → 0036 → 0037 (head)` on `keeper_test` & `0037 (head)` on `keeper`.
- **Backend**: `ruff` (0 errors) · `check_api_docs.py` (**197/197 zero drift**) · `pytest -q` (**1143 passed**) · `replay_agent_runs.py` (`4/4`, `token_reduction=70.18%`, `cache_hit=84.98%`, `taboo_violations=0`).
- **7-Suite Golden Baseline (PG runs #40–#56, Taboo Veto `0.0%`)**: `rag` 1.0000/0.9286 · `sensing` 0.9062 · `harness` 1.0000 · `extraction` 1.0000 · `preference` 0.9500 · `memory_conflict` 1.0000 · `knowledge_rag` 1.0000.
- **Frontend**: `vue-tsc` (0 errors) · `vitest` (**31 files / 177 passed**) · `vite build` (PWA 73 entries).
- **Real Browser QA** (`http://127.0.0.1:5173`, `keeper-e2e`): `/products` 私有知识库上传（201）与 `hybrid_rrf` 检索（200）、`/admin` 用量与配额（200，零商业定价）、`/admin` 7 套件评测中台（200）全部 **4/4 PASS**；`console.error = 0`、登录后 HTTP `>= 400 = 0`，E2E 已清场。
