# 10 · 待办板块 Spec

> 对应文件：`services/recurrence.py`、`services/todo.py`、`services/todo_template.py`、`api/todos.py`、`api/todo_templates.py`
> 计划：**W10 / v1.1.2**
> 依赖：`todos`、`todo_templates`、`todo_reminders`、`reminders`

---

## 1. 这个板块解决什么问题

**一句话**：把"要做的事"记下来，勾掉。

三个约束：

**① 待办可以不挂人。** "回复昨天的私信"不属于任何人。所以 `person_id` 可空。
**② 删人不删任务。** 唯一用 `SET NULL` 的业务表——任务本身还有意义，只是失去归属。
**③ 错了也无所谓。** 待办不设确认队列（对应宪法原则三的例外：待办错了删掉就行）。

---

## 2. 流程

```
新增（三个来源）
  ├─ 用户手动输入
  ├─ 每日固定模板（下播 SOP）
  └─ 从提醒转过来（source='reminder', source_id=提醒id）
  ↓
列表（按 due_date 排序，未完成的在前）
  ↓
勾选 → status='done', done_at=now
```

---

## 3. 数据流

| 操作 | 读 | 写 |
|---|---|---|
| 列表 | `todos` | — |
| 新增 | — | `todos` |
| 勾选 | `todos` | `todos.status`、`done_at` |
| 删除 | `todos` | `todos` |

---

## 4. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `validate_rrule` | 校验并规范化 RFC 5545 重复规则子集 | `create_todo` / `update_todo_with_next` / `create_template` / `update_template` / `create_event` / `update_event` |
| `matches_date` | 判断目标日期是否命中重复规则（含农历与截止日） | `ensure_daily_template` |
| `next_occurrence` | 计算重复任务完成后的下一次日期（支持 `anchor_date` 防漂移，遵守 COUNT / UNTIL / recur_end_on） | `update_todo_with_next` |
| `expand_occurrences` | 在日期区间内有界展开重复规则（支持月末钳位、`UNTIL=...Z` 与 `max_items` 截断） | `services/event._expand_rrule` |
| `describe_rrule_zh` | 把 RRULE 转成简洁中文描述 | 后端/前端展示辅助与测试 |
| `validate_due_time` | 校验 `"HH:MM"`（00:00–23:59）时间格式 | `create_todo` / `update_todo_with_next` |
| `list_todos` | 按状态和日期查 | `GET /api/todos` |
| `create_todo` | 新增（含重复规则与时间） | `POST /api/todos` |
| `update_todo` | 改内容 / 勾选（返回 `Todo` 兼容旧调用） | `services/` 单测与内部调用 |
| `update_todo_with_next` | 改内容 / 勾选（支持 `scope: single\|all`，完成重复任务幂等派生下一期） | `PATCH /api/todos/{id}` |
| `delete_todo` | 删除 | `DELETE /api/todos/{id}` |
| `ensure_daily_template` | 今日模板任务补齐（按 `rrule` 过滤命中当日的模板并复制 `rrule`/`person_id`） | `GET /api/today` |
| `create_template` | 新增模板（含 `rrule` 默认 `FREQ=DAILY` 与 `person_id`） | `POST /api/todo-templates` |
| `update_template` | 改模板（含 `rrule` / `person_id`） | `PATCH /api/todo-templates/{id}` |

---

## 5. 逐函数六问

---

#### `list_todos(session, status: str | None, due_before: date | None) -> list[Todo]`

1) **WHAT** —— 查待办，默认只返回未完成的。
2) **WHO** —— `GET /api/todos`、`services/today`。
3) **INPUT** —— `status`（默认 `open`）、`due_before`（可选）。
4) **OUTPUT** —— 按 `due_date` 升序（空的排最后）。
5) **HAPPY** —— `WHERE status='open'` + 可选条件 → 排序返回
6) **EDGE** ——
   - 无数据 → 空列表 + 200
   - `status='all'` → 不过滤

---

#### `create_todo(session, user_id, payload: TodoCreate) -> Todo`

1) **WHAT** —— 新增一条待办。
2) **WHO** —— `POST /api/todos`、`services/reminder.to_todo`。
3) **INPUT** —— `title, detail?, due_date?, person_id?, source?, ai_reason?`。
4) **OUTPUT** —— 新建的 `Todo`。
5) **HAPPY** —— 校验 → insert → commit
6) **EDGE** ——
   - `title` 为空 → Pydantic 拦
   - `person_id` 不属于自己 → 404
   - `source='ai'` 时 `ai_reason` 应非空（可空但建议有）

---

#### `update_todo(session, todo_id, payload: TodoUpdate) -> Todo`

1) **WHAT** —— 改内容或勾选完成。
2) **WHO** —— `PATCH /api/todos/{id}`。
3) **INPUT** —— 只含要改的字段。
4) **OUTPUT** —— 更新后的 `Todo`。
5) **HAPPY** ——
   - `status` 改成 `done` → 同时写 `done_at=now`
   - `status` 改成 `open` → `done_at=None`
   - 逐字段 setattr
