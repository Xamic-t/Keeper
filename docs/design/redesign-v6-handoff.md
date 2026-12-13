# Keeper 前端重设计 v6「档案」· 交接方案

> 2026-12-11 · 作者：上一任设计/实现 Agent · 状态：**第一阶段（样张）已完成，等用户批准；第二阶段（全量重写）未开始**
> 样张：[`docs/design/redesign-preview-v6.html`](./redesign-preview-v6.html)（单文件，零依赖，双击打开）
> 接手者：**设计已经定了，以样张为准**，你负责照着它把生产前端改写完。拿不准时以样张的 CSS 和 JS 为准，不要另外再设计一套。

---

## 0. 开工前必须知道的

1. **两阶段约束**：用户明确要求先出样张 → 用户批准 → 再动生产代码。**用户还没有批准样张。**下一任第一件事：请用户打开样张看，拿到「可以开始」的明确答复，再进 §5。用户要改什么，就先改样张，再改代码。
2. 必读（顺序不要乱）：`AGENTS.md` → `.impeccable.md` → `docs/ARCHITECTURE.md` §7.6.1 / §7.6.2 / §23.8 / §23.10–§23.12 → `docs/36-信息架构.md` §六 → `frontend/src/nav.ts` / `router/index.ts` / `router/ia.test.ts` / `api/types.ts` / `api/client.ts`。
3. 硬红线（违反就是返工）：
   - 不读 `.env`，不打印密钥或 PII；后端、接口、`api/types.ts` / `api/client.ts` 的契约**一行都不改**。
   - `nav.ts` 是导航唯一事实源；`ia.test.ts` 的 9 条断言必须保持全绿（一级菜单 ≤5 项、孤儿路由为 0、设置和后台不进一级菜单）。
   - FullCalendar 的 DOM 结构不动（`.fc-daygrid` / `.fc-event` / `td[data-date]` / 拖拽），只通过 `--fc-*` 变量换皮。
   - 助理 SSE 链路不动（`ReadableStream` / `AbortController` / `callId` 配对）；`v-html` 只允许从 `lib/markdown.ts` 一个出口进（markdown-it，`html:false`）。
   - `?demo=1` 离线演示、PWA（`theme_color` / `background_color`、`/api` NetworkOnly）保持原样。演示数据模块继续用动态 `import()`。
   - 先改文档，再改依赖和代码（宪法纪律 2 / §22）。不 commit、不 push，除非用户点头。不许 `git add .`。

---

## 1. 设计方向（定稿依据）

**「档案」**：把每个人当成一份私人档案，每次确认就是盖一个章。保留 `.impeccable.md` 的性格（克制、可信、有温度但不亲昵），也回到 `AGENTS.md` 写的原始方向——**用分隔线不用卡片，墨色当主色，印章红是唯一的高饱和色**。现行的陶土橙 + NCard 圆角卡片退役。

| 原则 | 落地 |
|---|---|
| 墨色主色 | 主按钮 = 墨底配纸色字（夜间主题自动反转）。每页最多一个主按钮 |
| 印章红只给「确认 / 到期 / 今天」 | 待确认印章、「记下」按钮、今天到期、日历上的今天、生日倒计时、未结清、「忌」字章，以及底部导航「今日」的一个小红点。别处一律不用 |
| 分隔线代替卡片 | 列表用 1px `--line`。只有三处用浮层面：温度仪表、对话里的动作卡片、抽屉 |
| 衬线体做档案感 | 页面大标题、人名、提醒标题、AI 综述、话术引用块、确认内容用 `--serif`；其余用系统无衬线 |
| 数字等宽 | 金额、日期、分数、计数一律 `tabular-nums` |
| 新增「夜」主题 | 暖黑底 `#131210`，不用纯黑，给凌晨关灯时用。跟随 `prefers-color-scheme`，设置里可以手动切 |

---

## 2. 设计令牌（直接抄进 `frontend/src/styles.css` 的 `@theme`）

