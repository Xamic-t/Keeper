# 2026-12-09 · AI-native Handoff（交给下一个会话直接开工）

> **这份文件是给「另一个 AI 会话」看的，不是给人看的总结。**
> 它假设你（接手者）**没有任何上下文**：所有路径、命令、账号、当前状态、坑、验收标准都在这里。
> 仓库：`/Users/xamic/Customers_System`（git 仓库根，下文所有相对路径以它为根）。
> 产品名 Keeper：私域关系维护 AI Agent（投喂聊天截图 → 抽取 → 人确认 → 档案 + 提醒）。
>
> **先读顺序（别跳）**：`AGENTS.md` → `docs/ARCHITECTURE.md`（**v3.6，硬约束**，重点 §23）→
> `docs/50-功能测试反馈与迭代计划.md`（**本轮任务的总纲**）→ `docs/48-决策落地执行记录.md`（已完成台账）→
> 本文。需要背景再看 `docs/29`（决策清单）、`docs/45`（评审）、`docs/46`（修复与决策记录）。

---

## 0. 你接手时的状态（2026-12-09 10:55）

| 项 | 值 |
|---|---|
| 分支 / 提交 | `main` @ **`bc41c07`**（写此文档时）；**现为 `7a0568d` 之后，见 `git log -1`** |
| 远端 | **`ssh://git@github.com/Xamic-t/Keeper.git`**（2026-12-09 10:57 起。HTTPS 通道当时报 `HTTP2 framing layer` / `CONNECT tunnel failed 502`，切成 `ssh://` 前缀可绕过机器上 `url.https://github.com/.insteadOf git@github.com:` 的改写规则，走 ed25519 key） |
| 架构版本 | `ARCHITECTURE` **v3.9**（§23.10 待办模板与提醒策略、§23.11 标签分两类与角色两级、§23.12 关系温度与需求感知） |
| 数据库迁移 | head = **`0019`**（`0011` 待确认态 / `0012` todos 唯一约束 / `0013` 删 avatar_path / `0014` 审计表 / `0015` 新人+layer / `0016` 主体类型+自定义字段 / `0017` 待办模板+提醒策略 / `0018` person_tags / `0019` 温度快照） |
| 抽取 prompt | **`v5_extract.md`（当前，新增 `detected_role`）**；v1–v4 保留可回滚；`PROMPT_VERSION="v5"` 在 `backend/app/services/extract.py` |
| 助理 prompt | **`v2_assistant.md`（当前，2026-12-09 第 1 轮新建）**；`v1` 保留可回滚；`PROMPT_VERSION="v2"` 在 `backend/app/services/conversation.py`；Harness 任务头在 `services/assistant_stream.py::_TASK_HEAD`（同步了方案类规范） |
| 其他 prompt | `v1_reminder.md` / `v1_summary.md` |
| 测试基线 | **pytest 625**（跑在独立库 `keeper_test`）· **vitest 75** · **e2e 10/10** · vue-tsc 干净 · 构建入口 **283.17 KB** · 端点 91 条无漂移 |
| 助理预算 | `assistant_max_tokens=4096` / `assistant_budget_s=45`（第 1 轮由 800 / 20 上调，见 `docs/51`） |
| 服务 | 后端 `127.0.0.1:8000`（受管后台任务 `vvVVsB`）· 前端 `127.0.0.1:5173`（`xvEJyl`）；手机同 Wi-Fi `http://192.168.5.36:5173` |
| 账号 | `Admin / adminadmin`（owner，真实数据）· `w13-verify / Verify-pass-123`（member，**含 11 张验收数据**：已确认「小赵」+39 条事实+1 个自定义字段）· `keeper-e2e`（e2e 专用，已 purge 业务数据） |
| 未完成项 | `docs/50` 的 24 条反馈 **4 轮全部完成**（记录见 `docs/51` / `docs/52`）；剩 `A-8` 删 5 个测试账号、`D-34` 标签去重、`D-35` 历史气泡耗时（建议不动） |

---

## 1. 环境与命令（照抄即可）

