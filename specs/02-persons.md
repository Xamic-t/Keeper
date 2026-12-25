# 02 · 人板块 Spec

> 对应文件：`services/person.py`、`api/persons.py`
> 计划：**W2**
> 依赖：`persons` + `relationships` 表（W1 已建）

---

## 1. 这个板块解决什么问题

**一句话**：系统里所有"人"的入口——列表怎么看、档案怎么建、关系怎么改、删掉怎么清。

三个产品约束决定它的形状：

**① 列表和对象是两个东西。** 列表是**给人扫的**（一行一个人，6 个字段，带分页）；对象是**给人读的**（聚合了关系、标签、统计）。这两个用不同的响应模型，不能混。

**② 建人必须同时建关系。** `persons` 和 `relationships` 是 1:1。只建一半，后面查档案会拿到空关系，整个画像都是坏的。所以**两个 insert 必须在同一事务**。

**③ 删人是真删。** 用户要求"全删不留痕"。删一个人 → 级联 10 张表 + 删文件，**唯一例外是待办**（任务留着，只是没了归属）。

**④ 老客 Excel/CSV 批量导入必须经人工预览确认。** 支持下载模板、上传 `.xlsx`/`.csv`（≤5MB / ≤500 行）、自动映射称呼/别名/圈层/角色/生日/禁忌/预算/备注并与已有 confirmed 联系人查重（精确昵称或别名命中），预览阶段零写库，必须由用户逐条核对选择「新建 / 合并补全 / 跳过」后才经 `POST /api/persons/import/confirm` 单事务落库。

---

## 2. 业务流程

### 2.1 列表

```
GET /api/persons?page=1&size=20&keyword=王
      ↓
① get_session → 认证 + SET LOCAL（RLS 生效）
      ↓
② Pydantic 校验 page≥1、size≤100
      ↓
③ service：select persons（RLS 自动过滤，不写 where user_id）
      ↓
④ 同条件 count(*) → meta.total
      ↓
⑤ 转成 PersonListItem（6 个字段）
      ↓
{ "data": [...], "meta": {total, page, size, total_pages, has_next} }
```

### 2.2 建人

```
POST /api/persons  {nickname: "王姐", roles: ["ge_jie"]}
      ↓
① Pydantic 校验 nickname 1-50、roles 在枚举内
      ↓
② service.create_person：
   ┌─ 事务开始
   │   insert persons
   │   insert relationships（person_id = 新 id，roles 来自请求）
   └─ 事务提交
      ↓
③ 201 + Location: /api/persons/21
```

### 2.3 删人

```
DELETE /api/persons/19
      ↓
① 校验人存在且属于自己（RLS 保证后者）
      ↓
② 查出该人所有 raw_inputs.file_path
      ↓
③ 事务：DELETE persons → 级联 10 张表
      ↓
④ 事务提交后：删磁盘文件（**不能在事务里**）
      ↓
204 No Content
```

---

## 3. 数据流

| 操作 | 读 | 写 |
|---|---|---|
| 列表 | `persons`、`relationships` | — |
| 详情 | `persons`、`relationships`、`tags`、`facts`(count)、`ledger`(count)、`events`(count)、`todos`(count) | — |
| 建人 | `persons` | `persons`、`relationships` |
| 改人 | `persons` | `persons` |
| 改关系 | `relationships` | `relationships` |
| 删人 | `persons`、`raw_inputs` | 级联删 10 张表 + 文件 |

---

