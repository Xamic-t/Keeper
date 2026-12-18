# Keeper · 项目架构设计文档

> **这份文档是项目的总纲。** 任何人（包括三个月后的你）接手这个项目，先读这一份。
> 它讲两类东西：**业务边界**（做什么）和 **工程规范**（怎么建）。
> 细节在分文档里，本文负责给规则、给索引，不重复细节。
>
> **本文的效力**：新增依赖、调整目录、自定义错误码、更换框架——**都必须先改本文，写明原因，再动代码。**
>
> 版本：v4.0 · 2026-12-11（前端重设计 v6「档案」落地：移除 Naive UI，改用自建组件层 `src/ui/` + `reka-ui` + Tailwind CSS 4 单一令牌；支持「纸 / 夜」双主题；PWA `theme_color` 同步为 `#F6F4EF`）

---

# 第一部分 · 业务边界

## 1. 一句话

> **人只提供原始材料（聊天截图、一句话），系统负责记住、判断、在该出手时提醒。**

它回答的不是"他是什么人"，而是"**我现在该做什么**"。

## 2. 用户与场景

### 2.1 谁在用

一个人经营私域的主播 / 小生意人。维护 **20 人以内**（上限）的核心哥姐与客户。
不是团队，不是公司，没有运营助理。

### 2.2 三个真实场景

| 场景 | 时刻 | 用户动作 | 系统动作 |
|---|---|---|---|
| **收提醒** | 早上 7-9 点，还没起床 | 看一眼手机 | 推送"今天该管谁" |
| **投喂** | 晚上 11 点后，刚下播，困 | 批量传截图 | 认出是谁、抽出事实、列成卡片 |
| **查档案** | 见人前 10 分钟，在车上 | 翻一眼 | 一句话说清这人是谁、别踩什么雷 |

**共同点**：都在手机上进行，都发生在用户**没耐心**的时候。整个产品的信息密度必须为"扫一眼"设计，不是"坐下来研究"。

### 2.3 三条不可妥协的原则

1. **人只做两件事：投喂和查看**——任何要求"先整理再录入"的设计都是失败的
2. **AI 的建议必须带依据**——没有出处的建议，用户不会信
3. **不确定的交给人，AI 不许硬猜**——生日、金额、禁忌抽错，比没有系统更糟

## 3. 主要业务逻辑

后端全部代码服务于这六条线。**判断一个函数该不该存在：它属于哪条线？说不出来就是多余的。**

```
① 投喂线   图片/文字 → 存储 → 异步抽取 → 确认队列 → 落库
② 画像线   事实变更 → 综述重写 → 标签派生 → 关系价值重算
③ 时间线   事件生成 → 日历查询 → 提醒扫描 → 推送 → 转待办
④ 查询线   人列表 / 档案 / 时间线 / 标签筛选
⑤ 治理线   认证 / 隔离 / 删除 / 导出 / 设置
⑥ 支撑线   定时任务 / 文件 / 审计
```

### 3.1 每条线的关键约束

| 线 | 最难的地方 | 约束 |
|---|---|---|
| 投喂 | VLM 抽不准 | **宁可少抽，不可错抽**；低置信度全进确认队列 |
| 画像 | 档案会变脏 | 事实带**半衰期**，过期自动降权 |
| 时间线 | 漏一条就是事故 | 提醒**幂等**，定时任务重跑不重复发 |
| 查询 | "谁喜欢茶"这类跨人筛选 | 走 **SQL + 标签**，不走 RAG |
| 治理 | 多用户串数据 | **RLS 在数据库层强制**，不靠应用层自觉 |
| 支撑 | 模型挂了 | **模型故障不能导致数据丢失** |

## 4. 主要功能

| 模块 | 做什么 | 版本 |
|---|---|---|
| **投喂** | 截图（多选）/ 一句话 / 手动补录 | V1 |
| **确认队列** | 抽取结果逐条 ✓ / ✗ / 改 | V1 |
| **人** | 档案、综述、标签、时间线、多重关系 | V1 |
| **往来** | 打赏 / 订单 / 礼物 / 收付款 | V1 |
| **日历** | 生日（含农历）/ 节日 / 结款 / 自定义 | V1 |
| **提醒** | 日期驱动 + AI 建议（带依据）+ 话术 | V1 |
| **待办** | 固定模板 + AI 生成 | V1 |
| **今日** | 一屏看全今天该做什么 | V1 |
| **设置** | 原图保留开关 / 推送通道 / 改密码 | V1 |
| **导出** | 全量 ZIP + 单人 JSON | V1 |
| **管理** | **独立管理后台**（`/admin`，独立侧栏，不混在业务菜单）：概览 / 账号管理 / 每个账号的行为量 / 系统信息 | V1 |
| **离线回放** | 预录 fixture，断网演示完整流程 | V1 |
| **助理** | 主界面一级菜单里的原生对话：发文字/图片、问问题、让模型建待办与事件 | V1 |
| **关系温度** | 五维打分驱动活跃窗口 | V2 |
| **需求感知** | 温度 × 场景的 2×2 判断 | V2 |
| **对话式问答** | 混合检索路由 | V2 |
| **助理编排** | DeepSeek Harness 驱动（工具调用可见），主服务只做 BFF | V2（2026-11-03 起） |
| **RAG 检索** | 投喂/事实/综述 → 切片 + 向量（默认硅基流动 `BAAI/bge-m3`，1024 维，OpenAI 兼容可配）→ `keeper_search` 工具；没配 key 时切片照写、检索退化为关键词 | V2（✅ 2026-11-04 上线，12-10 全流程补齐） |

## 5. 边界：明确不做

| 不做 | 为什么 |
|---|---|
| 自动抓取微信/抖音聊天 | 违反平台协议，会封号 |
| 全自动归档（AI 抽完直接落库） | 抽错了你不知道，比没系统更糟 |
| AI 替我聊天 | 只帮记和提醒，说话的还是人 |
| 团队协作（多人共享客户库） | 多用户是"每人独立空间"，不是共享 |
| 原生 App / 小程序 | 响应式 Web + PWA 够用 |
| 做平台 / 做社区 | 一个极锋利的个人工具，比平庸平台有价值 |

**2026-11-02 决策**：D1-A 保留 PWA 为 V1 要求；D4-A 保留离线回放为 V1 验收项；
D5-A 补最小管理 UI。实现记录见 `docs/archive/27-决策落地记录.md`。

---

# 第二部分 · 工程规范

## 6. 技术架构总览

```
┌──────────────────────────────────────────────────┐
│  浏览器（手机 / 电脑）                              │
│  Vue 3 SPA + Tailwind + PWA                      │
└────────────────────┬─────────────────────────────┘
                     │ /api/*  JSON
┌────────────────────┴─────────────────────────────┐
│  Caddy（自动 HTTPS + 托管前端静态文件 + 反代 API）    │
└────────────────────┬─────────────────────────────┘
                     │
┌────────────────────┴─────────────────────────────┐
│  Uvicorn + FastAPI（API 容器）                     │
│  ├── api/      路由（薄）                          │
│  ├── services/ 业务逻辑（不 import fastapi）        │
│  ├── models/   SQLModel 表定义                     │
│  └── core/     安全、错误、日志                     │
├──────────────────────────────────────────────────┤
│  Scheduler（同一镜像的独立容器）                    │
│  └── jobs/daily.py --serve（APScheduler 08:00）    │
├──────────────────────────────────────────────────┤
│  PostgreSQL 17（RLS 行级隔离）                     │
│  data/uploads/  截图原图                           │
└──────────────────────────────────────────────────┘
                     │
        企业微信 webhook → PushPlus（降级）

Harness：`dsh --profile sdk` 常驻 stdio 子进程，由 API 进程按用户孵化（一用户一进程），
         不是独立容器、没有监听端口、没有 Web UI。挂了只让这一轮降级为内置对话。
```

**一句话**：一个 Python API + 一个定时任务进程 + 一个 Vue 静态包 + 一个 Postgres 实例；
Harness 是 API 进程内的常驻子进程（见 19.7.12），前端零感知、不依赖端口。
**2026-11-06 起删除 `assistant` compose profile / 3080 Web UI / 静态 token**：
这三件是 19.7.10 被用户否决的东西，留着就是一条可走的越权旁路（见 `docs/40` H1）。

### 6.1 进程与故障边界（2026-11-02 起）

| 进程 / 容器 | 起什么 | 挂了会怎样 | 为什么这样切 |
|---|---|---|---|
| `app` | Uvicorn + FastAPI | 页面和接口全部 502 | 主服务 |
| `scheduler` | `python -m app.jobs.daily --serve`（每日 08:00） | 当天不生成/不推送提醒；可手动 `uv run python -m app.jobs.daily` 补跑 | **不让定时任务拖垮 API**；API 发布也不会打断定时器 |
| `web` | Caddy：静态文件 + 反代 `/api` | 全站打不开（但 API 还活着） | HTTPS 与静态托管分离 |
| `db` | PostgreSQL 17 | 全站不可用 | 唯一业务真相源，备份优先级最高 |
| `dsh --profile sdk`（API 进程孵化） | 每用户一个常驻 Node 子进程，stdio JSON-RPC | 这一轮自动降级为内置对话；投喂/提醒/待办不受影响 | 不监听端口、不占容器；失败域只有当前这一轮（19.7.12） |

**部署脚本契约**：`deploy.sh` 必须同时起 `app` + `scheduler` + `web`；只起 API 视为部署不完整。`deploy.sh` 的健康检查在 `app` 容器内直测 `http://127.0.0.1:8000/api/health`（避免 Caddy 开启 HTTPS 后 `http://127.0.0.1` 返回 `308` 误判失败），并在迁移后幂等执行 `uv run python scripts/seed_catalog.py`。`docker-compose.yml` 为 4 个服务统一配置 `json-file` 日志轮转（`max-size: 20m`、`max-file: 3`），防止长期运行撑满磁盘。
**本地开发**：`./dev.sh` 默认起 scheduler；调接口不想被写库干扰时用 `./dev.sh --no-scheduler`。

> ✅ 2026-11-02 决策 D3-A：确认采用 **API + Scheduler 双进程**。理由：scheduler 崩了不影响 API，
> API 发布也不打断定时器；多 worker 部署时不会重复跑同一份提醒。不再回到单进程方案。

---

## 7. 后端语言与框架

> **规则：更换语言、框架或核心 SDK，必须先改本节，写明原因，再动代码。**
> 允许的理由：安全漏洞无补丁 / 核心依赖停止维护 / 已确认的性能瓶颈。
> 不允许的理由："看起来更先进" / "网上说那个更快" / "想试试新技术"。
>
> **例外（2026-11-13 登记）**：上面三条是"技术栈底座"的替换判据，**不覆盖项目所有者直接拍板的产品 / 工程决策**。
> 这类决策同样必须**先改本文、写明可核查的理由、再动代码**；但理由要落到**维护成本或能力缺口**，
> 不得包装成"性能瓶颈"来套用上面的条款。已登记的例外只有一条：**§7.6.2 引入 Naive UI**。
> 它换的是"UI 原子组件由谁实现"，**没有更换语言、框架、后端 SDK，也没动表结构 / 接口 / 部署拓扑**。

### 7.1 定稿

| 项 | 选择 | 版本 |
|---|---|---|
| 语言 | **Python** | 3.13 |
| 框架 | **FastAPI** | 最新稳定 |
| ORM | **SQLModel** | 最新稳定 |
| 迁移 | **Alembic** | 最新稳定 |
| 数据库 | **PostgreSQL**（镜像带 pgvector，V1 不启用向量检索） | 17 / 0.8+ |
| 定时任务 | **APScheduler** | 3.x |
| 模型 | DeepSeek `deepseek-flash`（主）→ 通义 `qwen-vl-max`（备） | — |

### 7.2 为什么是 Python

| 理由 | 具体到这个项目 |
|---|---|
| **AI 生态是 Python 优先的** | VLM 调用、向量、图像处理，Python 的 SDK 永远最新最全 |
| **开发者已有实操经验** | 学习成本为零——这一条比任何技术优势都重要 |
| **脚本化能力强** | 抽取调试、数据修复、批量回填，写个脚本就能跑 |
| **类型系统够用** | Python 3.13 + Pydantic 的类型校验，对业务代码完全够 |

**不选 Node/TypeScript 统一全栈**：前后端同语言听起来省事，但 AI 生态（模型 SDK、图像处理）在 Node 侧明显薄弱。**为了语言统一去牺牲 AI 能力，是本末倒置。**

**不选 Go / Rust**：性能不是这个项目的瓶颈。20 人规模的瓶颈在"AI 抽得准不准"，不在"每秒能处理几个请求"。用 Go 写，你会为每个 AI 功能找库、封装、踩坑。

### 7.3 为什么是 FastAPI

**先说清它是什么：微框架，不是全家桶。** 它只解决一段——`HTTP 请求进来 → 校验参数 → 调你的函数 → 返回 JSON`。

选它的四个真理由：

| # | 理由 | 落到哪一行代码 |
|---|---|---|
| 1 | **Pydantic 校验抽取结果** | VLM 返回的 JSON 字段缺失、类型错、多抽少抽都是常态，schema 写一次校验就有了 |
| 2 | **自动 OpenAPI** | 前端 TS 类型从 `/openapi.json` 生成，前后端字段永远对得上 |
| 3 | **依赖注入适配 RLS** | 每个请求注入带 `SET LOCAL app.user_id` 的 session，隔离不靠自觉 |
| 4 | **异步原生** | 调模型等几秒不阻塞其他请求 |

**不是因为它快。** 你这个并发量，Starlette 的性能优势一点都用不上。**单纯为了性能选它，就是过度选型。**

### 7.4 为什么不选 Django

Django 是全家桶：自带 ORM、Admin、用户系统、权限、模板、迁移。为什么不用？

| 维度 | Django 给的 | 对这个项目的实际影响 |
|---|---|---|
| **自带 Admin 后台** | 开箱即用的数据管理界面 | **用不上**——这个产品自己的界面就是全部，不需要第二个后台 |
| **自带用户/权限体系** | 完整的 auth、组、权限 | **太重**——我们只要"一个账号 + 一个密码 + 两种角色" |
| **Django ORM** | 和框架绑死 | **不合适**——异步支持是后补的，和 async 路由配合别扭 |
| **模板 + 表单** | 服务端渲染 | **用不上**——前端是 Vue SPA |
| **约定优于配置** | 目录、命名都定死 | **双刃剑**——你的业务形状（Person × Relationship）不贴 Django 的约定 |
| **自动 API 文档** | 需第三方插件 | FastAPI 自带 |
| **学习曲线** | 陡，要学一堆"魔法" | 一个人做，学 Django 的时间够写两个功能 |

**最关键的一条**：Django 的好处全部集中在"快速做一个带后台的内容管理系统"。**而我们的产品恰恰不需要后台**——它的界面就是它的全部。

> 反过来说：如果哪天需求变成"要给运营团队做后台管理界面"，Django 会立刻变成更好的选择。**但现在不是。**

### 7.5 为什么不选 Flask

Flask 和 FastAPI 同属微框架，为什么不选更"经典"的？

| 维度 | Flask | FastAPI |
|---|---|---|
| **类型校验** | 无，要自己装 marshmallow / pydantic | **Pydantic 内置** |
| **自动 API 文档** | 需 flasgger 等插件，配置繁琐 | **自动生成，零配置** |
| **异步** | 需换 Quart，或 ASGI 适配 | **原生** |
| **依赖注入** | 无 | **`Depends` 内置** |
| **生态** | 更老、更广 | 更现代、增长更快 |
| **AI 熟悉度** | 高 | **很高** |

**一句话**：Flask 能做的 FastAPI 都能做，而且自带了三样 Flask 要额外装的东西（校验、文档、依赖注入）。**没有理由选一个需要更多胶水的方案。**

### 7.6 框架自带 vs 需要额外库

**自带（不用装）**：

| 能力 | 用什么 |
|---|---|
| 路由分组 | `APIRouter` |
| 请求/响应校验 | Pydantic v2 |
| 依赖注入 | `Depends` |
| API 文档 | `/docs`、`/redoc`、`/openapi.json` |
| 异步 | `async def` |
| 后台任务 | `BackgroundTasks` |
| CORS | `CORSMiddleware` |
| 生命周期 | `lifespan` |
| 测试客户端 | `TestClient` |
| 文件上传解析 | `python-multipart`（唯一必装的小依赖） |

**需要额外库**：

