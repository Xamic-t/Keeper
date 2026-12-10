# 44 · Naive UI 迁移排期与施工记录（P1）

> 来源：2026-11-13 用户拍板——「全部改成 Navi UI，你现在给我排期，然后操作一下，注意 Architecture，
> 然后 Architecture 给它改了，就是用前端用这个库，我允许了」。
> 选型依据：`docs/43`；现状说明书：**`ARCHITECTURE v3.4 §7.6.2`**；待拍板入口：`docs/29`（D-13 已关闭）。
>
> **本文档是 P1 的施工与验收入口**。分批状态、组件映射、E2E 迁移、逐批回归结果都写在这里，
> 不散落在 handoff 里。

---

## 一、动手前：文档先行（已完成）

按 `ARCHITECTURE` 头部「新增依赖必须先改本文，写明原因，再动代码」与 §22 变更纪律，
**一行代码都没碰之前**先完成了：

| # | 改动 | 位置 |
|---|---|---|
| 1 | 头部版本 `v3.3 → v3.4`，变更记录新增 v3.4 行 | 第 9 行 / 变更记录表 |
| 2 | §7 登记「项目所有者直接拍板」例外，与 §22 同步，避免规则自相矛盾 | §7 开头 / §22 末 |
| 3 | §7.6.1 依赖表新增 `naive-ui 2.45.x`；顺带修两处漂移：`vite-plugin-pwa` 1.x→2.x、E2E 8→10 条 | §7.6.1 |
| 4 | **撤销**「前端明确不用任何 UI 组件库」禁令，新增 **§7.6.2**（写实理由 + 6 条落地约束） | 原第 316 行 |
| 5 | §8.1 新增 E2E 选择器规则（禁手写 class 定位、原生 `confirm()` 换组件后改点确认按钮） | §8.1 |
| 6 | §19.2 决策表加 Naive UI 行；§20 加 `docs/43` / `docs/44` 索引；§22 加「更换/引入 UI 组件库」变更行 | §19.2 / §20 / §22 |
| 7 | `docs/05` 2.4 节原「V1 不引入 UI 库」标为已推翻并改写；2.2 清单 / 3.1 总表 / 拓扑图 / 第 2 节结论同步 | `docs/05` |
| 8 | `docs/29` D-13 关闭；`docs/41` P1 转已开工；`docs/43` 标注结论已定 | 三份文档 |

**写实理由**（写进总纲的口径，不是「组件库更先进」，也没套用 §7 三条技术理由）：
12 个 view 约 **259–320 处**手写 UI 元素 + `styles.css` 6 个手写组件 class，每个页面各写一遍，
且缺焦点管理、键盘导航、ARIA 与一致的禁用 / 加载 / 校验态。引入组件库是**消除重复实现与
无障碍缺口**，不是更换框架；后端、表结构、接口、认证、部署拓扑一律不动。

---

## 二、工作量盘点（迁移前实测）

| 口径 | 数量 |
|---|---|
| 待迁移 `.vue` | **15 个**（`views/` 12 + `components/` 3），另 `App.vue` 是 Provider 接入点 |
| 手写 class 模板行（`.card/.btn/.btn-primary/.btn-ghost/.input/.tag`） | 128 行 |
| 原生交互标签行（button/input/select/textarea/table/form/details） | 131 行 |
| 合计（保守 / 展开动态绑定） | 约 **259–320 处** |
| 自造弹窗 / bottom sheet | 3 个（`CalendarView`） |
| 原生 `confirm()` | **5 处**（`IngestView` 1 / `CalendarView` 1 / `PersonDetailView` 3） |
| 手写 toast / 轻提示 | 约 12 个文件 |
| 原生 `<table>` | 2 张（`AdminConsoleView`） |
| E2E 用例 | 10 条，其中 **8 条硬耦合现有 DOM** |
| Vitest 单测 | 6 个文件 / 46 条，**不 mount 组件、不查 DOM**，可作全程回归基线 |

`frontend/src/api/schema.d.ts` 是 OpenAPI 自动生成的 4561 行类型文件，**不计入工作量、不修改**。

---

## 三、分批排期与状态

