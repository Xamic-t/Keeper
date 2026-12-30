# AGENTS.md

「向上管理（暂定英文名 Akra，原 Keeper）」是面向**职场向上管理（老板 / 领导 / 核心决策人）与高价值社交（大客户 / 贵人 / 资源方）**的个人关系维护 AI Agent 系统：用户只提供原始材料（语音、聊天截图、一句话、系统分享），系统完成多模态抽取、语义去重、冲突消解、双层画像、关系状态判断与主动提醒——**人只做两件事：投喂和查看**。技术栈：Python 3.13 + FastAPI + SQLModel + PostgreSQL 17（RLS + pgvector）+ APScheduler；前端 Vue 3 + TypeScript + Vite + Tailwind + 自建组件 + reka-ui + PWA + Capacitor 双端原生壳；模型 DeepSeek `deepseek-flash`（主）→ 通义 `qwen-vl-max`（备），助理编排走 `dsh --profile sdk-minimal` 常驻子进程。**唯一验收标准：10 秒极简录入，见面前 30 秒速览档案，打开手机三分钟内知道今天该联系谁、说什么。**

动手前的阅读顺序，不要跳：`docs/CONSTITUTION.md` → `docs/ARCHITECTURE.md` §11 / §16 / §19.6 → 对应分册（`docs/技术架构/数据库设计.md` / `docs/技术架构/后端接口设计.md` / `docs/技术架构/接口响应规范.md`）→ 对应 `specs/NN-xxx.md`。**不要通读 ARCHITECTURE**（1790+ 行）：先看章节标题，再按章节号查。它当前是 v4.0，引用章节号前先核对。

## 文档优先级

```
CONSTITUTION > ARCHITECTURE > docs/技术架构/数据库设计.md > docs/技术架构/后端接口设计.md > docs/技术架构/接口响应规范.md > docs/技术架构/技术栈与产品形态.md > docs/产品设计/产品基线.md > docs/产品设计/立项说明.md
```

> 文档总入口为 `docs/README.md`，采用企业分层中文目录（`产品设计/`、`技术架构/`、`工程治理/`、`运维与交接/`），新增文档不加数字序号前缀。

下层与上层冲突时以下层为准，然后**回头把上层改对**——不许改文档迁就代码。`docs/archive/HANDOFF.md` / `docs/archive/HANDOFF2.md` / `docs/archive/` 内历史文档是**已归档历史文档**，不要按它们的排期和状态开发；其中的六条铁律、9 步、已知的坑、验收命令仍然有效。

## 仓库布局

```
docs/               总入口 README、宪法 CONSTITUTION、架构总纲 ARCHITECTURE + 4 大中文目录（产品设计/技术架构/工程治理/运维与交接）+ prompts/ + design/ + archive/
specs/              函数级 spec：README 总纲 + 01-auth … 14-pc-sync 共 14 个板块
backend/app/models/     表定义（SQLModel），26 张表 = 24 业务表 + users + catalog_chunks
desktop-sync/       Win + Mac 独立桌面只读同步小助手（Python 托盘 + 本地 3 屏配置页）
backend/app/api/        路由层，一个业务模块一个文件
backend/app/services/   业务逻辑，可脱离 HTTP 单测
backend/app/jobs/       定时任务入口，内部只调 service
backend/app/core/       errors.py / logging.py / response.py / security.py
backend/app/deps.py     get_session / get_current_user / require_csrf / require_owner
backend/prompts/        带版本号的 prompt（v1_*.md、v2_extract.md）
backend/alembic/        迁移脚本，每个版本一个文件
backend/tests/          services/ 单测 + api/ 接口测试 + test_architecture / test_rls_metadata
backend/scripts/        check_api_docs / seed_e2e / reindex / check_model / test_extraction
frontend/           Vue 3 SPA（pnpm），src/ 下 views / components / api / stores
e2e/                Playwright 真浏览器验收：run.mjs + cases/（10 个用例）
harness/            dsh 工具插件与覆盖层（keeper-tools/、cordis.patch.yml）
data/uploads/       截图原图，按 user_id 分目录，不进 git
db/                 init-keeper-app.sh（容器内建 keeper_app 角色）
scripts/            preflight_deploy.sh（上线前只读预检）
docker-compose.yml  4 个 service：db / app / scheduler / web
Caddyfile           同域托管前端 + 反代 /api
dev.sh start.sh     本地开发（前台 / 后台常驻）
deploy.sh backup.sh 生产部署 / pg_dump 备份
```