| 能力 | 库 | 用在哪 |
|---|---|---|
| ORM | SQLModel | 16 张表（V1 14 张 + V2 `vector_chunks` + `agent_runs`；`temperature_snapshots` 未建，见 19.3） |
| 迁移 | Alembic | 建表、改表 |
| 配置 | pydantic-settings | 读 `.env` |
| 密码哈希 | argon2-cffi | 登录 |
| Cookie 签名 | itsdangerous | 会话、CSRF |
| 定时任务 | APScheduler | 每日 08:00 扫事件 |
| 图片处理 | Pillow | 压缩、裁边、转格式 |
| 出站 HTTP | httpx | 调 DeepSeek / 通义 |
| 模型 SDK | openai（官方 Python SDK） | DeepSeek 兼容 OpenAI 格式 |
| 农历 | lunar-python + chinesecalendar | 农历生日、法定节假日 |
| 重复规则 | python-dateutil | 日历事件的 `rrule` 展开（`rrulestr`） |
| 向量 | pgvector（SQLAlchemy 扩展） | V2 的 RAG 与产品/偏好向量检索 |
| Excel 导入 | openpyxl（只读模式 `read_only=True`） | Batch M3 产品库 `.xlsx` 批量导入与标准模板导出（纯 Python 无 C 扩展；`.csv` 用标准库 `csv`） |

**明确不用**：Redis、Celery、Django、Flask、Nginx、Kubernetes、GraphQL。

#### 7.6.1 前端依赖（Vue 侧）

前端不是"零依赖"，但**每个包都必须能回答"不用它会具体损失什么"**（19.1）。

| 能力 | 库 | 版本 | 用在哪 | 不用会损失什么 |
|---|---|---|---|---|
| 框架 | `vue` | 3.5.x | 全部页面 | — |
| 状态 | `pinia` | 2.x | 登录态（`stores/auth.ts`）、日历数据（`stores/calendar.ts`） | 跨视图共享状态要靠 prop 层层传 |
| 路由 | `vue-router` | 4.x | 全部页面（今日/投喂/人/确认/日历/待办/设置/登录/助理） | 手写 hash 路由 |
| 样式 | `tailwindcss` + `@tailwindcss/vite` | 4.x | 全部 | 手写 CSS，且 token 无法集中管理 |
| 构建 | `vite` | 6.x | dev server / 打包 | — |
| 类型 | `vue-tsc` | 2.x | 类型检查（统一维护 `frontend/src/api/types.ts`，R-05 移除零引用的 `schema.d.ts` 与 `gen:types` 避免双份漂移） | 前后端字段漂移只能运行时发现 |
| **无样式基础组件** | **`reka-ui`** | **2.x** | 自建组件层 `src/ui/` 的 Dialog / AlertDialog / Popover / DropdownMenu / Select / Tabs / Checkbox / Switch / ToggleGroup 等无样式交互原语（MIT，Vue 3） | Dialog / Popover / Select / Tabs / Checkbox / Switch 的焦点陷阱、键盘导航、ARIA 都要手写，而且容易写错；详见 §7.6.2 |
| PWA | `vite-plugin-pwa` | 2.x | manifest + service worker；静态资源预缓存，`/api` 网络优先 | 手机不能"添加到主屏幕"，断网只剩白屏 |
| 前端单测 | `vitest` + `happy-dom` | 5.x / 21.x | `npm test`：client 契约、calendar store、demo fixture | 交互回归只能手工点 |
| 端到端 | `playwright`（根目录 `e2e/`，不放进前端依赖） | 1.x | 真浏览器 10 条用例 | 只能靠人工验收 |
| **Markdown 渲染** | **`markdown-it`** | **15.x** | 只用于助理回答气泡（`lib/markdown.ts`），把模型的 `**加粗**` / 有序列表 / 表格 / 代码块渲染出来 | 让模型在回答里「不要用 Markdown」是压不住的（实测仍会输出 `**` 与 `1.`），要么原样显示符号，要么自己手写解析器——后者是 §10.1「自己写不出来」那一类 |

**`markdown-it` 落地约束（违反就是安全漏洞）**：

1. **`html: false`**：投喂进来的截图 OCR 文本、用户原话都可能含 `<script>` / `<img onerror>`，模型会把它抄进回答。禁止 raw HTML，只允许 Markdown 语法产生的固定标签。
2. **`linkify: false`、外链统一补 `target="_blank" rel="noopener noreferrer nofollow"`**：链接只来自模型自述，不给它注入任意 URL 的能力。
3. **渲染结果只经 `v-html` 进气泡**，且**只允许 `lib/markdown.ts` 一个出口**——别处不许再 `v-html` 用户或模型内容。

**大件依赖之一：日历网格**（另一个是 §7.6.2 的 UI 组件库）

| 项 | 内容 |
|---|---|
| 包 | `@fullcalendar/core` · `@fullcalendar/vue3` · `@fullcalendar/daygrid` · `@fullcalendar/interaction` |
| 版本 | **钉死 6.x**（四个包必须同版本）。npm 上 `latest` 已是 7.x，**不写版本号会装错** |
| 用途 | 日历页的月网格、翻月、同日多条目折叠，以及**把待办拖到另一天**（`interaction` 提供 `eventDrop`） |
| 授权 | MIT 核心版够用。付费 Premium 只有 resource timeline 那类，本项目不涉及 |
| 为什么不用更轻的 | `vue-cal` 更轻，但月网格拖拽手感要自己调；**手搓网格**正是 §10.1「自己写不出来」那一类，不碰 |
| 为什么不用 Schedule-X | 它的拖拽已划到付费插件 `@sx-premium/drag-and-drop`，而拖拽正是核心需求 |
| 为什么是 6 不是 7 | ① v7 自带整套主题体系（`skeleton.css` + `theme.css` + `palettes/*`），和本项目手写的暖米色 token 是两套设计语言；**v6 只改变量** ② v7 需额外装 `temporal-polyfill` ③ 6.x 是最主流写法，语料最多 |

**落地约束（违反会越写越脏）**：

1. FullCalendar 自己生成 DOM，**Tailwind class 加不进去**。改外观只有两条路：CSS 变量（`--fc-*`）、或 `eventContent` 插槽。**不许用 `!important` 去压 `.fc-*`**
2. 拖拽只对**可写条目**开放（`event_id != null` 的自定义事件 + 待办）。节日、节气、关系表派生的农历生日是算出来的，`editable: false`
3. 合并事件时 **id 必须带前缀**（`todo-12` / `event-7`）。两张表的自增 id 都是小整数，混用必撞车，撞了后果是拖 A 改了 B
4. 翻月数据源是 `datesSet` → `view.activeStart/activeEnd`，**不要在 `onMounted` 死拉当月**，否则用户翻月就是空白

详细交接见 [`archive/18-日历页接入交接.md`](./archive/18-日历页接入交接.md)。

#### 7.6.2 自建组件层 `src/ui/` + `reka-ui`（2026-12-11，v4.0 生效）

**设计演进（v3.4 Naive UI → v4.0「档案」自建组件层）**：v3.4 曾引入 Naive UI 解决多页面重复手写与无障碍缺口，但随前端重设计 v6「档案」（`docs/design/redesign-preview-v6.html`）落地——以分隔线替代卡片、墨色为主色、印章红为唯一高饱和色、支持「纸 / 夜」双主题并采用容器查询（`@container/app`）——重型样式组件库的主题覆盖层与首屏体积（283–290 KB）成为主要阻力。v4.0 移除 Naive UI，改为**行为交给无样式原语库 `reka-ui`（MIT，Vue 3），视觉全部落在自建 `frontend/src/ui/` + Tailwind CSS 4 令牌**。后端、表结构、接口、认证、部署拓扑一律不动。

**落地约束（违反会越写越脏）**：

1. **布局仍归 Tailwind**：`src/ui/` 只封装带行为或跨页复用的原子组件（`KButton` / `KInput` / `KSelect` / `KSheet` / `KConfirm` / `KToast` / `KTabs` / `KCheck` / `KSwitch` 等），页面排版继续用 Tailwind 4 工具类与 `@container/app` 容器断点。
2. **令牌只在 `styles.css` 的 `@theme` 一处定义**：纸（默认）与夜（`[data-theme="night"]` / `prefers-color-scheme: dark`）两套色值只在 `frontend/src/styles.css` 定义；删除 `src/theme.ts` 与 `src/lib/testid.ts`，不许在 view 里写死色值，也不许用 `!important` 压组件样式。
3. **三块业务骨架不换**：FullCalendar 的 `.fc` / `.cal-pill`（见 7.6.1 落地约束 1，仅通过 `--fc-*` 变量换皮）、`AssistantChatView` 的 SSE `ReadableStream` / `AbortController` / `callId` 配对与 `lib/markdown.ts` 单一 `v-html` 出口、`nav.ts` 信息架构（`router/ia.test.ts` 9 条断言全绿）。
4. **全局挂载点**：`App.vue` 去掉 Naive Provider，统一挂载 `<KToastHost />` 与 `<KConfirmHost />`，覆盖业务外壳以及登录页、管理后台两条裸布局分支。
5. **首屏体积纪律（v3.5 延续）**：任何只为「离线演示 / 调试」服务的数据模块必须按需 `import()`，不许被 `api/client.ts` 等基础层静态引入。
6. **E2E 选择器契约**：所有 `src/ui/` 组件必须透传 `$attrs`（尤其是 `data-testid`、`aria-*`）；E2E 统一用 `getByRole` / `getByLabel` / `getByText` / `data-testid`，不再依赖 `.n-dialog` 等第三方内部类名，见 §8.1。
7. **PWA 复验**：`vite-plugin-pwa` 的 `workbox.globPatterns` 与 precache 体积要重验；`theme_color` / `background_color` 同步为纸色 `#F6F4EF`（`index.html` 支持浅/深色 `theme-color`，夜色 `#131210`）；`NetworkOnly` 的 `/api/` 规则不动。

**前端明确不用**：Naive UI、Element Plus、PrimeVue、Vuetify、Ant Design Vue、`htmx`+服务端渲染、图表库、`axios`（`fetch` 够用）。

---

## 8. Python 语言工程规范

> 这一节管"写法"。格式交给工具，风格交给这里。

### 8.1 工具链（不许手工调格式）

| 工具 | 作用 | 什么时候跑 |
|---|---|---|
| **ruff format** | 格式化 | 保存 / commit 前 |
| **ruff check** | Lint（含 import 排序、未使用变量） | commit 前 |
| **pytest** | 后端单测 + 接口测试 | 每次改 service / api 后 |
| **pytest-cov** | 后端覆盖率（`--cov=app`） | 交付前 / 改动安全与隔离后 |
| **Vitest** | 前端 store / API client 单测 | 改 `frontend/src` 逻辑后 |
| **Playwright** | 真浏览器 E2E（`e2e/`） | 交付前 / 改交互后 |

**规则：不允许手工调缩进和对齐。** 格式不一致 = 没跑 ruff。
**测试规则**：新增 API 至少有一条 HTTP 层用例；新增 store 逻辑至少有一条 Vitest 用例；改核心交互同步 e2e。

**E2E 选择器规则（v3.4 起，v4.0 同步）**：前端统一使用 `src/ui/` + `reka-ui`，**禁止用 `a.card` / `input.input` / `div.flex.items-center` / `.n-dialog` 这类样式类或第三方内部类名定位**；统一用 `getByRole` / `getByLabel` / `getByText`，实在需要锚点时给业务元素加 `data-testid`。仅 FullCalendar 内部 DOM（`.fc-daygrid` / `.fc-event` / `td[data-date]`）与拖拽坐标例外——那是 §7.6.1 明确保留的第三方结构。**确认框走 `KConfirm`（暴露 `role="dialog"`）后 `page.on('dialog')` 不再触发，对应用例点击弹窗内的确认按钮。**

### 8.2 类型注解（强制）

**所有函数签名必须标注类型，包括返回值。**

```python
# ✅
def calculate_total(entries: list[LedgerEntry]) -> Decimal: ...

# ❌
def calculate_total(entries): ...
```

| 场景 | 规则 |
|---|---|
| 参数 | 必须标注 |
| 返回值 | 必须标注（无返回值写 `-> None`） |
| 局部变量 | 能推断的不标（`x = 1` 不用写 `x: int`） |
| 复杂结构 | 用 `TypedDict` 或 Pydantic 模型，不用裸 `dict` |

**为什么强制**：类型是给 AI 看的，也是给你三个月后看的。**没有类型的函数，改起来像拆炸弹。**

### 8.3 命名

| 对象 | 规则 | 例子 |
|---|---|---|
| 模块 / 包 | 全小写，可下划线 | `relationship.py` |
| 函数 / 变量 | snake_case | `get_person_by_id` |
| 类 | PascalCase | `PersonService` |
| 常量 | UPPER_SNAKE | `MAX_UPLOAD_SIZE` |
| 私有成员 | 前缀下划线 | `_recompute_totals` |

**禁止**：拼音命名（`wangjie`）、无意义缩写（`rel_stg`）、单字母变量（循环里的 `i` 除外）。

### 8.4 导入

**顺序固定**：标准库 → 第三方 → 本项目（ruff 自动排）。

```python
# 标准库
from datetime import datetime
from decimal import Decimal

# 第三方
from fastapi import APIRouter, Depends
from sqlmodel import Session

# 本地
from app.models.person import Person
from app.services.profile import rewrite_summary
```

**禁止**：`from xxx import *`。

### 8.5 异常

| 规则 | 说明 |
|---|---|
| **不裸 `except:`** | 至少 `except Exception`，且必须记日志 |
| **不用 `assert` 做业务校验** | `assert` 在 `-O` 下会被移除 |
| **业务异常继承 `AppError`** | 统一带 code 和 http_status |
| **异常里不放敏感信息** | 不把 SQL、文件路径、堆栈塞进 message |

### 8.6 数字与时间

| 规则 | 例子 |
|---|---|
| **金额用 `Decimal`，不用 `float`** | `Decimal("520.00")` |
| 金额和数据库类型对齐 | `numeric(12,2)` ↔ `Decimal` |
| **时间戳必须带时区** | `datetime.now(UTC)`，不用 `datetime.now()` |
| **业务日期用 `local_today()`**，不用 `date.today()` / `datetime.now(UTC).date()` | `from app.core.clock import local_today` |
| 用 f-string | `f"person {pid}"`，不用 `%` 或 `.format()` |

> **时间戳和业务日期是两件事，分开算。**
> 存库、记 `sent_at`、日志——用 UTC 时间戳，这条不变。
> 但"今天是哪天"（今日页、提醒档位 T-7/T-3/T-0、待办模板）必须按**用户所在时区**算。
> 容器默认 TZ 是 UTC，北京时间 0 点到 8 点之间 `date.today()` 返回的还是昨天：
> 今日页会显示昨天的任务，生日当天的 T-0 提醒会提前一天发。
> 产品是单区域（用户都在国内），所以统一 `Asia/Shanghai`，见 `app/core/clock.py`。


### 8.7 路径与文件

| 规则 | 说明 |
|---|---|
| 用 `pathlib.Path` | 不用 `os.path.join` 拼字符串 |
| 拼接用户可控路径前必须校验 | 防止 `../` 穿越 |
| 用 `with open(...)` | 保证句柄释放 |

### 8.8 异步

| 规则 | 为什么 |
|---|---|
| **异步函数里不调同步阻塞 API** | 一个阻塞会卡住整个事件循环 |
| 必须调时用 `run_in_threadpool` | 显式丢到线程池 |
| 模型调用用 `httpx`，不用 `requests` | 后者是同步的 |

### 8.9 文档字符串

| 规则 | 说明 |
|---|---|
| 公开函数写**一行**中文说明 | 不写长篇，一行够了 |
| 复杂业务函数写清"为什么" | 代码已经说了做什么 |
| 不写"TODO: 以后优化" | 要么现在做，要么进文档待办 |

### 8.10 禁止清单

| 禁止 | 因为 |
|---|---|
| 可变对象做默认参数（`def f(x=[])`） | 会被所有调用共享 |
| 用 `print()` 调试 | 用日志 |
| 硬编码密钥、密码、路径 | 走 `.env` |
| 在 model 里写数据库查询 | 违反分层（见 11.2） |
| 用 `time.sleep()` 等异步结果 | 阻塞事件循环 |

### 8.11 测试分层（2026-11-02 定）

| 层 | 工具 | 放哪 | 管什么 | 不做什么 |
|---|---|---|---|---|
| service 单测 | pytest | `backend/tests/services/` | 业务规则、边界、幂等 | 不测 HTTP 状态码 |
| API 契约 | pytest + httpx ASGI | `backend/tests/api/` | 状态码、响应字段、RLS、CSRF | 不重复 service 细分支 |
| 前端单测 | Vitest + happy-dom | `frontend/src/**/*.test.ts` | client 契约、Pinia store | 不做整页快照 |
| E2E | Playwright | `e2e/cases/` | 真交互：登录、拖拽、投喂、勾选 | 不碰真实用户数据 |