```bash
# 后端（开发！必须带 --reload，见 §3 坑 1）
cd /Users/xamic/Customers_System/backend
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# 前端
cd /Users/xamic/Customers_System/frontend
npx vite

# 数据库（容器常驻）
cd /Users/xamic/Customers_System && docker compose ps db

# 迁移
cd backend && uv run alembic upgrade head

# 后端测试（自动连 keeper_test 并自动迁移；不需要 purge）
cd backend && uv run ruff check . && uv run pytest -q

# 前端检查
cd frontend && npx vue-tsc --noEmit && npm run test && npm run build

# 真浏览器 e2e（必须真跑，选择器改动后尤其）
cd backend && uv run python scripts/seed_e2e.py
cd ../e2e && E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs
# 跑完清理：cd ../backend && uv run python scripts/seed_e2e.py --purge

# 备份（做破坏性动作前）
cd /Users/xamic/Customers_System && ./backup.sh
```

**环境事实**：Python 3.13 + `uv`；Vue 3 + Vite 6 + Naive UI 2.45.3 + Tailwind 4；PostgreSQL 17（pgvector）跑在 docker；
pytest 的 `tmp_path` 在这台机器会撞 `FileExistsError`，用 `tempfile.mkdtemp()`。

---

## 2. 硬规则（破了就是事故，来自 `AGENTS.md` + `ARCHITECTURE v3.6`）

1. **`ARCHITECTURE.md` 是总纲**：涉及部署拓扑 / 目录 / 依赖 / 权限 / 安全 / 测试体系 / 表结构，
   **先改文档（ARCHITECTURE → docs/02 → docs/06 → docs/07）再改代码**。
2. **不读 `.env`**；**不 `git add .`**（逐路径 add）；**可以 commit + push**（本项目已授权推送）。
3. **AI 不许直接写档案**：抽取/助理只能落 `pending`，人确认才生效。
4. **RLS 登记只有一处实现**：`app/db.py::scoped_session(user_id)`；别处不许写 `session.info["rls_user_id"]`
   （`tests/test_architecture.py` 会红）。
5. **查询不写 `where user_id`**（RLS 负责），唯一例外是 `users` 表。
6. **日志只记 `person_id` 与异常类型**，不记 `str(exc)` / SQL 参数（隐私红线）。
7. **改 prompt 必须新建 `vN` 文件 + 升 `PROMPT_VERSION`**，不原地改。
8. **换实现层的改动必须真跑 e2e**（2026-12-07 教训：静态全绿但 e2e 0/10）。
9. **FullCalendar DOM**（`.fc-daygrid` / `.fc-event` / `td[data-date]` / 拖拽坐标）与
   **SSE 契约**（`ReadableStream` / `AbortController` / `callId` 配对）不许重构。
10. **破坏性动作先备份 + 先列清单**（删账号、删数据）。

---

## 3. 已知的坑（这几条都真实踩过，按顺序记住）

1. **`uvicorn` 不带 `--reload` 时改代码不生效**。2026-12-09 用 v3 prompt 跑了 11 张图，
   结果全「归属待定」——因为服务从昨晚起没重启，日志里 `prompt_version=v2`。
   **改 prompt / 改抽取代码后必须重启**，或开发时直接 `--reload`。
2. **演示模式（`?demo=1`）必须完全隔离**：`client.ts` 在 fixture 未命中时抛 `DEMO_MISS`，
   **绝不回落真实请求**；`AssistantChatView` 演示模式不走裸 `fetch` SSE。
3. **Naive UI 三条**：`v-model:value`（不是 `v-model`）；`NInput` 的 `id`/`data-testid` 必须走
   `:input-props`（用 `lib/testid.ts::inputTestId()`）；`NButton :loading` 不等于 `disabled`。
4. **e2e 选择器要用 `exact: true`**（`getByRole('button', {name:'编辑'})` 会被新加的「编辑画像」子串命中）。
5. **上传接口一次最多 10 张 / 单张 8MB**；前端已前置校验（`lib/uploadLimits.ts`），
   超限立即提示，不发请求。上传请求超时已放宽到 120 秒。
6. **macOS TCC**：终端/沙箱读不到 `/Users/xamic/Desktop`。截图素材已复制到
   `data/验收截图/`（11 张），用那个路径。