| 批次 | 内容 | 状态 |
|---|---|---|
| **0** | 文档先行（见第一节） | ✅ 完成 |
| **1** | 文档链路：`docs/02/05/29/41/43` + 本文档 | ✅ 完成 |
| **2** | 基础设施：`package.json` 装 `naive-ui ^2.45.3`、`src/theme.ts`、`App.vue` Provider | ✅ 完成（2026-12-07 收口：Provider 由四个改三个，见第五节更正） |
| **3** | 批次 A（容易 5 个）：`PageHeader` / `EmptyState` / `AppShell` / `LoginView` / `SettingsView` | ✅ 完成 |
| **4** | 批次 B（中等 5 个）：`TodayView` / `TodosView` / `PersonsView` / `ConfirmView` / `IngestView` | ✅ 完成 |
| **5** | 批次 C+D（困难 5 个）：`AdminConsoleView` / `PersonDetailView` / `CalendarView` / `ChatView` / `AssistantChatView` | ✅ 完成 |
| **6** | E2E 迁移：8 个耦合用例改 `getByRole` + `data-testid` | ✅ 完成（2026-12-07；`calendar.mjs` 与 `admin.mjs` 无需改动，理由见第六节） |
| **7** | 全量回归：vitest 46 / `vue-tsc` / build / PWA 体积 / E2E 10/10 / 后端 / ruff / API 无漂移 / alembic | ✅ 完成（2026-12-07，数字见第七节） |
| **8** | 本文档回填验收记录 + 本地 commit + 工作日志 | ✅ 完成（2026-12-07） |
| **9**（新增） | 首屏体积整改：入口 361.31 → 282.85 KB | ✅ 完成（2026-12-07，见 `docs/46` 第四节） |

> 每批完成后在第六节登记实际结果，不要只写「完成」。

---

## 四、组件映射表（统一口径）

| 现有手写 | Naive UI | 注意 |
|---|---|---|
| `.btn` / `.btn-primary` / `.btn-ghost` | `NButton`（`type="primary"` / `tertiary` / `default`） | 保留原按钮文案；`busy` 用 `:loading` |
| `.input` / `<input>` / `<textarea>` | `NInput`（`type="textarea"` 时 `autosize`） | **e2e 依赖的 `placeholder` 必须原样保留** |
| `<select>` | `NSelect` | `page.selectOption()` 对虚拟下拉无效，e2e 要改点选 |
| `type="date"` | `NDatePicker` | 值格式统一 `yyyy-MM-dd`，别把后端契约改了 |
| `type="checkbox"` / 自造圆形勾选 | `NCheckbox` / `NSwitch` | 保留 `:aria-label` |
| `type="range"` | `NSlider` | `PersonDetailView` 权重 0–1 step 0.1 |
| `type="file"`（label 包隐藏 input） | `NUpload`（`custom-request`） | `IngestView` 的 20 轮轮询状态机**不改** |
| `.card` | `NCard` | **e2e 的 `a.card` 会失效**，改 `getByRole` / `data-testid` |
| `.tag` / 手写 badge | `NTag` | 状态色用 `type` 而非手写 class |
| 手写空状态 `EmptyState.vue` | `NEmpty` | 共享组件，改一次影响 8 处引用 |
| 手写 toast / `flash` / `notice` / `message` | `useMessage()` | 需要 `NMessageProvider`（见 §五） |
| 原生 `confirm()` ×5 | `NPopconfirm` / `useDialog` | **`page.on('dialog')` 不再触发**，e2e 改点确认按钮 |
| 手写 bottom sheet ×3 | `NModal`（`preset="card"`，移动端 `placement="bottom"`） | 保留 `@click.self` 关闭语义 |
| `v-show` 页签 ×4 | `NTabs` | `AdminConsoleView` 合并桌面 / 手机两套 |
| 原生 `<table>` ×2 | `NDataTable`（`columns` + `render` + `scroll-x`） | 最大的单点改造 |
| 手写时间线 | `NTimeline` / `NTimelineItem` | `PersonDetailView` |
| 「加载中…」纯文字 | `NSpin` / `NButton :loading` | 不改数据加载时机 |
| 手写折叠面板 `showMore` | `NCollapse` | `TodosView` |
| 分段切换（wecom / pushplus） | `NRadioGroup` | `SettingsView` |

**主题映射**：`src/theme.ts` 用 `GlobalThemeOverrides` 把 `styles.css` 的 `@theme`
（`--color-bg/#faf7f2`、`--color-accent/#d9694a` 等）逐条映射，**一个色值都不许顺手优化**。
已在 `naive-ui-demo/src/theme.ts` 验证过，直接移植。

---

## 五、三条红线（不许换）

按 `ARCHITECTURE §7.6.2` 落地约束 3：

1. **FullCalendar 自定义 DOM**：`CalendarView.vue` 的 `#eventContent` 插槽、`.cal-pill*` / `.cal-dot`、
   `styles.css` 第 134–199 行的 `.fc` 变量染色**原样保留**。§7.6.1 明令不许用 `!important` 压 `.fc-*`。
   e2e 的 `.fc-daygrid` / `.fc-event` / `td[data-date]` / 拖拽坐标也靠这层结构。
