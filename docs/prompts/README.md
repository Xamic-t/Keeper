# prompts 索引（v3.8 · `docs/50` D3）

> 用户原话：「综述 / 抽取的 prompt 要好好记录，后面自己要改」。
> 这份索引是**唯一入口**：想知道某个 prompt 干什么、当前哪个版本、改它要注意什么，先看这里。
> 文件本体在 `backend/prompts/`，**改 prompt 必须新建 `vN` 文件 + 升对应 service 的 `PROMPT_VERSION`**，
> 不许原地改（铁律，见 `AGENTS.md`）。

## 当前生效版本

| prompt | 文件 | 版本常量在哪 | 用途 |
|---|---|---|---|
| 抽取 | `v5_extract.md` | `services/extract.py::PROMPT_VERSION` | 截图 / 一句话 → 事实、事件、往来、对话片段 + 归属（`detected_name`）+ 新人角色（`detected_role`） |
| 助理（内置 / 降级） | `v2_assistant.md` | `services/conversation.py::PROMPT_VERSION` | 内置对话一轮：回话 + 4 种写动作。**Harness 走通时不使用** |
| 助理（Harness 任务头） | 代码常量 `_TASK_HEAD` | `services/assistant_stream.py` | 文字回答的主路径：交给侧车前的任务说明（含方案类回答规范） |
| 提醒 | `v2_reminder.md` | `services/reminder.py::PROMPT_VERSION` | 每条提醒的双轨建议文案与依据（区块 A 偏好/话题 vs 区块 B 行为/禁忌） |
| 综述 | `v1_summary.md` | `services/profile.py::PROMPT_VERSION` | 人物综述重写 |
| 偏好推断 | `v1_infer_preference.md` | `services/preference_inference.py::PROMPT_VERSION` | 偏好分簇质心 + 知识库 RAG 软建议精排（仅落 `inferred_preferences`） |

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
  - v4 → **v5**：`detected_role`（哥姐 / 客户，默认客户），只在**新建 pending 人**时使用
- **改动注意**：
  - 「没有 evidence 就丢」是红线，字段表里每一条都要写清取值规则，否则模型给 null 且不报错
  - 改了字段名要同步 `services/extract.py::parse_result`，非法值必须落 None 而不是崩
  - 改完必须**重启后端**（uvicorn 不带 `--reload` 时改 prompt 不生效，2026-12-09 踩过）

### 助理 `v2_assistant.md`

- **输入**：`{snapshot}`（人名 / 别名 / 未来 7 天的日子 / 今天的待办）+ 最近 8 轮历史 + 本轮
- **输出**：JSON `{reply, actions[]}`；`reply` 直接给用户看（前端按 Markdown 渲染）
- **版本史**：v1 → **v2** 新增「方案类回答规范」（结论 → 2–3 方案 + 好处/代价 → 为什么推荐 → 下一步）
- **改动注意**：
  - **只改这个文件不够**：文字回答的主路径是 Harness，`services/assistant_stream.py::_TASK_HEAD`
    必须同步同一套口径，否则用户仍然只看到一句结论（2026-12-09 实测）
  - 动作白名单与「一轮最多 3 个」由代码兜底，prompt 只负责让模型别乱提

### 提醒 `v2_reminder.md` / 综述 `v1_summary.md` / 偏好推断 `v1_infer_preference.md`

- 提醒：`v1_reminder.md` 保留作回滚；`v2_reminder.md`（`reminder.PROMPT_VERSION = "v2"`）按双轨分区传入 `{track_a_preferences}`（偏好 + 近 60 天非忙事场景 + 已确认人设标签）与 `{track_b_constraints}`（作息/行为习惯 + 全量禁忌雷区 + 忙事时机约束），严格隔离消费偏好与作息习惯/硬禁忌。`reasons` 为空一律降级只报日期。
- 综述：`{nickname, stage, facts[]}` → ≤150 字的人物综述
- 偏好推断：`v1_infer_preference.md` 接收单簇已确认偏好（附真实 `fact.id`）、`catalog_chunks` Top-5 知识卡、`raw_input` 语境片段、行为习惯、全量禁忌与已忽略词，输出带 `evidence_fact_ids` 的 JSON 软建议（缺依据或跨簇引用一律后置丢弃）。
- **改动注意**：综述失败要保留旧文案（`profile.rewrite_summary` 已处理），不要改成"失败就清空"

## 新增一个 prompt 的动作

1. `backend/prompts/vN_xxx.md`（新建，不改旧文件）
2. 对应 service 的 `PROMPT_VERSION` 升版本
3. 本文件补一行（用途 / 输入 / 输出 / 改动注意）
4. 跑 `uv run pytest -q` + **真机验一次**（prompt 的错只有真调模型才看得见）
