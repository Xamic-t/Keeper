# Harness（Keeper 的助理编排层）

> **2026-11-06 起形态变了**（V2 代码评审 H1）：这里**不再是独立服务**。
> 没有容器、没有 Web UI、没有 3080 端口、没有静态 token 要粘。
> 主服务 `backend/app/services/harness.py` 按登录用户孵化
> `dsh --profile sdk-minimal` **常驻 stdio 子进程**（冷启 ~0.23s、常驻 ~96MB，服务启动与登录自动预热），本目录只提供 dsh 依赖、工具插件与覆盖层配置。
>
> 设计与红线：`docs/ARCHITECTURE.md` §6 / 19.7.12 · 评审：`docs/archive/40-V2代码评审报告.md`

---

## 它做什么

`dsh`（DeepSeek 开源的 Agent 运行时）负责编排：模型自己决定调哪个工具，
工具就是 `keeper-tools/index.js` 里注册的 10 个函数 —— 它们 `fetch` 主服务的
`/api/assistant/*`，拿回真实数据再组织成回答；4 个写工具走
`POST /api/assistant/actions` 的白名单。

```
你问：王姐喜欢什么？
  → 模型：调 keeper_find_person{keyword:"王姐"}   → 拿到 person_id
  → 模型：调 keeper_facts{person_id}              → 拿到已确认的事实
  → 模型：用事实组织回答
```

**模型不记业务事实。** 每次回答都真的去查 Postgres。用户在档案页把「喜欢普洱」
改成「喜欢白茶」，助理下一次就答白茶 —— 这是 19.7.4 的硬要求。

## 三条红线（别在这儿破）

| # | 红线 | 破了会怎样 |
|---|---|---|
| 1 | 只能通过 `/api/assistant/*` 访问数据，且带**用户级签名令牌** | 直连库 / 静态 token 冒充 owner → 绕过 RLS，多用户隔离失效 |
| 2 | 不许把事实存进 assistant 的 memory | 两处存同一件事，必然打架 |
| 3 | 主服务不许依赖侧车 | 地基变单点；侧车挂了要能降级到内置对话 |

## 怎么跑

**不用手动起 Harness。** 只需要装一次依赖：

```bash
cd harness
./run.sh            # 只装 dsh + 自检，不会起服务、不会开端口
../dev.sh           # 起主服务；登录后主服务自动预热该用户的 Harness 进程
```

`run.sh` 旧版会起 `npx dsh web` 开 3080 Web UI、并从 `.env` 读静态
`KEEPER_ASSISTANT_TOKEN` —— 那条路径已在 2026-11-06 删除（`docs/40` H1）。
现在环境变量由主服务在孵化子进程时注入：`KEEPER_API`、
`KEEPER_ASSISTANT_TOKEN`（`v1.<uid>.<exp>.<sig>`，2 小时有效）、
`DEEPSEEK_API_KEY`。**不要**再往 `harness/.env` 里写 token。

## 工具清单（15 个）

| 类型 | 工具 | 打到哪个接口 |
|---|---|---|
| 读 | `keeper_today` / `keeper_find_person` / `keeper_person_brief`（复合简报，1 跳替代 4-5 跳）/ `keeper_person` / `keeper_facts` / `keeper_ledger` / `keeper_search` / `keeper_products` / `keeper_recommendations` / `keeper_temperature` / `keeper_general_knowledge` | `GET /api/assistant/*` |
| 写 | `keeper_create_todo` / `keeper_create_event` / `keeper_add_fact` / `keeper_create_ledger` | `POST /api/assistant/actions` |

> **v1.1.4 增量流与优雅停止**：`keeper-tools/index.js` 在进程内订阅 `agent/assistant-stream`，将可见 `text-delta` 以 `session.delta` JSON-RPC 通知逐 token 推给主服务 SSE（过滤 `reasoning-delta`）；并监听 `SIGUSR2` 原地调用 `agent.cancel({ kind: 'user' })`，在不杀死常驻 `dsh` 进程的前提下立即停止本轮生成。

写动作受白名单、人名识别、一轮 ≤3（`services/turn_budget.py`）、10 分钟幂等窗口约束。
`cordis.patch.yml` 按插件 id 关掉 bash / fs / web / subagent 等本机工具 ——
助理是「记事簿的嘴」，不是「电脑的手」。

## 出问题先看这里

| 现象 | 大概原因 |
|---|---|
| 前端一直显示「Harness 未启用」 | `harness.available()` 为假：`HARNESS_ENABLED=false`，或 `harness/node_modules/.bin/dsh` / `cordis.patch.yml` 不在。先跑 `./run.sh` |
| 一直显示「Harness 启动中」或冷启动慢 | 2026-12-20（ADR-015）已切至 `sdk-minimal` 裁剪 + 静态模型清单 + `NODE_COMPILE_CACHE`，冷启 ~0.23s、启动即预热；若仍慢请查 `dsh --profile sdk-minimal --patch ./cordis.patch.yml --dump-config` 是否有报错 |
| 工具调用返回 401 | 进程里的用户级令牌过期（2 小时）。主服务每 90 分钟重启进程换令牌；手动重启主服务即可 |
| 工具调用返回空数据 / 看到别人的数据 | RLS 没注入：查 `X-Assistant-Token` 是不是主服务签发的，别用旧静态 token |
| 一轮里第 4 个写动作被拒 | `turn_budget` 生效，符合预期（一轮 ≤3） |
| 模型答得像是编的 | 看 `agent_runs.tool_calls` 有没有真的调工具；没调就是工具描述不够清楚 |

## 目录

```
harness/
├── keeper-tools/index.js   # 插件本体：10 个工具（6 读 + 4 写）
├── cordis.patch.yml        # 覆盖层：挂插件 + 关掉本机工具
├── run.sh                  # 装 dsh 依赖 + 自检（不起服务）
└── package.json            # dsh 版本钉死
```

## 升级注意

dsh 是 **developer preview**，官方明说会有破坏性变更。升级时：

1. 改 `package.json` 里的版本，`npm install`
2. 跑后端全量单测 + E2E（真浏览器那条助理用例）
3. 坏了就回退版本 —— 主服务会自动降级到内置对话，投喂/提醒/待办不受影响