## 4. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `list_persons` | 分页查人，带关键词搜索 | `GET /api/persons` |
| `get_person_detail` | 聚合档案（人+关系+标签+计数） | `GET /api/persons/{id}` |
| `create_person` | 建人 + 建关系（同一事务） | `POST /api/persons` |
| `update_person` | 改身份信息 | `PATCH /api/persons/{id}` |
| `update_relationship` | 改关系状态 | `PATCH /api/persons/{id}/relationship` |
| `count_circles` | 统计已确认联系人的核心圈/泛客池人数 | `GET /api/persons` |
| `update_circle` | 切换联系人圈层（`core` / `pool`） | `PATCH /api/persons/{id}/circle` |
| `advance_last_interaction` | 推进关系最近联系时间（只前进不倒退） | `extract.persist_candidates`、`ingest.assign_person` |
| `circle_promotion.list_promotion_candidates` | 扫描泛客池升格提示候选（三大信号 + 30 天冷却） | `GET /api/persons/promotion-candidates` |
| `circle_promotion.dismiss_promotion` | 暂不关注某泛客升格提示（写 30 天冷却与最高收款额） | `POST /api/persons/{id}/promotion-dismiss` |
| `delete_person` | 级联删 + 删文件 | `DELETE /api/persons/{id}` |
| `data_export.neutralize_csv_cell` | 对 CSV/表格单元格做公式注入中和（拦截 `= + - @ \t \r \n`） | `data_export.render_csv_table` / 导出渲染器 |
| `data_export.render_csv_table` | 将表头与多行数据渲染为防公式注入的 RFC 4180 CSV 文本 | `data_export` 表格导出与单测 |
| `data_export.export_person_dossier` | 导出单人完整私域记忆档案（Markdown / JSON 附件，严格 RLS） | `GET /api/persons/{person_id}/export` |
| `data_export.export_user_backup` | 导出当前用户全量个人业务数据备份（JSON / Markdown，可选确定性脱敏） | `GET /api/settings/export-data` |
| `person_batch.batch_update_persons` | 批量增删已确认联系人的 `persona_tags` 或切换圈层（`core`/`pool`） | `POST /api/persons/batch` |
| `person_batch.find_duplicate_persons` | 扫描当前账号下疑似重复的已确认联系人对并推荐主档案 | `GET /api/persons/duplicates` |
| `person_batch.merge_persons` | 单事务无损合并重复联系人（升序 `FOR UPDATE` 行锁 + 全子表迁并 + 溢标签/截断提示） | `POST /api/persons/merge` |

---

## 5. 逐函数六问

### 5.1 `services/person.py`

---

#### `list_persons(session, *, offset: int, limit: int, keyword: str | None = None) -> tuple[list[PersonSummary], int]`

1) **WHAT** —— 按关键词分页查人，返回当页数据和总数。
2) **WHO** —— `api/persons.list_persons`。
3) **INPUT** ——
   - `session`：带 RLS 的会话
   - `offset` / `limit`：由 `deps.Pagination` 算好后传进来（size 已限 1-100）
   - `keyword`：可选，1-50 字符，模糊匹配 `nickname` 和 `aliases`
4) **OUTPUT** —— `(当页 Person 列表, 总数)`。**列表可能为空，总数可能是 0**。
5) **HAPPY** ——
   - 构造 `select(Person)`
   - 有 keyword → `.where(Person.nickname.ilike(f"%{keyword}%"))`
   - `.order_by(Person.updated_at.desc())`
   - `.offset(pagination.offset).limit(pagination.size)`
   - 执行 → 拿到列表
   - 同条件 `count(*)` → 总数
   - 返回元组
6) **EDGE** ——
   - 无数据 → 返回 `([], 0)`，**不是 404**
   - keyword 为空串 → 当作无关键词
   - keyword 含 `%` 或 `_` → **要转义**，否则会被当通配符
   - **不写 `where user_id`** —— RLS 会加
   - `count(*)` 也会被 RLS 过滤，得到的正是"你自己的数量"

---

#### `get_person_detail(session, person_id: int) -> PersonDetail`

1) **WHAT** —— 一次查询拿到档案页需要的全部数据。
2) **WHO** —— `api/persons.get_person`。
3) **INPUT** —— `person_id` 正整数。
4) **OUTPUT** —— 聚合对象：`person` + `relationship` + `tags` + `counts`。
5) **HAPPY** ——
   - 查 `persons` → 不存在抛 `AppError(NOT_FOUND, 404)`
   - 查 `relationships`（person_id 唯一，必有）
   - 查 `tags`（未过期的）
   - 四个 `COUNT(*)`：facts / ledger / events / todos
   - 组装返回
