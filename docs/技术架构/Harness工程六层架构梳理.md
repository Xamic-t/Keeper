# Keeper Harness Engineering 六层架构梳理（入门精讲 + 优化体检报告）

> 适用版本：**v1.0.7** · 更新日期：2026-12-20  
> 阅读定位：面向**零基础 / 大一新生**也能一口气看懂的工程梳理文档，同时逐层对照 Keeper 真实代码做架构体检，标注**已经做得好的亮点**与**下一阶段值得优化的差距**。

---

## 0. 先用 1 分钟搞懂：到底什么是 Harness Engineering？

把大模型（DeepSeek）想象成一个**智商很高、但今天第一天入职的实习生大脑**：

- **光有大脑不能直接上岗**：他不知道公司数据库密码、看不见你手机里的客户档案、一激动可能乱改数据或瞎编答案。
- **Harness（缰绳 / 装配架）**：就是你给这个实习生配的一整套**工位、工牌、权限门禁、操作手册、专用工具、打卡监控和防闯祸保险丝**。
- **Harness Engineering（编排装配工程）**：不是去重新训练一个大模型，而是把外围这套「让大模型既能干活、又绝不闯祸、还能越用越准」的 6 层基础设施打磨好。

### 一张图看懂 Keeper 的六层流转

```mermaid
flowchart TD
    U["用户发一句话（如：中秋给王姐送什么好？）"] --> L3A["③ 执行编排层·前置意图路由<br/>chat_intent.py（0 大模型开销分流）"]
    L3A -->|"商品表/聊天记录"| ING["投喂抽取管线（直接落 pending）"]
    L3A -->|"查人/推品/写动作"| L1["① 信息边界层<br/>子进程密钥清洗 + 用户级令牌 + Postgres RLS + 禁本机工具"]
    L1 --> L3B["③ 执行编排层·常驻子进程<br/>dsh --profile sdk-minimal（0.23s 冷启 / 0ms 热命中）"]
    L3B <-->|"按需读写"| L2["② 工具系统层<br/>keeper-tools（9 只读 + 4 白名单写动作）"]
    L2 <-->|"唯一业务真相"| L4["④ 记忆状态层<br/>Postgres（三层 facts / 往来 / 产品 / 向量 RAG）"]
    L2 -->|"写前拦截"| L6["⑥ 约束校验与恢复层<br/>一轮≤3写动作 / 人工确认闸门 / M4四道硬拦截 / 失败降级原生"]
    L3B -->|"全链路事件"| L5["⑤ 评估与观测层<br/>agent_runs 审计 + 耗时/业务成败 + 离线回放评测"]
    L3B -->|"SSE 事件流"| FE["前端时间线 + 回答气泡"]
```

---

## 一、信息边界层（Information Boundary Layer）

### 1. 这层是干嘛的？（大一新生大白话）
**管“门禁和保密”**——决定大模型**能看见什么、绝对不能看见什么、绝对不能碰什么**。  
就像银行柜员：他只能看当前来办业务的这位客户的账本，绝对不能看隔壁客户的余额，更不能拿到金库总钥匙。

### 2. Keeper 里具体怎么做的？
Keeper 的信息边界层非常扎实，做了 **5 道隔离墙**：

| 隔离墙 | 具体代码位置 | 干了什么事 |
|---|---|---|
| **① 环境变量脱敏** | `backend/app/services/harness.py::_child_env()` | 启动 `dsh` 子进程前，按黑名单 + 正则把 `SECRET_KEY`、`DB_PASSWORD`、`DATABASE_URL`、`WECOM_WEBHOOK`、备用模型 Key 等全部剔除，只给 `KEEPER_API`、`KEEPER_ASSISTANT_TOKEN`、`DEEPSEEK_API_KEY`。 |
| **② 用户级临时工牌** | `backend/app/services/assistant_token.py` | 每个登录用户启动自己独立的 `dsh` 子进程，只发一张带签名且 2 小时过期的用户令牌（`v1.<uid>.<exp>.<sig>`），绝不共用全局万能 Token。 |
| **③ 数据库行级强制隔离** | `backend/app/db.py::scoped_session()` | 工具调回主服务 `/api/assistant/*` 后，数据库用非 owner 角色 `keeper_app` 执行 `SET LOCAL app.user_id`，由 PostgreSQL **ENABLE + FORCE RLS** 在数据库内核层锁死，哪怕代码漏写 `WHERE` 也绝查不到别人的客户。 |
| **④ 封死宿主机能力** | `harness/cordis.patch.yml` | 改用 `sdk-minimal` + 规范 `disabled: true` 关掉 `persistent-bash`、`tool-fs`、`sandbox`、`pty`、`subprocess` 等 17 个本机插件，助理只能是「记事簿的嘴」，绝不是「服务器的黑客终端」。 |
| **⑤ 空目录沙箱** | `harness.py::_workspace(user_id)` | 给每个子进程指定独立空工作目录 `data/harness/u{user_id}`。 |

