# PR Acceptance Record — Keeper `v1.1.8`

- **Branch**: `feat/v1.1.8-efficiency-slo` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 高频效率、移动端容错、桌面分发与 SLO 加固（第一纪元 `v1.1.x` 收官）

## 1. Independent Strict Code Review (`v118-reviewer`) & Debug Zeroing (`v118-debugger` + `v118-integrator`)
- **P0 (1/1 resolved)**: 正确挂载 `persons_batch.router`（位于 `persons.router` 之前）与 `admin_slo.router` 至 `api/router.py`，真实 `app.main:app` 实测通过并补齐 `Person.deleted_at.is_(None)` 过滤。
- **P1 (7/7 resolved + regression tests)**:
  1. `person_batch.py`：升序 `FOR UPDATE` 双行锁防并发互合并死锁，对齐 `MAX_PERSONA_TAGS` 并返回 `dropped_persona_tags`/`note_truncated`。
  2. `slo.py` + `main.py`：`pg_stat_*` 查询包 `raw.begin_nested()` 防权限报错中止事务；挂载 HTTP 耗时中间件实时上报 `record_api_sample`。
  3. `notify.py` + `jobs/daily.py`：ClawBot 兼容现有 `ck_channel_kind` 约束（无需额外迁移），fail-closed 校验 + 异步 DNS；DND 队列改 `0600` `fcntl` 锁文件持久化并挂 5 分钟自动补发任务。
  4. `PersonsListPane.vue`：所有筛选/圈层/关键词变更重置虚拟滚动 `scrollTop`，精确按 `res.circle` 更新圈层计数与 `personsStore.byCircle`。
  5. `OfflineDraftBanner.vue`：`retryAll()` 在异步重试后重读草稿队列仅删成功 ID，杜绝丢失并发新增草稿。
- **P2 (5/5 resolved)**: `desktop-sync-release.yml` 仅对 `release` job 授 `contents: write`；挂载 `SloHealthPanel.vue`（`/admin`）、`OfflineDraftBanner.vue`（`AppShell`）及桌面下载卡片（`SettingsView`）；补齐 4 条 API 文档与 `specs/` 六问。

## 2. Gates & Real Browser QA
- **Backend**: `ruff` (0 errors) · `check_api_docs.py` (**185/185 zero drift**) · `pytest -q` (**1076 passed**).
- **Desktop-Sync**: `pytest -q` (**21 passed**) · `build_package.py --dry-run` OK.
- **Frontend**: `vue-tsc --noEmit` (0 errors) · `vitest` (**30/30 files / 174 passed**) · `vite build` (PWA green).
- **Real Browser QA** (`http://127.0.0.1:5173`, `keeper-e2e`): `/persons` 拼音首字母 `csj` 高亮匹配 `测试甲`、多选批量打标 2 人（200 OK）、查重弹窗（200 OK）、`/settings` 桌面小助手下载卡、`/admin` `SLO 健康` 面板（200 OK，PG 缓存命中率 `99.76%`）全部 **4/4 PASS**；`console.error = 0`、登录后 HTTP `>= 400 = 0`，E2E 已 `--purge` 清场。