6) **EDGE** ——
   - `done → open` 允许（用户点错了要能改回来）
   - `dropped` 是"不做了"，与 `done` 区分
   - 空 payload → 返回原对象

---

#### `validate_rrule(rrule: str) -> str`

1) **WHAT** —— 校验并规范化 RFC 5545 RRULE 子集字符串。
2) **WHO** —— `create_todo`、`update_todo_with_next`、`create_template`、`update_template`。
3) **INPUT** —— `rrule: str`（支持 `FREQ=DAILY|WEEKLY|MONTHLY|YEARLY`、可选 `INTERVAL`、`BYDAY`、`BYMONTHDAY`、`COUNT`、`UNTIL`）。
4) **OUTPUT** —— 规范化大写 RRULE 字符串。
5) **HAPPY** —— 解析键值对 → 校验取值范围与频率兼容性 → 规范化输出。
6) **EDGE** —— 空串、未知键、非法 `FREQ`/`BYDAY`/`BYMONTHDAY`、`INTERVAL<=0`、`COUNT<=0`、非法 `UNTIL` → 抛 `AppError(VALIDATION_ERROR, 400)`。

---

#### `matches_date(rrule, target_date, anchor_date, lunar=False, recur_end_on=None) -> bool`

1) **WHAT** —— 判断 `target_date` 是否命中从 `anchor_date` 起算的重复规则。
2) **WHO** —— `ensure_daily_template` 及重复调度逻辑。
3) **INPUT** —— `rrule: str`、`target_date: date`、`anchor_date: date`、`lunar: bool`、`recur_end_on: date | None`。
4) **OUTPUT** —— `bool`。
5) **HAPPY** —— 按 `DAILY/WEEKLY/MONTHLY(月末安全钳位)/YEARLY(公历或 lunar-python 农历)` 判断日期命中，同时校验 `UNTIL`/`recur_end_on`/`COUNT`。
6) **EDGE** —— `target_date < anchor_date` 返回 `False`；超过 `recur_end_on` 或 `UNTIL` 返回 `False`；月末 31 号在 2/4/6/9/11 月自动钳位至当月最后一天；农历闰月缺失安全回退至常规月、30 日小月钳位至 29 日。

---

#### `next_occurrence(rrule, current_date, lunar=False, recur_end_on=None, occurrence_count=1, anchor_date=None) -> date | None`

1) **WHAT** —— 计算完成当前实例后下一次应发生的日期。
2) **WHO** —— `update_todo_with_next`。
3) **INPUT** —— `rrule: str`、`current_date: date`、`lunar: bool`、`recur_end_on: date | None`、`occurrence_count: int`、`anchor_date: date | None`。
4) **OUTPUT** —— 下一期 `date`，若已达 `COUNT` / `UNTIL` / `recur_end_on` 上限则返回 `None`。
5) **HAPPY** —— 依据频率与原始锚点 `anchor_date` 推进到严格大于 `current_date` 的下一有效日期并校验终止边界。
6) **EDGE** —— `occurrence_count >= COUNT` 返回 `None`；推进后超过 `recur_end_on` 或 `UNTIL` 返回 `None`；公历 2/29、无 `BYMONTHDAY` 月末 31 日、农历大月 30 日与闰月始终基于 `anchor_date` 钳位不漂移。

---

#### `expand_occurrences(rrule, anchor_date, start, end, *, lunar=False, recur_end_on=None, max_items=500) -> list[date]`

1) **WHAT** —— 在 `[start, end]` 区间内有界展开重复规则，用于日历事件渲染。
2) **WHO** —— `services/event._expand_rrule`。
3) **INPUT** —— `rrule: str`、`anchor_date: date`、`start: date`、`end: date`、`lunar: bool`、`recur_end_on: date | None`、`max_items: int`。
4) **OUTPUT** —— 区间内有序公历 `date` 列表（最多 `max_items` 条）。
5) **HAPPY** —— 经 `parse_rrule` 校验后按频率跳跃/步进生成日期，遇到 `bound` / `COUNT` / `max_items` 立即停止。
6) **EDGE** —— `end < start` 或 `end < anchor_date` 返回空列表；`UNTIL=...Z` 正常解析为日期不抛时区异常；`BYMONTHDAY=31` 按当月天数钳位。

---

#### `describe_rrule_zh(rrule, lunar=False, recur_end_on=None) -> str`

1) **WHAT** —— 生成可读的中文重复规则摘要（如「每个工作日」「每月 31 日」「每年（农历）」）。
2) **WHO** —— 展示辅助与单测验证。
3) **INPUT** —— `rrule: str | None`、`lunar: bool`、`recur_end_on: date | None`。
4) **OUTPUT** —— 中文描述字符串。
5) **HAPPY** —— 组合频率、星期/日期、农历标识及次数/截止日后缀。
6) **EDGE** —— `rrule` 为空返回「不重复」。

---

#### `validate_due_time(due_time: str | None) -> str | None`