## 硬规则

每条都能判断「我违反了没有」，出处是权威章节。

- `api/` 只接参数调 service；**路由函数超过 30 行就是放错了**。（§11.2）
- `services/` 不 import fastapi；出现 `from fastapi import Request` 就是违规（`HTTPException` 例外，`JSONResponse` 也不许）。这是最重要的一条，它保证核心逻辑能脱离 HTTP 单测。（§11.2 / §11.3）
- `models/` 只定义表，出现 `select()` 就是错的。（§11.2）
- 多用户隔离由 PostgreSQL RLS 强制，**查询一律不写 `where user_id`**；唯一例外是 `users` 表（登录前还不知道 user_id）。（§15.5）
- 应用连库必须用普通角色 `keeper_app`，**不能用库 owner 或 `postgres`**——会静默绕过 RLS 且不报错。（§15.2 / 宪法纪律 4）
- RLS **登记实现只有一处**：`db.scoped_session(user_id)`；`db.py` 的 `after_begin` 事件下发 `set_config('app.user_id', %s, true)`。**调用点可以有多处**，但不许再手写 `session.info["rls_user_id"] = ...`（`tests/test_architecture.py` 会断言）。少登记会直接查不出数据。（§15.2 / D-22）
- 业务错误用 `AppError(code, message, status_code)`，不裸抛 `HTTPException`；错误码集中在 `core/errors.py` 的 `ErrorCode`，业务代码里不写错误码字符串。（§13.2）
- 新增错误码三步：`core/errors.py` 加常量 → `docs/07` 4.3 加一行 → 前端按 `code` 写分支。不允许在业务代码里临时写 `code="XXX_ERROR"`。（§13.3）
- 响应格式：成功 `{data, meta}`，失败 `{error:{code,message,detail}}`；`code` 大写下划线且稳定，前端看 `code` 不看 `message`；500 不返回堆栈；越权返回 404 而不是 403。（§12）
- 框架优先：状态码用标准码不自造；校验用 Pydantic `Field`/`Query`/`Path`；异常用 `@app.exception_handler` 全局注册，不在路由里 `try/except`；路由分组用 `APIRouter`；日志用 `logging` + `%s` 惰性格式化，不用 `print()`；依赖注入用 `Depends`。（宪法第三节 / §10）
- 加任何封装前答三问：框架有现成机制吗（有就必须用）？这个封装解决什么问题（说不清就不写）？当前有调用者吗（只有「以后可能用」就不写）？三条全过才允许写。（§19.6.1）
- 先改文档再改代码：改表结构先改 `docs/06`、改接口行为先改 `docs/07`、改响应格式先改 `docs/10`、改技术选型/目录/依赖/部署拓扑先改 `ARCHITECTURE`。（宪法纪律 2 / §22）
- **版本号纪律（`vX.Y.Z`，2026-12-20 用户拍板铁律）**：每次更新发版前，**必须先判断本次属于大版本/新功能还是小版本/修复**：
  - **第 1 位 `X`（总版本，当前 `1`）**：**未经用户明确批准，绝对不许改动！**
  - **第 2 位 `Y`（大版本 / 新功能，当前 `0`）**：只有**新增完整新功能或大版本升级**时才递增第 2 位（同时第 3 位归 `0`，如未来数据中台/评测中台落地时升 `v1.1.0`）；
  - **第 3 位 `Z`（小版本 / 小 Bug 修复，当前 `7`）**：**小 Bug 修复、性能优化、体验微调、文档/运维加固**一律只递增最后一位（如 `v1.0.7 → v1.0.8`）；
  - 每次升版须同步 `backend/app/config.py`、`backend/pyproject.toml`（含 `uv.lock`）、`frontend/package.json`、`desktop-sync/pyproject.toml`（含 `uv.lock`）、`harness/package.json`、`README.md` 与 `CHANGELOG.md`。
- 隐私红线：日志里只能出现 `person_id`，不出现人名、聊天原文、OCR 全文、cookie、密码哈希、`nickname` 与具体事实的组合。（§14.3）
- 改 prompt 必须新建 `vN` 文件并升对应 service 的 `PROMPT_VERSION`，不原地改；prompt 里的字段必须写清取值规则，否则模型一律给 null 且不报错。（`docs/17` 的 `said_at` 事故）
- 表结构变更走 alembic 迁移，不手工 `ALTER TABLE`、不手工建表。（§16.4）

## 红线：AI 与数据