**硬规则**：
1. API 新增/改响应，必须同步 `tests/api/`；只改 service 测试不算覆盖契约。
2. 前端 store/client 逻辑改动，必须有一条 Vitest；纯样式改动不强制。
3. E2E 只使用隔离账号，先跑 `backend/scripts/seed_e2e.py`；失败截图要清掉再重跑。
4. 覆盖率是**发现盲区**的工具，不是 KPI；当前基线 80%，见 `docs/25`。
5. `tests/test_architecture.py` 把分层/路由长度/依赖方向变成可执行断言；改架构后同步改它。
6. **测试库与开发库必须隔离（v3.6 起，D-9）**：`APP_ENV=test` 时 pytest 一律连独立库
   `keeper_test`，由 fixture 建表 / 清表；**e2e 与运行中的服务不再与 pytest 共用同一个库**。
   迁移必须两边同步（`alembic upgrade head` 对两个库各跑一次）。
   理由：2026-11-05 实测，e2e 留在隔离账号里的事件会被 `run_once` 的全库扫描扫到，
   表现为 `ScanResult.failed` 假红，必须 `seed_e2e.py --purge` 才能拿到干净结果——
   这是**测试体系缺陷**，不是「记住要 purge」能解决的。

### 8.12 离线回放（V1 演示模式）

| 项 | 规则 |
|---|---|
| 入口 | `?demo=1` 或构建时 `VITE_DEMO_MODE=true`；进入后写 sessionStorage，刷新仍有效 |
| 数据 | `frontend/src/demo/fixtures.ts` 预录：登录态、今日页、人列表/档案、确认队列、日历、待办、设置 |
| 拦截层 | `api/client.ts` 在 fetch 之前拦截 `/api/*`，**不请求后端、不调模型、不写数据库** |
| 写操作 | 返回演示用成功响应；不改真实数据。演示结束关标签页即回到真实模式 |
| 离线 | PWA 预缓存前端壳；首次在线打开后断网仍能走完整演示流程 |
| 边界 | 只覆盖演示需要的页面；不是“离线增删改查”，不能拿来当生产缓存 |

**为什么放在前端而不是后端**：断网时后端也不可达；fixture 放在前端才能真的“断网演示”。

---

## 9. FastAPI 框架最佳实践

> 这一节管"用法"。每一条都是踩过的坑。

### 9.1 路由

| # | 规则 | 为什么 |
|---|---|---|
| 1 | 用 `APIRouter` 分组，一个模块一个文件 | `main.py` 超过 100 行就没法读 |
| 2 | 路由函数**不超过 30 行** | 超了说明业务逻辑塞进来了 |
| 3 | 路由里**只做三件事**：取参数、调 service、返回 | 第四件事就是错的 |
| 4 | 路径前缀定义在 `APIRouter` 上 | 改前缀只改一处 |

```python
router = APIRouter(prefix="/api/persons", tags=["persons"])

@router.get("/{pid}", response_model=PersonDetail)
async def get_person(pid: int, svc: PersonService = Depends()):
    return await svc.get_detail(pid)
```

### 9.2 Pydantic 模型

| # | 规则 | 为什么 |
|---|---|---|
| 1 | **请求模型和响应模型分开** | 否则 `password_hash` 会跟着响应出去 |
| 2 | 响应模型必须写 `response_model` | 显式声明 = 自动过滤多余字段 |
| 3 | 输入模型不写 `id`、`created_at` | 这些是服务端生成的 |
| 4 | 枚举用 `Literal` 或 `Enum` | 自动校验，不在白名单直接 422 |
| 5 | 校验规则写在模型上，不写在路由里 | 一处定义，多处复用 |

> **唯一例外**：`FileResponse`（原图）和 `StreamingResponse`（导出 ZIP）不写 `response_model`，
> 因为它们不是 JSON 响应；其余 JSON 接口必须写，健康检查也不例外。

### 9.3 依赖注入

| # | 规则 | 为什么 |
|---|---|---|
| 1 | 当前用户、db session、分页参数都做成依赖 | 不用每个函数重复写 |
| 2 | **不用全局变量传状态** | 异步下不安全 |
| 3 | 依赖可以依赖依赖（`get_session` 依赖 `get_current_user`） | 组合复用 |
| 4 | 需要清理的资源用 `yield` | 保证请求结束释放 |

### 9.4 生命周期与异常

| # | 规则 | 为什么 |
|---|---|---|
| 1 | 用 `lifespan`，**不用 `@app.on_event`** | 后者已废弃 |
| 2 | 异常处理用 `exception_handler` 全局注册 | 不在每个路由 try/except |
| 3 | 自定义异常继承 `AppError` | 统一格式 |

### 9.5 配置

| # | 规则 | 为什么 |
|---|---|---|
| 1 | 用 `pydantic-settings`，**不读 `os.environ`** | 有类型、有默认值、有校验 |
| 2 | 配置类模块级初始化一次 | 不重复读 `.env` |
| 3 | 密钥字段用 `SecretStr` | 打印时自动遮蔽 |

---

## 10. 框架最大化利用原则

> **核心一句：框架已经解决的，一行都不要自己写。**

判断标准：**动手之前先问"框架有没有现成的？"** 有就用，哪怕写法你不太熟，去查文档。

### 10.1 对照表（写代码前对着这张表查一遍）

| 需求 | ❌ 不要自己写 | ✅ 用框架的 |
|---|---|---|
| 参数必填 / 可选 | `if not name: raise` | Pydantic 类型 + 默认值 |
| 参数类型转换 | `int(request.args["id"])` | 函数签名 `pid: int` |
| 参数范围校验 | 手写 if 判断 | `Field(ge=1, le=100)` |
| 请求体解析 | `json.loads(await request.body())` | 签名直接收 Pydantic 模型 |
| 文件上传解析 | 手动解析 multipart | `UploadFile` + `python-multipart` |
| 拿当前用户 | 每个函数里查 cookie | `Depends(get_current_user)` |
| 数据库会话 | 每个函数 `create_session()` | `Depends(get_session)` |
| 分页参数 | 每个函数 `request.query_params` | 做成 `Pagination` 依赖 |
| 写 API 文档 | 手写 swagger 注释 | 自动生成 |
| 异常转响应 | 每个路由 `try/except` | 全局 `exception_handler` |
| CORS | 手写响应头 | `CORSMiddleware` |
| 启动/关闭钩子 | 模块级 `init()` | `lifespan` |
| 后台任务 | 自己开线程 | `BackgroundTasks` |
| 并发调多个模型 | 手写线程池 | `asyncio.gather` |
| 测试接口 | 手动构造 HTTP 请求 | `TestClient` |
| 连接池 | 自己管理连接 | SQLAlchemy `engine` |
| 事务 | 手写 `BEGIN/COMMIT` | `session.begin()` |
| 表结构版本 | 手写 SQL | Alembic |
| 读配置 | `os.environ.get` | `pydantic-settings` |
| 密码哈希 | 自己写哈希 | `argon2-cffi` |
| Cookie 签名 | 自己写 HMAC | `itsdangerous` |
| 定时任务 | `while True: sleep(86400)` | `APScheduler` |

### 10.2 三条判断规则

| 情况 | 怎么办 |
|---|---|
| 框架**有**这个能力 | **必须用**。写法不熟就去查文档 |
| 框架**没有**，社区有成熟库 | 用库，但先写进本文 7.6 节 |
| 框架和库**都没有** | 自己写，放 `services/`，并说明为什么必须自己写 |

### 10.3 反面例子

| 反模式 | 问题 |
|---|---|
| 每个路由 `try/except` 包一层返回 JSON | 框架已有全局异常处理，重复劳动且格式不一致 |
| 自己写 `require_login` 装饰器 | `Depends` 就是干这个的，还能自动进文档 |
| 手动 `json.loads` 请求体 | Pydantic 做校验、转换、错误提示，手写全丢 |
| 用 `print` 打日志 | 没法分级、没法带 trace_id、上线后看不到 |

---

## 11. 目录约束

### 11.1 目录结构

```
backend/
├── app/
│   ├── main.py           # 入口：lifespan、中间件、挂路由
│   ├── config.py         # pydantic-settings 读 .env
│   ├── db.py             # 引擎、SessionLocal
│   ├── deps.py           # 依赖：当前用户、session、分页
│   ├── core/
│   │   ├── security.py   # argon2、cookie、CSRF
│   │   ├── errors.py     # AppError + 错误码
│   │   ├── http.py       # 全局复用 httpx.AsyncClient + 退避重试
│   │   └── logging.py    # 日志配置
│   ├── models/           # SQLModel 表定义
│   ├── api/              # 路由（薄）
│   ├── services/         # 业务逻辑
│   └── jobs/             # 定时任务
├── prompts/              # 提示词（带版本号）
├── alembic/              # 迁移
├── scripts/              # 需要 import app 的运维脚本（抽取验收、文档漂移、备份校验）
└── tests/

scripts/                  # 仓库根：不 import app 的 shell 运维脚本（部署预检）
```

**两个 `scripts/` 的分工（2026-11-03 明确）**：

| 位置 | 内容 | 判据 |
|---|---|---|
| `backend/scripts/` | 要 `import app`、要连库、要跑 service 的脚本（`test_extraction.py`、`check_api_docs.py`、`verify_backup.sh`） | 依赖 Python 环境 |
| `scripts/`（根） | 只看文件与配置的 shell 脚本（`preflight_deploy.sh`） | 在裸服务器上也能跑，不要求装 Python |

### 11.2 三条分层纪律（带违规判断标准）

| # | 规则 | 违规判断标准 |
|---|---|---|
| 1 | **`api/` 不写业务逻辑** | 路由函数超过 30 行 |
| 2 | **`services/` 不 import fastapi** | 出现 `from fastapi import Request`（`HTTPException` 例外） |
| 3 | **`models/` 只定义表，不写查询** | 出现 `select()` 调用 |

**第 2 条最重要**：它保证核心逻辑（抽取、画像、提醒、温度）能脱离 HTTP 单独测试。**这也是后面做对比实验的基础。**

### 11.3 目录责任表

来源标记：**【框架】** = FastAPI / Starlette 官方推荐或框架本身约定 · **【项目】** = 本项目自定义 · **【工具】** = 第三方工具的约定

| 目录 / 文件 | 主要职责 | 以后应该放什么 | 禁止放什么 | 对应的框架机制 | 示例文件 | 来源 |
|---|---|---|---|---|---|---|
| `app/main.py` | 应用入口 | `lifespan`、中间件、CORS、异常处理器注册、`include_router` | 任何路由函数、任何业务逻辑、任何数据库查询 | `FastAPI()`、`@app.middleware`、`include_router` | `main.py`（139 行） | 【框架】 |
| `app/config.py` | 读配置 | 所有环境变量字段 + 默认值 + 校验 | 业务常量（如预算档位）、密钥明文 | `pydantic-settings.BaseSettings` | `config.py`（114 行） | 【项目】 |
| `app/db.py` | 数据库连接 | 引擎、`SessionLocal`、连接池参数、连通性探测 | 查询语句、表定义、业务逻辑 | SQLAlchemy `create_async_engine` / `async_sessionmaker` | `db.py`（74 行） | 【项目】 |
| `app/deps.py` | 请求级依赖 | 认证入口、RLS 会话开关、CSRF、分页、owner 校验 | 业务规则 | FastAPI `Depends` + `yield` 依赖 | `deps.py`（143 行） | 【框架】<br>（官方叫 `dependencies.py`） |
| `app/core/errors.py` | 错误体系 | `AppError`、`ErrorCode` 枚举、全局异常处理器 | 具体业务错误文案、SQL | `@app.exception_handler` | `errors.py`（132 行） | 【项目】 |
| `app/core/http.py` | 外呼连接池 | 全局复用 `httpx.AsyncClient`（keep-alive + 429/5xx 抖动退避重试）与 lifespan 优雅关闭 | 业务逻辑、API Key 明文 | `httpx.AsyncClient` / `httpx.Limits` | `http.py`（以文件为准） | 【项目】 |
| `app/core/logging.py` | 日志体系 | `JsonFormatter`、`setup_logging` | 业务日志调用（应在各处 `logger.info`） | 标准库 `logging` | `logging.py`（以文件为准） | 【项目】 |
| `app/core/response.py` | 响应包装 | `ok()`（分页等真有调用者时再加） | 具体接口的字段定义 | 无（纯工具函数） | `response.py`（以文件为准） | 【项目】 |
| `app/core/security.py` | 安全原语 | argon2 哈希、cookie 签发、CSRF token | 登录流程编排（属 service） | 无（`argon2-cffi` / `itsdangerous`） | `security.py`（98 行） | 【项目】 |
| `app/api/router.py` | 路由汇总 | 每个模块一行 `include_router` | 任何路由函数本体 | `APIRouter(prefix="/api")` | `router.py`（45 行） | 【框架】 |
| `app/api/*.py` | 路由层 | 一个业务模块一个文件：取参数、调 service、返回；**该模块的请求/响应模型** | 数据库查询、业务判断、模型调用、超过 30 行的函数 | `APIRouter`、`response_model`、`Depends` | `api/health.py`（35 行，规模参考） | 【框架】 |
| `app/models/` | 表定义 | SQLModel 类：字段、约束、关系、`__tablename__` | 任何 `select()` / `session.exec()`、业务方法 | SQLModel / SQLAlchemy 2.0 | 16 张表（15 业务表 + `users` 白名单，见 `models/__init__.py`） | 【项目】 |
| `app/services/` | 业务逻辑 | 一条业务主线的完整实现，可脱离 HTTP 单测 | `from fastapi import Request`、`JSONResponse` | 无（纯 Python，方便 pytest） | `services/person.py`、`services/reminder.py` | 【项目】 |
| `app/jobs/` | 定时任务 | 任务入口函数，内部调 service | 业务逻辑（应下沉到 service） | `APScheduler` | `jobs/daily.py`（`--serve` 常驻 + 单次） | 【项目】 |
| `alembic/versions/` | 迁移脚本 | 每个版本一个文件，顶部写清对应文档与回滚影响 | 手工改库留下的临时 SQL | Alembic | `alembic/versions/0001–0006` | 【工具】 |
| `prompts/` | 提示词 | 带版本号的 prompt 文件（`v1_extract.md`） | prompt 字符串常量散落在代码里 | 无 | `prompts/v1_extract.md`、`v2_extract.md` | 【项目】 |
| `tests/` | 测试 | `tests/services/` 单测、`tests/api/` 接口测试 | 依赖真实网络的测试 | `pytest` + `TestClient` | `tests/services/`、`tests/api/`（当前 198 条，见 `docs/25`） | 【工具】 |
| `scripts/`（根） | 运维脚本 | 不 import app 的 shell 检查（部署预检、备份恢复） | 业务逻辑、需要 Python 环境的脚本（放 `backend/scripts/`） | 无（纯 bash） | `preflight_deploy.sh` | 【项目】 |

> 行数只作规模参考，**以文件为准**；接口/表数量也不要手抄进新文档，统一指向 `docs/06`、`docs/07` 或 OpenAPI。

### 11.3.1 请求/响应模型放哪（一个待定项）

ARCHITECTURE 9.2 要求"请求模型和响应模型分开"，但**没说放哪个目录**。本项目的决定：

| 情况 | 放哪 |
|---|---|
| 该模块只有 1-3 个模型 | **直接写在 `api/xxx.py` 顶部**（接口契约跟路由走） |
| 超过 50 行 | 拆到 `api/schemas/xxx.py` |
| 是表的直接映射（增删改查不需要额外字段） | 复用 `models/` 里的 SQLModel |

**不新建 `app/schemas/` 根目录**——模型是接口契约，跟 `api/` 走更近。

### 11.4 六个关键位置（请求怎么流转）

```
HTTP 请求
   │
   ▼
① 请求入口 ────────────── app/main.py
   │                       · access_log 中间件：生成 trace_id、记耗时、打日志
   │                       · CORS 中间件
   ▼
② 路由 ────────────────── app/api/router.py → app/api/xxx.py
   │                       · APIRouter 匹配路径
   │                       · 参数校验（Pydantic 自动，失败 → 400 VALIDATION_ERROR）
   ▼
③ 权限校验 ────────────── app/deps.py（通过 Depends 注入）
   │                       · get_current_user   → 认证，失败 401
   │                       · get_session        → SET LOCAL app.user_id，RLS 生效
   │                       · require_owner     → 管理接口角色校验，失败 403
   ▼
④ 业务规则 ────────────── app/services/xxx.py
   │                       · 业务判断、状态流转、调外部 API
   │                       · 不 import fastapi（保证可单测）
   ▼
⑤ 数据库访问 ──────────── app/services/（查询） + app/models/（表定义）
   │                       · session 由 get_session 注入，已带 RLS 变量
   │                       · 查询**不写** where user_id
   ▼
⑥ 错误处理 ────────────── app/core/errors.py
   │                       · service 抛 AppError → 全局 handler
   │                       · Pydantic 抛 ValidationError → 全局 handler
   │                       · 未捕获 → 500，堆栈只进日志
   ▼
返回
   · 成功：{ "data": ..., "meta": ... }
   · 失败：{ "error": { "code": ..., "message": ... } }
```

#### 六个问题，逐条对应到文件和机制