### 3. 目前做得好的地方
- 安全边界在同类开源项目里属于**第一梯队**：密钥零泄漏进子进程、强 RLS 隔离、本机工具已彻底关闭（v1.0.7 已修补旧 `- disable:` 失效隐患）。

### 4. 还能怎么优化？（体检结论）
- **[P1] 上下文 Token 预算硬裁剪**：目前 `recent_dialogue()` 按最近对话条数截断，如果某轮回复特别长，总上下文可能悄悄膨胀；建议改成「按字符/Token 上限截断 + 保留最近 N 轮」。
- **[P2] 工具返回体瘦身（字段投影）**：当某位老客有几十条事实或往来时，`keeper_facts` / `keeper_ledger` 原样返回大 JSON 会白烧大量输入 Token；建议对工具返回做紧凑字段投影与条数上限。
- **[P2] 未来多租户规模化时的共享进程演进**：现在「一用户一 Node 进程」隔离最稳，但在 2G 小机上最多只能同时热驻 1 个用户；未来如果同时在线付费用户 > 20 人，需要评估在协议层透传用户令牌以支持进程复用（现阶段个人/小圈子不急改）。

---

## 二、工具系统层（Tool System Layer）

### 1. 这层是干嘛的？（大一新生大白话）
**给大脑配“眼睛和手”，并写清楚每件工具的说明书。**  
大模型本身只会聊天，查不了你库里“王姐对花生过敏”，也建不了待办。你把查库、建待办封装成一个个函数（Tool），写清楚“什么时候该用、要传什么参数、返回什么结果”，模型才能精准调用。

### 2. Keeper 里具体怎么做的？
- **13 个白名单工具**集中在 `harness/keeper-tools/index.js`（只依赖 `tools` 插件）：
  - **9 个只读“眼睛”**：`keeper_today`（今日清单）、`keeper_find_person`（按名找人）、`keeper_person`（读档案）、`keeper_facts`（读已确认事实与禁忌）、`keeper_ledger`（读往来）、`keeper_search`（混合检索资料与产品）、`keeper_products`（查在售产品）、`keeper_recommendations`（查推品建议）、`keeper_temperature`（查五维关系温度）。
  - **4 个受控“手”**：`keeper_create_todo`（建待办）、`keeper_create_event`（建事件）、`keeper_add_fact`（记待确认事实，**只落 pending**）、`keeper_create_ledger`（记往来）。
- **人话翻译层**：`harness.py::_summary()` 把工具返回的冰冷 JSON 翻译成「找到 2 人：王姐、小雨」「关系温度 78 分（升温）」展示在前端时间线。
- **HTTP 成功 ≠ 业务成功**：`harness.py::_business_result()` 专门拆出写工具的 `business_ok` 和 `reason`（比如“没认出张三”HTTP 是 200，但业务失败，前端不会误标绿勾 ✓）。
- **固定核查 SOP**：`backend/prompts/v1_harness_task.md` 写死了“选礼推品 4 步核查”和“关系维护先查温度”的强制调用顺序。

### 3. 目前做得好的地方
- 读写分离清晰、写工具全走统一白名单网关 `POST /api/assistant/actions`、前端时间线可读性极好。

### 4. 还能怎么优化？（体检结论）
- **[P1] 新增「单人全景只读复合工具」降延迟**：现在问“中秋给王姐送什么”，模型往往要**串行**调 `find_person → person → facts → ledger → recommendations` 整整 4–5 跳，每跳多一次大模型往返（白多 3–5 秒等待！）。如果加一个只读聚合工具 `keeper_person_brief(person_id)` 一次返回档案+禁忌+近期往来+温度，推品问答速度能直接快一倍！
- **[P1] 标准化工具错误码与自救提示（Recovery Hint）**：当 `keeper_find_person` 查不到人或重名时，直接返回结构化的 `hint`（如“重名：请把候选列表展示给用户确认”），减少模型瞎猜。
- **[P2] 工具契约自动化校验**：目前 `keeper-tools/index.js` 手写参数定义，与后端 `api/assistant.py` 没有自动一致性测试，以后改后端 query 参数容易漏改 JS。

---

## 三、执行编排层（Execution & Orchestration Layer）