```css
/* 纸（默认） */
--color-bg:#F6F4EF; --color-bg-2:#EEEBE4; --color-surface:#FFFFFF;
--color-ink:#1D1915; --color-ink-2:#5B544C; --color-ink-3:#958C81;
--color-line:rgb(29 25 21 / .085); --color-line-2:rgb(29 25 21 / .17);
--color-seal:#B3322A; --color-seal-soft:rgb(179 50 42 / .075);
--color-moss:#4D7457; --color-ochre:#94701F; --color-ochre-soft:rgb(148 112 31 / .10);
/* 夜：写在 [data-theme=night] 和 @media (prefers-color-scheme: dark) 里覆盖同名变量 */
--bg:#131210; --bg-2:#1B1916; --surface:#1E1C19; --ink:#ECE6DB; --ink-2:#A39A8E; --ink-3:#6E675E;
--line:rgb(236 230 219 / .075); --line-2:rgb(236 230 219 / .15);
--seal:#E0604F; --seal-soft:rgb(224 96 79 / .13); --moss:#86AD90; --ochre:#C9A257;

--font-sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans SC",sans-serif;
--font-serif:"Songti SC","Noto Serif SC","Source Han Serif SC","Source Han Serif CN","STSong",serif;
--ease-keeper:cubic-bezier(.2,.8,.2,1);
```

- **字号**：大标题衬线 700，手机 32 / 桌面 38；人名 36；提醒标题衬线 18.5；综述衬线 17 / 18，行高 1.95；正文 15–15.5；分组标题 13 / 600 / 字距 .06em；元信息 12.5；温度数字 46 / 300。
- **间距**：4 · 8 · 12 · 16 · 20 · 24 · 32 · 48 · 56。手机页边距 20，桌面 56。
- **圆角**：标签 6 · 按钮和输入框 10 · 仪表和动作卡片 12–16 · 底部面板 20 · 胶囊全圆。
- **触控**：可点区域至少 44px（勾选框看着是 22，用 `::after` 把触区扩到 44）。
- **内容最宽**（沿用 §23.8）：对话 720 · 列表和档案 1040 · 后台 1280。
- **动效**：180–400ms，统一用 `--ease-keeper`；要支持 `prefers-reduced-motion`。
- `theme_color` / `background_color`：样张的纸色是 `#F6F4EF`（夜色 `#131210`）。同步改 `frontend/vite.config.ts` 的 PWA manifest、`frontend/index.html` 的 `<meta name="theme-color">`（可加两行 `media="(prefers-color-scheme: light/dark)"`）以及 `docs/ARCHITECTURE.md` §7.6.2 第 7 条。

---

## 3. 第二阶段先改的文档（一行代码都不写之前）

1. **`docs/ARCHITECTURE.md`**（升 v4.0，写进变更记录）
   - §7.6.1 表格：删掉 `naive-ui` 那一行，新增 **`reka-ui`**（无样式的可访问基础组件，MIT，Vue 3）。「不用会损失什么」那一栏写：Dialog / Popover / Select / Tabs / Checkbox / Switch 的焦点陷阱、键盘导航、ARIA 都要手写，而且容易写错。
   - §7.6.2 整节改写成「自建组件层 `src/ui/` + reka-ui」。保留原来的约束 3（三块骨架不换）、5（首屏体积）、6（E2E 选择器）、7（PWA 复验）；约束 2 改成「令牌只在 `styles.css` 的 `@theme` 一处定义」；删掉约束 4（NConfigProvider 等）；「明确不用」清单加上 Naive UI。
   - §23.8「不变的红线」：删掉「Naive UI 三条坑」，换成「`ui/` 组件必须透传 `data-testid` 和 `aria-*`」。
2. **`.impeccable.md`** 的 Aesthetic direction 整段换成本文件 §1 和 §2 的要点，对齐对象从 v5 改成 `redesign-preview-v6.html`。删掉「统一使用 Naive UI `<NCard>`」和「陶土橙」。
3. **`AGENTS.md`**：开头的技术栈把「Naive UI」改成「自建组件 + reka-ui」。其他不动。
4. **`docs/05-产品形态与技术栈.md`** 和 `docs/00-索引.md` 的 design 行：同步「v6 为现行」。
5. **`nav.ts` 的 `SECONDARY_ROUTES.ingest` 文案**：改成「手机右下「投喂」悬浮按钮 / 桌面侧栏顶部「投喂」（快捷键 N）」。
6. `docs/48-决策落地执行记录.md` 追加一条执行记录。