6) **EDGE** ——
   - **不存在和越权返回同一个 404**（不区分，防泄露）
   - `relationship` 缺失（数据不一致）→ 抛 500，**不要静默补**
   - `counts` 用 `COUNT(*)`，**不要加载全量再 len()**
   - tags 过滤 `expires_at IS NULL OR expires_at > now()`

---

#### `create_person(session, user_id: int, *, nickname: str, roles: list[str], aliases=None, platform_ids=None, note=None) -> PersonSummary`

1) **WHAT** —— 建一个人，同时建他对应的关系记录。
2) **WHO** —— `api/persons.create_person`。
3) **INPUT** ——
   - `user_id`：当前用户（写操作必须显式传）
   - 其余字段就是 `PersonCreate` 拆开的入参（见第 5 节末"W2 实现说明"）
4) **OUTPUT** —— `PersonSummary`（person + relationship，tags 为空列表）。
5) **HAPPY** ——
   - `session.add(Person(...))`
   - `await session.flush()` 拿到 person.id
   - `session.add(Relationship(person_id=person.id, roles=roles))`
   - `await session.commit()`
   - 返回 `PersonSummary`
6) **EDGE** ——
   - **两个 insert 必须在同一事务**，第二个失败要回滚第一个
   - 为什么不是 `async with session.begin():` —— 见第 5 节末"W2 实现说明"：session 在
     `get_session` 里已经因为要下发 RLS 变量而开启了事务，再 `begin()` 会直接报错
   - `roles` 为空数组 → 默认 `["ge_jie"]`（Pydantic 层给默认值）
   - `nickname` 重复 → **允许**（可能有两个"王姐"），不加唯一约束
   - `user_id` 非法（外键不存在）→ 抛 500，不该发生（来自登录态）

---

#### `update_person(session, person_id: int, changes: dict[str, Any]) -> PersonSummary`

1) **WHAT** —— 改人的身份信息（昵称、别名、联系方式、备注）。
2) **WHO** —— `api/persons.update_person`。
3) **INPUT** —— `person_id`；`changes` 是 `PersonUpdate.model_dump(exclude_unset=True)`（PATCH 语义）。
4) **OUTPUT** —— 更新后的 `PersonSummary`。
5) **HAPPY** ——
   - 查 person → 不存在 404
   - 按白名单过滤 `changes`（`nickname/aliases/platform_ids/contact/note`）
   - `update(...).returning(Person)` 一条语句改完并拿回新行
   - 提交前把 tags / relationship 查好（提交后 RLS 变量已失效）
   - commit → 返回
6) **EDGE** ——
   - 空 changes → 直接返回原对象（不报错）
   - **不能改 `user_id`**（白名单里没有）
   - `note` 传 null 表示清空；其他字段传 null 视为没传（列本身 NOT NULL）
   - `updated_at` 仍是库里的 `onupdate` 生成，只是用 `RETURNING` 拿回来，不手写时间

---

#### `update_relationship(session, person_id: int, changes: dict[str, Any]) -> Relationship`

1) **WHAT** —— 改关系状态（阶段、预算、生日、禁忌、角色）。
2) **WHO** —— `api/persons.update_relationship`。
3) **INPUT** —— `person_id`；`changes` 是 `RelationshipUpdate.model_dump(exclude_unset=True)`。
4) **OUTPUT** —— 更新后的 `Relationship`。
5) **HAPPY** ——
   - 先确认 person 存在 → 不存在 404（否则"查不到人"会被误报成 500）
   - 查 relationship → 不存在抛 500（数据不一致）
   - 按白名单过滤
   - **若 `stage` 被显式传入** → 同时设 `stage_source='manual'`、`stage_updated_at=now`
   - `update(...).returning(Relationship)` → commit
6) **EDGE** ——
   - 只改 `gift_budget_min` 不传 max → 允许，但 CHECK 会拦 `min > max`
   - `birthday_type='lunar'` 但没传 `birthday_lunar` → Pydantic 层校验拦
   - 手动改过阶段后，**自动算法不再覆盖**（靠 `stage_source='manual'` 判断）