这是这个项目的核心，违反任何一条都是在毁产品：

- AI 判不出归属就丢，**不许猜**。
- 抽错比不抽更糟：没有 `evidence` 就丢，没有 `reasons` 就降级，模型 Key 没配宁可 `failed` 也不编内容。
- AI 的建议必须带依据；**2026-12-30 拍板彻底取消独立待确认队列**——所有抽取经证据校验（无 `evidence` 丢弃、归属不明不猜）+ 语义去重 + 记忆 2.0 冲突消解（`superseded_by`）后全量直写 `confirmed`，并在对话内以弹性展开摘要卡呈现（禁忌 / 生日 / 金额印章红高亮，支持单条与整批 1 秒撤销 / 编辑）。
- 危险操作以主机/引擎的实际回答为准，不用本地推断代替；失败要有稳定错误码，不静默吞掉。

## 函数先有 spec

`specs/` 里没有的函数不许写。需要新函数时顺序是：先在对应 `specs/NN-xxx.md` 的「函数清单」表（列名：函数 / 一句话 / 被谁调用）加一行 → 再写六问 → 再写代码。

六问的准确字段名是 **WHAT / WHO / INPUT / OUTPUT / HAPPY / EDGE**。**WHO 答不出来，说明这个函数不该存在。**

`specs/README.md` 另给了三条跨板块约定：分层、错误用 `AppError`、所有业务函数都在 `get_session` 里跑且不写 `where user_id`。

## 写一个模块的标准动作

照 `docs/archive/14-开工手册.md` 的 9 步（已自包含在下方）：

1. `backend/app/models/xxx.py` 写表定义，照 `docs/06` 字段表，一个字段都不能少
2. alembic 迁移，不手工建表
3. `backend/app/services/xxx.py` 写业务逻辑，不 import fastapi
4. `backend/tests/services/test_xxx.py` 写单测，能脱离 HTTP 跑
5. `backend/app/api/xxx.py` 写路由 + 请求/响应模型，每个函数 ≤30 行
6. `backend/app/api/router.py` 挂一行 `include_router`
7. curl 验证：状态码、响应格式、日志
8. 换第二个账号交叉验证 RLS：跨用户拿不到数据
9. commit（push 记得带代理）

**第 7、8 步不许跳**，它们是唯一能证明「对」的环节。`docs/14` 另外强调第 4 步同样容易跳过。

## 命令

起环境：`docker compose up -d db`；`./dev.sh`（选项只有 `--db` 只起库、`--no-scheduler` 不起调度器；默认后端 8000 / 前端 5173 / DB 5432）。后台常驻版是 `./start.sh`，子命令 `stop` / `restart` / `status` / `logs [backend|frontend|scheduler]`。

```bash
# 后端
cd backend && uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
uv run pytest -q
uv run ruff check .
uv run alembic current
uv run python scripts/check_api_docs.py     # docs/07 端点表 vs 实际路由，有漂移退出 1

# 前端
cd frontend && pnpm install
pnpm dev
npm run test && npm run build

# e2e（seed 脚本在 backend/scripts/，不在 e2e/）
cd backend && uv run python scripts/seed_e2e.py
cd ../e2e && E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs
cd ../backend && uv run python scripts/seed_e2e.py --purge   # 必须清场

# 推送（不带代理会 502）
git -c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897 push origin main
```

部署与备份：`./scripts/preflight_deploy.sh`（只读预检，不打印密钥，失败退出 1）→ `./deploy.sh`（`--build` 强制重建；必须同时起 `app` + `scheduler` + `web`，只起 API 视为部署不完整）→ `./backup.sh [输出目录]`（产物 `backup/keeper-<时间戳>.sql`，默认删 30 天前）。

历史基线里的数字（502 passed、0010 head、70/70、46 passed、10/10）只作追溯，**以当前实跑为准**；汇报时写实际执行的命令和结果。

## 已知的坑

- 装了新前端依赖后必须重启 vite，否则 dev server 返回 504 `Outdated Optimize Dep`、白屏，刷新没用（Ctrl+C 重开，或 `npx vite --force`）。
- pytest 的 `tmp_path` 在这台机器会撞 `FileExistsError`（沙箱 shim）→ 用 `tempfile.mkdtemp()`。
- 沙箱读不了 `~/Downloads`（macOS 保护）。
- `roles` 默认值 `customer`（已知值 `customer` / `ge_jie` / `dealer` / `supplier` / `decision_maker` / `end_user`，v3.8 起允许中文自定义，前端一律显示中文，见 `ARCHITECTURE` §23.11）。
- 列表页操作后不要 `await load()`，本地更新视图，否则排序一抖屏幕就跳。
- 提醒幂等靠唯一约束，不靠应用层判断。
- e2e 与 pytest 共用同一个本地库，跑完不清场会让 `daily` 幂等红 2 条。