### 1. 这层是干嘛的？（大一新生大白话）
**当“交通指挥 + 流水线车间主任”**——决定一句话进来后走哪条快车道、大模型怎么一轮轮“思考→调工具→再思考”、结果怎么实时传给前端。

### 2. Keeper 里具体怎么做的？
- **第一关：零大模型开销的确定性意图路由（`backend/app/services/chat_intent.py`）**
  - 先用纯 Python 规则毫秒级分流：
    - 贴入商品清单文本 → 直接走商品暂存审核管线，不烧 Harness；
    - 粘贴聊天记录 → 直接走抽取管线进确认队列；
    - 回复「嗯 / 好的 / 收到」等纯应答词（`ack`）→ 明确告诉模型别乱建重复待办。
- **第二关：轻量化常驻执行引擎（`backend/app/services/harness.py` · v1.0.7 优化）**
  - 孵化 `dsh --profile sdk-minimal` 常驻子进程，通过 stdin/stdout 走 JSON-RPC 通信；
  - 静态 `models` 清单（0 外网阻塞）+ Node 22 `NODE_COMPILE_CACHE` 字节码缓存，冷启仅 **~0.23s**；
  - 服务启动（`main.py`）+ 登录/开对话页自动后台预热 + 1 小时保活，热命中 **0ms 等待**。
  - 每个用户一把 `_turn_lock`，保证同一用户不会同时并发打乱同一条会话。
- **第三关：SSE 事件流管线（`backend/app/services/assistant_stream.py`）**
  - 把 `tool_call / tool_result / notice / final / done` 实时转成 SSE 推给前端。

### 3. 目前做得好的地方
- v1.0.7 把冷启动从 26 秒压到 0.23 秒 + 启动常驻，单进程内存从 213 MB 压到 96 MB，已经彻底解决了“首次启动慢”的老大难问题；前置规则路由省钱又稳。

### 4. 还能怎么优化？（体检结论）
- **[P0 · 体感收益最大] 接通真正的“逐字流式输出（Token Streaming）”**：目前 `harness.py` 只监听 `assistant/message` 完整消息，也就是说**即使模型 1 秒就开始吐字，前端也得傻等整段话全生成完（可能 5–10 秒）才一次性蹦出来**！如果解析 `dsh` 的流式增量事件（delta）透传给前端打字机渲染，用户首字等待（TTFT）能直接从 6 秒降到 **1 秒以内**！
- **[P1] 支持用户中途点「停止生成」**：前端目前发出去后无法取消正在跑的 Harness 轮次；接上取消信号可避免用户发错问题干等或浪费 Token。
- **[P1] 单轮最大工具跳数上限（Max Steps）**：给 `turn()` 加上最多允许 N 次工具调用（比如 8 次）的硬上限，防止模型陷入反复查同一个接口的死循环。

---

## 四、记忆状态层（Memory & State Layer）

### 1. 这层是干嘛的？（大一新生大白话）
**管“短期记忆”和“长期档案柜”的分工。**  
- **短期记忆（工作台）**：你们刚才聊的最近几句话；
- **长期记忆（档案柜）**：客户的生日、过敏禁忌、历年送礼记录。  
核心原则：**绝不能让实习生凭脑子背客户资料，必须每次翻档案柜！**

### 2. Keeper 里具体怎么做的？
- **唯一业务真相在 PostgreSQL（宪法红线）**：
  - 三层客观事实 `facts`（`meta` 身份/禁忌 / `behavior` 习惯 / `attitude` 态度，带半衰期衰减 `weight`）；
  - 结构化台账 `events`（生日/节气/重要日子）、`ledgers`（礼尚往来）、`products`（自有商品库）；
  - 独立软建议表 `inferred_preferences`（AI 推测的偏好与推品建议，物理隔离绝不污染客观 `facts`）；
  - 混合检索索引 `vector_chunks`（`BAAI/bge-m3` 向量 + 中文关键词二字切词兜底）。
- **短期会话记忆**：`chat_messages` 表持久化对话历史；每次进 Harness 前，主服务用 `conversation.recent_dialogue()` 把最近几轮拼进任务头。
- **侧车彻底无状态**：不依赖 `dsh` 自己的 memory 存任何客户事实；进程回收时 `_cleanup_session_files()` 按前缀精准清理 `~/.dsh/sessions/{session_id}*`，防止磁盘越积越大。

### 3. 目前做得好的地方
- 「单一事实来源（Single Source of Truth）」做到了极致：用户在档案页把“喜欢普洱”改成“喜欢白茶”，下一秒助理立刻答白茶，绝无记忆打架。