---

#### `delete_person(session, person_id: int) -> None`

1) **WHAT** —— 删一个人，级联删所有关联数据，并删磁盘文件。
2) **WHO** —— `api/persons.delete_person`。
3) **INPUT** —— `person_id`。
4) **OUTPUT** —— 无。
5) **HAPPY** ——
   - 查 `raw_inputs` 里该人的 `file_path` 列表（**先查再删，删完就查不到了**）
   - 事务：`DELETE FROM persons WHERE id=?`（`persons` / 关系等靠数据库外键级联）
   - 数据库级联自动删：relationships / facts / tags / ledger / events / reminders / raw_inputs / chat_segments / extraction_logs
   - `todos.person_id` 被置 NULL（任务保留）
   - 事务提交后，遍历 file_path 删文件
6) **EDGE** ——
   - **文件删除必须在事务外**：文件系统不支持回滚
   - 文件删除失败 → 记 WARNING，**不回滚**（数据已删，孤儿文件可后续清理）
   - 删不存在的人 → 404
   - **越权删除 → 404**（RLS 查不到）

---

#### `advance_last_interaction(session, person_id: int, interaction_at: datetime | None) -> None`

1) **WHAT** —— 按给定的互动时间单调推进 `relationships.last_interaction_at`（只在新时间更晚或原值为 NULL 时更新）。
2) **WHO** —— `extract.persist_candidates`、`ingest.assign_person`（后续 M2 降噪与 M5 同步复用）。
3) **INPUT** —— `session`（带 RLS）、`person_id`、`interaction_at`（可空；若无时区则按 UTC 归一）。
4) **OUTPUT** —— 无（仅执行条件 UPDATE，不提交，由调用方统一 commit）。
5) **HAPPY** —— 执行 `UPDATE relationships SET last_interaction_at = ts WHERE person_id = :pid AND (last_interaction_at IS NULL OR last_interaction_at < ts)`（RLS 自动隔离用户，不写 `where user_id`）。
6) **EDGE** ——
   - `interaction_at` 为 `None` → 直接返回
   - `interaction_at` 早于或等于现有 `last_interaction_at` → 不倒退，保持原值
   - 该 `person_id` 无 `relationships` 记录或跨用户不可见 → 0 行受影响，不报错

---

#### `count_circles(session) -> tuple[int, int]`

1) **WHAT** —— 统计当前用户已确认联系人的 `(core_count, pool_count)`。
2) **WHO** —— `api/persons.list_persons`。
3) **INPUT** —— `session`（带 RLS）。
4) **OUTPUT** —— `(core_count, pool_count)`。
5) **HAPPY** —— `SELECT circle, COUNT(*) FROM relationships JOIN persons ... WHERE persons.status='confirmed' GROUP BY circle`。
6) **EDGE** —— 无联系人时返回 `(0, 0)`；pending 人不计入。

---

#### `update_circle(session, person_id: int, circle: str) -> Relationship`

1) **WHAT** —— 将已确认联系人在 `core` 与 `pool` 之间切换。
2) **WHO** —— `PATCH /api/persons/{person_id}/circle`。
3) **INPUT** —— `session`、`person_id`、`circle`（`'core'` 或 `'pool'`）。
4) **OUTPUT** —— 更新后的 `Relationship`。
5) **HAPPY** —— 校验人存在且 `status == 'confirmed'` → 更新 `relationships.circle` → 若移入 `core` 清空 `promote_dismissed_at` → commit。
6) **EDGE** —— 人不存在、pending 或跨用户 → 404；非法 `circle` → 400 `VALIDATION_ERROR`。

---

#### `circle_promotion.list_promotion_candidates(session, *, now=None) -> list[PromotionCandidate]`