7. **ego lite 上传**：`page.waitForFileChooser()` + `chooser.setFiles([绝对路径])`；
   页面 URL 用 `await page.url()`（直接打印是 Promise）。
8. **`git` 陈旧锁**：报 `Unable to create index.lock` 时先确认无 git 进程，再 `rm -f .git/index.lock`。
9. **测试别依赖开发库数据**：pytest 跑在 `keeper_test`，库是空的（owner 都不存在，用例要自己造）。

---

## 4. 代码地图（改哪里，一眼定位）

```
backend/app/
  api/            # 只解析参数 + 映射响应，不写业务 if，不碰 session（架构测试会拦）
    assistant.py  # 助理侧车接口（/api/assistant/*，工具白名单）
    confirmations.py # 确认队列（fact/event/ledger/person 四类）
    persons.py    # 人 + 关系 + 档案
    facts.py      # 事实（含手填 POST /persons/{id}/facts）
    profile_fields.py # 自定义字段定义 CRUD
    admin.py      # 账号 + 概览 + 审计
  services/       # 业务全在这
    extract.py    # 抽取（PROMPT_VERSION / parse_result / persist_candidates / _resolve_or_create_person）
    conversation.py # 对话一轮 + execute_actions（写动作幂等）
    assistant_stream.py # SSE 事件：notice/tool_call/tool_result/final/done
    harness.py    # dsh 子进程（一用户一进程；会话文件回收）
    confirm.py    # 确认/驳回/派生标签/新人
    today.py / todo.py / reminder.py / event.py / ledger.py / person.py / profile.py / facts.py
  models/         # SQLModel 表定义
  prompts/        # v4_extract.md 当前；改必须新建 vN
frontend/src/
  nav.ts          # 导航唯一事实源（当前 5 项：对话/今日/人/日历/待办）
  router/index.ts # / = 对话，/today = 今日，/assistant 重定向
  views/AssistantChatView.vue # 对话（步骤折叠、动作卡、撤销）
  views/TodayView.vue         # 今日（只勾选，缺 CRUD）
  views/PersonDetailView.vue  # 档案（主体/三层标签/自定义字段/时间线/往来）
  views/ConfirmView.vue       # 确认队列（四类都可确认/驳回）
  views/IngestView.vue        # 投喂（上传台账 + 一句话）
  views/SettingsView.vue      # 设置（4 组平铺，待重构）
  views/AdminConsoleView.vue  # 后台（概览/账号/行为/系统/审计）
  components/AppShell.vue     # 侧栏 5 项 + 手机 4 tab + 悬浮「＋」
docs/
  50-功能测试反馈与迭代计划.md  # ← 本轮任务的唯一总纲
  48-决策落地执行记录.md        # 做完了什么、怎么验的
  45-代码评审报告.md            # 评审结论 + 运行时审计清单
  29-待决策清单.md              # 待拍板 / 待操作（C-9 是批量拍板记录）
  46-修复与决策记录.md          # 答辩素材：每个 bug 的现象→根因→修法→验证
```

---

## 5. 本轮要做什么：`docs/50` 的 24 条，分 4 轮

> **优先级 = 下面顺序，不要跳轮**。每轮结束跑「验证四件套」并 push。

> **进度**：`docs/50` 的 4 轮 24 条已于 2026-12-09 **全部完成并验收**，记录见 `docs/51`（第 1 轮）与 `docs/52`（第 2–4 轮）。本节保留作历史对照；下一轮从这里自己排。
> 特别注意 A1 暴露的那个坑：**流式气泡必须写响应式代理**（`messages.value[len-1]`），
> 写 push 进去的原始对象不会触发重渲染——看起来就是「等答案生成完才出东西」。

### 第 1 轮 · 对话体验（约 1.5 天）