---

## 4. 组件层 `frontend/src/ui/`（替换 Naive UI）

每个组件都必须透传 `$attrs`（尤其是 `data-testid`、`aria-*`）。行为交给 reka-ui，样式全部用 Tailwind 4 令牌写。样式**照抄样张同名 CSS**，样张 `<style>` 里对应的类名写在括号里。

| 组件 | 样张类 | 实现 | 取代 |
|---|---|---|---|
| `KButton` variant=`primary/seal/line/text`，size=`md/sm`，loading | `.btn*` | 原生 button | NButton |
| `KIconButton` | `.icon-btn` | button + aria-label 必填 | — |
| `KIcon` name | `ICONS` 对象 | 把样张的 SVG path 原样搬到 `ui/icons.ts` | emoji 图标 |
| `KInput` / `KTextarea` | `.input` `.field` | 原生 + label；`v-model` | NInput（注意原来 `:input-props` 的 testid 透传：改成直接加在 input 上） |
| `KSelect` | `.chip` + `.menu` | reka `Select` | NSelect（e2e 原来用 `optionTestId`，要改成 `getByRole('option')`） |
| `KSegmented` | `.seg` | reka `ToggleGroup`（单选） | NRadioGroup 之类 |
| `KChip` / `KTag` / `KBadge` | `.chip` `.ptag` `.badge` | span 或 button | NTag |
| `KCheck` | `.chk` | reka `Checkbox`，圆形 | NCheckbox |
| `KSwitch` | — | reka `Switch` | NSwitch（设置页） |
| `KSheet` | `.layer .sheet` | reka `Dialog`；手机从底部弹出，桌面从右侧滑出（容器查询 `@container app (min-width:900px)`），加 `center` 变成桌面居中弹窗 | NDrawer / NModal |
| `KConfirm` | — | reka `AlertDialog`，配 `useConfirm()` 返回 Promise | `useDialog` |
| `KToast` + `useToast()` | `.toast` | 单例 store | `useMessage` |
| `KMenu` / `KPopover` | `.menu` | reka `DropdownMenu` | NDropdown |
| `KTabs` | `.ptabs` | reka `Tabs`（role=tab） | NTabs |
| `KSpinner` / `KSkeleton` / `KEmpty` | `.spin` `.empty` | — | NSpin / NEmpty |
| `PageHeader` / `SectionHeader` | `.ph` `.sec-h` | 改写现有的 `components/PageHeader.vue` | — |
| `SealMark` / `Stamp` | `.seal-mk` `.stamp` | 印章，带动画 | — |

`App.vue`：删掉 NConfigProvider / Message / Dialog 三个 Provider，挂上 `<KToastHost/>` `<KConfirmHost/>`（登录页和后台两条裸布局分支也要覆盖到）。删 `src/theme.ts` 与 `src/lib/testid.ts`（`KInput` / `KTextarea` 原生支持 `inheritAttrs: false` 直接透传 `data-testid` 到 `<input>` / `<textarea>`）。注意 `frontend/` 用 `pnpm-lock.yaml`，依赖变更请用 **`pnpm add reka-ui`** 与 **`pnpm remove naive-ui`**。

**响应式**：AppShell 根节点加 `@container/app`（Tailwind 4 自带 `@container` / `@[900px]/app:`），各页面用容器断点，不用视口断点。这样和样张一致，也方便在 e2e 里测窄容器。

---

## 5. 逐页落地清单（功能一项都不能少）

每一页都要：保留原有的全部 API 调用和交互；保留所有现有 `data-testid`（下面列了关键的）；`grep` 原文件里每一个 `@click` 和 `api.` 调用，逐条核对新文件里都还在。列表操作后本地更新视图，不要 `await load()`（AGENTS 的坑）。

