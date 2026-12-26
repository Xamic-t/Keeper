# PR Acceptance Record — Keeper `v1.1.7`

- **Branch**: `feat/v1.1.7-trash-sample` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 30 天软删除回收站 + 5 秒撤销 + 严格隔离新手样板间 + 月度维护简报（Migration `0036`）

## 1. Independent Strict Code Review (`v117-reviewer`) & Debug Zeroing (`v117-debugger` + `v117-integrator`)
- **P0 (3/3 resolved + regression tests)**:
  1. 挂载 `trash_sample.router` 至 `api/router.py`，在 `person`/`facts`/`event`/`todo`/`product`/`ledger`/`today`/`reminder`/`export`/`data_export`/`rag` 全链路增加 `deleted_at.is_(None)` 过滤，并在 `jobs/daily.py` 调度 `purge_expired_trash`。
  2. `clear_sample_workspace` 针对 `Person`（10 张子表）与 `Product`（`inferred_preferences`）增加 CASCADE 防护，确保绝不误删真实业务数据。
  3. `purge_expired_trash` 增加 `_purge_guard_clauses()`，跳过仍含活跃子记录的到期父表行。
- **P1 (3/3 resolved)**: 共享预览与清空可删谓词保证条数 100% 一致；`UndoToast.vue` 加 `requestToken` 防竞态与错误态倒计时恢复；月度简报排除软删父人物并改用 `confirmed_at`/`created_at`/`sent_at`。
- **P2 (resolved)**: 对齐 `.impeccable.md` 配色/圆角/`tabular-nums`，`GET /api/trash` 返回真实总数 `count_trash()`，默认月份对齐 `Asia/Shanghai`。

## 2. Gates & Real Browser QA
- **DB**: Migration `0036` verified `0035 → 0036 → 0035 → 0036 (head)` on `keeper_test` & `0036 (head)` on `keeper`.
- **Backend**: `ruff` (0 errors) · `check_api_docs.py` (**181/181 zero drift**) · `pytest -q` (**1045 passed**).
- **Frontend**: `vue-tsc --noEmit` (0 errors) · `vitest` (**28/28 files / 169 passed**) · `vite build` (PWA green).
- **Real Browser QA** (`http://127.0.0.1:5173`, `keeper-e2e`): 月度维护简报、样板间加载 16 条 -> 预览弹窗精确匹配 -> 清空后 3 位真实档案 100% 保留、30 天回收站渲染及档案页双风格话术全部 PASS；`console.error = 0`、登录后 HTTP `>= 400 = 0`，E2E 已 `--purge` 清场。