| 问题 | 答案 | 文件 | 机制 |
|---|---|---|---|
| **请求入口在哪？** | HTTP 进来的第一站是 `main.py`，路由匹配在 `api/` | `app/main.py`<br>`app/api/*.py` | 中间件链 + `include_router` |
| **业务规则在哪？** | 全在 `services/`，一行都不写在路由里 | `app/services/` | 无框架机制，纯 Python（这是设计目的） |
| **数据库访问在哪？** | 引擎在 `db.py`，session 在 `deps.py` 注入，**查询在 `services/`** | `app/db.py`<br>`app/deps.py`<br>`app/services/` | SQLAlchemy 引擎 + FastAPI `Depends` + `SET LOCAL` |
| **参数校验在哪？** | 路由函数签名上的 Pydantic 模型，**框架自动执行** | `app/api/*.py`（模型定义在同文件） | Pydantic v2 + FastAPI 自动绑定 |
| **错误处理在哪？** | 四个全局处理器集中在 `core/errors.py`，在 `main.py` 注册 | `app/core/errors.py` | `@app.exception_handler` |
| **权限校验入口在哪？** | 三层全部在 `deps.py`：认证、RLS、owner 校验；通过路由的 `Depends()` 挂载 | `app/deps.py` | FastAPI `Depends` + PostgreSQL RLS |

#### 三层权限的分工（再强调一次）

| 层 | 谁做 | 失败表现 |
|---|---|---|
| ① 认证 | `get_current_user` | 401 `UNAUTHENTICATED` |
| ② 数据隔离 | `get_session` 的 `SET LOCAL` + **数据库 RLS** | 查不到 → **404**（不是 403） |
| ③ 功能权限 | `deps.require_owner`（`/api/admin/*`） | 403 `FORBIDDEN` |

---

## 12. 接口响应规则

### 12.1 成功

```json
{ "data": [...], "meta": { "total": 18, "page": 1, "size": 20, "total_pages": 1, "has_next": false } }
```

单条资源可省 `meta`。`204 No Content` 直接空响应（**不能有 body**）。

### 12.2 失败

```json
{ "error": { "code": "PERSON_NOT_FOUND", "message": "找不到这个人", "detail": {} } }
```

### 12.3 四条硬规则

| # | 规则 |
|---|---|
| 1 | `code` **大写下划线，稳定不变**；前端判断分支看 `code`，**不看 `message`** |
| 2 | `message` 是给人看的中文，可以改 |
| 3 | **500 不返回堆栈**，只返回 `INTERNAL_ERROR` |
| 4 | 越权访问返回 **404 而不是 403**——403 等于告诉对方"这个资源存在" |

完整错误码表见 [`07-后端设计.md`](./07-后端设计.md) 第 4.3 节（14 个）。
**完整响应样例（列表/对象/创建/更新/删除/空列表/5 类错误）见 [`10-接口响应规范.md`](./10-接口响应规范.md)。**

---

## 13. 错误处理规则

### 13.1 三层结构

```
① 参数错误    Pydantic 自动抛 → 全局 handler 转成 VALIDATION_ERROR
② 业务错误    service 里 raise AppError(code, message, http_status)
③ 未捕获      全局兜底 → 500 INTERNAL_ERROR + 日志记堆栈
```

### 13.2 五条规则

| # | 规则 |
|---|---|
| 1 | **业务错误一律用 `AppError`**，不裸 `raise HTTPException`（框架层 401/404 例外） |
| 2 | 错误码集中定义在 `core/errors.py`，**业务代码里不写字符串** |
| 3 | 唯一约束冲突要转成 **409**，不能让它变成 500 |
| 4 | 外部服务失败用 **502/504**，和自身 500 区分开 |
| 5 | 错误信息**不放内部细节**（SQL、文件路径、堆栈） |

### 13.3 新增错误码的流程

```
1. 在 core/errors.py 加常量
2. 在 07 第 4.3 节的表里加一行
3. 前端按 code 写分支
```

**不允许**在业务代码里临时写 `code="XXX_ERROR"`。

---

## 14. 日志规则

### 14.1 格式

**JSON lines**，一行一条，便于 grep 和后续接日志系统。

```json
{"ts":"2026-10-28T00:10:00+08:00","level":"INFO","trace_id":"a1b2",
 "method":"POST","path":"/api/ingest/image","status":202,
 "duration_ms":38,"user_id":1,"msg":"upload accepted","count":3}
```

### 14.2 级别

| 级别 | 记什么 | 例子 |
|---|---|---|
| **INFO** | 每个请求一行 | method、path、status、duration_ms、user_id、trace_id |
| **WARNING** | 可恢复的异常 | 模型降级、推送失败、抽取置信度全低、RLS 查询为空 |
| **ERROR** | 未捕获异常 | 带 trace_id + 堆栈（只进日志，不进响应） |

### 14.3 隐私红线（绝对不记）

| 不记 | 为什么 |
|---|---|
| 密码、password_hash | 安全 |
| 完整 cookie / CSRF token | 安全 |
| **聊天原文、OCR 全文** | 这是别人的私事，日志不该留 |
| 图片 base64 | 体积 |
| **`nickname` + 具体事实的组合** | 日志泄露比数据库泄露更难察觉 |

> **日志里只能出现 `person_id`，不能出现人名和他说过的话。** 排查时用 id 去库里查。

### 14.4 trace_id

每个请求生成一个，贯穿全链路（包括异步任务），出问题时能串起来。

---

## 15. 数据库连接与权限校验入口

### 15.1 连接方式

```python
engine = create_async_engine(
    settings.database_url,
    pool_size=5,          # 20 人规模，5 个连接足够
    max_overflow=5,
    pool_pre_ping=True,   # 防连接被中途掐断
    echo=settings.debug,  # 生产必须 false（会把带隐私的 SQL 打进日志）
)
```

| 参数 | 值 | 为什么 |
|---|---|---|
| `pool_size` | 5 | 用户只有 20 人，并发请求个位数 |
| `max_overflow` | 5 | 突发时临时扩到 10 |
| `pool_pre_ping` | True | 云数据库会掐空闲连接，开了才不会突然报错 |
| `echo` | 仅本地 true | 生产开 echo 会把 SQL 全打进日志 |

### 15.2 会话注入（RLS 的唯一入口）

```python
# deps.py —— 只登记"这次请求属于谁"
async def get_session(user: User = Depends(get_current_user)) -> AsyncGenerator[Session, None]:
    async with SessionLocal() as session:
        session.info["rls_user_id"] = user.id   # RLS 的开关，不能省
        yield session


# db.py —— 每次事务开始前把变量下发下去
@event.listens_for(Session, "after_begin")
def _inject_rls_user_id(session, transaction, connection) -> None:
    user_id = session.info.get("rls_user_id")
    if user_id is None:
        return
    connection.exec_driver_sql("SELECT set_config('app.user_id', %s, true)", (str(user_id),))
```

**为什么不是一个 `SET LOCAL`**：Postgres 的 `SET` 语句**不接受绑定参数**，
`text("SET LOCAL app.user_id = :uid")` 会报 `syntax error at or near "$1"`
（W2 实跑才暴露，W1 没有业务路由所以从没执行过这行）。
参数化的等价写法是 `set_config(key, value, is_local=true)`。

**为什么挂在 `after_begin` 上**：`is_local=true` 的变量活不过事务。service 里
`commit()` 之后事务结束，变量随之失效，同一 session 再查库会拿到空串并报
`invalid input syntax for type bigint: ""`。挂在事件上，**每个新事务自动补一次**，
写代码的人不用记"提交后不能再查库"这种隐性规矩。

**三条铁律**：

| # | 规则 | 后果 |
|---|---|---|
| 1 | **每个业务 session 必须登记 `rls_user_id`** | 忘了 → RLS 拿不到变量 → 查询报错 |
| 2 | **必须用 `is_local=true`（事务级），不能用会话级** | 会话级变量在连接归还池子后还在，**下一个人会用你的 user_id** |
| 3 | **应用连库用普通角色 `keeper_app`** | 用 `postgres` 超级用户 → RLS 被绕过，且不报任何错 |

> 第 2 条是最隐蔽的坑。事务级变量随事务消亡，会话级变量随连接消亡。

**登记实现只有一处，调用点可以有多处（v3.6 起，D-22）**：
登记动作统一收口到 `db.scoped_session(user_id)` 上下文管理器——
`deps.get_session` / `api/assistant.py` / `jobs/daily.py` / 各 service **一律通过它拿 session**，
不再各自手写 `session.info["rls_user_id"] = ...`（2026-12-07 评审实测有 9 处各写一遍）。
`AGENTS.md` 的「RLS 入口只有一处」同步改为本口径：**实现一处、调用多处**。
`api/` 层不许写业务判断（`api/ingest.py` 的「哪些材料要排队抽取」、
`api/assistant.py` 的「一轮 ≤3 个写动作」两处 `if` 必须下沉到 service，并有单测）。

### 15.3 权限校验的三个入口

| 入口 | 位置 | 管什么 | 失败返回 |
|---|---|---|---|
| **① 认证** | `deps.get_current_user` | 有没有登录 | 401 |
| **② 数据隔离** | `deps.get_session` 里的 `SET LOCAL` + 数据库 RLS | 能不能看别人的数据 | 查不到 → 404 |
| **③ 功能权限** | `deps.require_owner` | 能不能用这个功能 | 403 |

**用法**：

```python
# 普通业务路由：声明 get_session 就等于要求登录（它内部依赖 get_current_user）
@router.get("/{pid}")
async def get_person(pid: int, session: Session = Depends(get_session)):
    ...

# 管理员路由：require_owner 已实现，见 api/admin.py
@router.post("/users")
async def create_user(..., _: User = Depends(require_owner)):
```

### 15.4 每个请求的执行顺序

```
请求进来
  ↓
① 中间件：解析 cookie → 拿 user_id（拿不到就 401，白名单除外）
  ↓
② 依赖 get_session：开 session → SET LOCAL app.user_id   ← RLS 靠这一步生效
  ↓
③ 依赖校验 CSRF（写操作）
  ↓
④ 路由函数：Pydantic 自动校验参数
  ↓
⑤ service：业务逻辑 + 业务校验
  ↓
⑥ 返回：统一包装
```

### 15.5 不依赖"应用层记得过滤"

所有 `SELECT` 都**不写** `WHERE user_id = ?`——RLS 会加。

**白名单例外（两张非租户表）**：
- `users`：登录前还不知道 `user_id`，登录查询按 `username` 过滤。
- `catalog_chunks`：公共静态礼赠/生活方式词典表（不含任何用户数据与隐私），`keeper_app` 仅具只读 `SELECT` 权限，写入仅限运维脚本使用 owner 角色执行。

---

## 16. 新增模块怎么放文件

### 16.1 决策树

```
要加一个新功能，文件放哪？

有新的数据要存吗？
├─ 有 → models/xxx.py 加表 + alembic 迁移 + 改 06 文档
└─ 无 → 跳过

有业务逻辑吗（超过 3 行）？
├─ 有 → services/xxx.py（不 import fastapi，能单测）
└─ 无 → 直接写在路由里（这种情况很少）

要对外暴露 HTTP 接口吗？
├─ 要 → api/xxx.py，挂到 main.py
└─ 不要 → 只被别的 service 调用，不建 api 文件

要定时跑吗？
├─ 要 → jobs/xxx.py，在 lifespan 里注册
└─ 不要 → 跳过
```

### 16.2 十步清单（照着走一遍）

```
□ 1. 先改文档：02（功能）→ 06（表）→ 07（接口），三处都改完再动代码
□ 2. models/ 加表定义（对应 06 的字段表，一个字段都不能少）
□ 3. alembic 加迁移（不直接在库里 ALTER）
□ 4. services/ 写业务逻辑（不 import fastapi，能单测）
□ 5. api/ 写路由（≤30 行，只解析参数、调 service、返回）
□ 6. 路由必须依赖 get_session 或 get_current_user
□ 7. 写操作必须校验 CSRF
□ 8. 错误用 AppError，加新错误码到 core/errors.py + 07 文档
□ 9. tests/services/ 写单测（不用起 HTTP）
□ 10. 同步 `frontend/src/api/types.ts` 类型 → 再写页面
```

> **已登记的豁免（2026-11-06，V2 评审 M14）**：`/api/assistant/*` 这一组是给
> Harness 侧车调的，**用 `X-Assistant-Token` 认证，不走 cookie 会话**。
> 因此第 6 条的 `get_session` 由 `api/assistant.py::assistant_session` 等价替代
> （它同样走 `db.scoped_session(user_id)`，RLS 照常生效）；
> 第 7 条的 CSRF 不适用——没有浏览器 cookie 可借，token 在请求头里，
> 不构成 CSRF 面。**豁免只限这一组，且必须在 `docs/07` 同步登记。**
> 写接口 `/api/assistant/actions` 另受「一轮最多 3 个动作」预算约束（19.7.12）。
>
> **已登记的豁免（2026-12-13，Batch M5）**：`GET /api/sync/whitelist` 与 `POST /api/sync/messages`
> 是给独立桌面只读同步小助手（`desktop-sync/`）调的**最小权限同步网关**，使用 `X-Sync-Token`
> 请求头认证（令牌格式 `ks_<user_id>_<32hex>`，仅存 SHA-256 哈希；经 `api/sync.py::sync_context`
> 调 `db.scoped_session(user_id)` 在 RLS 下校验哈希、未吊销及账号活跃状态）。不走 cookie，
> 不构成 CSRF 面；且**绝对不能用于访问 `/api/persons`、`/api/facts`、`/api/ledger` 等其他任何接口**（401）。
> 设备治理路由（`/api/sync/devices*`）照常走登录态 cookie + CSRF。

### 16.3 例子：加一个"送礼推荐"模块

```
1. 文档
   02 加功能「送礼推荐」
   06 如果要把推荐结果存下来 → 加表；每次现算 → 不加表
   07 加接口 POST /api/persons/{id}/gift-suggestion

2. models/
   现算就不需要新表

3. services/gift.py
   def suggest_gifts(person_id: int, budget: tuple[Decimal, Decimal]) -> list[GiftSuggestion]
   —— 内部调档案、记忆层、知识层

4. api/persons.py 加一个路由（复用现有 router，不新建文件）

5. tests/services/test_gift.py
   给一个假的 person，断言返回 2-3 个建议，且每个都带 reason

6. 同步 frontend/src/api/types.ts → 写组件
```

### 16.4 五条禁令

| 禁止 | 因为 |
|---|---|
| 在路由里写业务逻辑 | 无法单测，逻辑会散 |
| 在 service 里 `from fastapi import Request` | 绑死 HTTP，测试要起服务 |
| 直接 `ALTER TABLE` 改线上库 | 第二天没人知道线上结构 |
| 在业务代码里硬编码错误字符串 | 前端判断不到，改一处漏一处 |
| 新建表不加 `user_id` | RLS 保护不了它，必然串数据 |

### 16.5 加一张表的检查项

```
□ user_id NOT NULL ？（业务表必须）
□ 外键写了 ON DELETE 行为？（CASCADE 还是 SET NULL，必须显式）
□ 开了 RLS 并写了策略？（USING + WITH CHECK 都要）
□ 外键和查询条件建了索引？
□ 金额用 numeric(12,2) 且永远正数？
□ 状态用 text + CHECK，不用 DB ENUM？
□ 能解释每个字段为什么存在？（解释不了就删掉）
```

---

## 17. 安全与隔离（不可绕过）

| # | 规则 |
|---|---|
| 1 | 数据隔离靠 **RLS**，不靠应用层 `where user_id` |
| 2 | 每个请求必须 `SET LOCAL app.user_id`，在 `deps.py` 统一做 |
| 3 | 应用连库用**普通角色 `keeper_app`**，不能用 `postgres`（会绕过 RLS） |
| 4 | 密码用 **argon2id**，登录失败 5 次锁 15 分钟 |
| 5 | 会话用 httpOnly cookie，不用 JWT 存 localStorage |
| 6 | 文件按 `uploads/{user_id}/` 分目录 |
| 7 | 删除一个人 = 真删 + 级联 + 删文件（用户要求"不留痕"） |
| 8 | `SECRET_KEY` 无默认值；生产弱于 32 字符或命中占位词直接拒启动 |
| 9 | 启动时查 `pg_roles`：当前连接角色是 superuser/BYPASSRLS 时，dev 告警、prod 拒启动 |
| 10 | 助理 token 只放 `sessionStorage`，不进 `localStorage`；关闭标签页即清 |

---

## 18. 性能与复杂度（不要过早优化）

| 原则 | 说明 |
|---|---|
| **V1 不做缓存** | 18 个人数据，每次查库毫秒级 |
| **不做分页游标** | offset 分页够用 |
| **不上消息队列** | 上传用 BackgroundTasks，定时用 APScheduler |
| **不建全文索引** | `ILIKE` 够用 |
| **不为性能反范式** | 除非在文档里写明理由（`06` 第 7 节有 6 条，都给了原因） |

> **判断标准**：如果优化后用户感知不到差别，就不要优化。
> **这个项目最难的不是性能，是你三个月后还能看懂自己的代码。**

