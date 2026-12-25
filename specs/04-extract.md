# 04 · 抽取板块 Spec

> 对应文件：`services/vision.py`、`services/extract.py`
> 计划：**W5**
> 依赖：`raw_inputs`、`chat_segments`、`facts`、`ledger`、`events`、`extraction_logs`

---

## 1. 这个板块解决什么问题

**一句话**：把一张聊天截图，变成结构化的"这个人的事实 / 事件 / 往来"。

这是整个项目的**技术命门**——抽不准，后面全是垃圾。

三个约束：

**① 宁可少抽，不可错抽。** 低置信度的全进确认队列，而不是直接落库。
**② 必须留出处。** 每条抽取结果带 `evidence`（原文）和 `source_id`（哪张图）。
**③ 必须有主备。** DeepSeek 挂了切通义，都挂了标 failed 等人工。

---

## 2. 三步流程（为什么不是一步）

```
截图
 ↓
① 识别：这是不是聊天记录？谁说了什么？时间？
 ↓
② 归属：这是和谁的？（从候选 20 人里选，或 unknown）
 ↓
③ 抽取：facts / events / ledger，每条带 confidence + evidence
```

| 为什么拆三步 | 说明 |
|---|---|
| 失败可定位 | 抽错了知道是看错图还是理解错 |
| 可分别重试 | 归属错了只重跑②，不用重读图 |
| 中间产物可展示 | 每一步都能给用户看，这是"可解释"的具体形态 |
| 可分别评估 | 论文里能按步骤报准确率 |

---

## 3. 数据流

| 步骤 | 读 | 写 |
|---|---|---|
| 抽取 | `raw_inputs`、`persons`（候选列表） | `extraction_logs` |
| 落库 | — | `chat_segments`、`facts`、`events`、`ledger`（均为 pending 态） |

---

## 4. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `VisionClient.extract` | 统一模型入口（抽象） | `extract_from_raw_input` |
| `_call_deepseek` | 主通道 | `VisionClient.extract` |
| `_call_qwen` | 备通道 | `VisionClient.extract` |
| `build_prompt` | 组装三步抽取 prompt | `extract_from_raw_input` |
| `parse_result` | 解析并校验模型返回的 JSON | `extract_from_raw_input` |
| `extract_from_raw_input` | 编排整个抽取流程（含两级降噪与 `skip_denoise` 兜底） | `run_extraction` |
| `persist_candidates` | 把抽取结果写成 pending 态记录（含同义语义防重压制） | `extract_from_raw_input` |
| `denoise.is_pure_noise` | 一级快速拦截：判定纯寒暄/询货/营业时间/小额碎账 | `extract_from_raw_input` |
| `denoise.should_skip_ledger` | 按账期/赠礼/阈值过滤日常小额碎账 | `persist_candidates` |
| `denoise.find_conflicting_fact` | 检测新事实与同人同类别旧已确认事实的潜在状态变更冲突 | `persist_candidates` |
| `ingest.force_extract_raw_input` | 跳过一级降噪，重置状态准备强制重抽 | `POST /api/raw-inputs/{id}/force-extract` |
| `ingest.today_ingest_summary` | 统计今日投喂/降噪/待确认条数 | `GET /api/raw-inputs` |

---

## 5. 逐函数六问

---

#### `VisionClient.extract(image: bytes | None, text: str | None, prompt: str, schema: dict) -> dict`

1) **WHAT** —— 调模型把图片/文字转成结构化 JSON，主备自动降级。
2) **WHO** —— `extract_from_raw_input`。
3) **INPUT** —— 图片二进制（可空）、文本（可空）、prompt、期望的 JSON schema。
4) **OUTPUT** —— 解析后的 dict。
5) **HAPPY** ——
   - 按 `settings.vision_provider` 选 provider
   - 调对应 `_call_*`
   - 用 Pydantic 校验返回结构
   - 返回