1) **WHAT** —— 检测泛客池（`circle='pool'`）中触发升格信号的已确认联系人并返回触发依据。
2) **WHO** —— `GET /api/persons/promotion-candidates`。
3) **INPUT** —— `session`（带 RLS）、可选 `now`（测试用当前时间）。
4) **OUTPUT** —— 按触发强度与最近互动排序的 `PromotionCandidate` 列表（含 `person_id`/`nickname`/`reasons`/`max_single_amount`）。
5) **HAPPY** ——
   - 检测 3 条信号：① 单笔 confirmed 收款 ≥ 500 或近 30 天累计 confirmed 收款 ≥ 1000；② 近 14 天内 ≥ 3 个 6 小时独立会话；③ 高置信（`confidence >= 0.7`）confirmed 事实含企业团购/茶歇/批量礼盒/长期定制大单意向。
   - 过滤冷却：若 `promote_dismissed_at` 距今 < 30 天，除非出现单笔 confirmed 收款 `>= 500` 且严格高于 `promote_dismissed_max_amount`，否则不提示。
6) **EDGE** —— 核心圈客户与 pending 人绝不进入候选；无信号返回 `[]`。

---

#### `circle_promotion.dismiss_promotion(session, person_id: int, *, now=None) -> Relationship`

1) **WHAT** —— 记录用户对某泛客点「暂不关注」，开启 30 天冷却并记录当时最高单笔已确认收款额。
2) **WHO** —— `POST /api/persons/{person_id}/promotion-dismiss`。
3) **INPUT** —— `session`、`person_id`、可选 `now`。
4) **OUTPUT** —— 更新后的 `Relationship`。
5) **HAPPY** —— 校验人存在且 confirmed → 查该人当前最高单笔 confirmed `direction='in'` 金额 → 写 `promote_dismissed_at` 与 `promote_dismissed_max_amount` → commit。
6) **EDGE** —— 人不存在或跨用户 → 404；无收款记录时 `promote_dismissed_max_amount` 记 `0`。

---

### 5.2 `api/persons.py`

路由层只做三件事：接参数、调 service、包响应。**每个函数不超过 15 行。**

| 路由 | 方法 | 返回 | 状态码 |
|---|---|---|---|
| `list_persons` | GET `/api/persons` | `ok(items, meta)` | 200 |
| `get_person` | GET `/api/persons/{id}` | `ok(detail)` | 200 |
| `create_person` | POST `/api/persons` | `ok(person)` | 201 + `Location` |
| `update_person` | PATCH `/api/persons/{id}` | `ok(person)` | 200 |
| `update_relationship` | PATCH `/api/persons/{id}/relationship` | `ok(rel)` | 200 |
| `delete_person` | DELETE `/api/persons/{id}` | 空 | **204** |
| `export_person` | GET `/api/persons/{person_id}/export?format=md\|json` | 附件下载（`text/markdown` 或 `application/json`） | 200 / 404 |

**请求/响应模型**（放 `api/persons.py` 顶部，见 `ARCHITECTURE` 11.3.1）：

```
PersonCreate      nickname, roles, aliases?, platform_ids?, note?
PersonUpdate      nickname?, aliases?, platform_ids?, contact?, note?
RelationshipUpdate stage?, roles?, birthday_*?, gift_budget_*?, taboo?
PersonListItem    id, nickname, avatar_path, stage, stage_source, tags[], last_interaction_at
PersonDetail      person + relationship + tags + counts
```

---

## 6. 验收标准

| # | 检查 | 怎么验 |
|---|---|---|
| 1 | 两个账号各建一个人，互相看不见 | 双账号登录，分别 GET 列表 |
| 2 | 建人后 relationship 同步存在 | 查库 `SELECT * FROM relationships WHERE person_id=?` |
| 3 | 建人事务性 | 人为让 relationship insert 失败，persons 里不该留记录 |
| 4 | 空列表返回 200 | 搜索不存在的关键词 |
| 5 | 删人级联 | 删完查 10 张表都无该人数据；`todos.person_id` 变 NULL |
| 6 | 越权访问 404 | 用账号 B 的 person_id 请求 |
| 7 | 路由都用 `response_model` | `/docs` 里能看到响应结构 |

---

## 7. W2 实现说明（写代码时定下的三件事）

写这份 spec 时没想清楚、写代码时才撞上的，记在这里，免得下次又绕一遍。

