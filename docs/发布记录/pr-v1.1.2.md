# PR Acceptance Record — Keeper `v1.1.2`

- **Branch**: `feat/v1.1.2-calendar-recurrence` → `main` (`--no-ff`)
- **Date**: 2026-12-25
- **Theme**: 日历 × 今日 × 待办三端彻底打通 + 类苹果闹钟/日历重复规则（Migration `0035`）

## 1. Independent Strict Code Review (`reviewer-v112`) & Debug Zeroing (`debugger-v112-2`, `0c8991f`)
- **P0 (2/2 resolved + regression tests)**:
  1. `services/todo.py`：`update_todo_with_next` 增加 `pg_advisory_xact_lock` + `SELECT ... FOR UPDATE`，根治并发双击完成产生重复 `next_todo` 与重复提醒。
  2. `services/event.py`：以 `services/recurrence.py` 替换裸 `rrulestr`，阻断亚日频次/大区间 OOM DoS，修复 `UNTIL=...Z` 与月末 31 日跳过缺陷。
- **P1 (6/6 resolved + regression tests)**:
  1. `RecurrencePicker.vue` / `recurrence.ts` / `ScheduleEditSheet.vue` / `TodoTemplatesSheet.vue`：补齐 `encodeUntilInRrule` 与 `allowNone`，修复日程与模板截断 `recur_end_on` 及“不重复”静默改写。
  2. `ScheduleEditSheet.vue` / `stores/schedule.ts`：编辑重复日程不误改 `occurs_on`，避免删除早期实例并局部刷新 `/events`。
  3. `CalendarView.vue` / `services/event.py`：重复日程拖拽改期确认与整系列同步，`scope="single"` 明确 400 拒绝避免克隆重复实例。
  4. `services/recurrence.py` / `services/todo.py`：`next_occurrence` 传入 `anchor_date=series_root.due_date`，修复 2 月 29 / 月末 / 农历腊月三十跨年漂移。
  5. `services/todo.py` / `stores/schedule.ts`：`scope="all"` 不修改历史 `done` 根待办，自动平移单日 `BYDAY`/`BYMONTHDAY` 并同步未完成兄弟实例日期与提醒策略。
  6. `services/todo.py`：`ensure_daily_template` 使用 `BUSINESS_TZ` 转换 `created_at` 消除 00:00–07:59 UTC 日期偏差。
- **P2 (7/7 resolved)**: 保留 `INTERVAL`/多日 `BYMONTHDAY`、无重复态同步 `referenceDate`、补拉 `today` 新增模板待办、`todayBadge` 排除已完成待办、保留联系人副标题与空值精确判断、移动端隐藏隐形 `+` 按钮、清空 `rrule` 时清理 `lunar`/`recur_end_on` 并对齐 `events.py` `max_length=255`。

## 2. Gates & Real Browser QA
- **DB**: Migration `0035` upgrade/downgrade/upgrade verified on `keeper` & `keeper_test` (`0035 (head)`).
- **Backend**: `ruff check .` (0 errors) · `check_api_docs.py` (**169/169 zero drift**) · `pytest -q` (**962 passed**).
- **Frontend**: `vue-tsc --noEmit` (0 errors) · `vitest` (**21 files / 135 passed**) · `vite build` (PWA green).
- **Real Browser QA** (`http://127.0.0.1:5173`, `keeper-e2e`, Desktop + Mobile `390x844`): **5/5 PASS**, `console.error = 0`, post-login HTTP `>= 400 = 0`, E2E purged.