1) **WHAT** —— 校验待办当日时间 `"HH:MM"`（00:00–23:59）。
2) **WHO** —— `create_todo`、`update_todo_with_next`。
3) **INPUT** —— `due_time: str | None`。
4) **OUTPUT** —— 合法 `"HH:MM"` 或 `None`。
5) **HAPPY** —— 匹配 24 小时制正则后原样返回。
6) **EDGE** —— `24:00`、`9:00`、`12:60` 等非法格式抛 `AppError(VALIDATION_ERROR, 400)`。

---

#### `update_todo_with_next(session, todo_id, changes, scope="single") -> tuple[Todo, Todo | None]`

1) **WHAT** —— 修改待办或勾选完成；支持 `scope="single"|"all"` 批量更新系列；完成重复待办时保留历史记录并幂等派生下一期。
2) **WHO** —— `PATCH /api/todos/{id}`（`update_todo` 委托本函数并返回 `todo`）。
3) **INPUT** —— `todo_id`、`changes`（支持 `rrule`/`lunar`/`recur_end_on`/`due_time` 等）、`scope: Literal["single", "all"]`。
4) **OUTPUT** —— `(updated_todo, next_todo)`。
5) **HAPPY** ——
   - `scope="all"`：仅同步更新所有 `status='open'` 兄弟实例（绝不篡改已完成的 `done` 历史根任务）的 `title`/`detail`/`rrule`/`lunar`/`recur_end_on`/`due_time`/`person_id`/`remind_policy`/`remind_offsets`，并在 `due_date` 移动时按偏移平移所有 `open` 实例的 `due_date`（未显式改 `rrule` 时同步调整单值 `BYDAY`/`BYMONTHDAY`）；
   - `status` 由非 `done` 变为 `done` 且含 `rrule`（非 `source='template'`）：在 `pg_advisory_xact_lock(hashtext('todo_recur'), series_root_id)` + `SELECT ... FOR UPDATE` 保护下保留当前已完成记录，以系列根任务 `due_date` 为 `anchor_date` 按 `next_occurrence` 幂等创建下一期（`parent_todo_id = todo.parent_todo_id or todo.id`）并铺好提醒计划，返回 `(todo, next_todo)`。
6) **EDGE** ——
   - 重复对已 `done` 待办再设 `status='done'` → 幂等，不重复派生，`next_todo=None`；
   - 已存在同系列同日期后续实例 → 幂等不重复创建；
   - 超过 `COUNT` / `UNTIL` / `recur_end_on` → 不再派生，`next_todo=None`。

---

#### `create_template` / `update_template`（`services/todo_template.py`）

1) **WHAT** —— 创建或修改待办模板，支持 `rrule`（默认 `FREQ=DAILY`）与可选 `person_id`。
2) **WHO** —— `POST /api/todo-templates`、`PATCH /api/todo-templates/{id}`。
3) **INPUT** —— `title, detail?, position?, is_active?, rrule?, person_id?`。
4) **OUTPUT** —— `TodoTemplate`。
5) **HAPPY** —— `validate_rrule` 校验规则、校验 `person_id` 存在（RLS 下不可见返回 404）后入库。
6) **EDGE** —— `rrule` 非法返回 400；`person_id` 跨用户或不存在返回 404；显式传 `person_id=None` 清空归属。

---

#### `ensure_daily_template(session, user_id, today: date) -> int`

1) **WHAT** —— 如果今天的固定模板任务还没生成，按各模板的 `rrule` 筛选命中 `today` 的启用模板并补上。
2) **WHO** —— `services/today.get_today`。
3) **INPUT** —— `user_id`、今天。
4) **OUTPUT** —— 新建条数。
5) **HAPPY** ——
   - 事务级 advisory lock 保护下，将过期未完成模板置 `dropped`；
   - 查今天是否已有 `source='template'` 的任务，已有则返回 0；
   - 否则遍历启用模板，调用 `matches_date(tpl.rrule, today, anchor)`，仅命中者生成待办并复制 `rrule` 与 `person_id`（`source_id=None` 避免多天撞唯一约束）。
6) **EDGE** ——
   - 已有 → 返回 0（幂等）
   - 当日无匹配模板（如仅有周一模板而今天周二）→ 返回 0

---

## 6. 验收标准

| # | 检查 | 怎么验 |
|---|---|---|
| 1 | 勾选后 today 页消失 | 勾掉一条，刷新今日页 |
| 2 | 删人后任务还在 | 删人，查 todos 里该任务 `person_id` 变 NULL |
| 3 | 模板不重复生成 | 一天内多次打开今日页，模板任务只有一份 |
| 4 | 提醒转待办不重复 | 同一条提醒点两次，第二次 409 |

---

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-10-28 | v1.0 | 首版 |
| 2026-12-25 | v1.1 | v1.1.2：新增 `services/recurrence.py`、`todos` 重复规则与 `due_time`/`scope`/`next_todo` 派生、`todo_templates` 周期 `rrule` 与 `person_id` |