**① service 不收 Pydantic 请求模型。**
`PersonCreate` / `PersonUpdate` 定义在 `api/persons.py`（接口契约跟路由走，ARCHITECTURE 11.3.1）。
service 若 import 它们，就变成 `services/ → api/` 的反向依赖，还会循环 import。
所以：建人拆成关键字参数；改人传 `dict`（就是 `model_dump(exclude_unset=True)` 的结果），
service 内部按白名单过滤。**`Pagination` 同理**——它定义在 `deps.py`（import 了 fastapi），
service 只收算好的 `offset` / `limit`。

**② 事务由 session 自己带着走，service 只写 `commit()`。**
`get_session` 为了让 RLS 变量有事务可依附，session 一进路由就已经在事务里了。
service 再写 `session.begin()` 会抛 `A transaction is already begun`。
所以 `create_person` 的两个 insert 天然同事务，只是最后 `commit()` 一次。

**③ 提交之后不要再用同一个 session 查库——现在也不会出错了。**
`set_config(..., is_local=true)` 随事务消亡。W2 的做法是在 `db.py` 挂 `after_begin` 事件
（见 ARCHITECTURE 15.2）：每个新事务开头自动补一次变量，所以提交后再查也不会拿到空变量。
即便如此，**返回给前端的数据尽量在提交前备齐**，少一次往返。

---

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-10-28 | v1.0 | 首版：6 个 service 函数 + 6 个路由 + 请求响应模型清单 |
| 2026-10-28 | v1.1 | W2 实现后回填：签名去掉 Pydantic 入参（改 offset/limit 与 dict）、事务写法、关系更新先校验人存在；新增第 7 节 |


---

## v1.1.0 增补 · 人物身份/人群小标签（`persona_tags`）

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `normalize_persona_tags` | 清洗人群标签（trim、去空、限长、保序去重、限数量） | `create_person` / `update_person` / `extract.parse_result` |
| `merge_persona_tags` | 无损合并抽取标签并返回新增项（供整批撤销回滚） | `extract.persist_candidates` |
| `set_persona_tags` | 整体替换联系人 `persona_tags` | `PUT /api/persons/{person_id}/persona-tags` |

- **WHAT**：维护 `persons.persona_tags` JSONB 数组及预设身份标签 `PERSONA_TAG_PRESETS`（公司老板娘/企业老板/公务员/医生/教师/宝妈/长辈/投资人等）。
- **WHO**：档案页头部编辑与抽取管线自动合并。
- **INPUT**：`values: list[str]`（trim 后 1–20 字，≤12 个；抽取侧上限 4 个）。
- **OUTPUT**：归一化后的 `list[str]`（merge 额外返回 `added: list[str]`）。
- **HAPPY**：重复/带空白/大小写重复标签自动合并为单条；`GET /api/persons?persona_tag=宝妈` 精确筛选。
- **EDGE**：空值、纯空格自动丢弃；超长截断至 20 字；超量截断至 12 个；越权更新返回 404。

---

## v1.1.1 增补 · 合法个人档案导出与全量便携备份（`services/data_export.py`）

### `data_export.neutralize_csv_cell(value: Any) -> str`

1) **WHAT** —— 对将要写入 CSV 或表格单元格的值做公式注入中和，防止被电子表格软件当作公式执行。
2) **WHO** —— `data_export.render_csv_table`、Markdown 表格单元格渲染器与导出单测。
3) **INPUT** —— 任意单元格值 `value`（`None` 转空串，其余转 `str`）。
4) **OUTPUT** —— 若首字符或去前导空白后的首字符属于 `=`, `+`, `-`, `@`, `\t`, `\r`, `\n`，在原字符串前加单引号 `'`；否则原样返回。
5) **HAPPY** —— 普通中文/英文/数字直接透传；`=SUM(A1:A2)`、`+cmd|...`、`-1+1`、`@SUM(1)`、`\t=1`、`\r=1` 均被前置 `'` 中和。
6) **EDGE** —— `None` 返回 `""`；带前导空格的 `"  =1+1"` 同样被中和为 `"'  =1+1"`。