| ID | 任务 | 关键文件 | 验收（必须真机看） |
|---|---|---|---|
| A1 | **实时步骤条**：Agent 调工具时立即显示「在找人：小赵」「在读待办 12 条」，进行中展开、本轮结束折叠成一行 | `views/AssistantChatView.vue`（`live.steps` 已存在）、`lib/assistantDisplay.ts`（文案） | 提问后 1 秒内出现步骤，逐步追加；结束后收成「查了 N 个工具 · X 秒」；自动跟随滚动 |
| A2 | **Markdown 渲染**：`**加粗**`、`1. 2. 3.`、表格、代码块 | 新增 `lib/markdown.ts`（建议 `markdown-it`，**禁 raw HTML**） | 上述语法正常；`<script>` 不执行 |
| A3 | **回答质量**：显式 `max_tokens`（建议 4096，做成配置 `assistant_max_tokens`）；prompt 加「方案类回答规范」（结论 → 2-3 方案 + 取舍 → 推荐 → 下一步） | `services/conversation.py`（请求参数）、**新建 `prompts/v2_assistant.md`** + 升 `PROMPT_VERSION` | 说「给我出个建议」→ 产出分点方案；前端能看出是否被截断 |
| A4 | **人名可点**：回答里的「小赵」→ `/persons/:id` | 后端 `assistant_stream` 的 `tool_result` 已带 `ref_id`/人名；前端渲染时做名字→链接 | 点击跳到档案 |

### 第 2 轮 · 今日 + 待办 + 提醒策略（约 2 天）

| ID | 任务 | 关键点 |
|---|---|---|
| B1 | 页内标题统一「今日」（现在写「今天要做」） | `TodayView.vue` |
| B2 | **模板可编辑 / 可关**：`todo.DAILY_TEMPLATE` 是硬编码 3 条 → 建 `todo_templates` 表 + 设置页管理 | 迁移 + `docs/06` |
| B3 | **今日待办 CRUD**：新建 / 点开编辑（标题/备注/日期/归属）/ 删除，成功失败都有反馈 | `TodayView.vue` + 新建 `TodoEditDrawer.vue` |
| B4 | 「最近记下的」改**固定高度滚动区**，默认 10 条 + 「查看全部」 | `TodayView.vue` |
| E1 | 待办页**保留路由**，改引导页「已并入今日」 | `TodosView.vue`（日历/提醒深链接不能 404） |
| E2/E3 | **提醒策略**（用户要「先做出来看」）：`todos` 加 `remind_policy`（once/daily/weekly/custom）+ `remind_offsets`（如 `[3,0]` = 提前 3 天 + 当天）；调度器按策略生成 | **先改 ARCHITECTURE §23 / docs/06 / docs/07**，再迁移 `0017` |

### 第 3 轮 · 标签体系 + 档案重构（约 2 天）