### AppShell（`components/AppShell.vue`）
- 手机：状态栏下面就是内容；底部 5 个 tab（来自 `BUSINESS_NAV`，图标改用 `KIcon` 名，`nav.ts` 的 `icon` 字段换成图标 key）。右下悬浮「＋ 投喂」药丸按钮，在 `/` 和 `/confirm` 隐藏。底部要留 `env(safe-area-inset-bottom)`。
- 桌面：左侧栏 248px，从上到下是 字标 Keeper（衬线）+ 日期 →「＋ 投喂」主按钮（快捷键 N）→ 导航 → 底部账号区（头像字母、名字、角色、设置 · 管理后台（仅 owner）· 退出）。
- 「今日」导航上的红点：只在 today 接口有 `due === 今天` 的项时显示（拉一次 today 接口，或者共享 store），没有就不显示。

### 对话 `/`（`AssistantChatView.vue`，801 行，最复杂）
- 逻辑层一行不改，只换模板和样式：
  - 用户气泡用 `.bubble-u`；助理不用气泡，前面是「K」字标 + Keeper，下面直接是正文。
  - 步骤条：进行中展开成 `.steps`（转圈 → 打勾 + 耗时），结束后折叠成 `.steps-pill`「查了 N 步 · X 秒」。`data-testid="assistant-steps-toggle"` / `assistant-steps` / `assistant-content` / `assistant-send` 都要保留。
  - Markdown 样式按 `.md`：有序列表用小圆序号；`blockquote` 用衬线、加左边线，右上角给「复制」按钮（`lib/markdown.ts` 渲染完后，在 `onBodyClick` 里加复制按钮，或者在渲染函数里给 blockquote 包一层。**不许放开 html**）。
  - 动作卡片 `.acard`：成功的给 链接 + 撤销（沿用现有的 `actionView` / `canUndo` / `undoAction`）；失败的用 `.acard.fail`（虚线框 + `failureText`）；已撤销的用 `.undone`。
  - 输入框固定在底部（手机在 tab 栏上方），包括 附图 / 预览 / 移除、建议问题胶囊、以及边界提示「对话里发图只看这一张；整批截图请用『投喂』」。
  - 保留：`notice` / `degraded` / `truncated` / 重试 / 「正在想…」。

### 今日 `/today`（`TodayView.vue` + `TodoEditDrawer.vue`）
- 顺序：日期 → 一句话概括 → 待确认印章条（`pending_count` / `pending_preview`）→ 该联系的（`type==='reminder'`：`title` 作衬线标题，`subtitle` 作正文；到期标签按 `due` 算；`unsent` 显示琥珀色「未推送」，`unsent_reason` 放进 title 属性；按钮：转待办、看档案）→ 待办（`KCheck` 加 `toggleDone`，点正文打开 `TodoEditDrawer`（换成 KSheet），已完成默认收起，`tasks_more` 提示）→ 最近记下的（`recent`）→ `degraded` 提示。
- 桌面右栏：待确认、本周条（7 天，点进日历）、最近记下的。本周条用 calendar store 的数据，没有就隐藏。
- 保留 `today-todo-${id}`、错误提示放在链外（R4-02 那个坑）、「去投喂」的入口（现在由 FAB 和侧栏承担，页尾那个按钮可以删）。
- TodoEditDrawer：标题、备注、截止日、关联的人、`remind_policy` 用分段控件、`remind_offsets` 用胶囊（最多 5 个，0..60）、删除二次确认。新建也走同一个抽屉。

### 人 `/persons` 和档案 `/persons/:id`（`PersonsView.vue` / `PersonDetailView.vue`，1270 行）
- 桌面是主从布局：`/persons` 和 `/persons/:id` 都渲染「左列表 300 + 右档案」。`/persons` 不带 id 时右边显示空态「选一个人」，**不要擅自改路由**。手机保持两页，档案页顶部有「‹ 人」返回，桌面用面包屑（修 docs/36 D8）。
- 列表：搜索、标签筛选（`tag-filter`）、新建（抽屉）、`person-card`。**列表接口没有温度，不要显示温度。**
- 档案顺序：名字 + 主体 / 角色 / 阶段（标「手动」）/ 最近联系 → 人设标签（置顶的带图钉；添加用 `tag-input` / `tag-category` / `tag-add`）→ 温度（手机默认折叠，展开有走势线 `history`、五维、`alert_allowed` 文案、`insufficient` 空态；`temperature-quadrant`）→ 综述（衬线 + 左线；`summary_stale` 显示「更新中」；重写按钮）→「忌」章（`taboo`）+ 生日（含农历）/ 送礼预算 / 往来合计 → 分页签：时间线 · 事实（按 `layer` 三层分组，点开看 `evidence`，置信 <0.7 标「存疑」，编辑 / 删除 / 手动补录）· 往来（`ledger-submit` / `ledger-row` / `ledger-delete`）· 事件（`event-row`）。
- 编辑档案抽屉（`info-save`、`roles-select`）：称呼、主体、角色（可自定义）、阶段、预算、禁忌、备注、自定义字段（新增 / 编辑，`FIELD_TYPES` / `FIELD_LAYERS`）。「⋯」菜单：合并、导出、删除（二次确认，说清会删掉什么）。
- 桌面右栏：温度（常展开）+ 关键信息。