### `data_export.render_csv_table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> str`

1) **WHAT** —— 使用标准 `csv.writer` 将表头和行数据序列化为防公式注入的 CSV 文本。
2) **WHO** —— `data_export` 内部表格渲染与单测调用。
3) **INPUT** —— `headers`（列名序列）、`rows`（二维单元格序列）。
4) **OUTPUT** —— UTF-8 文本格式的 CSV 字符串（全部表头与单元格均经过 `neutralize_csv_cell`）。
5) **HAPPY** —— 正确转义逗号/引号/换行，并确保无任何单元格以危险公式字符开头。
6) **EDGE** —— 空 `rows` 仅输出表头行；单元格为 `None` 时输出空字段。

### `data_export.export_person_dossier(session, person_id: int, fmt: str = "md") -> ExportBundle`

1) **WHAT** —— 聚合单人完整私域记忆档案（身份、人群标签 `persona_tags`、人设/派生标签、关系状态、分层活跃事实、禁忌/红线、往来账与互动、日历事件、近期沟通摘要、偏好软建议与关联待办），渲染为 Markdown 或 JSON 可下载附件。
2) **WHO** —— `GET /api/persons/{person_id}/export`。
3) **INPUT** —— `session`（带 RLS）、`person_id`（正整数）、`fmt`（`"md"` 或 `"json"`，默认 `"md"`）。
4) **OUTPUT** —— `ExportBundle(content, media_type, filename, content_disposition)`；`content` 为完整 Markdown 或 JSON 文本，`content_disposition` 符合 RFC 5987（ASCII 回退 + UTF-8 文件名）。
5) **HAPPY** ——
   - 严格依赖数据库 RLS（不写 `where user_id`），查 `Person` + `Relationship`；
   - 拉取活跃确认事实（按 `meta`/`behavior`/`attitude`/未分层归类）、禁忌红线（合并 `relationships.taboo` 与 `category='taboo'` 事实）、确认往来与收付汇总、确认事件、近期 `raw_inputs` / `chat_segments` 沟通摘要、活跃软建议与关联待办；
   - Markdown 表格单元格均经公式注入中和与竖线转义；日志仅记录 `person_id` 与格式，绝不输出 PII。
6) **EDGE** ——
   - 人不存在或属于其他用户（RLS 过滤不可见）→ 统一抛 `AppError(NOT_FOUND, 404)`；
   - 非法 `fmt` → 抛 `AppError(VALIDATION_ERROR, 400)`；
   - 昵称含路径遍历/特殊符号/非 ASCII 字符 → 文件名安全清洗，HTTP 头不因非 latin-1 报错。

### `data_export.export_user_backup(session, fmt: str = "json", redact: bool = False) -> ExportBundle`

1) **WHAT** —— 导出当前用户全部业务表的可迁移个人数据备份（联系人、关系、事实、标签、往来、事件、待办、待办模板、产品库、自定义字段、偏好软建议、近期沟通材料与对话片段），支持可选确定性脱敏。
2) **WHO** —— `GET /api/settings/export-data`。
3) **INPUT** —— `session`（带 RLS）、`fmt`（`"json"` 或 `"md"`，默认 `"json"`）、`redact`（默认 `False`）。
4) **OUTPUT** —— `ExportBundle(content, media_type, filename, content_disposition)`；严格不包含密码哈希、推送通道密钥、同步令牌哈希或本地磁盘绝对路径。
5) **HAPPY** ——
   - 严格依赖 RLS（不写 `where user_id`）全量读取当前用户业务数据；
   - `redact=True` 时，先收集通讯录全部昵称与别名，共用同一确定性 `name_map` 调用 `app.services.redactor.redact_text`，稳定剥离实名/别名（`[PERSON_N]`）、手机号（`[PHONE]`）、微信号（`[WECHAT]`）、邮箱（`[EMAIL]`）、地址（`[ADDRESS]`）、身份证/长数字（`[ID_NUM]`）与金额（`[AMOUNT]`），并对 `contact`/`platform_ids` 中的微信/电话等结构化键做兜底脱敏；
   - Markdown 输出中的表格单元格均做公式注入中和。
