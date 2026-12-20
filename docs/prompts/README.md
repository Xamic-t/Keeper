# prompts 索引（v3.8 · `docs/50` D3）

> 用户原话：「综述 / 抽取的 prompt 要好好记录，后面自己要改」。
> 这份索引是**唯一入口**：想知道某个 prompt 干什么、当前哪个版本、改它要注意什么，先看这里。
> 文件本体在 `backend/prompts/`，**改 prompt 必须新建 `vN` 文件 + 升对应 service 的 `PROMPT_VERSION`**，
> 不许原地改（铁律，见 `AGENTS.md`）。

## 当前生效版本

| prompt | 文件 | 版本常量在哪 | 用途 |
|---|---|---|---|
| 抽取 | `v7_extract.md` | `services/extract.py::PROMPT_VERSION` | 截图 / 一句话 → 脱水抽取 + 多图同批上下文串联 + 报价与个人偏好分离 + 短词 `tag_hint` + 禁止企业产出 `attitude`（`v6_extract.md` / `v5_extract.md` 保留回滚） |
| 助理（内置 / 降级） | `v3_assistant.md` | `services/conversation.py::PROMPT_VERSION` | 内置对话一轮：回话 + 4 种写动作 + 注入过四道闸门的自有推品依据（`v2_assistant.md` 保留回滚） |
| 助理（Harness 任务头） | `v2_harness_task.md` | `services/assistant_stream.py::PROMPT_VERSION` | 文字回答的主路径：交给侧车前的任务说明（`v2` 新增自然人话表达纪律禁吐英文枚举与工程师黑话，保留 `v1_harness_task.md` 回滚；含推品与关系温度核查 SOP） |
| 提醒 | `v3_reminder.md` | `services/reminder.py::PROMPT_VERSION` | 双轨建议文案 + 核心圈高匹配自有产品软建议切入点（区块 A 偏好/推品 vs 区块 B 行为/禁忌；`v2_reminder.md` 保留回滚，Batch M4） |
| 综述 | `v2_summary.md` | `services/profile.py::PROMPT_VERSION` | 人物综述重写（纳入人工标签、启用自定义字段、累计往来与近期事件；`v1_summary.md` 保留回滚） |
| 偏好推断 | `v2_infer_preference.md` | `services/preference_inference.py::PROMPT_VERSION` | 「以人找货」自有产品优先 + 公共礼赠回落软建议精排（仅落 `inferred_preferences`；`v1_infer_preference.md` 保留回滚，Batch M4） |
| 产品补全 | `v1_product_enrich.md` | `services/product_import.py::PROMPT_VERSION` | Excel 批量导入时为待确认商品补全 `scene_tags` / `target_audience` / `avoid_taboos`（失败降级不阻断导入，Batch M3） |
| 对话商品清单抽取 | `v1_product_text_parse.md` | `services/product_import.py::TEXT_PARSE_PROMPT_VERSION` | 对话内发送商品清单文本时抽取标准化商品行（只落 `pending` 待审核；模型不可用自动降级正则行解析） |

> 历史已取代版本（`v1–v4_extract.md`、`v1_assistant.md`）已于 2026-12-10（R-02）统一 `git mv` 归档至 `backend/prompts/archive/`，保留作回滚与答辩对比素材；`backend/prompts/` 根目录只保留当前生效的 4 份。

## 逐个说明

### 抽取 `v5_extract.md`

- **输入**：`{candidates}`（最近活跃的 20 个人：id / 昵称 / 别名）+ 一张截图或一段文字
- **输出**：一个 JSON 对象 —— `is_chat` / `person_id` / `detected_name` / `detected_name_confidence` /
  `detected_role` / `segments[]` / `facts[]` / `events[]` / `ledgers[]`