6) **EDGE** ——
   - 主通道超时/5xx → **重试 1 次** → 切备通道
   - 备通道也失败 → 抛 `AppError(AI_UPSTREAM_ERROR, 502)`
   - 返回不是合法 JSON → 抛 `AppError(AI_UPSTREAM_ERROR)`，**不要尝试修复**
   - 图片超过 8MB → 先压缩再传

---

#### `build_prompt(candidates: list[dict], kind: str) -> str`

1) **WHAT** —— 组装三步抽取的 prompt，把候选人物列表塞进去。
2) **WHO** —— `extract_from_raw_input`。
3) **INPUT** —— 候选列表 `[{id, nickname, aliases}]`（最多 20 人）、材料类型。
4) **OUTPUT** —— 完整 prompt 字符串。
5) **HAPPY** —— 从 `prompts/v1_extract.md` 读模板 → 填入候选人 → 返回
6) **EDGE** ——
   - 候选为空（第一个人）→ prompt 里说明"这是第一个联系人，归属请返回 unknown"
   - 模板文件缺失 → 抛 500（**这是部署错误，不能兜底**）

---

#### `parse_result(raw: dict, candidates: list[dict]) -> ExtractionResult`

1) **WHAT** —— 校验模型返回，过滤掉不合格的条目。
2) **WHO** —— `extract_from_raw_input`。
3) **INPUT** —— 模型原始输出、候选列表。
4) **OUTPUT** —— `ExtractionResult(person_id, segments, facts, events, ledgers)`。
5) **HAPPY** ——
   - 校验 `person_id` 在候选内，否则置 `None`
   - 每条抽取校验 `confidence` 在 0-1，`evidence` 非空
   - 丢掉缺 `content` 或 `evidence` 的条目
6) **EDGE** ——
   - `confidence < 0.7` → **保留，但标记**（仍进确认队列）
   - 金额/生日/禁忌类 `confidence < 0.85` → 保留但强制人工确认
   - 模型编造的 `person_id`（不在候选内）→ 置 None，归属待定
   - 返回为空 → 合法，表示"这张没抽出有用信息"

---

#### `extract_from_raw_input(raw_input_id: int) -> ExtractionResult`

1) **WHAT** —— 编排：读材料 → 调模型 → 解析 → 写候选 → 记审计。
2) **WHO** —— `services/ingest.run_extraction`。
3) **INPUT** —— `raw_input_id`。
4) **OUTPUT** —— 抽取结果（同时写库）。
5) **HAPPY** ——
   - 读 `raw_inputs`，拿图片或文字
   - 查最近 20 个活跃人当候选
   - `build_prompt` → `VisionClient.extract` → `parse_result`
   - `persist_candidates`：写 `chat_segments`、`facts(status=pending)`、`events`、`ledger`
   - 写 `extraction_logs`（模型名、prompt 版本、原始输出、耗时）
6) **EDGE** ——
   - **模型失败不抛到上层**：写 `raw_inputs.status='failed'`，返回空结果
   - 归属判为 unknown → `raw_inputs.person_id` 留空，事实先不落库（等用户指定人）
   - `extraction_logs` 无论如何都要写（审计需要）

---

#### `persist_candidates(session, raw_input_id, person_id, result) -> None`

1) **WHAT** —— 把抽取结果写成待确认记录。
2) **WHO** —— `extract_from_raw_input`。
3) **INPUT** —— session、材料 id、归属人 id、抽取结果。
4) **OUTPUT** —— 无。
5) **HAPPY** ——
   - `chat_segments` 逐句插入
   - `facts` 每条 `status='pending'`
   - `ledger` 直接落库（V1 无 pending 态，见 `07` 的说明）
   - `events` 插入