### 往来 `/ledger`（`LedgerView.vue`）
- 概览条（`ledger-summary` / `ledger-total-in` / `ledger-total-out` / `ledger-unsettled-toggle` / `ledger-unsettled-amount`），点「待结清」切换只看未结清。
- 筛选：方向用分段控件（`ledger-filter-direction`），类型 / 状态 / 时间用 KSelect（`ledger-filter-kind` / `-settled` / `-range`）。
- 按月分组，带当月收付小计（**小计在前端按当前页数据算，并注明是当页**；不要加新接口）。行（`ledger-row`、`ledger-person-link`、`ledger-unsettled-badge`）：手机点一行出操作面板，桌面悬停露出 `ledger-settle` / `ledger-delete`。分页沿用 meta 里的 `has_next`。
- 「记一笔」用 KSheet，原有表单字段的 testid 全部保留（`ledger-form-person` / `-direction` / `-kind` / `-submit` 等）。

### 确认 `/confirm`（`ConfirmView.vue`）
- 按人分组；每条显示 类别 · 置信（<0.7 标琥珀「请留意」）· 衬线内容 · 出处 + 缩略图（点开 `ImageLightbox`）。按钮：不记 / 改（就地编辑后 `saveEdit`）/ 记下（印章红，盖「已记」章的动画约 650ms，然后收起）。
- 不同 `kind` 的 `confirmTyped` / `rejectTyped`；未归属分组用 `assignOne`（「归给谁…」，从最近 20 人里选，带搜索）；「全部记下」= `confirmAll`。
- 盖章动画在 `prefers-reduced-motion` 下直接淡出。

### 日历 `/calendar`（`CalendarView.vue` + `stores/calendar.ts`）
- FullCalendar 保留。改 `styles.css` 里的 `.fc` 变量：今天的格子用 `--seal-soft`，事件用墨色和浅底，到期类事件用印章色（通过 eventClassNames 加类名，不压 `.fc-*`）。
- 手机：月格只显示圆点，下面列当天日程；桌面：右侧是当天日程栏。拖拽改日期、`.cal-pill`、农历标记全部保留。

### 投喂 `/ingest`（`IngestView.vue`）
- 页面保留（深链接和 e2e 要用），版式照样张的投喂面板：大号「选截图」区（多选、`uploadLimits`、重复图片 hash 提示）→「或者记一句」文本框 → 「刚投喂的」状态列表（处理中转圈 / 失败原因 / 抽出 N 条 → 去确认）。
- FAB 和侧栏按钮可以直接打开同一个 Sheet（组件复用，里面嵌 IngestPanel），也可以跳 `/ingest`。**两种都能用，但 IA 里只算一个入口。**