### 4. 还能怎么优化？（体检结论）
- **[P1] 利用 DeepSeek Prompt Cache 优化前缀结构**：现在每轮把 `v1_harness_task.md`（固定）+ `intent_hint`（变化）+ `recent_dialogue`（变化）+ `本轮问题` 拼在一起；把**完全静态的规则与工具说明始终固定在最前面**，能让 DeepSeek 自动命中前缀缓存，响应更快且输入费用可降 50%–80%。
- **[P2] 长会话滚动压缩**：聊超过 20 轮时，用极低成本把早期对话压成 3 行摘要，避免既丢上文又烧 Token。

---

## 五、评估与观测层（Evaluation & Observability Layer）

### 1. 这层是干嘛的？（大一新生大白话）
**给系统装“行车记录仪 + 成绩单”。**  
你之前一针见血说过：**“我把 Prompt 从 v1 改到 v2，怎么证明 v2 比 v1 更好？没有数据就是拍脑袋！”** 这一层就是用客观数字回答三个问题：① 线上跑得稳不稳、花了多少钱？② 哪一步最慢、哪个工具最容易失败？③ 新版 Prompt / Harness 上线前到底提升了多少？

### 2. Keeper 里具体怎么做的？
- **在线黑匣子（`backend/app/services/agent_runs.py::TurnTracker`）**：每一轮对话在 `finally` 里异步写入 `agent_runs` 表，记录 `run_id`、`channel`（`harness` 或降级 `native`）、`model`、`prompt_version`、`tool_calls`（每步工具名、耗时 `ms`、HTTP `ok`、`business_ok`、失败 `reason`）、总耗时 `latency_ms`、最终状态 `status`。
- **用户反馈闭环**：`extraction_logs` 脱敏记录用户对 AI 抽取结果的采纳/驳回/编辑类别差异（严禁存原文与人名）。
- **离线脚本**：`backend/scripts/eval_rag.py`（测 RAG Recall@1/3、MRR、禁忌误推率、Day 10 推品回放）、`backend/scripts/replay_sensing.py`（需求感知离线回放）。
- **Owner 后台看板**：`/admin` 展示 Harness 命中率 vs 原生降级占比、模型通道健康度、估算成本。

### 3. 目前做得好的地方
- 审计写库严格隔离，失败绝不拖垮主对话；每一步工具调用的毫秒耗时与业务成败已落库。

### 4. 还能怎么优化？（体检结论 — **当前最值得补强的一层**）
- **[P0 · 已修一个小 Bug]** 刚才巡检发现 `assistant_stream.py` 原来把 `conversation_service.PROMPT_VERSION` 误记进了 Harness 轮次的 `agent_runs.prompt_version`（顺手已修复为：走 Harness 记 `assistant_stream.PROMPT_VERSION`，降级原生才记 `conversation_service.PROMPT_VERSION`）。
- **[P1] 补齐真实 Token 与成本采集**：`agent_runs` 里的 `input_tokens / output_tokens / cost` 目前还是 `NULL`（尚未从 `dsh` 事件中提取模型真实用量），导致单轮成本只能靠估算。
- **[P1] 建设「数据中台与评测中台」（已出完整方案）**：把离线脚本升级为 Owner 后台可视化的 **Prompt / Harness 版本对比评测台**（固定黄金用例集 → 自动化跑 v1 vs v2 → 对比工具选对率、推品禁忌零误推率、首字延迟 TTFT、单轮成本，让每次迭代都有硬核数据支撑）。详见已归档方案：[数据中台与评测中台架构方案.md](./数据中台与评测中台架构方案.md)。

---

## 六、约束校验与恢复层（Guardrails, Verification & Recovery Layer）

### 1. 这层是干嘛的？（大一新生大白话）
**给系统装“安全带 + 限速器 + 备用发电机”。**  
大模型本质上是概率模型，哪怕 99% 的时候都很聪明，剩下 1% 也可能发疯（一口气建 20 个待办、推荐过敏食物、卡死超时）。这一层保证：**就算 AI 发疯或挂掉，业务数据绝不被破坏，用户界面绝不崩盘。**