- **版本史**：
  - v1 → v2：`said_at` 写清取值规则（v1 只写字段没写规则，模型一律给 null —— `docs/17` 的教训）
  - v2 → v3：`detected_name`（未命中就建 pending 人，D-11）+ `layer`（三层数据，D-28）
  - v3 → v4：把价格、身体、称呼、情绪四类难判的事实写成判定表（A-1 复测 75.9% → 96.6%）
  - v4 → v5：`detected_role`（哥姐 / 客户，默认客户），只在**新建 pending 人**时使用
  - v5 → v6（Batch M2）：二级语义脱水——混合对话剥离纯日常买卖水话，仅抽跨天记忆价值的偏好、禁忌、生活事件、大单意向与关键日期；金额往来按「欠款账期 / 赠礼 / 大额（默认 ≥200 元）」分层，跳过零散小额碎账；`v5_extract.md` 原封不动保留回滚
  - v6 → **v7**（v1.2）：① 支持 `{prior_context}` 多图同批上下文串联；② 将报价/单价记录归类到 `situation`/`structure`，禁止混入 `preference` 污染选礼聚类；③ 为 `structure`/`preference` 增加可选短词 `tag_hint`（≤8 字）；④ 强约束企业档案（`subject_type='company'`）不产出 `attitude` 层事实；`v6_extract.md` 原封不动保留回滚
- **改动注意**：
  - 「没有 evidence 就丢」是红线，字段表里每一条都要写清取值规则，否则模型给 null 且不报错
  - 改了字段名要同步 `services/extract.py::parse_result`，非法值必须落 None 而不是崩
  - 改完必须**重启后端**（uvicorn 不带 `--reload` 时改 prompt 不生效，2026-12-09 踩过）

### 助理 `v2_assistant.md`

- **输入**：`{snapshot}`（人名 / 别名 / 未来 7 天的日子 / 今天的待办）+ 最近 8 轮历史 + 本轮
- **输出**：JSON `{reply, actions[]}`；`reply` 直接给用户看（前端按 Markdown 渲染）
- **版本史**：v1 → **v2** 新增「方案类回答规范」（结论 → 2–3 方案 + 好处/代价 → 为什么推荐 → 下一步）
- **改动注意**：
  - **只改这个文件不够**：文字回答的主路径是 Harness，需同步核对 `prompts/v1_harness_task.md`（`services/assistant_stream.py::PROMPT_VERSION`），否则用户仍然只看到旧口径（2026-12-09 实测）
  - 动作白名单与「一轮最多 3 个」由代码兜底，prompt 只负责让模型别乱提

### 提醒 `v3_reminder.md` / 综述 `v1_summary.md` / 偏好推断 `v2_infer_preference.md`

- 提醒：`v1_reminder.md` 与 `v2_reminder.md` 原封不动保留作回滚；`v3_reminder.md`（`reminder.PROMPT_VERSION = "v3"`，Batch M4）在区块 A 新增 `{track_a_products}`（核心圈高匹配在售自有产品软建议，附依据），受区块 B 行为习惯与全量禁忌硬约束，禁止硬广推销词。`reasons` 为空一律降级只报日期。
- 综述：`{nickname, stage, facts[]}` → ≤150 字的人物综述
- 偏好推断：`v1_infer_preference.md` 保留作回滚；`v2_infer_preference.md`（`preference_inference.PROMPT_VERSION = "v2"`，Batch M4）优先接收自有在售/限定产品候选（`product_candidates`），无自有品或全部被拦截时回落 `catalog_candidates`，严格要求 `evidence_fact_ids` 真实有效且落独立软建议表 `inferred_preferences`（严禁写 `facts`/`vector_chunks`）。
- **改动注意**：综述失败要保留旧文案（`profile.rewrite_summary` 已处理），不要改成"失败就清空"

## 新增一个 prompt 的动作

1. `backend/prompts/vN_xxx.md`（新建，不改旧文件）
2. 对应 service 的 `PROMPT_VERSION` 升版本
3. 本文件补一行（用途 / 输入 / 输出 / 改动注意）
4. 跑 `uv run pytest -q` + **真机验一次**（prompt 的错只有真调模型才看得见）