6) **EDGE** ——
   - `person_id` 为空 → **只写 chat_segments，不写 facts**（事实必须挂人）
   - 重复抽取同一张图 → 先删旧的 pending 记录再写（幂等）
   - 同义事实防重（M2）：与已有 pending/confirmed 事实规范化一致或向量余弦 ≥ 0.88 直接压制不入队
   - 全部写在一个事务里

---

#### `denoise.is_pure_noise(text: str, *, small_ledger_threshold: Decimal = Decimal("200")) -> tuple[bool, str | None]`

1) **WHAT** —— 一级确定性规则降噪：识别纯寒暄、纯营业时间/定位/日常询货、以及无结款日/无赠礼且金额小于阈值的小额零散转账。
2) **WHO** —— `extract.extract_from_raw_input`（及 M5 `sync` 链路）。
3) **INPUT** —— 原始对话文本、小额往来阈值（默认 `200`）。
4) **OUTPUT** —— `(是否纯水话, 命中原因)`。
5) **HAPPY** —— 先检长周期高价值信号（偏好/禁忌/家庭宠物/生活事件/大单意向/日期约定/账期赠礼/大额金额），任一命中即判非水话；否则若整段只由寒暄/确认词/日常询货或小额碎账组成，返回 `(True, reason)`。
6) **EDGE** —— 混合对话（「留两袋吐司 + 30 人团建茶歇 + 橘猫生病」）必判 `(False, None)`，放行至二级语义脱水，绝不误杀。

---

#### `ingest.force_extract_raw_input(session, raw_input_id: int) -> RawInput`

1) **WHAT** —— 将已降噪或空结果材料重置为 `pending` / `denoise_status='none'`，供后台跳过一级规则强制走 VLM 抽取。
2) **WHO** —— `POST /api/raw-inputs/{raw_input_id}/force-extract`。
3) **INPUT** —— `session`、`raw_input_id`。
4) **OUTPUT** —— 重置后的 `RawInput`。
5) **HAPPY** —— 查材料存在 → 重置 `status='pending'`、`denoise_status='none'`、`error_msg=None` → commit。
6) **EDGE** —— 不存在或跨用户 → 404；正在处理中 → 400 `INVALID_STATE`。

---

## 6. 验收标准

| # | 检查 | 怎么验 |
|---|---|---|
| 1 | 抽 30 张真实截图 | 人工核对，**事实准确率 ≥75%** |
| 2 | 金额/日期准确率 | **≥95%**（错一个 0 就完了） |
| 3 | 主备切换 | 故意填错 DeepSeek key，应自动切 qwen |
| 4 | 审计可查 | `extraction_logs` 有模型名、prompt 版本、原始输出 |
| 5 | 低置信度进队列 | 造一张模糊图，条目应标黄 |

---

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-10-28 | v1.0 | 首版 |


---

## v1.1.0 增补 · 极简直写与 v8 抽取字段

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `build_prompt`（v8） | 渲染 `v8_extract.md`，支持 `persona_tags`/`scene_role`/`ends_at` | `extract_from_raw_input` |
| `parse_result`（v8） | 校验并清洗 `persona_tags`、`scene_role`、`ends_at` | `extract_from_raw_input` |
| `persist_candidates`（直写） | 默认 `auto_confirm=True` 直写 `confirmed` 并绑定 `extraction_log_id` | `extract_from_raw_input` |

- **WHAT**：取消强制 `pending` 阻断，识图/文本/语音解析后默认直写 `confirmed` 并立即生效；同步记录 `extraction_log_id`、`auto_applied_count` 与 `applied_summary`。
- **WHO**：`ingest` 后台抽取任务与前端轻量撤销提示条。
- **INPUT**：`raw_input_id`、`user_id`、`auto_confirm=True`、`extraction_log_id`。
- **OUTPUT**：`ExtractionResult`（含 `persona_tags`、`extraction_log_id`、`auto_applied_count`、`applied_summary`）。
- **HAPPY**：抽取结果立即写入档案并派生标签、更新往来累计与触发综述刷新，返回批次 ID 供一键撤销。
- **EDGE**：无 `evidence` 丢弃；非法 `scene_role` 置 `None`；非法 `ends_at` 置 `None`；企业档案禁止 `attitude`；无原文依据的 `persona_tags` 返回 `[]`。