### 设置 `/settings`、登录 `/login`、待办引导 `/todos`、后台 `/admin`
- 设置：按 docs/36 D3 分组（账号与安全 / 通知 / 数据 / 助理与关于），用 `KTabs` 保留原有 `settings-tab-account` / `settings-tab-data` / `settings-tab-assistant` 等 `data-testid`（`e2e/cases/settings.mjs` 强依赖），分组内用分隔线排版。新增「外观：跟随系统 / 纸 / 夜」，存 localStorage，不进后端。原有项全部保留：离线演示、保留原图、推送通道、待办模板（`template-title`）、改密码（`settings-password-old`/`next`/`again` +「保存新密码」）、导出、版本信息、prompt 和模型版本、退出。
- 登录：纸色底，居中一栏，宽 360。字标 Keeper（衬线 40）+ 一句「人只做两件事：投喂，和查看」+ 账号、密码、墨色登录按钮 + 离线演示入口。
- `/todos`：一段引导文案 + 按钮去「今日」。
- `/admin`：裸布局、最大宽 1280。顶部身份条「你正在以管理员身份使用 Keeper 后台 | ← 返回应用」（D7）。概览 / 账号 / 行为 / 系统 / 审计 用 KTabs；表格用原生 `<table>` 加分隔线样式、等宽数字；建号、禁用、重置密码用 KSheet 或 KConfirm。`adminFormat` 不动。

---

## 6. 执行顺序

1. 用户批准样张 →
2. 改文档（§3）→
3. 改 `styles.css` 令牌和 `@container`，建 `ui/` 组件，写组件单测（vitest：按钮的 loading/disabled、Sheet 的打开/Esc/焦点归还、Select 的键盘操作）→
4. AppShell + App.vue 去掉 Provider →
5. 逐页改写，顺序：Login → Today + TodoEditDrawer → Persons + PersonDetail → Ledger → Confirm → Assistant → Ingest → Calendar → Settings → Todos → Admin。**每改完一页就跑一遍下面的验证**，不要攒到最后 →
6. `pnpm remove naive-ui`；`grep -r "naive-ui" frontend/src e2e` 必须没有结果 →
7. 全量验证（§7）→ 汇报（AGENTS 要求的格式：改了什么、为什么、实际跑了哪些命令、结果如何、哪些没验证）。

---

## 7. 验证（全部真跑，不能伪造）

```bash
cd frontend
npx vue-tsc --noEmit
npm run test            # 含 ia.test.ts 9 条、client 契约、demo fixture、markdown
npm run build           # 和 v3.5 的入口 chunk 290 KB 比，应该明显更小，把数字写进汇报
cd ../e2e && node run.mjs   # 11/11
cd ../backend && uv run python scripts/seed_e2e.py --purge   # e2e 跑完必须清场
```

- e2e 选择器：原来依赖 Naive 内部结构的（`.n-dialog`、`.n-*`）一律改成 `getByRole` + `data-testid`。允许改 e2e 用例的**选择器**，**不允许改断言的业务含义**。
- 手工验收：390×844 和 1440×900 两档，纸和夜两套主题，每页截一张图；用 `?demo=1` 断网再走一遍；PWA「添加到主屏幕」后离线打开。
- 无障碍：Tab 键能走遍所有页面；Sheet 打开时焦点被困在里面，关掉后焦点回到触发按钮；颜色对比度——`--ink-3` 只用在辅助信息上（纸主题对比度约 3.2:1，**不能用在正文**）。

### 7.1 现有 11 条 E2E 用例精确选择器契约（重写时务必保留）