---

## 19. 技术选型复核（防过度设计）

### 19.1 复核方法

面对任何一个技术选择，问三个问题：

1. 它解决的是**真问题**，还是**想象的问题**？
2. 有没有**更轻**的方案能解决同一个问题？
3. 如果用更轻的方案，**代价**是什么？

**判断标准**：如果答不出"不用它会具体损失什么"，那就是过度选型。

### 19.2 逐项结论

| 组件 | 是否过度 | 依据 | 结论 |
|---|---|---|---|
| **Python + FastAPI** | ❌ 不过度 | 选它不是因为性能，而是 Pydantic 校验 + 自动 OpenAPI | 保留 |
| **SQLModel** | ❌ 不过度 | 比纯 SQLAlchemy 少写代码，是"减"不是"加" | 保留 |
| **PostgreSQL** | ⚠️ 偏重，但理由成立 | 纯数据量 SQLite 够。**但 RLS 是 SQLite 给不了的** | 保留，**理由是隔离，不是性能** |
| **pgvector** | ⚠️ **现在用不上** | V2 的 RAG 才需要 | 建议推迟，见 19.3 |
| **APScheduler** | ❌ 不过度 | 比 Celery 轻一个数量级 | 保留 |
| **Alembic** | ❌ 不过度 | "改表先改文档再改迁移"的铁律需要它 | 保留 |
| **Docker Compose** | ⚠️ 偏重 | 单机项目可以 systemd 跑 | 保留（环境一致 + 迁移方便） |
| **Caddy** | ❌ 不过度 | 配置量是 Nginx 的 1/10 | 保留 |
| **Vue 3 + TypeScript** | ❌ 不过度 | 产品负责人指定；学习成本靠类型生成抵消 | 保留 |
| **FullCalendar 6.x** | ⚠️ 体积偏大（约 250KB gzip） | 但它是"不写就做不完"的前端库：月网格 + 拖拽 + 翻月。§10.1 已明确这块自己写不出来 | 保留，见 7.6.1 |
| **Naive UI 2.45.x** | ❌ 不过度 | 消除 12 个 view 约 259–320 处重复手写与焦点 / 键盘 / ARIA 缺口；CSS-in-JS 无全局样式表，与 Tailwind 4 零冲突；是"减"不是"加" | 保留，见 7.6.2（2026-11-13 拍板） |

### 19.3 三处减负（已执行，2026-11-02 校正）

| 项 | 现状 | 决定 | 结果 |
|---|---|---|---|
| `vector_chunks` 表 | **✅ 已建（迁移 0008）** | pgvector 0.8.7 + HNSW；`embedding vector(1024)` 可空 | RAG 的落点 |
| `agent_runs` 表 | **✅ 已建（迁移 0009，2026-11-05）** | 每轮助理：run_id / session / 通道 / 工具序列 / 耗时 / token / 状态 | 可观测性，字段见 `docs/06` §5.17 |
| `temperature_snapshots` 表 | **未建** | 推迟到 V2 第二批（五维口径未定，见 `docs/29`） | 关系温度趋势 |

**结论**：V1 实际 **14 张表**（12 个业务对象 + `extraction_logs` + `notification_channels`；2026-11-03 增 `chat_messages`），V2 已加第 15 张 `vector_chunks`（RAG）与第 16 张 `agent_runs`（可观测性）。
字段清单以 `docs/06` 和 `backend/app/models/` 为准。

**理由**：这三张表 V1 一行数据都不会写；建了只会让迁移、RLS、备份多三份维护成本。
2026-11-05 把 `agent_runs` 提前，是因为 Harness 上线后"这句话为什么答成这样"只能翻日志，而 `agent_runs`
不引入新依赖、不改交互、不需要用户拍板；`temperature_snapshots` 仍卡在五维定义这个产品口径上。

### 19.4 真正的风险不是"过度"，是"组件多"

这套栈单个组件都不高级，但**要同时跑起来的东西有 6 个**（Harness 另算可选）：

```
前端构建产物 · API 进程 · Scheduler 进程 · 数据库 · 反向代理 · 容器编排
```

**一个人维护 6 个组件，出问题时定位成本是指数的。**
Scheduler 单独容器是刻意选择：它崩了不影响 API，API 发布也不打断定时任务；代价是多一个要看的进程。

三条对策：一条命令起全栈 / 一个 `/api/health` 查 API / `docker compose logs` 按服务看日志。

### 19.5 结论

- **没有为了"高级感"选任何东西**——全是主流方案
- **没有为了"性能感"选任何东西**——FastAPI 的性能用不上，Postgres 不是因为它快
- **有一处接近"安全感"，但站得住**：PostgreSQL。理由是 RLS，不是"企业级"

### 19.6 最小必要封装原则（硬约束）

> **一句话：能用框架的，绝不自己写；要自己写的，必须说清理由且当前就在用。**
>
> **后端架构要稳，不是要复杂。**

#### 19.6.1 三条判定

新增任何封装前，依次回答：

| # | 问题 | 答不上来就别写 |
|---|---|---|
| 1 | **框架有现成机制吗？** | 有 → **必须用**，不许自己包一层 |
| 2 | **这个封装解决什么问题？** | 说不清 → **不写** |
| 3 | **当前代码有调用者吗？** | 只有"以后可能用" → **不写，等用到再加** |

**三条全过，才允许写。**

#### 19.6.2 七类能力必须优先复用框架

| 能力 | 必须用的框架机制 | 禁止 |
|---|---|---|
| **HTTP 状态码** | 标准码：`200/201/204/400/401/403/404/409/413/429/500/502/504` | 自造状态码、用 200 包错误 |
| **参数校验** | Pydantic `Field` / `Query` / `Path` 约束 | 手写 `if not x: raise` |
| **错误处理** | `@app.exception_handler` 全局注册 | 路由内 `try/except` |
| **路由分组** | `APIRouter` + `include_router` | 手动维护路由表 |
| **中间件** | `@app.middleware("http")` / `CORSMiddleware` | 手写 header 处理 |
| **日志** | 标准 `logging` + `extra={}` | `print()` |
| **依赖注入** | `Depends` | 全局变量 / 自定义装饰器 |

#### 19.6.3 自定义封装的四条准入门槛

同时满足才允许新增：

- [ ] 框架**没有**等价机制（或等价机制明显不够用）
- [ ] 能**一句话说清**它解决什么问题
- [ ] **当前代码有调用者**（不是"以后会用"）
- [ ] 已写进本文对应章节

**缺一条就不加。**

#### 19.6.4 "骨架机制"与"功能封装"的区别

这是唯一的例外条款，必须写清楚，否则会走两个极端：要么什么都预留，要么把地基也删了。

| | **骨架机制** | **功能封装** |
|---|---|---|
| 定义 | **每个业务路由都必须经过** | 某个功能专用 |
| 例子 | 认证入口、RLS 会话开关 | 分页、角色校验、raw session |
| 零调用时 | **保留**——删了架构不成立 | **删除**——等有调用者再加 |
| 当前保留 | `get_current_user`、`get_session` | 见 19.6.7：`require_owner`、`Pagination`、`require_csrf` 等都有真实调用者 |

#### 19.6.5 已经因此被删掉的（记录在案）

| 封装 | 删因 | 何时再加 |
|---|---|---|
| `get_raw_session` | 零调用；注释说给健康检查用，实际 health 走 `engine.connect()` | W2 写登录时 |
| `get_pagination` + `Pagination` | 零调用 | 第一个列表接口 |
| `paginated()` | 零调用 | 第一个列表接口 |
| `require_owner` | 零调用（当时还没有 admin 路由） | 第一个 admin 接口（已于 W3 加回，见 19.6.7） |

**加回来都是 5-10 行的事**，但那一刻它会有真实调用者，能被验证。

### 19.6.7 W3–W10 加回来的封装（都有真实调用者）

| 封装 | 位置 | 为什么现在才加 |
|---|---|---|
| `get_raw_session` | `deps.py` | 登录与认证时还没有 user_id，不能走带 RLS 的 session |
| `require_owner` | `deps.py` | W3 有了 admin 接口，功能权限第一次有真实调用者 |
| `Pagination` | `deps.py` | 第一个列表接口（`/api/persons`）出现 |
| `DataResponse` / `PageResponse` | `core/response.py` | 统一信封 `{data, meta}`，没有它就没法用 `response_model` |
| `page_meta` | `core/response.py` | 分页 meta 的计算，抽出来只因为有三处列表接口 |
| `verify_csrf` + `require_csrf` | `core/security.py` / `deps.py` | 有了写操作路由，CSRF 才有真实调用者 |
| `RateLimiter` | `core/ratelimit.py` | 登录接口需要限流；框架没有现成机制，所以自己写（写清局限：进程内存） |
| `storage` 三件套 | `services/storage.py` | 投喂链路开始有真实文件写入/删除 |
| `notify` 通道降级 | `services/notify.py` | 有了推送通道数据，企微→PushPlus 的降级才有调用者 |

#### 19.6.6 反例（这三种都算违规）

| 反例 | 为什么违规 |
|---|---|
| "以后肯定要用，先写上" | 违反第 3 条：没有当前调用者 |
| "封装一下更优雅" | 违反第 2 条：说不出具体解决什么问题 |
| "框架那个写法和我们习惯不一样" | 违反第 1 条：框架有机制就必须用 |

### 19.7 DeepSeek Harness 接入方案

> **决定（2026-10-29 更新）：直接接，作为侧车。** 原定"V1 不接、V2 接"，用户在 10-29 拍板提前接。
> 本节说明怎么接、以及接的时候必须守住什么。真实仓库调研与分阶段路线图见 [`16-Harness接入方案.md`](archive/16-Harness接入方案.md)。

> ⚠️ **19.7.1–19.7.11 是「决策演进记录」，不是现状说明书（2026-11-06 标注）。**
> 这几节保留了当时拍板时的原貌，所以里面会出现 `dsh web` / `3080 端口` /
> `service token` / `--profile headless` / 「5 个只读接口」等**已被推翻或替换**的说法。
> **现行形态以第 6 节拓扑与 19.7.12 为唯一准绳**：主服务按用户孵化
> `dsh --profile sdk` 常驻 stdio 子进程、6 个读工具 + 4 类写动作、用户级签名令牌、
> 没有独立容器 / Web UI / 静态 token。审计时不要拿历史小节的措辞当现状判定依据
> （`docs/40` V2 代码评审 M13 专项已逐条对齐现状文档）。

#### 19.7.1 它是什么

**DeepSeek Harness（`dsh`）** 是 DeepSeek 2026-08 开源的 **Agent 运行时框架**，MIT 协议。

| 特征 | 内容 |
|---|---|
| 核心架构 | 基于 Cordis 插件系统，"一切皆插件"——**连 Agent 主循环本身都是插件** |
| 定位 | 对标 OpenAI Codex / Anthropic Claude Code，**通用 agent 运行时** |
| 能力 | 工具调用、子 Agent 编排、会话持久化、记忆、沙箱、文件系统 |
| 技术栈 | **Node.js**（monorepo），支持 40+ 模型提供方；另带 **Python SDK**（`deepseek-harness-sdk`，stdio JSON-RPC 驱动运行时） |
| 核心价值 | **让模型自主决定"下一步调什么工具"** |
| 运行 | `npx @deepseek-ai/dsh web`（Web UI，默认 `127.0.0.1:3080`），或源码 `pnpm dsh web` |

> ⚠️ **developer preview**：官方明确"未来将出现破坏兼容性的变更"。所以只能当**侧车**接（见 19.7.3），不能侵入主服务；升级坏了随时可拆。

#### 19.7.2 为什么直接接、但必须是侧车

**直接接，不代表放进主流程。** 三条理由：

| 理由 | 说明 |
|---|---|
| **助理的命根子是数据** | 助理要回答"谁喜欢喝茶"，得靠 V1 攒下的 20 个人、几百条事实。数据没攒厚之前，它一问三不知，价值体现不出来 |
| **preview 会破坏性变更** | dsh 正在快速迭代，升级可能坏。接成侧车，它坏了投喂/提醒照跑 |
| **两套技术栈** | dsh 是 Node，主服务是 Python。侧车 + HTTP 是唯一不互相拖累的接法 |

**侧车的好处**：主流程不知道 dsh 存在；dsh 挂了、被删了、升级坏了，投喂/抽取/提醒/待办一根汗毛都不受影响。助理的"插座"已经天然存在——所有数据都能通过现有只读 API 拿到，不需要为它改主流程。

#### 19.7.3 怎么接：侧车，不是地基

> 下图是 **2026-10-29 初版形态**（独立 Node 容器 + 5 个只读接口 + service token），
> 已被 19.7.12 与第 6 节替换：现在是主服务孵化的常驻 `sdk` 子进程、6 读 + 4 写、
> 用户级签名令牌。三条「不能破的前提」（19.7.4）与记忆三分法（19.7.5）**至今有效**。

```
┌─────────────────────────────────────────────┐
│  Python 主服务（FastAPI）· Docker            │
│  ├── 投喂 / 抽取 / 确认                       │
│  ├── 画像 / 往来 / 日历 / 提醒 / 待办          │
│  └── Postgres（唯一业务真相源）                │
└───────────────┬─────────────────────────────┘
                │ 只读 HTTP（service token）
┌───────────────▼─────────────────────────────┐
│  Harness 侧车（Node）· 独立容器               │
│  ├── 对话式助理                               │
│  ├── 工具 = 调主服务的 5 个只读接口             │
│  └── 自己的会话存储（不含业务事实）              │
└─────────────────────────────────────────────┘
```

**主流程不知道 Harness 存在。** 助理挂了，投喂、提醒、档案全都照跑。

#### 19.7.4 三个不能破的前提

只要守住这三条，接 Harness 就**不会伤到主架构**：

| # | 前提 | 破了会怎样 |
|---|---|---|
| 1 | **业务真相只在 Postgres** | Harness 另存一份人物档案 → 两套数据打架，用户不知道信谁 |
| 2 | **Harness 只能通过只读 API 访问数据** | 直连数据库 → 绕过 RLS，多用户隔离失效 |
| 3 | **侧车不可用不影响主流程** | 助理挂了整个系统挂 → 地基变成了单点 |

#### 19.7.5 记忆系统：必须分成三种（**最容易接错的地方**）

Harness 有 memory 能力，但这个项目里"记忆"有三个不同的东西，**只有一个能放在 Harness**：

| 类型 | 是什么 | 放哪 | 能不能用 Harness 的 memory |
|---|---|---|---|
| **会话记忆** | 这次对话聊了什么 | Harness 自己的存储 | ✅ **可以，推荐** |
| **工作记忆** | 当前任务的中间状态（查到第几个人） | Harness 运行时 | ✅ 可以 |
| **长期记忆（业务事实）** | 王姐喜欢白茶、她女儿上高二 | **必须在 Postgres 的 `facts` / `tags`** | ❌ **绝对不行** |

**为什么第三条是禁区**：

```
用户在档案页把「喜欢普洱」改成「喜欢白茶」
        ↓
助理的记忆里还存着「喜欢普洱」
        ↓
用户问助理：王姐喜欢什么茶？
助理答：普洱
        ↓
用户：？？？我刚改过的
```

**一旦有两个地方存业务事实，就必然出现"两个都对"的冲突。**

正确做法：

```
Harness 需要知道"王姐喜欢什么"
        ↓
不查自己的 memory
        ↓
调 GET /api/assistant/persons/{id}/facts
        ↓
Python 从 Postgres 读
        ↓
返回最新的、已确认的、带权重的
```

**一句话**：**Harness 可以记得"我们聊过王姐的生日"，但不能记得"王姐的生日是 3 月 12 日"——后者必须去数据库读。**

#### 19.7.6 能力接入清单

| Harness 能力 | 接不接 | 说明 |
|---|---|---|
| **Agent 主循环** | ✅ | 助理的核心 |
| **工具调用** | ✅ | 白名单：**6 个读工具 + 4 种写动作**（2026-11-06 校正；见 19.7.10 / 19.7.12）。早期「5 个只读接口」是 V1 形态，已作废 |
| **会话持久化** | ✅ | 助理要记得上下文 |
| **记忆（memory）** | ⚠️ **只用会话级** | 业务事实严禁存入，见 19.7.5 |
| 子 Agent 编排 | ❌ | 一个助理够了，多 Agent 只会更难调试 |
| 沙箱 / 文件系统 | ❌ | 助理不需要读写文件，开了就是风险面 |
| 代码执行 | ❌ | 不需要，且危险 |
| 自带 Web UI | ❌ **V1 不用** | 2026-11-03 用户否决 iframe 方案（要另起服务、粘 token、手机进不去）。助理改为主界面自研对话，见 19.7.8 |
| 四种预设模式 | 选 **minimal** | 工具少、行为可预测 |

#### 19.7.7 架构影响清单