2. **SSE 流式对话**：`AssistantChatView.vue` 的 `ReadableStream` 解包、`AbortController` + 120s
   空闲超时、`callId` 配对 `tool_call`/`tool_result`、双路径（图片 multipart / 文字 stream）、
   气泡 DOM 与工具步骤 `<details>` **整体保留**；只换按钮 / 输入 / 提示等原子件。
   Naive UI 没有聊天 / 流式 / 工具时间线组件。`ChatView.vue` 的气泡与失败重试快照同理。
3. **信息架构**：`nav.ts` 的 `BUSINESS_NAV` 是唯一事实源，`router/ia.test.ts` 断言每条路由都被归类；
   `AppShell` 的桌面侧栏 + 手机底 tab 双布局、管理后台不混在业务菜单里的约束都不改。

**Provider 挂载**：`App.vue` 用 `NConfigProvider` + `NMessageProvider` + `NDialogProvider` 包住**全部** `RouterView` 分支，包括 `isLogin` / `isAdminConsole` 两条裸分支，否则 `useMessage` / `useDialog` 在登录页和管理后台会失效。

> **2026-12-07 更正（v3.5）**：原写的是四个 Provider 含 `NNotificationProvider`。实测全项目零 `useNotification` 调用，
> 挂载它等于把 `notification` 整条实现塞进首屏，故撤掉；同时 `App.vue` 不再 `import { lightTheme }`
> （不传 `theme` 时各组件回退自带 light 主题，视觉等价）。详见 `ARCHITECTURE §7.6.2` 落地约束 4 / 5。

---

## 六、E2E 选择器迁移清单

| 用例 | 现有耦合 | 迁移后 |
|---|---|---|
| `calendar.mjs` | `.fc-daygrid` / `.fc-event` / `td[data-date]` / `boundingBox()` 拖拽 | **保留**（FullCalendar 红线），只改按钮定位 |
| `calendar-event.mjs` | `.fc-*`、placeholder、`page.on('dialog')` accept | 确认弹窗改点 `NPopconfirm` 的确认按钮；`.fc-*` 保留 |
| `persons.mjs` | `a.card` ×5、`label:has-text("按标签筛") select` + `selectOption()` | `getByRole('link')` / `data-testid`；下拉改点选 |
| `demo.mjs` | `a.card`、`getByRole('button', {name:/离线演示/})` | 保留 role 定位，卡片改 `data-testid` |
| `person-edit.mjs` | `a.card`、`input.input`、`label:has-text("称呼") input`、两个 placeholder、`form button:has-text("保存")`、`div.flex.items-center.justify-between`、3 处 `page.on('dialog')` | 全部改 `getByRole` + `data-testid`；确认改点按钮 |
| `todos.mjs` | `form input`、`div.flex.items-center`、`button:has-text("添加"/"删除")` | `getByRole('textbox')` / `getByRole('button')` |
| `assistant.mjs` | `textarea`、`getByRole('button', {name:'发送'})`、`iframe#harness-frame` 计数 0 | 保留（SSE 红线），只确认按钮可访问名不变 |
| `settings.mjs` | 3 个 `input[placeholder=...]`、`button:has-text("保存新密码")` | `NInput` 保留原 placeholder 即可 |
| `admin.mjs` | 只断言 body 文本与路由 | **不受影响** |
| `auth.mjs` | `form input` | 基本不受影响，回归时确认 |

**原则**（`ARCHITECTURE §8.1`）：禁止再用手写 class 与 Tailwind 布局类定位；统一
`getByRole` / `getByLabel` / `getByText`，需要锚点就加 `data-testid`。仅 FullCalendar 内部 DOM 例外。

---

## 七、逐批验收记录

| 批次 | 命令 | 结果 | 日期 |
|---|---|---|---|
| 0 / 1 | 文档一致性检查（禁令无残留、版本号、索引可达） | ✅ `ARCHITECTURE` 现为 **v3.5**（今晚因体积整改升版）；§7.6.1 禁令已无残留 | 2026-12-07 |
| 2 | `npx vue-tsc --noEmit` / `npm run build` / `npm test` | ✅ 类型零报错 · 构建通过 · vitest 6 文件 46 条全绿 | 2026-12-07 |
| 3 | 同上 + 登录 / 设置走查 | ✅ e2e `auth` / `settings` / `admin` 全绿 | 2026-12-07 |
| 4 | 同上 | ✅ e2e `today`（`todos` 用例）/ `persons` / `demo` 全绿 | 2026-12-07 |
| 5 | 同上 | ✅ e2e `person-edit` / `calendar` / `calendar-event` / `assistant` / `chat` 全绿 | 2026-12-07 |
| 6 | `E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs` | ✅ **10/10**（真后端 8000 + 真前端 5173，跑完 `--purge` 清场） | 2026-12-07 |
| 7 | 全量回归 | ✅ vitest 46 · `vue-tsc` 零错 · build 通过 · **后端 513 passed** · ruff 全绿 · `alembic current` = 0010 (head) · `check_api_docs` 70↔70 无漂移 · e2e 10/10 | 2026-12-07 |
| 9 | `npm run build` 体积对比 | ✅ 入口 361.31 → **282.85 KB**（gzip 114.75 → **95.44 KB**）· CSS 28.32 → 24.97 KB · precache 1275.33 → **1235.09 KiB** | 2026-12-07 |