6) **EDGE** ——
   - 空账号（0 联系人）→ 正常返回结构完整的空备份（不 404）；
   - 非法 `fmt` → 抛 `AppError(VALIDATION_ERROR, 400)`；
   - 跨用户隔离：在用户 B 的 RLS session 下绝不包含用户 A 的任何记录。

---

## v1.1.8 增补 · 批量打标换圈与无损去重合并（`services/person_batch.py`）

### `person_batch.batch_update_persons(session, person_ids, *, add_persona_tags=None, remove_persona_tags=None, circle=None) -> dict[str, Any]`

1) **WHAT** —— 批量为已确认联系人增删 `persona_tags` 与/或切换所属圈层（`core` / `pool`）。
2) **WHO** —— `POST /api/persons/batch`。
3) **INPUT** —— `session`（带 RLS）、`person_ids`（1–200 个正整数，去重）、可选 `add_persona_tags` / `remove_persona_tags` / `circle`。
4) **OUTPUT** —— `{updated_count, updated_ids, skipped_ids, circle, added_tags, removed_tags}`。
5) **HAPPY** —— 按 RLS 批量查出 confirmed 联系人与关系，依次移除/合并 `persona_tags`（上限 `MAX_PERSONA_TAGS=12`）、更新圈层（移入 `core` 时清空升格冷却字段），单事务提交；日志仅记录计数。
6) **EDGE** —— 空 ID / 超 200 人 / 非法圈层 / 未提供任何变更均抛 400 `VALIDATION_ERROR`；不存在、pending 或跨用户 ID 自动归入 `skipped_ids` 且不泄露存在性。

### `person_batch.find_duplicate_persons(session) -> list[dict[str, Any]]`

1) **WHAT** —— 扫描当前账号下疑似重复的已确认联系人对，按匹配度倒序返回并推荐主档案。
2) **WHO** —— `GET /api/persons/duplicates`。
3) **INPUT** —— `session`（带 RLS）。
4) **OUTPUT** —— 候选列表，每项含 `primary` / `duplicate`（id、nickname、aliases、circle、stage、persona_tags、record_count）、`reasons` 与 `score`。
5) **HAPPY** —— 基于归一化昵称/别名重叠、平台 ID 交集、联系方式交集与去后缀前缀相似度打分，按 `(circle=='core', record_count, -id)` 推荐保留主档案。
6) **EDGE** —— 联系人少于 2 位或无命中返回 `[]`；跨用户数据由 RLS 隔离绝不可见。

### `person_batch.merge_persons(session, primary_id: int, duplicate_id: int) -> dict[str, Any]`

1) **WHAT** —— 单事务无损合并两名已确认联系人：迁移全部 14 张子表与关系字段、去重唯一约束表、重算累计往来金额并删除重复壳。
2) **WHO** —— `POST /api/persons/merge`。
3) **INPUT** —— `session`（带 RLS）、`primary_id`、`duplicate_id`。
4) **OUTPUT** —— `{primary_id, merged_from_id, nickname, aliases, persona_tags, dropped_persona_tags, note_truncated, circle, moved}`。
5) **HAPPY** —— 先按主键升序执行 `SELECT ... FROM persons WHERE id IN (...) ORDER BY id ASC FOR UPDATE` 行锁防死锁/竞态；迁移全部事实/事件/提醒/待办/模板/往来/原始材料/片段/向量及 5 张带唯一约束子表；保留更活跃感知态与置顶标签；合并 `note`（超 2000 字显式标记 `note_truncated=True`）；重算 `persona_tags`（上限 12 条，溢出标签通过 `dropped_persona_tags` 显式返回）；删除重复壳并调用 `recalc_totals`。
6) **EDGE** —— `primary_id == duplicate_id` 抛 400；任一方不存在、pending 或跨用户（RLS 不可见）统一抛 404；并发互换主次合并按升序行锁串行化，后者见已删行返 404。