| 影响 | 严重度 | 应对 |
|---|---|---|
| 多一个 Node 容器 | 中 | Docker Compose 加一个 service，一条命令起全栈 |
| 部署与调试变复杂 | 中 | 统一 `trace_id`，两个服务都打进同一份日志 |
| 认证多一跳 | 中 | service token + 只读，不传用户密码 |
| **两套记忆可能打架** | **高** | 定死 19.7.5 的规则：业务事实只在 Postgres |
| 备份要备两套 | 低 | Postgres 照旧；Harness 的会话存储单独挂卷 |
| 冷启动变慢 | 低 | Harness 容器独立，不阻塞主服务启动 |

#### 19.7.8 接入的落地步骤（2026-10-29 按真实仓库更新）

```
第 1 步 · 跑起来：npx @deepseek-ai/dsh web，配 DEEPSEEK_API_KEY 环境变量
第 2 步 · 写工具插件：一个 dsh 插件里 ctx.tools.register(defineTool({...}))
            execute 里 fetch 调主服务的只读接口（如 GET /api/today）
第 3 步 · 接主服务：抽出 5 个只读接口（persons / persons/{id} / facts / ledger 汇总 / today）
            docker-compose 加 harness 侧车容器，工具里用容器主机名 app:8000
第 4 步 · 装进 profile：dsh plugin add 把工具插件装成组合包，配进 profile
第 5 步 · 前端加"助理"入口：`/assistant` 已落地（2026-11-02），嵌 dsh Web UI
第 6 步 · 灰度：先只给自己用一周，再放开
```

> 详细步骤、插件/工具/LLM 适配器的真实写法、给 key 到底发生什么，见 [`16-Harness接入方案.md`](archive/16-Harness接入方案.md)。

**第 1 步之前，V1 一行代码都不用改。**

#### 19.7.9 一句话

> **Harness 接在侧面，不接在中间。**
> **它能记住"聊过什么"，但不能记住"业务是什么"——后者永远只有 Postgres 说了算。**

> 反过来：**如果哪天想让助理能"改数据"，必须先设计一件事：写操作要不要进确认队列。**
> **这个问题的答案已经有了，见 19.7.10**：写操作走白名单 + 全部落"待确认"，不进档案。

#### 19.7.10 2026-11-03 决策：助理自研前端，Harness 降为可选

**用户否决了 iframe 方案**，原话要点：不要另开窗口、不要单独启动、不要藏在设置里。
实测痛点：侧车没起是白屏、token 每次重启都变要手粘、手机端从设置进不去。

| 项 | 2026-11-02（D2-A） | **2026-11-03（D6-A，现行）** |
|---|---|---|
| 助理入口 | `/assistant` iframe 嵌 dsh Web UI，桌面侧栏 + 设置页 | **主界面一级菜单**（桌面侧栏 + 手机底部 tab） |
| 前端实现 | 不自研 | **自研对话 UI**：气泡、打字中、重试、附图、动作卡片、历史 |
| 对话能力 | Harness 提供 | 主服务 `services/conversation.py`，复用 `VisionClient` 主备通道 |
| 写操作 | 无（只读） | **白名单 3 种**：`create_todo` / `create_event` / `add_fact`（只落 pending）<br>（2026-11-05 起扩到 4 种：+ `create_ledger` 记往来，见 v3.2） |
| Harness 侧车 | 必需（否则助理不可用） | **可选、默认不启**，前端零依赖；保留给将来的 agent 实验 |
| 会话存储 | Harness 的存储 | **Postgres 新表 `chat_messages`**（RLS 同其它业务表） |

**为什么自研而不是继续嵌**：助理要能"建待办"，这一步必须落在主服务里——
它要过 RLS、要过服务层校验、要能被审计。sidecar 做不到这点还必须开写接口，
那才是真的破坏 19.7.4 的三条前提。**自研前端 + 主服务执行动作，反而让边界更干净。**

**写操作的安全边界（回答 19.7.9 那个问题）**：

| 规则 | 实现 |
|---|---|
| 破坏性动作一律不在白名单 | 删人、改别人数据、批量导入，模型说得出也做不了 |
| 一轮最多 3 个动作 | `MAX_ACTIONS_PER_TURN`，防"一口气建 20 条待办" |
| 记事实只进确认队列 | `add_fact` 落 `status=pending`，用户在确认页点过才算数 |
| 执行结果进对话气泡 | 「✅ 已创建待办 · 查看」，用户当场能看见、能去删 |

#### 19.7.11 2026-11-03 晚：Harness 回归编排层（用户在 V2 明确要求）

> **已被 19.7.12 取代一半**：接入形态从 `headless`（一轮一进程）换成常驻 `sdk` 进程，
> 其余决策（BFF、用户级令牌、写操作白名单、降级）全部沿用。看结论直接跳到 19.7.12。

用户原话：「我就要 DeepSeek Harness，不要主服务原生对话」「不要另开窗口的意思是
给我融合到下面 7 个菜单栏里面」。所以：**编排交回 Harness，界面仍是那 7 个 tab 里的「助理」**。

| 项 | 决定 |
|---|---|
| 接入形态 | `dsh --profile headless`：**一轮一个子进程**，不开端口、不留常驻状态、不用粘 token |
| 与前端的关系 | 主服务当 BFF：`POST /api/conversation/turn/stream` 把 dsh 的 NDJSON 转成 SSE；页面不变 |
| 身份 | 每轮签 `v1.<uid>.<exp>.<sig>` 用户级令牌（HMAC，3 分钟），工具以**当前用户**身份调接口；不再用全局 token 冒充 owner |
| 工具 | keeper-tools 现有 5 个只读；V2 扩写工具（建待办/事件/记事实/往来）+ `keeper_search`（RAG） |
| 写操作边界 | 沿用 19.7.10：白名单、一轮 ≤3、`add_fact` 只落 pending |
| 降级 | dsh 没装/超时/崩 → 自动回退 `services/conversation.py`，页面不报错 |
| 不采用 | Web UI / iframe / 3080 端口 / 粘 token：这三件正是 19.7.10 里被用户否决的东西 |

**实测到的硬伤（待解）**：dsh 单次进程冷启动 **28–36 秒**（四次测量 30.8 / 36.4 / 28.1 / 31.9），
裁剪插件与开启 Node 编译缓存只省 4 秒左右——这是它加载整套插件图的固有成本。
因此下一批要把它换成**常驻 SDK 进程**（`dsh --profile sdk`，stdio JSON-RPC：
`initialize` / `session/prompt` / `session/event` / `session/wait`），
按用户懒启动并闲置回收，目标是每轮 2–3 秒。在换完之前，BFF 会先推一条
「Harness 启动中，首次约 30 秒」的提示，不让界面看起来像卡死。

#### 19.7.12 2026-11-04：编排换成常驻 SDK 进程，RAG 上线

**问题**：19.7.11 的 `dsh --profile headless` 是"一轮一个进程"，实测每轮冷启动
**26–36 秒**（四次测量：30.8 / 36.4 / 28.1 / 31.9）。发一句话等半分钟，不是慢，是不能用。
裁插件、开 Node 编译缓存只省 4 秒——这是加载整套插件图的固有成本。

**改法**：同一个运行时，换成 `dsh --profile sdk`（stdio JSON-RPC，`initialize` /
`session/prompt` / `session.event` / `session/wait` / `shutdown`），进程常驻。

| 指标 | headless（一轮一进程） | **sdk 常驻（现行）** |
|---|---|---|
| 首次 26s 冷启动 | 每轮都付 | **只付一次**（initialize 26.1s） |
| 第 1 轮 | 30s | **2.2s** |
| 第 2 轮起 | 30s | **0.74s** |
| 端到端（含 SSE + 落库） | 30s | **3.2s / 4.0s**（真浏览器与 curl 各测一次） |
| 工具调用可视化 | NDJSON → SSE | `session.event` 的 `tool/call` / `tool/result` → SSE（同一条协议） |

**四个实现约束，缺一个都会出问题**：

| 约束 | 为什么 |
|---|---|
| **一个用户一个进程** | `keeper-tools` 在模块加载时读 `KEEPER_ASSISTANT_TOKEN`（`const TOKEN = ...`），一个进程只能有一个身份。多用户共进程 = 越权 |
| **登录后预热**（`harness.schedule_prewarm`） | 冷启动还有 26 秒，挪到"用户还在点页面"的时候。打开助理页也会触发 |
| **闲置 15 分钟回收 / 90 分钟强制重启** | 前者回收 Node 内存；后者换新令牌（令牌 TTL 2 小时，进程活多久令牌就活多久） |
| **进程池上限与 LRU 淘汰（`HARNESS_MAX_PROCS`，默认 4）** | 每个 `dsh` Node 子进程常驻约占 150–250MB 内存，2vCPU/4GB 生产机不能无限叠加；池满时优先淘汰最久未用的空闲进程，保证不 OOM |
| **生产容器内置 Node + `harness/`** | `backend/Dockerfile` 以仓库根为构建上下文安装精简 Node 运行时并打包 `harness/`（含 `dsh` 与 `keeper-tools`），避免生产 Docker 静默降级 |
| **会话 id 每进程唯一**（`keeper-{uid}-{ts}`） | dsh 会把会话落盘，跨进程复用同一 id 会报 `session already exists`。历史由我们自己管（`conversation.recent_dialogue`），不靠侧车续聊 |

失败语义不变：进程崩/超时 → 丢掉进程 → 这一轮回退内置对话（`services/conversation.py`）。

**RAG（同一天上线）**：

| 项 | 决定 |
|---|---|
| 表 | `vector_chunks`（迁移 0008，pgvector 0.8.7 + HNSW 余弦，RLS 与其它业务表一致） |
| 写入时机 | 事实**确认后**（`confirm_fact`）+ 投喂识别完成后（`extract`）；待确认的猜测一律不进索引 |
| 检索 | `services/rag.search`：有 key 走向量（`embedding <=> vec`），没 key 走关键词（ILIKE，`semantic=false` 如实告诉模型） |
| 工具 | `keeper_search` → `GET /api/assistant/search`（**用户级签名令牌**，RLS 照旧；`docs/40` H1 已删全局 service token） |
| 降级 | 没配 `DASHSCOPE_API_KEY` 时切片照写、`embedding` 为 NULL，功能不消失只是变弱；配上 key 跑 `scripts/reindex.py` 补齐 |
| 不引新依赖 | 自己写了一个 `VectorType`（bind 成 `'[..]'` 文本），不为一个字段引 `pgvector` 这个 Python 包 |

**写操作幂等（2026-11-05 补 `docs/37` T4，2026-11-06 按 `docs/40` H3/L4 加固）**：
`services/idempotency.py` 用进程内 10 分钟窗口缓存「用户 + 原话 + 动作 + 参数」→
成功结果，重发不重复落库；失败不缓存（用户改一句话就能重试）。
键值用 JSON 数组编码 + 数值归一（避免裸 `|` 拼接的碰撞与 `1` / `1.0` 分裂），
并且 **per-key `asyncio.Lock` 把「查缓存 → await handler → 写缓存」整段串行化**——
单 worker 的 asyncio 并发下（双开标签页、手抖连发）原先的 check-then-act 会各写一次。
**这是单进程方案**：V1 只跑一个 uvicorn worker，够用；若将来开多 worker / 多机，
必须换成共享存储（Postgres 表或 Redis），否则同一用户落到不同进程会各建一条。
Harness 工具路径拿不到用户原话，键退化为「用户 + 动作 + 参数」。

**动态上下文与调用预算（2026-11-05 补，`docs/37` F4/F6）**：
`build_snapshot(focus_text=...)` 按本轮原话点名的人只给这些人多加载事实/标签
（5 条上限），没点名的只留名字；一个都没点名时退回全量，避免泛问被掏空。
`vision.converse` 对主服务**原生 / 降级**对话加 `max_tokens` 与整轮预算
（含两次 JSON 重试、主备切换、纯文本兜底），超时直接给人话 + 空动作。
2026-12-09 起两个默认值调整（`docs/50` A3）：`max_tokens` **800 → 4096**、
整轮预算 **20 → 45 秒**。原因是用户让它出建议时，方案 + 取舍 + 下一步会被
800 token 硬切在半句上（`finish_reason=length`）；撞上限时 `final` 事件带
`truncated: true`，前端提示「可能没说完」。**代价是慢模型更容易吃掉整轮预算**，
所以两者必须同时调，只调 max_tokens 会大面积触发超时兜底。
Harness 编排路径不受这两个值约束（它由 `harness_timeout_s` 与 SSE 流式管）。

**一轮动作预算（2026-11-06 补，`docs/40` H2）**：19.7.10 的「一轮最多 3 个动作」
原先只对内置对话生效——`execute_actions` 截的是一次传入的动作数组，而 Harness
每个写工具调用只送 1 条，切片恒为长度 1。现由 `services/turn_budget.py` 按
`(user_id, run_id)` 注册活跃轮，`POST /api/assistant/actions` 落库前 `consume()`，
超额返回 `ok=false` + 人话原因。降级路径仍由 `execute_actions[:3]` 管。
**与幂等一样是单进程方案**：多 worker / 多机必须换共享存储。

**审计工具序列（2026-11-06 补，`docs/40` M5）**：`agent_runs.tool_calls` 每项
记 `{tool, label, ok, business_ok, ms, summary, reason}`。`ms` 由 `harness.py`
用 `callId` 配对 `tool/call` 与 `tool/result` 的时间戳算出，见 `docs/06` §5.17。

**已知遗留**：`dsh` 会话文件会落在 `~/.dsh/sessions`，我们没有清理策略（只影响磁盘，不影响数据正确性）；
清理阈值待拍板（`docs/29` D-10）。

---

# 第三部分 · 文档地图

## 20. 核心文档各自管什么

| 文档 | 管什么 | 什么时候读 |
|---|---|---|
| **本文（ARCHITECTURE）** | 业务边界 + 工程规范 + 框架用法 | **接手项目先读** |
| [`01-立项说明`](./01-立项说明.md) | 为什么做、给谁做、爆点与边界 | 答辩、介绍项目 |
| [`02-产品设计`](./02-产品设计.md) | 界面、流程、功能清单、版本范围 | 写页面前 |
| [`03-数据与技术`](./03-数据与技术.md) | AI 链路、温度模型、可解释性 | 写 AI 相关逻辑前 |
| [`05-产品形态与技术栈`](./05-产品形态与技术栈.md) | 唯一技术方案、选型理由 | 开工前、换栈时 |
| [`06-数据库设计`](./06-数据库设计.md) | **16 张表**（15 业务表 + `users` 白名单）的字段、约束、索引、范式校验 | **改表前必读** |
| [`07-后端设计`](./07-后端设计.md) | 接口总表、认证、校验、异常、降级；**数量以代码/OpenAPI 为准** | **写后端前必读** |
| [`archive/04-计划与验收`](./archive/04-计划与验收.md) | 早期里程碑、四层验收、止损信号（现行排期看 `53` / `59`） | 追溯对照 |

**交付与证据（按时间倒序）**：
- `docs/archive/27-决策落地记录.md`：D1-A ~ D5-A 的落地与验收（PWA / iframe / 双进程 / 离线回放 / 管理 UI）
- `docs/archive/26-架构符合性审计.md`：直接违背已修 + 决策清单
- `docs/archive/25-测试补齐报告.md`：测试补齐记录（当时 198 pytest；当前 267，含 69 条架构约束）
- `docs/archive/24-评审问题debug报告.md`：P0/P1/P2 逐条处置
- `docs/archive/23-夜间开发报告.md`：B0–B10 批次
- `docs/archive/21-剩余清债与业务时区.md`、`docs/archive/22-Harness接入记录.md`

> **2026-12-10 文档整理**：以上 21/23/24/25/26/27 等一次性过程报告已移入 `docs/archive/`
> （内容不变，仅位置变化；现行口径只看本文与 `docs/06` / `docs/07` / `docs/53`）。

**前端 P1（2026-11-13 起）**：
- `docs/archive/43-前端组件库选型调研.md`：四方案横向核实 + 唯一推荐 Naive UI（选型依据）
- `docs/archive/44-Naive-UI 迁移排期与施工记录.md`：分批排期、组件映射表、E2E 选择器迁移、逐批验收记录

**补充材料**：`docs/design/` 是五版界面样张（v4 定稿前的探索），`.impeccable.md` 是设计上下文。

## 21. 文档优先级（冲突时听谁的）

```
06 数据库设计  >  07 后端设计  >  05 技术栈  >  02 产品设计  >  01 立项说明
      ↑                                                          ↑
   表结构最硬                                              价值判断最软
```

**规则**：下层和上层冲突时，以下层为准，然后**回头把上层改对**。

## 22. 变更纪律