### 6.1 E2E 迁移实际改动（2026-12-07）

| 用例 | 改了什么 |
|---|---|
| `persons.mjs` | `a.card` → `getByTestId('person-card')`；标签筛选从 `selectOption()` 改成点开下拉再点选项（`NSelect` 是虚拟下拉） |
| `person-edit.mjs` | 删掉 `page.on('dialog')`；改成等 `getByRole('dialog')` 可见后点 `getByRole('button', { name: '确认' })` 再等弹窗消失；`input.input` → `getByLabel('称呼')`；4 个「保存」用 `data-testid` 区分（`info-save` / `ledger-submit`）；往来行与行内「删」加 `ledger-row` / `ledger-delete` |
| `demo.mjs` | `a.card` → `getByTestId('person-card')`；「离线演示」按钮的 role 定位保留 |
| `todos.mjs` | `form input` → `getByTestId('todo-title-input')`；`div.flex.items-center` → `getByTestId('todo-row').filter({hasText})` |
| `calendar-event.mjs` | 删掉 `page.on('dialog')`，改成等 `.n-dialog` 后点「确认」；弹窗内的输入 / 保存 / 删除都限定在 `calendar-create-modal` / `calendar-event-modal` 作用域里（页面上有多个「保存」） |
| `settings.mjs` | 3 个密码框 → `getByTestId('settings-password-old/-next/-again')`；「保存新密码」→ `getByRole('button')` |
| `assistant.mjs` | `textarea` → `getByTestId('assistant-input')`；「发送」按钮可访问名不变；`iframe#harness-frame` 计数 0 的断言保留 |
| `auth.mjs` | `waitForSelector('form input')` → `getByRole('textbox').first().waitFor()` |
| `calendar.mjs` | **未改**：全文只有 `.fc-*` 与拖拽坐标，按红线原样保留 |
| `admin.mjs` | **未改**：只断言 body 文本与路由，不受组件影响 |

**加的 `data-testid`**：`person-card` / `tag-filter` / `tag-filter-option` / `info-save` / `ledger-submit` /
`ledger-row` / `ledger-delete` / `todo-title-input` / `todo-row` / `calendar-create-modal` /
`calendar-event-title-input` / `calendar-event-modal` / `settings-password-old|-next|-again` /
`assistant-input` / `assistant-send`。

**为什么输入类组件要用 `:input-props`**：naive-ui 2.45.3 的 `NInput` 没有 `inheritAttrs: false`，
裸写在标签上的 `id` / `data-testid` 会落到外层 `div.n-input` 上，`fill()` 直接失败。
统一走 `src/lib/testid.ts` 的 `inputTestId()`（`input-props` 的类型不接受 `data-*`，
直接写字面量过不了 `vue-tsc`，会报 TS2353）。

**全量回归命令**（沿用项目现行口径）：

```bash
cd frontend && npm test && npm run build
cd ../backend && uv run pytest -q && uv run ruff check . && uv run alembic current
cd .. && uv run python backend/scripts/check_api_docs.py
cd e2e && uv run python scripts/seed_e2e.py && E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs && uv run python scripts/seed_e2e.py --purge
```

> e2e 与 pytest 共用同一个本地库，跑完 e2e 必须 `--purge` 再跑 pytest（D-9 / BLOCKED，未改测试体系）。

---

## 八、边界

- 后端、`docs/06` 表结构、`docs/07` 接口、`docker-compose.yml`、`.env.example` **一律不动**。
- 不引入第二套 UI 组件库、不引入图表库、不引入 `axios`、不引入 copy-own 源码型方案。
- PWA 的 `NetworkOnly` `/api/` 规则、`theme_color`/`background_color` `#FAF7F2` 不动；
  只复验 `workbox.globPatterns` 与 precache 体积。
- 本地 commit，**不 push**。