---

## v1.1.5 增补 · v9 极性保真抽取与记忆清洗归并

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `build_prompt`（v9） | 渲染 `v9_extract.md`，注入 `{reference_date}` 与全字段取值规则 | `extract_from_raw_input` |
| `parse_result`（v9） | 校验 `permanent` 半衰期、`tag_hint` 去前缀、企业主体 `attitude→behavior` 降级与可选原文证据核验 | `extract_from_raw_input` |
| `memory_cleanup.deduplicate_person_facts` | 对单人已确认非受保护事实执行语义/词面去重并软撤销冗余切片 | `memory_cleanup.consolidate_user_memory` |
| `memory_cleanup.consolidate_relevance_decay` | 按半衰期刷新衰减权重并归档低权重过期短期事实（永不衰减/删除禁忌与高风险确认事实） | `memory_cleanup.consolidate_user_memory` |
| `memory_cleanup.consolidate_user_memory` | 单租户 RLS 安全的记忆清洗总入口（去重 + 衰减归并 + 清理失效向量切片） | `jobs/memory_consolidation.py` |

#### `build_prompt` / `parse_result`（v9 强化）
1) **WHAT** —— 升级至 `v9_extract.md`（保留 `v8_extract.md` 可回滚），针对 Bad Case #3 强化否定极性/习惯切换规则（「不喝 A 改喝 B」严禁反转），并显式声明所有字段取值与空值约定。
2) **WHO** —— `extract_from_raw_input`。
3) **INPUT** —— `candidates`、`kind`、可选 `prior_context`、`reference_date`；`parse_result` 接收模型原始 JSON、候选列表与可选 `source_text`。
4) **OUTPUT** —— 渲染后 prompt 字符串 / 清洗后的 `ExtractionResult`。
5) **HAPPY** —— 注入参考日期、清洗 `tag_hint` 动词前缀、`permanent` 强制 `half_life_days=None`、企业主体自动把 `attitude` 降级为 `behavior`。
6) **EDGE** —— 传入 `source_text` 时，非原文子串的伪造 `evidence` 直接丢弃；`half_life_days <= 0` 或布尔值回退至 `HALF_LIFE[category]`。

#### `memory_cleanup.consolidate_user_memory(session, *, today=None, dry_run=False) -> MemoryConsolidationReport`
1) **WHAT** —— 定期对单用户档案内的已确认事实做语义/规范化去重与半衰期衰减归并，清理冗余与失效 `vector_chunks`。
2) **WHO** —— `app.jobs.memory_consolidation.run_once`（及 `daily._serve()` 定时调度）。
3) **INPUT** —— 已由 `scoped_session(user_id)` 登记 RLS 的 `AsyncSession`、可选参考日期 `today`、`dry_run`。
4) **OUTPUT** —— `MemoryConsolidationReport`（脱敏计数：扫描人数、合并重复数、权重更新数、过期归档数、受保护跳过数、清理切片数）。
5) **HAPPY** —— 逐人检测规范化/Bigram Jaccard/向量余弦同义重复（保留手动/高权重/高置信度主条，软撤销冗余条并删其向量切片）；重算非受保护事实半衰期权重，对已过期且权重跌破阈值的低风险 `mood`/`situation` 软归档并标 `summary_stale=True`。
6) **EDGE** —— **硬红线**：`taboo`、`permanent`、`manual` 及含高风险关键字（生日/过敏/禁忌/金额/账期/孕期/健康等）的已确认事实**永不衰减、永不自动归档、永不被删除**；数值/年级变更事实（如高二→高三、预算 200→500）绝不当作重复吞并。