## 验证与交付标准

- [ ] 只改了任务范围内的文件，没夹带无关重构 / 格式化 / 依赖升级
- [ ] 动了表结构 → `docs/技术架构/数据库设计.md` 改了吗？动了接口 → `docs/技术架构/后端接口设计.md` / `docs/技术架构/接口响应规范.md` 改了吗？
- [ ] `uv run pytest -q` 与 `uv run ruff check .` 全绿
- [ ] curl 验过状态码、响应格式、日志
- [ ] **换第二个账号验过 RLS**（跨用户拿不到数据）
- [ ] 改了前端 → `npm run build` 通过；改了主流程 → e2e 跑过并已清场
- [ ] 没读 `.env`、没打印任何密钥
- [ ] 跑不了的项目写「未运行」+ 原因，不拿桌面结果替代真机
- [ ] 汇报里写清：改了什么、为什么、实际执行了哪些命令、结果如何、哪些没验证

## 绝对不要做

| 不要做 | 为什么 |
|---|---|
| 手工 `ALTER TABLE` / 手工建表 | 第二天没人知道线上结构 |
| 在 `api/` 里写业务 `if` | 无法单测，逻辑会散 |
| 查询里写 `where user_id` | RLS 会加，重复且可能出错 |
| 业务代码硬编码错误字符串 | 前端按 `code` 判断不到 |
| 加「以后可能用」的封装 | 零调用代码会腐烂（§19.6） |
| 改了 `docs/` 的设计结论却不说 | 设计与代码会脱节 |
| 跳过第二账号验证 | RLS 问题最难发现 |
| 读 `.env` 等含密钥文件 | 用户明确要求；需要配置状态时让脚本自己读，只打印「已填 / 未填」 |
| 为「让它先跑起来」吞异常、写死配置、跳过测试 | 债务会立刻被下一轮继承 |
| 伪造验证结果 | 没跑过就写没跑过 |
| 未经要求 commit / push / 打 tag / 发布 | 用户没点头 |
| `git add .` / `git add -A` | 只暂存明确路径 |
| force push main | 不可逆 |

## 待拍板与待操作

`docs/工程治理/待决策清单.md` 是**唯一入口**（详见顶部速查表与未决项）。不要在别处复制清单内容。遇到需要人拍板的事，往 `docs/工程治理/待决策清单.md` 追加，**不要自己替用户决定**。

## 界面相关工作

动手前先读 `.impeccable.md`，**不要靠读代码反推设计意图**。最关键的三条：

- 目标用户是需要维护关键人际关系的职场人与个人经营者，覆盖**职场向上管理（老板 / 领导 / 核心决策人）**与**高价值社交（大客户 / 贵人 / 资源方）**，不是团队；90% 手机、单手操作、高频出现在通勤、会后 10 秒录入与见面前 30 秒速览场景。
- 品牌性格：克制、可信、有温度但不亲昵。像一个可靠的私人秘书，不多话但什么都记得。
- 明确不要：CRM 的仪表盘 / 漏斗图 / 商机阶段 / KPI 卡片；社交软件的红点轰炸、点赞、头像墙；AI 玩具感的渐变发光与机器人图标；文艺手账的手写体、贴纸、胶带。

设计方向是「克制的私人档案 × Apple HIG 浅/深双主题」：每个人是一份可 30 秒速览的私人档案，采用 Apple HIG 中性画布（浅 `#F5F5F7` / 深 `#000000`）+ 表面层级（浅 `#FFFFFF` / 深 `#1C1C1E`）；**唯一的高饱和点睛色是印章红**（`#B3322A` / 深 `#FF453A`），只出现在禁忌警示、生日/金额高风险高亮、「到期」「今天」等真正需要注意的地方。

## 编辑本文件

`AGENTS.md` 是真身，`CLAUDE.md` 只是指向它的六个字。规则变化时改这里，每条保持自包含并带出处章节号，细节链接到权威文档，不要把 `ARCHITECTURE` / `docs/06` / `docs/07` 的内容抄进来。ARCHITECTURE 的版本会变（当前 v4.0），引用章节号前先核对。