| 用例文件 | 依赖的 role / 文案 / `data-testid` | 迁移注意 |
|---|---|---|
| `auth.mjs` | `today-new-todo` | 登录进入后等待今日页新建按钮 |
| `demo.mjs` | 按钮 `/离线演示/`、`person-card` | 登录页保留「离线演示」按钮 |
| `assistant.mjs` | `assistant-input`、按钮 `发送`、无 `iframe#harness-frame` | `KTextarea` 直接挂 `data-testid="assistant-input"` |
| `todos.mjs` | `today-new-todo`、`todo-title`、`todo-save`、按钮 `删除` → `确定删除`、`todos-go-today` | `/todos` 引导页保留 `todos-go-today` |
| `persons.mjs` | `person-card`、`tag-filter`、`tag-filter-option`（含 `全部人` / 标签名） | `KSelect` 选项保留 `data-testid="tag-filter-option"` 与「全部人」文案 |
| `person-edit.mjs` | `person-card`、按钮 `编辑`(exact)、`info-save`、按钮 `记一笔`、`ledger-submit`、`ledger-row`、`ledger-delete`、按钮 `导出 JSON`、`role="dialog"` 内 `确认` | `KConfirm` 必须暴露 `role="dialog"`（或同步 `person-edit.mjs`），确认按钮文案 `确认`；导出按钮含 `导出 JSON` |
| `ledger.mjs` | `ledger-summary`、按钮 `+ 记一笔`、`ledger-form-person`/`amount`/`note`/`submit`、`ledger-row`、`ledger-person-link`、`ledger-delete`、`role="dialog"` 内 `确认` | 桌面 `ledger-delete` 悬停显示用 `opacity-0 group-hover:opacity-100`，**不要用 `hidden`/`display:none`**，保证 Playwright 可点 |
| `calendar.mjs` | `.fc-event`、`td[data-date="YYYY-MM-DD"]`（拖拽） | FullCalendar DOM 不可改 |
| `calendar-event.mjs` | 按钮 `新建`、`calendar-event-modal`、`calendar-event-title-input`、按钮 `删除`、`.n-dialog` → `确认` | **唯一硬编码 `.n-dialog` 的用例**：去 Naive UI 时把 `page.locator('.n-dialog')` 改为 `page.getByRole('dialog')`（或 `alertdialog`） |
| `settings.mjs` | `settings-tab-data` / `assistant` / `account`、`settings-password-old`/`next`/`again`、按钮 `保存新密码` | 设置页用 `KTabs` 保留三个 `data-testid` |
| `admin.mjs` | 仅断言页面文本与路由权限 | 保留顶部身份条与四/五页签数据渲染 |

---

## 8. 样张的已知局限（不要当成需求照搬）

- 样张数据是编的。提醒卡片只用了 `title` + `subtitle`，生产也一样，**不要为了好看去加后端字段**。
- 对话里的「查过的档案」卡片和失败卡片是在演示 `actions` 字段的几种形态；实际有几张卡由后端返回决定。
- 日历在样张里是手写的网格，**生产仍然用 FullCalendar**。
- 中文衬线字体靠系统自带：macOS / iOS 有宋体（Songti SC），Android 和 Windows 会回落到 Noto Serif SC 或系统 serif，观感会差一些。要不要自托管一个衬线字体子集（体积约 +300 KB）是**待用户拍板的事项**，写进 `docs/29`，不要擅自加。
- 「夜」主题和桌面快捷键 N 是新增的体验，不涉及后端。如果用户不要，删掉就行。

## 9. 待用户拍板（写进 `docs/29-待决策清单.md`）

| 编号 | 问题 | 建议 |
|---|---|---|
| UI-1 | 批准 v6 样张，开始第二阶段？ | 等用户明确回复 |
| UI-2 | 引入 `reka-ui`（无样式基础组件）替换 Naive UI | 建议引入；不引入的话焦点和键盘要全部手写 |
| UI-3 | 是否自托管中文衬线字体子集 | 先不做，系统字体回落 |
| UI-4 | 「夜」主题默认跟随系统 | 跟随系统 |

---

## 10. 下一任接手提示词（确认样张后直接复制给新对话）

> 你正在接手 **Keeper**（`/Users/xamic/Customers_System`）前端重设计 v6「档案」的**第二阶段（全量重写）**。
> 视觉与交互设计已由上一任定稿，样张位于 `docs/design/redesign-preview-v6.html`，完整交接方案位于 `docs/design/redesign-v6-handoff.md`。
>
> 请先按顺序通读：`docs/design/redesign-v6-handoff.md`、`docs/design/redesign-preview-v6.html`、`AGENTS.md`、`.impeccable.md`、`docs/ARCHITECTURE.md`（§7.6 / §23.8 / §23.10–§23.12）。
>
> 严格遵循交接方案中的设计令牌、组件架构（移除 Naive UI，改用 `src/ui/` + `reka-ui` + Tailwind CSS 4）、先改文档再改代码规则、逐页功能与 E2E 选择器契约（§7.1），完成全部页面重写并通过 `npx vue-tsc --noEmit`、`npm run test`、`npm run build`、Playwright E2E `11/11` 与 `seed_e2e.py --purge`。
>
> （若我对样张有微调意见，我会附在下方；否则完全忠实于 `redesign-preview-v6.html` 执行。）