### 2. Keeper 里具体怎么做的？
- **写前四道硬护栏**：
  1. **人工确认闸门（P0 宪法红线）**：`keeper_add_fact` 永远只落 `pending` 确认队列，绝不跳过用户盖章直接篡改客户档案。
  2. **单轮写动作限速器（`backend/app/services/turn_budget.py`）**：跨 HTTP 请求计数，一轮最多允许执行 **3 个写动作**；纯应答词（`ack`）直接给 **0 预算**；脱离活跃对话轮次的脚本重放直接拒绝。
  3. **10 分钟幂等防重 + 租户 AI 配额闸门**：防止手抖或模型重试建出重复待办/往来；配额到 80% 软预警、100% 返回 HTTP 429 硬拦截防刷爆账单。
  4. **推品 M4 四道硬拦截**：在售状态、全量与同义禁忌、1.5× 预算上限、近一年送礼防重全部由后端确定性代码兜底，绝不把安全赌在 Prompt 上。
- **故障自动隔离与无缝降级**：
  1. **单轮熔断 + 自动降级**：`harness.py` 一旦抛 `HarnessError`（进程崩/超时/无回复），立刻 kill 掉坏进程防卡死，由 `assistant_stream.py` 自动切到内置原生对话 `_native_events()` 兜底回复，用户只看到一条柔和提示，绝不红屏报错。
  2. **定时换血防内存泄漏**：单进程每 90 分钟强制轮换重启（顺手换新令牌、清 V8 内存），应用退出时 `shutdown_all()` 清理全部子进程防孤儿 Node。
  3. **持久化后台队列容错**：异步抽取走 PostgreSQL `background_jobs`（`FOR UPDATE SKIP LOCKED` + 10 分钟崩溃锁自动回收 + 最多 3 次指数退避重试），服务重启不丢任务。

### 3. 目前做得好的地方
- 遵循了 Agent 工程的黄金准则：**「安全约束写在确定性代码里，而不是祈祷 Prompt 听话」**。降级链路和崩溃恢复设计非常成熟。

### 4. 还能怎么优化？（体检结论）
- **[P1] 重复工具调用死循环熔断**：如果模型连续 3 次用相同参数调用同一个失败工具，应由执行层主动截断并返回明确指令“停止重试，直接向用户说明情况”，避免白等 180 秒超时。
- **[P2] 回答一致性事后核验（Groundedness Check）**：对于推品或金额/日期类回答，未来可在评测中台引入轻量校验，抽检模型最终说出的价格/日期/禁忌是否与当轮工具返回的真实数据一致，抓出隐性幻觉。
- **[P2] 多 Worker 扩容时的状态外移**：当前 `turn_budget` 与 10 分钟幂等缓存存在单进程内存（2核2G 单 worker 完全够用）；未来扩容到多容器/多 worker 时迁入 Postgres/Redis 即可。

---

## 总结：一眼看清 Keeper Harness 体检打分与下一步最值优化 Top 5

| 层级 | 当前成熟度 | 一句话评价 | 最值得做的下一项优化 |
|---|---|---|---|
| **① 信息边界层** | ⭐⭐⭐⭐⭐ | 密钥清洗 + 强制 RLS + 禁本机工具，安全极稳 | 给上下文与工具大 JSON 加 Token 预算裁剪 |
| **② 工具系统层** | ⭐⭐⭐⭐☆ | 13 工具读写分明、人话摘要、业务成败拆清 | 新增 `keeper_person_brief` 复合只读工具，减少串行多跳 |
| **③ 执行编排层** | ⭐⭐⭐⭐☆ | v1.0.7 冷启已压至 **0.23s** + 启动常驻 0ms | **接通真逐字流式输出（TTFT 直降到 <1s，体感最爽）** |
| **④ 记忆状态层** | ⭐⭐⭐⭐⭐ | Postgres 唯一真相、无状态侧车、零记忆打架 | 优化静态前缀顺序吃满 DeepSeek Prompt Cache |
| **⑤ 评估与观测层** | ⭐⭐⭐☆☆ | 已有审计表与离线脚本，但缺版本对比中台 | **落地「评测中台」+ 解析真实 Token 用量（量化 v1→v2 收益）** |
| **⑥ 约束校验与恢复层** | ⭐⭐⭐⭐⭐ | 硬闸门在代码层、失败秒降级原生、重启不丢任务 | 补「重复失败工具调用死循环熔断」 |

> **如果接下来只挑 2 件性价比最高的事干**：  
> 1. **体验最立竿见影**：打通 **③ 执行编排层的“逐字流式 SSE” + ② 工具层的“单人全景复合工具”**（用户发完话 1 秒内开始蹦字，推品问答提速一倍）；  
> 2. **工程与毕设答辩含金量最高**：把 **⑤ 评估与观测层** 按 [数据中台与评测中台架构方案.md](./数据中台与评测中台架构方案.md) 落地，每次改 Prompt/Harness 都能拉出硬核的 A/B 对比报表。