| 变更类型 | 必须做什么 |
|---|---|
| 新增依赖 | 先改本文 7.6 节，写明用途和替代方案 |
| **更换 / 引入 UI 组件库** | 先改本文 **7.6.2**，写明写实理由、主题映射、Provider 挂载、E2E 选择器策略与 PWA 影响；同步 `docs/44` |
| 调整目录 | 先改本文第 11 节，写明原因 |
| 自定义错误码 | 先改 `core/errors.py` + 07 的 4.3 节 |
| 更换框架 | 先改本文第 7 节，写明原因 |
| **调整部署拓扑**（新增容器/进程） | 先改本文第 6 节 + `docker-compose.yml` + `deploy.sh`，写清故障隔离关系 |
| **改数据库连接角色** | 先改本文 17 节 + `.env.example`，同时验证 RLS 用例仍绿 |
| **新增测试依赖** | 先改本文 7.6.1 / 8.1，说明它替代了什么人工验收 |
| **改表结构 / 加表**（v3.6 起） | 先改 `docs/06` + 本文相关章节（§19.3 / §23），写清迁移与回滚方式，再写 alembic 迁移 |
| **改测试库拓扑**（v3.6 起） | 先改本文 §8.11 + `docker-compose.yml` |
| **改前端信息架构**（导航 / 首页 / 路由，v3.6 起） | 先改 `docs/36` + 本文 §23；`nav.ts` 与 `router/ia.test.ts` 必须同步 |

**允许换栈的理由**：安全漏洞无补丁 / 核心依赖停止维护 / 已确认的性能瓶颈。
**不允许的理由**："看起来更先进" / "网上说那个更快" / "想试试新技术"。
**项目所有者直接拍板的例外**：见 §7 开头（v3.4 起）。同样必须**先改本文**；理由落到维护成本 / 能力缺口，不得伪装成上面三条。唯一已登记的是 §7.6.2 引入 Naive UI。

---

## 23. v3.6 决策落地约束（2026-12-08）

> 来源：用户 2026-12-08 批量拍板（`docs/29` C-9），方案见 `docs/47`。
> 本节是**硬约束**，与前文冲突时以本节为准；表结构细节在 `docs/06`，接口在 `docs/07`。

### 23.1 抽取产物一律待确认（**P0 红线**，D-16）

| 规则 | 说明 |
|---|---|
| `events` / `ledger` **必须有待确认态** | 抽取只写 `status='pending'`；只有 `confirmed` 才参与提醒、日历、今日清单 |
| 原因 | 生日、金额抽错代价最高。现状是抽完直接落正式表，而 `reminder` 扫所有 `is_done=false` 的事件 → **抽错一个生日 = 给用户发一条假提醒** |
| 配套 | 确认队列要能确认 / 拒绝这两类；`docs/06` 同步字段与索引 |
| 不变 | `facts` 仍是 `pending` → 人确认；「AI 不许直接写档案」这条铁律不变 |

### 23.2 推送与外部出口

| 项 | 约束 | 决策 |
|---|---|---|
| 多账号 + `.env` 兜底通道 | 只发**不含人名与事实的摘要**；单账号行为不变 | D-15 A |
| 自建 webhook | 必须 `https://` + 域名白名单（`qyapi.weixin.qq.com`），**拒绝 IP 字面量与内网网段**（SSRF） | D-19 A |
| 登录限流分桶 | 生产经 Caddy 反代，uvicorn 必须带 `--proxy-headers --forwarded-allow-ips="*"`（app 端口不对外发布，只 compose 内网可达），否则全站共用一个桶 | D-20 A |

### 23.3 列表接口必须有上限（D-21 A）

`limit` / `size` 一律 `Query(ge=1, le=100)` 或直接用 `deps.Pagination`。
裸 `int` 会让 `?limit=999999` 把整表拉出来——2026-12-07 评审发现三处漏改
（`/api/raw-inputs`、`/api/reminders`、`/api/persons/{id}/ledger`）。

### 23.4 事务与幂等

| 项 | 约束 | 决策 |
|---|---|---|
| 幂等缓存 | `idempotency.put()` **必须在 `session.commit()` 成功之后**；提交失败不能留「已创建」 | D-17 A |
| 模板并发 | `todo.ensure_daily_template` 的 stale 置 dropped 与模板插入**必须同一事务**（中间 commit 会当场释放 `pg_advisory_xact_lock`） | D-18 A① |
| 提醒转待办 | 幂等靠**唯一约束** `UNIQUE (user_id, source, source_id)`，不靠应用层先查后插 | D-18 A② |
| 定时任务 | `jobs/daily` 循环体必须 `try/except` 隔离单个用户，`failed += 1; continue`；一个用户炸了不能连累其余用户（调度器当天不会补跑） | D-23 A |

### 23.5 隐私与审计

| 项 | 约束 | 决策 |
|---|---|---|
| `extraction_logs.raw_output` | 认定为**审计表**（不是日志），保留模型原文前 4000 字；`docs/06` 必须写明「这张表含 OCR 全文 / 人名 / 聊天原话，按隐私数据保管」 | D-25 A |
| 管理员操作留痕 | 新增 `admin_audit_logs`（actor / action / target / time）+ 后台页签；谁在什么时候禁用了谁、重置了谁的密码必须可查 | D-8 B |
| 对话历史 | `chat_messages` **永久保留**，用户可手动清空，不做自动过期 | D-6 A |

### 23.6 数据模型变更（细节见 `docs/06`）

| 变更 | 决策 |
|---|---|
| 删 `persons.avatar_path`（只出不进、全项目无写入点） | D-1 A |
| `facts` 加 `layer`（`meta` / `behavior` / `attitude`）；态度层带 `evidence` / `captured_by` / `captured_at` | D-28 A |
| `persons` 加 `subject_type`（个人 / 企业客户 / 终端用户 / 决策团队）+ `profile` JSONB | D-27 A / D-29 A |
| 新增 `profile_fields`（自定义字段定义表：≤30 个字段、必填 ≤5、**停用不删除**） | D-29 A |
| 新增 `admin_audit_logs` | D-8 B |

> **态度数据只能挂在人身上**（`docs/42` 硬口径）：企业没有态度数据，
> 企业的「价格导向」是行为结果，不是态度。

### 23.7 抽取行为变更（D-11 B）

`extract` 多输出 `detected_name`，按 `nickname + aliases` 查：命中挂人，
**未命中 `create_person` 并标待确认**（新建的人一律进确认队列，人不确认不生效）。
这**放松**了原「AI 判不出归属就丢，不许猜」的硬规则，因此必须：

1. prompt **新建 `vN` 文件 + 升 `PROMPT_VERSION`**，不原地改；
2. 新建的人带 `detected_name` 与置信度，进确认队列；
3. `docs/07` 同步「抽取可能新建人」的语义。

### 23.8 前端信息架构（v3.6 起，D-26 / D-31）

| 规则 | 说明 |
|---|---|
| **对话是入口，数据库是下钻视图** | 首页 `/` = 对话；`/today`、人、日历、待办仍可直达 |
| 一级导航 **≤5** 项；手机底部 **4** tab + 中间「＋」投喂 | `nav.ts` 仍是唯一事实源 |
| **孤儿路由必须为 0** | 删 `/chat`（与「投喂」「助理」语义重叠） |
| 「确认」不是一级导航 | 它是流程态，收进「今日」与对话里的待确认卡 |
| 版式规范 | 内容最大宽度：对话 760 / 列表·档案 1040 / 后台 1280；字号 15·13·12；间距 4·8·12·16·24·32；每页只允许一个主按钮 |
| 工具结果必须卡片化 | 人 / 事实 / 待办 / 往来 / 日程五种卡，卡片可确认、可改、可展开看全部字段、可跳档案 |
| 过程默认折叠 | **流式进行中：步骤条实时展开**（新步骤出现即显示，一句话人话，如「在找人：小赵」），本轮结束折叠成一行「查了 N 个工具 · X 秒」，点开看明细；**SSE 契约与 `callId` 配对不变** |
| 写动作走审批卡 | 显示「将要做什么」→ 确认 / 取消；沿用一轮 ≤3 与 10 分钟幂等窗口 |
| 演示模式必须隔离 | `?demo=1` 不得与真实数据混排、不得真的调模型写会话（D-24③） |

**不变的红线**：FullCalendar DOM 结构（`.fc-daygrid` / `.fc-event` / `td[data-date]` / 拖拽坐标）、
SSE 契约（`ReadableStream` / `AbortController` / `callId` 配对）、`ui/` 组件必须透传 `data-testid` 和 `aria-*`。

### 23.12 关系温度与需求感知（v3.9，`docs/02` 模块五 / `docs/03` §5.4）

> 毕设题目里的「需求感知」在 v3.9 之前**一行代码都没有**。本节是它的落地约束。
> 口径**不在这里重新设计**，以 `docs/03` §5.4 的五维因子表 + 公式 + 误报控制为准。

| 规则 | 说明 |
|---|---|
| **五维加权，不让模型打分** | `recency` 30% / `frequency` 25% / `quality` 20% / `value` 15% / `initiative` 10%；`temp = 100 × Σ(权重 × 因子)`，每个因子归一到 0–1。**可复现、可解释、可答辩**——温度不是 AI 说的，是算出来的 |
| **频率必须相对自己的基线** | `frequency = 近 30 天互动次数 ÷ 历史月均`（历史月均按该人第一条材料到现在算，最少 1 个月）。用绝对值会把所有人都判成冷的 |
| **"互动"的定义（唯一口径）** | 一次互动 = 一条挂到这个人的 `raw_inputs`（一张截图 / 一句话）；轮次 = 该材料的 `chat_segments` 条数；"他主动" = 该材料第一条 segment 的 `speaker='other'`；金额 = `ledger`（`status='confirmed'`） |
| **冷启动不评分** | 互动 < 2 次 → `score = null`，界面显示「数据不足」，**不许给一个编出来的分** |
| **快照幂等** | `temperature_snapshots` 加 `day date` + `UNIQUE (person_id, day)`；调度器重跑当天不会多出一条 |
| **趋势** | `temp_trend = 本次分 − 上一次快照分`；`≥ +5` 升、`≤ −5` 降、其余为「平」 |
| **2×2 落点（`docs/01` §6.2）** | 升×有场景 = 该出手；**降×有场景 = 别打扰，先记着**；升×无场景 = 正常维护；降×无场景 = 去关心一句。场景信号 = 近 60 天内 `category='situation'` 的已确认事实 ≥ 1 条 |
| **第一阶段只读** | 温度与落点**只展示，不改提醒行为**；把 2×2 接进提醒（尤其"别打扰"）要等用户看过实际效果再定 |
| **误报控制（`docs/03` 硬要求）** | ① 至少三个因子同降才允许提示"降温"；② 措辞留余地（"可能""也许只是忙"）；③ **温度只用于排序和提示，不用于自动发消息**；④ 下降超过 20 分才允许推送 |
| **统计缺陷修复（2026-12-10，不动表）** | 修复 `docs/58` C-01～C-08：① 时间锚点优先 `chat_segments.said_at`；② 计算层按 6h 内存聚合为会话（同日连传多张同段截图记 1 次）；③ 轮次按会话中位数；④ 跨度 <30 天或会话 <5 次时 `frequency` 降权为 0，跨度 <90 天或无金额时 `value` 降权为 0；⑤ 当天新入材料/场景事实/往来触发快照重算；⑥ 仅遍历五维键不混 `_meta` |

### 23.13 RAG 混合检索与全流程口径（2026-12-10，`docs/53` 批次 3）

| 规则 | 说明 |
|---|---|
| **三条入库链路** | ① **已确认事实**（`confirm_fact` / `reassign_fact` / `create_manual_fact` / `update_fact` → `source_type='fact'`, `scope='memory'`）；② **已处理投喂材料**（`extract_raw_input` → 优先 `raw_text` / `ocr_text`，缺失则拼接 `chat_segments` → `source_type='raw_input'`, `scope='knowledge'`）；③ **人物综述**（`rewrite_summary` → `source_type='summary'`, `scope='memory'`）。待确认 `pending` 一律不入索引 |
| **混合检索排序口径** | 当向量模型可用且查询向量生成成功时，合并向量候选池（余弦相似度 `vec ∈ [0,1]`）与关键词候选池（命中词占比 `kw ∈ [0,1]`），按 **`score = 0.8 × max(0, vec) + 0.2 × kw`**（未补齐向量的纯关键词命中记 `0.2 × kw`）降序返回；无 key / 向量失败时自动降级纯关键词检索（`score = 0.0`） |
| **向量提供方（可配）** | 默认硅基流动 `https://api.siliconflow.cn/v1` + `BAAI/bge-m3`（原生 1024 维，对齐迁移 `0008` `vector(1024)`，独立 `EMBEDDING_API_KEY` 不与视觉备通道混用）；`EMBEDDING_API_KEY` 写入 Harness 子进程环境黑名单 |
| **幂等回填与自检** | `scripts/reindex.py` 走 `scoped_session(user_id)`，支持 `--user` / `--person` / `--dry-run` / `--force`，原文未变且已有向量时跳过不重算；`scripts/check_rag.py` 只读打印配置状态（不打印密钥）、切片数、带向量数及降级状态。详见 `docs/56-RAG启用与验证.md` |
| **分层元数据与全链路过滤（2026-12-11，Phase A）** | 迁移 `0021` 为 `vector_chunks` 增 `layer` / `category` 与复合索引 `ix_vector_chunks_person_filter`，仅写当前有写入源的两列（不预留空列 `domain`）；`rag.index_fact` 透传两列，仅元数据变化时原位 UPDATE 不重算向量；`rag.search`（含向量混合与无向量关键词降级路径）统一支持 `person_id` / `source_types` / `layers` / `categories` / `exclude_categories`（NULL 安全）/ `scopes` / `query_vector`；提醒/话术升级 `prompts/v2_reminder.md`（`reminder.PROMPT_VERSION = "v2"`），实行「区块 A 偏好与话题切入点 vs 区块 B 行为习惯与禁忌雷区」双轨注入。详见 `docs/63-RAG分层检索与偏好推断交接方案.md` |
| **分簇质心 RAG 偏好推断（2026-12-11，Phase B）** | 迁移 `0022` 建 `inferred_preferences`（RLS 独立软建议表，绝不污染 `facts` / `vector_chunks`）与公共只读知识库 `catalog_chunks`（96 条内置礼赠/生活方式知识卡，由 `scripts/seed_catalog.py` 向量化入库）；纯 Python 实现 **Average Linkage** 层次凝聚聚类（`BAAI/bge-m3` 经 `scripts/calibrate_cluster_tau.py` 实测 F0.5 最优阈值 `τ = 0.63`）与衰减加权质心 → `catalog_chunks` Top-5 + `raw_input` Top-3 双路 RAG 召回 → `prompts/v1_infer_preference.md` 精排 + 禁忌/`avoid_taboos`/已忽略词语义防重（`cos >= 0.85`）后置拦截 |
| **统一产品 RAG、多源融合与离线评测（2026-12-16，§2.6 迭代）** | ① `rag.search` 接入第 4 路实时光源 `products`（`status IN ('active','seasonal')`，不建第二套真相；指定 `person_id` 时强制过 M4 四道硬闸门），新增 `rag.recommend_products_for_person` 面向场景+画像实时推品（绝不写 `facts`/`vector_chunks`）；② 检索侧增强中文 2-gram + 私域同义词扩展、`facts.weight` 衰减加权、多源 RRF 融合排序与可选轻量化 Rerank（`RERANK_ENABLED=False` 默认关闭，开启后默认复用 `EMBEDDING_API_KEY` 调 `BAAI/bge-reranker-v2-m3`，`RERANK_API_KEY` 列入 Harness 子进程环境黑名单，超时/失败静默回退）；③ 离线评测黄金集 `backend/data/rag_eval_dataset.json` + 可复用脚本 `backend/scripts/eval_rag.py` 量化输出 `Recall@K` / `MRR` / 禁忌误推率 |

### 23.14 语音输入链路（2026-12-11，`docs/53` 批次 5）

| 规则 | 说明 |
|---|---|
| **ASR 选型** | 硅基流动 `FunAudioLLM/SenseVoiceSmall`（OpenAI 兼容 `POST /v1/audio/transcriptions`）；默认 `ASR_BASE_URL=https://api.siliconflow.cn/v1`，未单独填 `ASR_API_KEY` 且同属硅基流动时自动复用 `EMBEDDING_API_KEY`；`ASR_API_KEY` 写入 Harness 子进程环境黑名单 |
| **数据模型** | 迁移 `0020` 放开 `raw_inputs.kind IN ('screenshot', 'text', 'audio')`；转写结果落 `raw_inputs.raw_text`（前端可通过 `GET /api/raw-inputs/{id}` 回看转写文本）；音频原文件保留策略与「保留原图」开关一致（关闭时抽取完成后自动删除磁盘音频） |
| **复用不造轮子** | `POST /api/ingest/audio` 接收单条音频（魔数校验 `mp3/wav/m4a/webm/ogg/flac`、上限 `MAX_AUDIO_MB=10MB`、`MAX_AUDIO_SECONDS=180s`、sha256 去重）立即返回 202 → 后台先转写落 `raw_text`（若已转写则重试不再重跑 ASR）→ **直接走现有 `text` 抽取 + 确认队列 + RAG 切片链路**；失败支持 `POST /api/raw-inputs/{id}/retry` 重试 |