| ID | 任务 | 关键点 |
|---|---|---|
| C1/C2 | **标签分两类**：人设标签（角色/职业/年龄段/财富）人工维护；事实派生标签不进列表主视觉；`situation/mood` 不再升格为标签 | 迁移 `0018`：`person_tags`；`derive_tags` 收紧 |
| D1 | 角色中文化 + 两层：`subject_type`（个人/企业/终端/决策团队）× `roles`（客户/哥姐/经销商/供应商/决策人/终端用户/**自定义**）；**投喂时由 Harness 先判哥姐/客户（默认客户）** | `services/person.py`、抽取 prompt 新建 `v5` |
| D2 | **综述自动更新**：确认事实/新增往来后异步重写（失败保留旧文案） | `services/profile.py` + 后台任务 |
| D4/D6 | 标签可增删改 + 置顶（现在是页面底部弱展示） | `PersonDetailView.vue` 重排 |
| D5 | 阶段/主体/生日/收付可编辑 | 同上 |
| D8/D9 | 时间线层级化（日期小/类型标签/内容主/金额强调）；事件**全量滚动** + 「设为标签」 | 同上 |

### 第 4 轮 · 上传 / 设置 / 角色分离（约 2 天）

| ID | 任务 | 关键点 |
|---|---|---|
| F1 | 上传工作台：拖拽 + 缩略图 + 进度 + 单张失败重试 | `IngestView.vue` |
| F2 | 「这批抽出了什么」+ **可复制的结果链接**（按 raw_input 过滤确认队列） | 后端加 `?raw_input_id=` 过滤 |
| F3 | 原图**灯箱**（关闭 / 上一张 / 下一张，关闭回到原滚动位置） | 新组件 `ImageLightbox.vue` |
| G1 | 设置重构：账号与安全 / 提醒与推送 / 数据与隐私 / 外观 / 助理（模型、prompt 版本）/ 关于 | `SettingsView.vue` |
| G2 | **owner 登录直达 `/admin`**；业务用另一个账号（真分离） | `router/index.ts` + `LoginView.vue`；e2e `auth`/`admin` 要改 |
| D3 | `docs/prompts/` 索引：每个 prompt 的用途/输入输出/版本/改动注意；设置页只读展示版本 | 新建文档 |

---

## 6. 已确认的 4 个决策（别再问用户）

1. **角色**：两层（`subject_type` × `roles`）+ **允许自定义**；投喂时 Harness 判「哥姐 / 客户」，默认客户。
2. **管理员**：**owner 登录默认进后台**，业务功能用另一个业务账号（彻底分离，不共用账号）。
3. **待办页**：**保留路由**（深链接不 404）；**日历页保留一级入口**（已恢复，别再降级）。
4. **提醒策略**：先做「一次性/周期性 + 第 1 次/第 2 次提前偏移」，做出来给用户看再调。

---

## 7. 验收标准（每轮必须全绿才能进下一轮）

```bash
cd backend  && uv run ruff check . && uv run pytest -q          # 期望 ≥587，不许红
cd frontend && npx vue-tsc --noEmit && npm run test && npm run build   # vitest ≥58，入口 ≤300KB
cd backend && uv run python scripts/seed_e2e.py
cd ../e2e   && E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs        # 期望 10/10
cd ../backend && uv run python scripts/seed_e2e.py --purge
```

**另外必须真机验证**（用户明确要求「我自己用起来不得劲」这类体感）：

- 对话：提问后看到实时步骤、Markdown 正常、人名可点、方案类回答不潦草；
- 今日：能新建/编辑/删除待办，模板能改；
- 档案：标签能加、综述会自动更新、时间线可读；
- 上传：原图能关回原位置。

**用 ego lite（ego-browser 技能）真机走的模板**：

```js
const task = await taskSpace("keeper verify");
const page = task.page("p1");
await page.goto("http://127.0.0.1:5173/login", { waitUntil: "domcontentloaded" });
await page.fill("#username", "w13-verify");
await page.fill("#password", "Verify-pass-123");
await page.click("button[type=submit]", { label: "登录" });
await page.waitForSelector('[data-testid="assistant-input"]', { timeout: 20000 });
// …操作…；结束时 await task.finish({ keep: [] });
```

---

## 8. 完成后怎么交付

1. 更新 `docs/48-决策落地执行记录.md`（每条：现象 / 改法 / 验收方式）。
2. 更新 `docs/30-夜间开发报告.md` 或新建当日报告（结果总表 + 未验证项）。
3. `docs/29` 里新出现的口径 → 记 `BLOCKED-DECISION`，**不要中途问用户**（除非阻塞全部工作）。
4. commit（逐路径 add）+ **push 到 origin/main**。
5. 给用户一句话：做了什么、验证结果、还剩什么。

---

## 9. 不要做（本轮明确排除）

- 往来页重构（用户说「没接入，先不说」）
- 多管理员 / 审计细化（基础审计已有）
- 语音输入、语义搜索（V2）
- Monid 接入（P2）
- 动 FullCalendar DOM、SSE 契约、Naive UI 的 `v-model:value` 约定
- 读 `.env`、`git add .`、删用户真实数据（除 `A-8` 那 5 个测试账号，且先备份 + 列清单）

---

## 10. 你接手后的前 30 分钟（照做）

1. `cd /Users/xamic/Customers_System && git status -sb && git log --oneline -3`（确认在 `bc41c07`、干净）。
2. 读 `AGENTS.md` 全文 + `docs/ARCHITECTURE.md` §23 + `docs/50` 全文。
3. 起后端（**带 `--reload`**）与前端，`curl /api/health` 应 200。
4. 跑一遍验证四件套，确认基线（587 / 58 / 10/10）。
5. 用 `w13-verify` 登进去，把 `docs/50` 的 24 条**照着页面走一遍**（对照着改，别凭想象）。
6. 从 **第 1 轮 A1（实时步骤条）** 开工。
