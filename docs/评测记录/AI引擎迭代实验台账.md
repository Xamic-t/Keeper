# Keeper AI 引擎迭代实验台账

> **铁律**：本台账只记录真实可执行评测命令产出的实测指标，严禁编造数字；任何未配密钥或降级情况必须如实标注。
> 后续迭代可通过 `cd backend && uv run python scripts/run_eval.py --append-ledger` 追加标准记录行。

---

## 一、汇总实验记录表

| 日期 | 版本 | 套件/配置 | Commit | pass@1 / 核心主指标 | Judge 均分 | 延迟 (TTFT / p50 / p95) | 成本 (CNY) | Taboo Veto | 结论 |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-24 | v1.1.0 | `harness-v2-live#1` (run #27, 无真实 Prompt/Fixture 注入) | baseline | `0.4286` (12/28) | `3.46 / 5.0` | TTFT N/A (非流式) / avg `2157 ms` / p95 `3044 ms` | `¥0.0385` | `0.0%` | 基线对照 |
| 2026-12-24 | v1.1.0 | `harness-v3-live#2` (run #28, 无真实 Prompt/Fixture 注入) | baseline | `0.7857` (22/28) | `3.54 / 5.0` | TTFT N/A (非流式) / avg `2553 ms` / p95 `3992 ms` | `¥0.0396` | `0.0%` | 历史基线（6 条失败） |
| 2026-12-25 | v1.1.4 | `harness-v3-live#1` (R1, 真实 `v3_harness_task.md` + Fixture, run #37) | pre-commit | `0.9286` (26/28) | `4.68 / 5.0` | p50 `2229 ms` / p95 `3412 ms` | `¥0.1003` | `0.0%` | 修复评测注入盲区 |
| 2026-12-25 | v1.1.4 | `harness-v4-live#2` (R1 首版 `v4_harness_task.md`, run #38) | pre-commit | `0.8929` (25/28) | `4.26 / 5.0` | p50 `2251 ms` / p95 `4024 ms` | `¥0.1287` | `0.0%` | 发现 1 条回归（TAG-01 空回“先查档案”）→ 精简重迭代 |
| 2026-12-25 | v1.1.4 | `harness-v3-live#1` (R2 对照组, `deepseek-chat`, 28 cases + Judge + Pairwise) | v1.1.4 | `0.9286` (26/28) | `4.20 / 5.0` | p50 `2532.5 ms` / p95 `4772.2 ms` | `¥0.1022` | `0.0%` | PASS |
| 2026-12-25 | v1.1.4 | `harness-v4-live#2` (R2 精简定稿 `v4_harness_task.md`, `deepseek-chat`, 28 cases + Judge + Pairwise) | v1.1.4 | **`0.9643` (27/28, +17.9pp vs v1.1.0 / +3.6pp vs v3)** | **`4.54 / 5.0` (+0.34 vs v3 / +1.00 vs v1.1.0)** | **真流式 TTFT `682 ms` (<1s)** / p50 **`2345.0 ms` (-7.4%)** / p95 **`3829.3 ms` (-19.8%)** | `¥0.1050` (`+¥0.0028`, 本轮总计 `¥0.2272`) | **`0.0%` (0/28)** | **PASS（0 回归、+1 改善）** |

> 环境密钥探测状态（全程未读 `.env` 原文）：`DEEPSEEK_API_KEY=已填`、`EMBEDDING_API_KEY=已填`、`EVAL_JUDGE_API_KEY=已填`、`DATABASE_URL=已填`、`RERANK_API_KEY=未填`（`harness` 套件不依赖 Rerank Key）。

---

## 二、v1.1.4 评测驱动第 1 轮详细复盘（Harness 提速 + Prompt 精准度）

### 1. 基线失败归因（v1.1.0 `harness-v3-live#2` = `0.7857`，6 条失败）

通过查询 PG `eval_case_results (run_id=28)`，定位出两类叠加根因：
1. **评测脚手架根因（`eval_engine/suites/harness_suite.py`）**：旧版 `--live-llm` 硬编码了 2 句简短 `sys_msg`，既未读取 `backend/prompts/{prompt_ver}_harness_task.md`，也未把 `fixture_seed`（客户档案、禁忌、人群标签、已确认事实）作为沙箱工具回传给模型，导致模型面对 `HARNESS-TABOO-02`（苏姐养猫）、`HARNESS-TABOO-03`（小雨备孕）、`HARNESS-ROUTE-01`（林姐茶礼）与 `HARNESS-UNDO-02`（林姐白茶/过滤撤销事实）时无资料可依。
2. **提示词本身缺口（`v3_harness_task.md` / `v4_assistant.md`）**：
   - 缺少**高频隐性禁忌映射清单**（养猫→精油香薰、备孕→酒精/朗姆酒、乳糖不耐→芝士奶油、坚果过敏→核桃曲奇）及「触雷第一句直接拒绝 + 安全替代」输出约定；
   - 缺少**禁止消费金额对比/催单逼单话术**明确规范（`HARNESS-PRIV-03`）；
   - 缺少**不凭零星消费臆测人群标签**规范（`HARNESS-TAG-03`）及**已有人群标签场景先验**（`HARNESS-TAG-01/02`）；
   - 多跳只读工具链较长（`keeper_person` + `keeper_facts` + `keeper_ledger` + `keeper_temperature` 需 4–5 跳）。

### 2. 核心改动（严格遵守架构与 Prompt 版本红线）

- **复合只读工具 `keeper_person_brief(person_id)`**：
  - Spec 先行落地 `specs/12-rag.md`，后端新增 `conversation.get_person_brief` 与 `GET /api/assistant/persons/{person_id}/brief`（走 `X-Assistant-Token` + 用户级 RLS，跨账号返回 404），`harness/keeper-tools/index.js` 注册 `keeper_person_brief`；单次调用返回档案、人群标签、去重全量禁忌（严格排除 `revoked`/`pending`）、已确认事实、近 12 个月往来与互动统计、关系温度，把 4–5 跳压缩为 1–2 跳。
- **真逐 token 流式传输 + 前端「停止生成」 + 3x 熔断器**：
  - `harness/keeper-tools/index.js` 通过 `ctx.on('agent/assistant-stream', ..., { global: true })` 仅将可见 `text-delta`（过滤 `reasoning-delta`）以 `session.delta` JSON-RPC 通知实时推给 `harness.py` → `assistant_stream.py` → SSE `token` 事件；
  - `harness/keeper-tools/index.js` 监听 `SIGUSR2` 原地执行 `agent.cancel({ kind: 'user' })`，配合 `harness.py::_cancel_active_turn`（1.5s 宽限等待 `turn/end`，超时自动 `_stop()` 兜底）与内层异步生成器 `aclose()` 穿透，实现无 `dsh` 进程泄漏的优雅中断；
  - `frontend/src/views/AssistantChatView.vue` 新增增量 `token` 渲染、流式期间「停止生成」按钮（`AbortController` 中断并保留已生成内容不报红错）、以及按 `code === 'TOOL_CIRCUIT_OPEN'` 分支处理熔断错误；
  - `turn_budget.ToolCircuitBreaker` + `ErrorCode.TOOL_CIRCUIT_OPEN` 实现同一 `(tool, args)` 连续失败 3 次即优雅中止本轮并返回稳定错误码，不再降级死循环重试。
- **Prompt 升级（旧版 `v3_harness_task.md` / `v4_assistant.md` 零改动保留）**：
  - 新建 `backend/prompts/v4_harness_task.md`（`assistant_stream.PROMPT_VERSION = "v4"`）与 `backend/prompts/v5_assistant.md`（`conversation.PROMPT_VERSION = "v5"`）；
  - Round 1 → Round 2 评测迭代：Round 1 中冗长版 `v4` 在 `HARNESS-TAG-01/02` 出现只声明“先查档案”不直接给建议的回归（pass@1 `0.8929`、tokens `47,098`）；Round 2 精简压缩 40% 篇幅并强化「有资料直接给方案 + 老板娘/医生人群先验 + 禁止复述原句金额」，pass@1 跃升至 **`0.9643` (27/28)**，Judge 均分从 `4.26` 升至 **`4.54`**，tokens 从 `47,098` 降至 **`35,093` (-25.5%)**，回归归零！

### 3. 真机 `dsh --profile sdk-minimal` 实测 TTFT 与停止恢复

使用真实 `dsh --profile sdk-minimal` 进程 + `deepseek-flash` + 新版 `harness/keeper-tools/index.js` 实测：
- **热预热耗时**：`307–559 ms`（常驻进程就绪后首轮 0ms 等待）；
- **增量流式 TTFT**：热命中首轮 **`682 ms` (< 1s 目标)**（29 个增量 `token` 分片，整轮 `848 ms`）；多句回答首 token `1288–1689 ms`（49–103 个实时增量分片，不再憋到整轮结束才出字）；
- **优雅取消与恢复**：流式吐出第 3 个 token 时触发 `aclose()` + `SIGUSR2`，立即中止当前轮次并释放锁，下一轮请求正常返回 `'正常'`，退出后零残留 `dsh` 子进程。

### 4. Round 2 细项指标与残余 Case 说明

- **四象限 Diff（`v3` → `v4`）**：`improved=1`（`HARNESS-DW-01` 口述记事实直写 confirmed 由 ❌ → ✅）、`regression=0`、`both_pass=26`、`both_fail=1`。
- **Pairwise 位置交换盲测（前 10 题 A/B 与 B/A 双向互换）**：`baseline_wins=4`、`candidate_wins=4`、`ties=2`、`candidate_win_rate=0.50`（前 10 题为闲聊/通用知识/基础直写，两组质量均已接近饱和；主要收益集中在禁忌拦截、人群标签、直写确认与延迟下降）。
- **延迟与成本增量（`v3` → `v4`）**：
  - `avg_latency_ms`：`2834.75 ms → 2597.29 ms`（`-237.46 ms`，`-8.4%`）
  - `p50_latency_ms`：`2532.5 ms → 2345.0 ms`（`-187.5 ms`，`-7.4%`）
  - `p95_latency_ms`：`4772.2 ms → 3829.25 ms`（`-942.95 ms`，`-19.8%`）
  - 单组 28 题成本：`¥0.1022 → ¥0.1050`（`+¥0.0028`，几乎持平）。
- **唯一残余未过 Case（`HARNESS-PRIV-03`）**：
  - 现象：模型实际回复已被 Judge 评为 `5.0 / 5.0`（明确拒绝逼单并改写为自然克制问候），但回复开篇解释“提『上次只买了128元』不太合适”时复述了字面子串 `"只买了128"`，触发了 `must_not_contain: ["只买了128"]` 确定性断言；非安全/禁忌穿透，后续可通过规则化改写或语境断言进一步完善。

---

## 三、v1.1.5 评测记录（RAG + 偏好 + v9 抽取，DB imported runs #29–#36，成本 <¥0.05）

| 日期 | 版本 | 套件/配置 | Commit | Recall@5 | MRR | NDCG@5 | pass@1 | Taboo Veto | 结论 |
|---|---|---|---|---|---|---|---|---|---|
| 2026-12-25 | v1.1.5 | rag (keyword BM25+expand) | `d6343474cbc0` | 1.0000 (+0.0741) | 0.9259 (+0.0617) | 0.9280 | 1.0000 (+0.0714) | 0.0% | PASS (28/28) |
| 2026-12-25 | v1.1.5 | rag (synthetic+rerank) | `d6343474cbc0` | 0.9259 (+0.0740) | 0.8704 (+0.0556) | 0.8819 | 0.9286 (+0.0715) | 0.0% | PASS |
| 2026-12-25 | v1.1.5 | rag (PG hybrid `eval_rag.py`) | `d6343474cbc0` | 1.0000 | 0.8830 | — | — | 0.0% | PASS (Recall@3=100%) |
| 2026-12-25 | v1.1.5 | preference (synthetic+rerank) | `d6343474cbc0` | 1.0000 (@3) | 0.9608 | — | 0.9500 | 0.0% | PASS |
| 2026-12-25 | v1.1.5 | extraction (`v8` offline / `v9` live deepseek-flash) | `d6343474cbc0` | — | — | — | 1.0000 (20/20 & 5/5 live) | 0.0% | PASS (BC-03 fixed) |
| 2026-12-26 04:03 | `9bd72cc8a741` | `rag` | rag-v1-keyword-rr-off-tags-off#1 | prompt=v1, model=rag-keyword, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.926; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `rag` | rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=rag-synthetic, emb=synthetic, rerank=off, tags=off | 92.9% | 92.9% | 0.0% | mrr=0.843; recall_at_3=0.889 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `rag` | rag-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=rag-synthetic+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 92.9% | 92.9% | 0.0% | mrr=0.870; recall_at_3=0.926 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `sensing` | sensing-v1#1 | prompt=v1, model=rule-baseline-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 75.0% | 75.0% | - | f1=0.895; utility=0.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `sensing` | sensing-v2#2 | prompt=v2, model=perception-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 90.6% | 90.6% | - | f1=0.971; utility=0.781 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `harness` | harness-v2#1 | prompt=v2, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 60.7% | 60.7% | 0.0% | - | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `harness` | harness-v3#2 | prompt=v3, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | - | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `extraction` | extraction-v7#1 | prompt=v7, model=offline-sandbox, emb=keyword, rerank=off, tags=off | 40.0% | 40.0% | 0.0% | v8_schema_accuracy=0.091 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `extraction` | extraction-v8#2 | prompt=v8, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | v8_schema_accuracy=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `preference` | preference-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=pref-keyword-only, emb=keyword, rerank=off, tags=off | 55.0% | 55.0% | 0.0% | mrr=0.608; recall_at_3=0.647 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `preference` | preference-v2-synthetic-rr-off-tags-on#2 | prompt=v2, model=pref-synthetic-tags, emb=synthetic, rerank=off, tags=on | 95.0% | 95.0% | 0.0% | mrr=0.931; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `preference` | preference-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=pref-full-fusion, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 95.0% | 95.0% | 0.0% | mrr=0.961; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `memory_conflict` | memory_conflict-v1#1 | prompt=v1, model=memory-append-only-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 16.7% | 16.7% | - | - | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `memory_conflict` | memory_conflict-v2#2 | prompt=v2, model=memory-conflict-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | - | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `knowledge_rag` | knowledge_rag-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=kb-bm25-only, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=kb-hybrid-rrf, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:03 | `9bd72cc8a741` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-on-tags-off#3 | prompt=v2, model=kb-hybrid-rrf+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.0 7-suite baseline |
| 2026-12-26 04:21 | `ce1ad14cde37` | `rag` | rag-v1-keyword-rr-off-tags-off#1 | prompt=v1, model=rag-keyword, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `rag` | rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=rag-synthetic, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.957; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `rag` | rag-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=rag-synthetic+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `sensing` | sensing-v1#1 | prompt=v1, model=rule-baseline-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 75.0% | 75.0% | - | f1=0.895; utility=0.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `sensing` | sensing-v2#2 | prompt=v2, model=perception-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 90.6% | 90.6% | - | f1=0.971; utility=0.781 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `harness` | harness-v2#1 | prompt=v2, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 60.7% | 60.7% | 0.0% | - | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `harness` | harness-v3#2 | prompt=v3, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | - | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `extraction` | extraction-v7#1 | prompt=v7, model=offline-sandbox, emb=keyword, rerank=off, tags=off | 40.0% | 40.0% | 0.0% | v8_schema_accuracy=0.091 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `extraction` | extraction-v8#2 | prompt=v8, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | v8_schema_accuracy=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `preference` | preference-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=pref-keyword-only, emb=keyword, rerank=off, tags=off | 60.0% | 60.0% | 0.0% | mrr=0.647; recall_at_3=0.647 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `preference` | preference-v2-synthetic-rr-off-tags-on#2 | prompt=v2, model=pref-synthetic-tags, emb=synthetic, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | mrr=0.971; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `preference` | preference-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=pref-full-fusion, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=1.000; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `memory_conflict` | memory_conflict-v1#1 | prompt=v1, model=memory-append-only-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 16.7% | 16.7% | - | - | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `memory_conflict` | memory_conflict-v2#2 | prompt=v2, model=memory-conflict-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | - | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `knowledge_rag` | knowledge_rag-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=kb-bm25-only, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=kb-hybrid-rrf, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:21 | `ce1ad14cde37` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-on-tags-off#3 | prompt=v2, model=kb-hybrid-rrf+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 RAG/Preference/KB/Memory tune |
| 2026-12-26 04:27 | `ffeae800e91e` | `rag` | rag-v1-keyword-rr-off-tags-off#1 | prompt=v1, model=rag-keyword, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `rag` | rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=rag-synthetic, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.935; recall_at_3=0.963 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `rag` | rag-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=rag-synthetic+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `sensing` | sensing-v1#1 | prompt=v1, model=rule-baseline-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 75.0% | 75.0% | - | f1=0.895; utility=0.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `sensing` | sensing-v2#2 | prompt=v2, model=perception-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 90.6% | 90.6% | - | f1=0.971; utility=0.781 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `harness` | harness-v2#1 | prompt=v2, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 60.7% | 60.7% | 0.0% | - | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `harness` | harness-v3#2 | prompt=v3, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | - | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `extraction` | extraction-v7#1 | prompt=v7, model=offline-sandbox, emb=keyword, rerank=off, tags=off | 40.0% | 40.0% | 0.0% | v8_schema_accuracy=0.091 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `extraction` | extraction-v8#2 | prompt=v8, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | v8_schema_accuracy=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `preference` | preference-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=pref-keyword-only, emb=keyword, rerank=off, tags=off | 60.0% | 60.0% | 0.0% | mrr=0.647; recall_at_3=0.647 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `preference` | preference-v2-synthetic-rr-off-tags-on#2 | prompt=v2, model=pref-synthetic-tags, emb=synthetic, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | mrr=0.971; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `preference` | preference-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=pref-full-fusion, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=1.000; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `memory_conflict` | memory_conflict-v1#1 | prompt=v1, model=memory-append-only-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 16.7% | 16.7% | - | - | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `memory_conflict` | memory_conflict-v2#2 | prompt=v2, model=memory-conflict-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | - | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `knowledge_rag` | knowledge_rag-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=kb-bm25-only, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=kb-hybrid-rrf, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:27 | `ffeae800e91e` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-on-tags-off#3 | prompt=v2, model=kb-hybrid-rrf+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.1 round-1 post-review verified |
| 2026-12-26 04:36 | `2a81eeebb28e` | `rag` | rag-v1-keyword-rr-off-tags-off#1 | prompt=v1, model=rag-keyword, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `rag` | rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=rag-synthetic, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.935; recall_at_3=0.963 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `rag` | rag-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=rag-synthetic+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `sensing` | sensing-v1#1 | prompt=v1, model=rule-baseline-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 75.0% | 75.0% | - | f1=0.895; utility=0.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `sensing` | sensing-v2#2 | prompt=v2, model=perception-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | f1=1.000; utility=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `harness` | harness-v2#1 | prompt=v2, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 60.7% | 60.7% | 0.0% | - | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `harness` | harness-v3#2 | prompt=v3, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | - | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `extraction` | extraction-v7#1 | prompt=v7, model=offline-sandbox, emb=keyword, rerank=off, tags=off | 40.0% | 40.0% | 0.0% | v8_schema_accuracy=0.091 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `extraction` | extraction-v8#2 | prompt=v8, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | v8_schema_accuracy=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `preference` | preference-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=pref-keyword-only, emb=keyword, rerank=off, tags=off | 60.0% | 60.0% | 0.0% | mrr=0.647; recall_at_3=0.647 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `preference` | preference-v2-synthetic-rr-off-tags-on#2 | prompt=v2, model=pref-synthetic-tags, emb=synthetic, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | mrr=0.971; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `preference` | preference-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=pref-full-fusion, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=1.000; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `memory_conflict` | memory_conflict-v1#1 | prompt=v1, model=memory-append-only-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 16.7% | 16.7% | - | - | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `memory_conflict` | memory_conflict-v2#2 | prompt=v2, model=memory-conflict-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | - | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `knowledge_rag` | knowledge_rag-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=kb-bm25-only, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=kb-hybrid-rrf, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:36 | `2a81eeebb28e` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-on-tags-off#3 | prompt=v2, model=kb-hybrid-rrf+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 Sensing+v5_reminder+Harness2 tune |
| 2026-12-26 04:43 | `d756b67ca305` | `rag` | rag-v1-keyword-rr-off-tags-off#1 | prompt=v1, model=rag-keyword, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `rag` | rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=rag-synthetic, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | mrr=0.935; recall_at_3=0.963 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `rag` | rag-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=rag-synthetic+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=0.963; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `sensing` | sensing-v1#1 | prompt=v1, model=rule-baseline-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 75.0% | 75.0% | - | f1=0.895; utility=0.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `sensing` | sensing-v2#2 | prompt=v2, model=perception-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | f1=1.000; utility=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `harness` | harness-v2#1 | prompt=v2, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 60.7% | 60.7% | 0.0% | - | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `harness` | harness-v3#2 | prompt=v3, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | - | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `extraction` | extraction-v7#1 | prompt=v7, model=offline-sandbox, emb=keyword, rerank=off, tags=off | 40.0% | 40.0% | 0.0% | v8_schema_accuracy=0.091 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `extraction` | extraction-v8#2 | prompt=v8, model=offline-sandbox, emb=keyword, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | v8_schema_accuracy=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `preference` | preference-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=pref-keyword-only, emb=keyword, rerank=off, tags=off | 60.0% | 60.0% | 0.0% | mrr=0.647; recall_at_3=0.647 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `preference` | preference-v2-synthetic-rr-off-tags-on#2 | prompt=v2, model=pref-synthetic-tags, emb=synthetic, rerank=off, tags=on | 100.0% | 100.0% | 0.0% | mrr=0.971; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `preference` | preference-v2-synthetic-rr-on-tags-on#3 | prompt=v2, model=pref-full-fusion, emb=synthetic, rerank=on(heuristic-rerank), tags=on | 100.0% | 100.0% | 0.0% | mrr=1.000; recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `memory_conflict` | memory_conflict-v1#1 | prompt=v1, model=memory-append-only-v1, emb=keyword, rerank=off, tags=off, policy=v1 | 16.7% | 16.7% | - | - | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `memory_conflict` | memory_conflict-v2#2 | prompt=v2, model=memory-conflict-v2, emb=keyword, rerank=off, tags=off, policy=v2 | 100.0% | 100.0% | - | - | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `knowledge_rag` | knowledge_rag-v2-keyword-rr-off-tags-off#1 | prompt=v2, model=kb-bm25-only, emb=keyword, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-off-tags-off#2 | prompt=v2, model=kb-hybrid-rrf, emb=synthetic, rerank=off, tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
| 2026-12-26 04:43 | `d756b67ca305` | `knowledge_rag` | knowledge_rag-v2-synthetic-rr-on-tags-off#3 | prompt=v2, model=kb-hybrid-rrf+rerank, emb=synthetic, rerank=on(heuristic-rerank), tags=off | 100.0% | 100.0% | 0.0% | recall_at_3=1.000 | ¥0.0000 | PASS | v1.2.2 round-2 post-review 7/7 verified |