### 23.9 死代码与启动校验（**2026-12-10 校正**）

> 本节曾被读成"`rebuild_tags` 与 `storage.delete_file` 全删"，但那是**错的**：
> `docs/29` **D-32 已拍板 A**——`rebuild_tags` **保留并接回**「改归属 / 合并人之后重算标签」，
> `storage.delete_file` 也有实际调用点不能删。照旧版执行会把标签刷新能力删掉。

| 项 | 约束 | 决策 |
|---|---|---|
| 死代码 | `weight_hint` / `summarize_facts_for_reminder` / `WeightUpdate` / `festival.today` 删除（注：`reminder.PROMPT_VERSION` 曾因 v1 硬编码无引用被删，2026-12-11 升 `v2_reminder.md` 时正式恢复并被 `_render_prompt` 与 `GET /api/settings` 动态读取） | D-2 A |
| **保留** | `rebuild_tags`（reassign / 合并人后必须重算 `tags`，否则标签永久过期）、`storage.delete_file`（有调用点） | **D-32 A** |
| 启动校验 | `app_env=prod` 且缺 `APP_DB_PASSWORD` → **拒启动**（与 `SECRET_KEY` 标准对齐）；dev 保留默认口令 | D-3 A |

> `tags` 是派生表：**改归属 / 合并人之后必须调 `profile.rebuild_tags()`**（D-32 A 已落地，
> 见 `services/confirm.py::reassign_fact`）。

### 23.10 待办模板与提醒策略（v3.8，`docs/50` B2/E2/E3）

| 规则 | 说明 |
|---|---|
| **模板表化** | 硬编码的 `DAILY_TEMPLATE` 3 条换成 `todo_templates` 表；**停用不删除**（`DELETE` = `is_active=false`），只在「该用户一行都没有」时播种默认 3 条 |
| **今日页是待办主入口** | 新建 / 编辑（抽屉）/ 删除都在今日页；`/todos` 保留路由做深链接，页面改成引导页（不再当主 CRUD） |
| **提醒策略字段** | `todos.remind_policy`（`none/once/daily/weekly/custom`）+ `remind_offsets int[]`（如 `{3,0}` = 提前 3 天 + 当天，上限 5 个、取值 0..60） |
| **计划表 + 唯一约束** | 新增 `todo_reminders`，`UNIQUE (user_id, todo_id, remind_on)` 保证「同一天只推一次」；**不许靠应用层先查后插**（§23.4 同一条） |
| **重算时机** | 改策略 / 改截止日 → 删该待办 `pending` 计划重算；待办 done/dropped → 剩余 pending 置 `skipped`；已 `sent` 的永不回滚 |
| **调度** | `jobs/daily` 在扫事件之外，再扫「今天有 pending 计划的待办」并推送；单用户异常必须隔离（§23.4） |
| **不变** | 提醒转待办仍靠 `todos UNIQUE (user_id, source, source_id)`；今日页 `tasks` 结构不变，待办项多带 `remind_policy` / `remind_offsets` 供界面显示 |

### 23.11 标签分两类与角色两级（v3.8，`docs/50` C1/C2/D1）

| 规则 | 说明 |
|---|---|
| **两类标签** | ① **人设标签**（`person_tags`，人工维护：角色/职业/年龄段/财富层级）；② **事实派生标签**（`tags`，由 confirmed facts 派生，仅作检索，**不进列表主视觉**） |
| **派生收紧** | `derive_tags` 只允许 `structure` / `preference` 且非短半衰期；`situation` / `mood` **不升格为标签**，只留在事实里 |
| **角色两级** | `persons.subject_type`（个人/企业客户/终端用户/决策团队）× `relationship.roles`（客户/哥姐/经销商/供应商/决策人/终端用户 + **自定义**）；前端一律显示中文，不出现 `ge_jie` |
| **投喂判角色** | 抽取 prompt 新建 `v5`：先判「哥姐 / 客户」（默认客户）；**改 prompt 必须新建 `vN` + 升 `PROMPT_VERSION`** |
| **综述自动更新** | 确认事实 / 新增往来后**异步**重写综述（失败保留旧文案，前端显示「更新中」），不再靠用户点「重写」 |

---

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-12-11 | v4.0 | **前端重设计 v6「档案」全量重写**：① §7.6.1 移除 `naive-ui`，新增无样式基础组件库 `reka-ui`（MIT，Vue 3）；② §7.6.2 改写为「自建组件层 `src/ui/` + `reka-ui`」，令牌收口到 `frontend/src/styles.css` 的 `@theme`（支持「纸 / 夜」双主题与 `@container/app` 容器查询），删除 `src/theme.ts` 与 `src/lib/testid.ts`，PWA `theme_color` / `background_color` 同步为 `#F6F4EF`（夜 `#131210`）；③ §23.8 红线更新为「`ui/` 组件必须透传 `data-testid` 和 `aria-*`」。**后端、表结构、接口、认证、部署拓扑一律未变**。 |
| 2026-12-09 | v3.9 | **关系温度与需求感知落地（第一阶段只读）**：① 新增 **§23.12**——五维加权（recency 30 / frequency 25 / quality 20 / value 15 / initiative 10）、「互动」的唯一口径、冷启动不评分、快照幂等（`UNIQUE (person_id, day)`）、趋势阈值 ±5、2×2 落点定义、误报控制四条；② **新表 `temperature_snapshots`**（RLS + FORCE + 授权）；③ `relationships.temp_score/temp_trend/temp_updated_at` 从预留转为**实际写入**；④ 温度与落点**只展示不改提醒行为**，接进提醒等用户看过再定。**接口前缀、认证、部署拓扑未变**。 |
| 2026-12-09 | v3.8 | **`docs/50` 第 2/3 轮落地**：① 新增 **§23.10**——待办模板表化（`todo_templates`，停用不删除）、提醒策略（`todos.remind_policy` / `remind_offsets`）+ 计划表 `todo_reminders`（`UNIQUE (user_id, todo_id, remind_on)` 保幂等）、`/todos` 降级为引导页；② 新增 **§23.11**——标签分两类（`person_tags` 人设标签 vs `tags` 事实派生）、派生只允许 `structure/preference`、角色两级（`subject_type` × `roles`，允许自定义）+ 抽取 prompt `v5` 判哥姐/客户、综述异步自动更新。**新增表 3 张**（`todo_templates` / `todo_reminders` / `person_tags`），`todos` 加 2 列；**部署拓扑、认证、接口前缀一律未变**。 |
| 2026-12-09 | v3.7 | **`docs/50` 第 1 轮（对话体验）落地**：① §7.6.1 新增前端依赖 **`markdown-it` 15.x**（只给助理气泡渲染 Markdown）+ 三条安全落地约束（`html:false` / 外链 `noopener noreferrer nofollow` / 唯一出口 `lib/markdown.ts`）；② §23.8「过程默认折叠」改为**流式时步骤条实时展开、结束后折叠成「查了 N 个工具 · X 秒」**（SSE 契约与 `callId` 配对不变）；③ 助理回答上限 `assistant_max_tokens` 默认 **800 → 4096**、整轮预算 **20 → 45 秒**（原值是按"只记事不写长文"设的，实测建议类回答会被截断；两者必须同时调，只调上限会大面积触发超时兜底），`final` 事件新增 `truncated` 口径；④ 助理 prompt 新增 `v2_assistant.md`（方案类回答规范），`PROMPT_VERSION` v1 → **v2**。**表结构、部署拓扑、接口路径、认证一律未变**；新增前端依赖仅 1 个。 |
| 2026-12-08 | v3.6 | **用户批量拍板落地（`docs/29` C-9）**：① 新增 **§23**——抽取产物一律待确认态（P0 红线，D-16）、推送与外部出口（D-15/D-19/D-20）、列表上限（D-21）、事务与幂等（D-17/D-18/D-23）、隐私与审计（D-25/D-8/D-6）、数据模型变更（D-1/D-27/D-28/D-29）、抽取行为变更（D-11）、前端「对话即入口」IA（D-26/D-31）、死代码与启动校验（D-2/D-3）；② §8.11 新增硬规则 6「测试库与开发库必须隔离」（D-9，独立 `keeper_test`）；③ §15.2 补「RLS 登记实现只有一处、调用点可有多处」（D-22，`db.scoped_session(user_id)`）；④ §22 变更纪律新增三行（改表结构 / 改测试库拓扑 / 改前端信息架构）。**部署拓扑**：仅 Dockerfile CMD 增加 `--proxy-headers --forwarded-allow-ips="*"`；**新增表**：`admin_audit_logs`、`profile_fields`（阶段 G）；**删除字段**：`persons.avatar_path`。 |
| 2026-12-07 | v3.5 | **P1 首屏体积整改（不改视觉、不改行为）**：① §7.6.2 落地约束 4 改为「只挂实际有调用者的 Provider」——`NNotificationProvider` 全项目零 `useNotification` 调用，撤掉（省约 16 KB 生成字节）；② 新增落地约束 5「首屏体积纪律」——`App.vue` 不再 `import { lightTheme }`（不传 `theme` 时各组件回退自带 light 主题，视觉等价；显式传会把全部组件 light 主题与 cssr 拖进入口 chunk，实测入口 361 KB → 290 KB、gzip 114.75 → 98.53 KB），并要求离线演示数据模块按需 `import()`；③ 原约束 5/6 顺延为 6/7。**依赖清单、表数、部署拓扑、后端、接口、认证一律未变**；未新增任何依赖。 |
| 2026-11-13 | v3.4 | **P1 前端全量改用 Naive UI**（用户当日拍板，D-13 关闭）：① 撤销 §7.6.1 原「前端明确不用任何 UI 组件库」禁令，新增 **§7.6.2** 写实理由（12 个 view 约 259–320 处重复手写 + 焦点 / 键盘 / ARIA 缺口，**不是换框架**）与 6 条落地约束；② §7.6.1 依赖表新增 `naive-ui 2.45.x`，顺带校正 `vite-plugin-pwa` 1.x→2.x、E2E 8→10 条两处漂移；③ §7 开头登记「项目所有者直接拍板」例外，与 §22 变更纪律同步，避免规则自相矛盾；④ §8.1 新增 E2E 选择器规则（禁用手写 class 定位、原生 `confirm()` 换组件后改点确认按钮）；⑤ §19.2 决策表加 Naive UI 行；⑥ §20 加 `docs/43` / `docs/44` 索引。**表数 16、部署拓扑、后端依赖、接口、认证一律未变**；新增依赖仅前端 1 个。 |
| 2026-11-06 | v3.3 | **V2 代码评审整改**（`docs/40`）：① §6 拓扑删除 `assistant` compose profile / 3080 Web UI / 静态 token，Harness 定为 API 进程内常驻子进程；② §16.2 登记 `/api/assistant/*` 的认证与 CSRF 豁免；③ §19.7.6 工具数由「5 个只读」校正为「6 读 + 4 写」；④ 补一轮动作预算（`turn_budget`）与 `tool_calls.ms` 口径；⑤ 清掉全局 token 旁路、幂等并发竞态、检索 OR、reindex 数据丢失等缺陷；⑥ 修复本表被 blockquote 打断的尾部并补齐 v2.3/v2.2。**表数与部署依赖未变**：16 张表，无新增容器 / 依赖。 |
| 2026-11-05 | v3.2 | **零输入批次**：① 新增 §19.3 的 `agent_runs`（迁移 0009，RLS 与其它业务表一致），表数 15 → **16**；② §4 无变化（可观测性是内部设施，不是用户功能）；③ 补 `RAG_ENABLED` 配置口径、`keeper_create_ledger` 写工具、写操作幂等键 / 人名模糊 / 调用预算；④ 头部版本从滞后的 v2.6 对齐到本条。未动 `temperature_snapshots`（五维口径待拍板）。 |
| 2026-11-04 | v3.1 | **V2 首批落地**：① 新增 19.7.12——编排从 `headless` 一轮一进程换成**常驻 sdk 进程**（26s 冷启动只付一次，第 2 轮起 0.74s；一个用户一个进程 + 登录预热 + 闲置回收）；② RAG 上线：`vector_chunks`（迁移 0008）+ `keeper_search` + 无 key 降级关键词；③ §4 RAG 行转「✅ 上线」；④ 表数 14 → 15 |
| 2026-11-03 | v3.0 | **V2 开工**：① §4 新增「助理编排 = Harness」与「RAG 检索」两行；② 新增 19.7.11（Harness 回归编排层：headless 子进程 + 用户级令牌 + 写工具白名单 + 工具调用可视化 + 冷启动实测 28–36s 与换常驻 SDK 的计划）；③ §19.3 `vector_chunks` 转「V2 进行中」、`agent_runs` 排到第二批 |
| 2026-11-03 | v2.9 | 管理后台口径（D7-A）：§4「管理」从「owner 账号列表 + 建号/禁用/重置密码」改为「独立管理后台：概览 + 账号 + 行为量 + 系统」；新增 `/api/admin/overview`（只出数量、不出内容，不为 RLS 加旁路） |
| 2026-11-03 | v2.8 | 助理口径变更（D6-A）：① §4 助理从「Harness 侧车 / V1 基础」改为「主界面自研对话 / V1」；② 新增 19.7.10（自研前端 + 写操作白名单，Harness 降为可选）；③ §6 拓扑注明侧车默认不启、前端零依赖；④ 表数 13 → 14（新增 `chat_messages`） |
| 2026-11-03 | v2.7 | ① 11.1/11.3 补仓库根 `scripts/` 目录与「两个 scripts 的分工」——N 批次新增 `preflight_deploy.sh`，属事实性目录说明，不改任何要求；② 无其它口径变更（RLS 全表审计通过，未改设计） |
| 2026-11-02 | v2.6 | D1-A/D2-A/D3-A/D4-A/D5-A 决策落地：PWA 保留为 V1；Harness UI 正式采用 iframe（V1）；API+Scheduler 双进程转正；新增 8.12 离线回放 fixture 模式；管理 UI 纳入 V1；7.6.1 补 vite-plugin-pwa |
| 2026-11-02 | v2.5 | 架构符合性审计：恢复 v2.4 擅自删除的 PWA 要求与 Harness "自带 Web UI ❌" 原约束（代码违背处列 `docs/26` 待决策）；给 Scheduler 双进程变更加"待追认"标记；新增 8.11 测试分层与架构约束测试说明 |
| 2026-10-28 | v2.3 | **19.7 重写为接入方案**：V1 不接（顺序问题，非不需要），V2 走侧车。新增三条不能破的前提、记忆三分法（业务事实严禁存入 Harness）、能力接入清单（接 4 项 / 不接 5 项）、架构影响清单、6 步落地流程 |
| 2026-10-28 | v2.2 | 新增 19.7 **为什么不用 DeepSeek Harness**：它是通用 agent 运行时，我们的模型不做决策；列出三个代价、现有 5% 迷你 harness、V2 若要做对话式助理应做成侧车而非地基 |
| 2026-11-02 | v2.4 | 同步交付后架构：① 第 6 节部署拓扑改为 API + Scheduler 双进程 + 可选 Harness 侧车；② 7.6/19.3 校正 V1 为 13 张表、pgvector V1 未启用；③ 7.6.1/8.1 补 Vitest / Playwright / pytest-cov 与 `gen:types` 离线生成；④ 3 处权限描述从"待实现"改为 `require_owner` 已落地；⑤ 17 节补 SECRET_KEY 强校验、启动查 `pg_roles`、助理 token 只进 sessionStorage；⑥ 19.7.6 修正"自带 Web UI 不用"为 iframe 嵌入；⑦ 20 节文档地图与 22 节变更纪律更新 |
| 2026-10-28 | v2.1 | W3–W10 交付后同步：7.6 补 `python-dateutil`；19.6 新增 19.6.7「W3–W10 加回来的封装」；15.2 改写为 `set_config` + `after_begin` 事件；11.3 从「职责边界」升级为**目录责任表**（15 行 × 7 列），新增 11.3.1 请求响应模型放哪的决策、11.4 六个关键位置与请求流转图 |
| 2026-10-28 | v2.0 | 补齐四块：① 为什么不选 Django/Flask（逐项对比）；② Python 语言规范 10 节（类型/命名/异常/异步/禁止清单）；③ FastAPI 最佳实践 5 组 + **框架最大化利用原则 22 行对照表**；④ 数据库连接方式与权限三入口（含 `SET LOCAL` vs `SET` 的坑）。同时修正 v1.0 中一处误植文本 |
| 2026-10-28 | v1.0 | 首版：业务边界 + 工程规则 |

> **历史欠账**：v2.2 / v2.3 的增量当时没有单独写入本表（只更新了 `docs/17`–`docs/22`），
> 2026-11-06 评审整改时已按倒序补回表格。需要追溯细节时仍以那几份记录为准，
> 不要再从本文猜。（此 blockquote 移到表格外，避免打断表格渲染。）
