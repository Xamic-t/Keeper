# Changelog

本文件记录 Keeper 所有正式版本的关键变更（格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)）。  
**版本号规范（`vX.Y.Z`，2026-12-20 用户拍板铁律）**：每次更新前必须先判断版本级别——**第 1 位 `X`（总版本，当前 `1`）未经用户批准严禁改动**；**第 2 位 `Y`（大版本/新功能，当前 `1`）仅在新增完整新功能或大版本升级时递增并令 `Z=0`**；**第 3 位 `Z`（小版本/小 Bug 修复）用于 Bug 修复、性能优化、体验微调与运维加固**。历史早期内部编号与 Git Tag 对照已在各节标题括注，方便溯源。  
每次发版同步更新本文件、[`README.md`](./README.md) 顶部版本表、各端工程配置版本号以及 GitHub Release Tag。

---

## [1.3.0] - 2026-12-30

### Changed（🚀 「向上管理 · Akra」产品体验大重构 + 高情商话术引擎 + Capacitor 双端真 App）
- **品牌与定位全面升级（`frontend/src/config/brand.ts` / `AGENTS.md` / `.impeccable.md` / 产品与接口文档）**：
  - 中文品牌名正式升级为「**向上管理**」，英文名暂定 **`Akra`**（抽离至单一配置常量与 `capacitor.config.ts`，支持一键替换）；全面覆盖**职场向上管理（老板 / 直属领导 / 核心决策人）+ 高价值社交（大客户 / 贵人 / 资源方）**，彻底清除全站「主播 / 下播 / 哥姐 / 直播间 / 微商卖货」旧语境。
- **Stage 1 · 黄金 4 Tab 导航与「我的」页去极客化（`nav.ts` / `AppShell.vue` / `CalendarView.vue` / `SettingsView.vue`）**：
  - 底部导航（桌面侧栏同步）重构为 **`对话（默认首屏 /）` ｜ `客户（/persons）` ｜ `日历（/calendar，今日清单 + 月历 + 周历合一）` ｜ `我的（/settings）`**，同步更新 `router/ia.test.ts` 守卫并保留 `/today → /calendar?view=today` 兼容重定向；
  - 原「产品与私有知识库」完整保留不删，收归 **「我的 → 我的产品与资料库」**；
  - 重做消费级「我的」页：个人名片 + 本月复盘 → 产品与资料库 / 回收站与导出 → 提醒与免打扰 / 外观与触感震动 / 账号安全（Owner 见管理后台），并将桌面同步助手、iOS 快捷指令、Webhook 通道、AI 配额、模型与 Prompt 版本全部折叠进底部「进阶工具」。
- **Stage 2 · 首屏 4 合 1 速记、全量清洗直写 + 秒撤与客户档案 30 秒速览**：
  - **彻底取消独立「待确认」阻断队列**：后端 `extract.py` / `ingest.py` / `confirm.py` / `conversation.py` / `assistant.py` / `harness.py` / `assistant_stream.py` 全链路严格执行证据校验 + 归属校验 + 语义去重 + Memory 2.0 冲突消解（`superseded_by`）后全量直写 `confirmed`，统一返回 `written_items`（标记禁忌/生日/金额 `is_high_risk`），单条/整批撤销时自动无损恢复 `superseded_by` 并重排向量索引；
  - **首屏对话 4 合 1 输入栏（`AssistantChatView.vue` / `IngestSummaryCard.vue`）**：集成打字/长聊天自动识别、按住说话实时声波律动与上滑取消、多图聊天截图/导出文件直传及系统分享预填；空屏挂轻量「今日最该联系」卡片；直写结果以弹簧展开「已记入档案」摘要卡呈现（高危项印章红高亮，1 秒单条撤销/编辑与整批撤销）；
  - **客户档案「见面前 30 秒速览」（`PersonDetailView.vue`）**：一屏看全人物头卡（含关系温度与距上次联系天数）+ 整人/近况双概括 + ⚠️ 雷区禁忌置顶印章红条 + 核心要点 + 「生成话术 / 记一笔 / 设提醒」动作栏；**保留「推品 / 送礼建议」展开卡不默认隐藏**；下方清爽切换 `记忆时间线 / 人情与往来 / 关联人`，并补齐档案风 Shimmer 骨架屏与 GPU 合成微动效（全量尊重 `prefers-reduced-motion`）。
- **高情商多风格跟进话术引擎（`v2_followup.md` / `followup_script.py` / `FollowupScriptSheet.vue`）**：
  - 根治历史致命 Bug：`followup_script.py` 误调 `vision.client.extract` 导致 100% 炸 `AttributeError` 静默回退旧微商模板，修复为 `vision.vision.extract(..., temperature=0.6, thinking=False)` 并补齐回归测试；
  - 新建版本化 `backend/prompts/v2_followup.md`，全量喂入整人综述、角色/阶段/温度/联系间隔、Memory 2.0 情景摘要、未过时事实、带倒计时事件与人情往来，采用 `<dossier_data>` 防注入边界与单趟正则替换；前端新增 5 类场景快选 + 自由联系目的输入、`克制直接 / 借事升温 / 带礼推品` 三风格切换、真实「切入思路」与真实引用依据展示，并按稳定枚举原因诚实提示兜底状态。
- **Stage 3 · 移动端 Bearer/CORS 认证与 Capacitor 双端真 App 工程**：
  - 后端 `config.py` / `main.py` / `api/auth.py` / `deps.py` 新增可配 `CORS_ALLOW_ORIGINS`（默认空且严禁 `*` 与 `allow_credentials=True` 组合）及兼容 Web Cookie 的移动端 **Bearer Session Token**（`issue_bearer` / `X-Client-Platform: mobile`，无效 Bearer 直接 401 不回退 Cookie，伪造 Bearer 无法绕过 CSRF，下游严格沿用 `scoped_session(user.id)` FORCE RLS）；
  - 前端 `client.ts` / `auth.ts` / `native.ts` / `authMedia.ts` / `main.ts` 支持 `VITE_API_BASE`、冷启动先水合 Bearer 再挂路由、SSE 流/模板下载/原生图片全量注入 Bearer，接入 `@capacitor/core`、`ios`、`android` 与 6 个官方插件（`app`、`status-bar`、`keyboard`、`haptics`、`splash-screen`、`preferences`），新增 `capacitor.config.ts`、`pnpm build:mobile` 与 [`docs/运维与交接/手机App双端打包指南.md`](./docs/运维与交接/手机App双端打包指南.md)。

### Verification
- `ruff` 0 错、`check_api_docs.py` **197/197 端点零漂移**、后端核心回归 + 双账号 Bearer FORCE RLS + `v2_followup` 全量通过（新增 15 条回归单测）；
- 前端 `vue-tsc` 0 错、`vitest` **32/32 文件 / 189 passed**、`vite build`（PWA）与 `npx cap sync`（Android & iOS 6 插件）全绿；
- 独立严格 Code Review 两轮（主体 2 P0 / 6 P1 / 5 P2 + 话术增量 2 P0 / 7 P1 / 3 P2）100% 清零；Playwright 手机（`390×844`）+ 桌面（`1440×900`）双视口真机 QA 全部 PASS（`consoleErrors=0`、登录后 `httpErrors=0`、全页 `0` 横向溢出，已清场）。

---

## [1.2.2] - 2026-12-26

### Changed（【评测驱动 `v1.2.0` 第 2 轮调优 · 第二纪元收官】需求感知 EU 边界 + `v5_reminder.md` + Harness 2.0 路由）
- **需求感知 Horvitz EU 单调疲劳校准（`sensing_suite.py` / `replay_sensing.py`）**：将 `c_ask` 统一标定为 `v_fa / 3.0`（随 `recent_pushes` 单调缩放）并对 `salience`/`hazard`/`recent_pushes` 做边界夹紧，`sensing-v2` 从 **`0.9062 (29/32) → 1.0000 (32/32)`**（`FA=0.0%`、`MN=0.0%`、`U=0.8594`）。
- **新建提醒 Prompt `v5_reminder.md`（保留 `v4_reminder.md` 不动）**：引入 `wait`/`ask`/`act` 语气矩阵（固定日历事件豁免忙事清空）、同步 30 项越界黑名单与内部枚举禁吐约束，`reminder.PROMPT_VERSION` 升至 `"v5"`。
- **Harness 2.0 多意图工具装配与分级路由精调（`harness_v2.py` / `replay_agent_runs.py`）**：收紧写操作/送礼正则边界（防 `建议/忘记/大约` 与 `送礼金` 误触），新增 `matched_intents`、Top-2 意图轮询分配、未定价模型回退 `FAST_TIER_MODEL_DEFAULT` 与多意图工具编排升级旗舰通路，`replay_agent_runs.py --builtin-sample` 实测 4/4 PASS、Cache 命中 **`83.11%`**、预估省本 **`26.85%`**、禁忌违规 `0`。

### Verification
- Migration `0037` 双库一致、`ruff` 0 错、`check_api_docs.py` **197/197 端点零漂移**、后端全量 `pytest` **1171 passed**、前端 `vue-tsc` + `vitest` **177 passed** + PWA 构建绿、桌面端 `pytest` **21 passed**；
- 7 套件评测全量入库 PG（runs #110–#124）并追加写入 `docs/评测记录/AI引擎迭代实验台账.md`：**全部 7/7 套件达成 `1.0000`**（Taboo Veto 恒为 **`0.0%`**）；
- `Gemini Neon (High)` 独立 Strict Code Review 检出 0 P0 / 3 P1 / 3 P2 并 100% 清零+补齐 6 条回归单测。

---

## [1.2.1] - 2026-12-26

### Changed（【评测驱动 `v1.2.0` 第 1 轮调优】RAG / 偏好融合 / 知识库 2.0 / 记忆库 2.0 通用算法精调）
- **RAG 词法-稠密融合与安全否定精调（`rag.py` / `product_guard.py` / `rag_suite.py`）**：修正 `_keyword_score` 核心词与同义词倒挂问题，新增 `extract_safe_negations()` 保留正向饮食标签（`低糖`/`无糖`/`0蔗糖`/`无坚果`）同时阻止 `无咖啡因` 触发咖啡扩展；人物推荐补充正向偏好画像融合；`rag` 合成双路+重排由 **`0.9286 → 1.0000`**（MRR `0.8704 → 0.9630`）。
- **偏好负反馈簇级降权（`preference_inference.py`）**：`_detect_themes` 与 `summary_counts` 匹配统一剥离安全否定词，对 3 次以上忽略簇施加乘法降权；`preference` 由 **`0.9500 → 1.0000`**（MRR `0.9608 → 1.0000`，R@1 `1.0000`）。
- **知识库 2.0 & 记忆库 2.0 边界加固（`knowledge_base.py` / `memory_v2.py`）**：对 RRF 分数做 `rrf_score / max_rrf` 归一化消除 50× 融合尺度偏差，夹紧切片 `chunk_size`/`overlap` 边界；记忆冲突引擎忽略出差/旅游瞬时城市，细分饮品子域（剥离 `奶茶` 防误覆盖 `白茶`）并将恢复词隔离至 `habit_resumed` 规则。

### Verification
- `ruff` 0 错、`check_api_docs.py` **197/197 端点零漂移**、后端全量 `pytest` **1160 passed**；
- 7 套件评测全量入库 PG（runs #74–#90）并追加写入 `docs/评测记录/AI引擎迭代实验台账.md`：**6/7 套件达成 `1.0000`**（Taboo Veto 恒为 **`0.0%`**）；
- `Gemini Neon (High)` 独立 Strict Code Review 检出 0 P0 / 3 P1 / 3 P2 并 100% 清零+补齐回归单测。

---

## [1.2.0] - 2026-12-26

### Added（🚀 第二纪元大版本：AI 记忆库 2.0 + 知识库 2.0 + Harness 2.0 + 实时计量配额引擎 · Migration `0037`）
- **记忆库 2.0（`memory_v2.py` / `api/memory_v2.py`）**：
  - `facts` 新增 `superseded_by` 演进链与索引，新建强制 RLS 表 `episodic_memories`（含 `UNIQUE(user_id, person_id, period_start, period_end)`）与 `person_relations`；
  - 落地 Core + Semantic + Episodic 三层记忆、习惯冲突自动消解（防循环与防误覆盖 `taboo`）、夜间睡眠整合及客户关系图谱接口（`GET /api/persons/{id}/memory-layers`、`GET/POST/DELETE /api/persons/{id}/relations`、`POST /api/memory/consolidate`）。
- **知识库 2.0 + 高阶 RAG 2.0（`knowledge_base.py` / `api/knowledge_base.py` / `KnowledgeBasePanel.vue`）**：
  - 新建多租户强制 RLS 表 `knowledge_docs` 与 `knowledge_chunks`（pgvector `vector(1024)` + HNSW），支持 PDF / Markdown / TXT / CSV 上传与标题路径语义分块、BM25 + pgvector 双路 RRF 融合、Rerank 与四道硬拦截（`/products` 新增「私有知识库」标签页）；
  - 评测中台扩至 **7 套件**，新增 `memory_conflict`（12 例，v1 `0.1667` → v2 `1.0000`）与 `knowledge_rag`（12 例，v2 `1.0000`，Taboo Veto `0.0%`）两大黄金套件并全量入库 PG（runs #40–#56）。
- **Harness 2.0（`harness_v2.py` / `scripts/replay_agent_runs.py`）**：
  - 实现动态最小工具集装配（实测工具 Schema Token 降 **`70.18%`**、预估 Prompt Cache 命中 **`84.98%`**）、Plan-Act-Verify 禁忌与证据自检闭环、多模型分级路由（预估降本 `22.19%`+）及线上脱敏 `agent_runs` 回放门禁脚本。
- **实时计量配额引擎（零商业定价耦合 · `metering.py` / `api/metering.py` / `MeteringQuotaPanel.vue`）**：
  - 新建强制 RLS `usage_ledger` 并扩展 `tenant_quotas` 7 列，通过 `FOR UPDATE` 行锁实现原子计量、滑动窗口统计、全量知识库字节核算与可热配置软预警/硬熔断，在 `/admin` 新增「用量与配额」运维驾驶舱。

### Verification
- Migration `0037` 双库 `0036 ↔ 0037` 可逆验证通过、`ruff` 0 错、`check_api_docs.py` **197/197 端点零漂移**、后端全量 `pytest` **1143 passed**、`replay_agent_runs.py` 4/4 PASS、前端 `vue-tsc` + `vitest` **177 passed** + PWA 构建通过；
- 独立 Strict Code Review（`v120-reviewer`）检出 2 P0 / 7 P1 / 4 P2 并 100% 清零；真机浏览器 QA 4/4 PASS（`console.error = 0`、登录后 HTTP `>= 400 = 0`）。

---

## [1.1.8] - 2026-12-26

### Added（高频效率、移动端容错、桌面分发与 SLO 加固 · 第一纪元收官）
- **批量打标/改圈层与智能查重无损合并（`person_batch.py` / `persons_batch.py`）**：新增 `POST /api/persons/batch`、`GET /api/persons/duplicates`、`POST /api/persons/merge`（挂载于 `persons.router` 之前，升序 `FOR UPDATE` 防死锁，单事务无损迁移 14 张子表并重算身份标签与统计，严格过滤软删除）。
- **前端高效检索与离线容错**：新建零依赖 `pinyin.ts` 拼音首字母检索与 `<mark>` 高亮；`PersonsListPane.vue` 新增多选批量栏、查重合并弹窗与大列表窗口虚拟滚动；新建 `OfflineDraftBanner.vue` 挂载于 `AppShell`，断网草稿并发安全重投。
- **桌面分发 CI + ClawBot 免打扰 + `/admin` SLO 面板**：新增 `.github/workflows/desktop-sync-release.yml` 自动打包 Win/Mac 桌面小助手并在设置页提供一键下载卡片；`notify.py` 新增腾讯 ClawBot 推送（fail-closed + 异步 DNS SSRF 校验）与 `BUSINESS_TZ` 跨午夜免打扰持久化队列（每 5 分钟自动补发）；新增 `slo.py`、`GET /api/admin/slo/health`、`main.py` 请求耗时采样中间件与 `/admin`「SLO 健康」面板（含 PG 缓存命中率、慢查询与零扫描索引体检）。

### Verification
- `ruff` 0 错、`check_api_docs.py` **185/185 端点零漂移**、后端全量 `pytest` **1076 passed**；桌面端 `pytest` **21 passed** + `build_package.py --dry-run` 通过；前端 `vue-tsc` 0 错、`vitest` **30/30 files / 174 passed**、`vite build`（PWA）通过；
- 独立 Strict Code Review（`v118-reviewer`）检出 1 P0 / 7 P1 / 5 P2 并 100% 清零；真机浏览器 QA 4/4 PASS（`console.error = 0`、登录后 HTTP `>= 400 = 0`）。

---

## [1.1.7] - 2026-12-26

### Added（30 天软删除回收站 + 5 秒撤销 + 严格隔离新手样板间 + 月度维护简报 · Migration `0036`）
- **Migration `0036` & 全链路软删除防护**：`persons` / `facts` / `events` / `todos` / `products` / `ledger` 6 张核心业务表新增 `deleted_at`、`is_sample` 与 12 条部分索引（开发库与测试库双库 `0035 ↔ 0036` 可逆验证通过）；全站列表/详情/今日/日历/导出/RAG 查询统一过滤 `deleted_at IS NULL`；`jobs/daily.py` 调度 30 天到期清理并防父表级联误删活跃子记录。
- **30 天回收站 + 5 秒撤销 + 严格隔离样板间**：新增 `GET /api/trash`、`POST /api/trash/{entity_type}/{entity_id}`、`POST /api/trash/{entity_type}/{entity_id}/restore`、`POST /api/workspace/sample/load`、`GET /api/workspace/sample/preview-clear`、`DELETE /api/workspace/sample`、`GET /api/workspace/monthly-summary` 共 7 条端点；`clear_sample_workspace` 与预览共享同一可删判定并针对 10 张关联表做 CASCADE 保护，100% 不触碰用户真数据；前端新增 `UndoToast.vue`（5 秒撤销）与 `TrashSampleSection.vue`（挂载于设置页「隐私与协助」：月度维护简报、样板间载入与预览清空弹窗、30 天回收站还原）。

### Verification
- Migration `0036` 双向可逆验证通过、`ruff` 0 错、`check_api_docs.py` **181/181 端点零漂移**、后端全量 `pytest` **1045 passed**；前端 `vue-tsc` 0 错、`vitest` **28/28 files / 169 passed**、`vite build`（PWA）通过；
- 独立 Strict Code Review（`v117-reviewer`）检出 3 P0 / 3 P1 / P2 并 100% 清零+补齐回归单测；真机浏览器 QA PASS（样板间载入/预览/清空后真实档案 100% 保留，`console.error = 0`、登录后 HTTP `>= 400 = 0`）。

---

## [1.1.6] - 2026-12-26

### Added（评测飞轮自动化 + 一键双风格跟进话术）
- **评测飞轮自动化（`data_hub.py` / `admin_hub.py` / `/admin`）**：新增 `user_edits` 高频纠偏聚类（仅投影非敏感列 + 严格 ASCII 枚举防 PII 泄漏）与一键幂等升格接口（`GET /api/admin/hub/eval-candidates`、`POST /api/admin/hub/eval-candidates/promote`），并在 `/admin` 数据与评测面板展示候选池与一键升格按钮。
- **Cross-Encoder Rerank 对比通道 & 台账自动写入**：`rerank.py` 新增可插拔 `HttpCrossEncoderProvider` 与 `compare_rerank_channels`（含 SSRF 校验、超时夹紧、非有限分数过滤与优雅回退）；`backend/scripts/run_eval.py` 新增 `--append-ledger` 参数自动追加实验台账行。
- **一键双风格跟进话术（`followup_script.py` / `FollowupScriptSheet.vue`）**：新增 `POST /api/persons/{person_id}/followup-script` 与 `POST /api/persons/{person_id}/followup-script/adopt`（原子 JSONB 采纳统计），结合 `persona_tags`、近况与在售商品生成「温和寒暄 / 自然推品」双风格话术并严格执行 M4 禁忌 0 穿透（含「对/对于 XX 过敏」词干剥离）；同步挂载于人物档案页与今日页待联系卡片。

### Verification
- `ruff` 0 错、`check_api_docs.py` **174/174 端点零漂移**、后端全量 `pytest` **1022 passed**；前端 `vue-tsc` 0 错、`vitest` **26/26 files / 163 passed**、`vite build`（PWA）通过；
- 独立 Strict Code Review（`v116-reviewer`）检出 0 P0 / 6 P1 / 5 P2 并 100% 清零+补齐回归单测。

---

## [1.1.5] - 2026-12-26

### Added（【评测驱动第 2 轮】RAG + 知识库 + 记忆清洗迭代）
- **混合 RRF 检索与前置硬过滤（`rag.py`）**：升级 BM25 词法 + pgvector 稠密向量 RRF 融合检索，新增 Query 意图改写与价格/在售/查询侧隐性禁忌硬过滤（`COALESCE` 区间严滤 + `糖/乳制品/海鲜/过敏不耐` 映射零穿透），修复 `_keyword_search` 20 条硬截断与向量命中漏召回；新增 `catalog_chunks` 自动增量重索引任务（`jobs/catalog_reindex.py`）。
- **通用知识库扩充与 `v9_extract.md`**：`general_knowledge.py` 扩充至 32 条商务礼仪/茶酒/节令知识；新建 `backend/prompts/v9_extract.md`（保留 `v8_extract.md` 不动），修复否定反转 Bad Case #3 并在生产抽取路径启用原句证据校验。
- **语义去重与半衰期整理（`memory_cleanup.py`）**：新增 RLS 安全事实语义去重（含正负极性保护与数值差异保护，绝不衰减/撤销禁忌、永久及高风险事实）并挂入 `jobs/daily.py`。
- **评测验证与台账**：实跑 `rag` / `preference` / `extraction` 套件入库 PG（runs #29–#36，花费 <¥0.05）并写入 `docs/评测记录/AI引擎迭代实验台账.md`：`rag Recall@5 1.0000 (+0.0741)`、`MRR 0.9259 (+0.0617)`、`preference Recall@3 1.0000`、`extraction v9 pass@1 1.0000`，Taboo Veto 恒为 **`0.0%`**。

### Verification
- `ruff` 0 错、`check_api_docs.py` **170/170 端点零漂移**、后端全量 + 回归复验 **993 passed**；
- 独立 Strict Code Review（`v115-reviewer`）检出 0 P0 / 4 P1 / 5 P2 并 100% 清零+补齐 6 条回归单测。

---

## [1.1.4] - 2026-12-26

### Added（【评测驱动第 1 轮】Harness 提速翻倍 + Prompt 精准度迭代）
- **全景复合工具 `keeper_person_brief`**：新增 `GET /api/assistant/persons/{person_id}/brief`（RLS 404 跨用户隔离）与 `harness/keeper-tools/index.js` 只读复合工具，单次调用拉齐档案、身份标签、禁忌、近 12 个月往来聚合与关系温度，将 4–5 跳压至 1–2 跳。
- **真逐字增量流式 + 停止生成 + 3 次熔断**：接入 `dsh` `session.delta` 逐字 SSE 流式（实测温启 **TTFT `682ms` < 1s**）；前端 `AssistantChatView.vue` 新增「停止生成」按钮与按请求隔离 `AbortController`，后端 `SIGUSR2` 协同取消并自动清理会话文件零进程泄漏、记录 `stop_reason="aborted"`；新增 `ToolCircuitBreaker` 连续 3 次同工具失败熔断并返回稳定错误码 `TOOL_CIRCUIT_OPEN`。
- **Prompt v4/v5 迭代与评测实验台账**：新建 `backend/prompts/v4_harness_task.md`（`assistant_stream` v3→v4）与 `backend/prompts/v5_assistant.md`（`conversation` v4→v5，旧版不动）；实跑 `harness` Live + Judge + Pairwise 入库 PG（runs #37–#39，总计 ¥0.58）并建立 [`docs/评测记录/AI引擎迭代实验台账.md`](./docs/评测记录/AI引擎迭代实验台账.md)：`pass@1` 从 **`0.7857 → 1.0000`（28/28）**，Judge 从 **`3.54 → 4.59`**，p95 延迟 **`-19.8%`**，Taboo Veto **`0.0%`**。

### Verification
- `ruff` 0 错、`check_api_docs.py` **170/170 端点零漂移**、`node --check harness/keeper-tools/index.js` 通过、后端 `pytest` **975 passed**、前端 `vue-tsc` + `vitest` **159 passed** + PWA 构建通过；
- 独立 Strict Code Review（`v114-reviewer`）检出 0 P0 / 3 P1 / 4 P2 并 100% 清零+补齐回归单测。

---

## [1.1.3] - 2026-12-26

### Added（全站 Apple 级微交互与动效体系 · 9 项零重依赖动效）
- 纯 CSS + 轻量 Vue Composables 实现并严格遵守 `@media (prefers-reduced-motion: reduce)`：
  1. **Safe Triangle 安全三角防误触**：新建 `frontend/src/composables/useSafeTriangle.ts` 保护日历悬浮预览气泡与斜向鼠标移动；
  2. **Spring Physics**：在 `tokens.css` / `motion.css` 注入 CSS `linear(...)` 阻尼弹簧曲线与 `cubic-bezier` 回退；
  3. **Sliding Pill**：`AppShell`（桌面侧栏/移动底栏）、`KSegmented`、`KTabs` 接入 `ResizeObserver` 驱动弹性滑动胶囊；
  4. **FLIP 列表平滑重排**：`TodayView` 接入 `<TransitionGroup name="k-flip-list">` 与离场几何锁定，消除列表跳动；
  5. **View Transitions 路由转场**：`router/index.ts` 版本化 `activeToken` 接入 `document.startViewTransition` 并带降级与防并发卡死兜底；
  6. **Sheet 弹性开合退场**（`KSheet.vue`）、**Checkmark SVG 弹簧画勾**（`KCheck.vue`）、**Tactile Press 触感微缩**（`.k-tactile`）与 **Shimmer 微光骨架屏**（`KSkeleton.vue`）。

### Verification
- `vue-tsc --noEmit` 0 错、`vitest` **25/25 files / 159 passed**、`vite build`（PWA）通过；
- 独立 Strict Code Review 检出 2 P0 / 3 P1 / 1 P2 并 100% 清零+补齐回归单测；真机浏览器 QA 5/5 PASS（`console.error = 0`、登录后 HTTP `>= 400 = 0`）。

---

## [1.1.2] - 2026-12-25

### Added（日历 × 今日 × 待办三端打通 + 类苹果闹钟/日历重复规则 · Migration `0035`）
- **Migration `0035` & 后端重复规则引擎**：
  - `todos` 新增 `rrule`、`lunar`、`recur_end_on`、`parent_todo_id`、`due_time` 及部分索引 `ix_todos_parent_todo_id`；`todo_templates` 新增 `rrule DEFAULT 'FREQ=DAILY'`、`person_id`（开发库与测试库双库可逆验证通过）；
  - 新建 `backend/app/services/recurrence.py`（零 `fastapi` 依赖，基于 `python-dateutil` + `lunar-python`），统一支持日/工作日/周多选/月(含月末夹紧)/年(公历与农历闰月安全锚点) 及 `COUNT`/`UNTIL`/`recur_end_on`，并替换 `event.py` 原始 `rrulestr` 消除 DoS 与 `UNTIL=...Z` 崩溃风险；
  - 勾选重复待办保留历史已完成记录，并通过 `SELECT ... FOR UPDATE` + `pg_advisory_xact_lock` 并发安全地自动生成下一期 `next_todo`；支持 `PATCH /api/todos/{id}` `scope="single"|"all"` 系列同步编辑。
- **前端统一新建与三端秒同步**：
  - 新建 `frontend/src/stores/schedule.ts` 统一日历、今日与待办本地状态，零 `await load()` 列表跳动；
  - 新建苹果闹钟同款 `RecurrencePicker.vue` 与统一 `ScheduleEditSheet.vue`（顶部切待办/日程，内置重复规则、时间、人物与常驻固定待办），移除设置页冗余模板 CRUD 表单（保留行业场景包一键套用）；
  - `CalendarView.vue` 升级月/周/日程三视图、日期格 `+` 新建、拖拽改期（重复项弹窗选改单次或全部）与侧栏直接勾选/编辑/删除。

### Verification
- Migration `0035` 升级/回滚/再升级通过、`ruff` 0 错、`check_api_docs.py` **169/169 端点零漂移**、后端 `pytest` **962 passed**；
- 前端 `vue-tsc` 0 错、`vitest` **135 passed**、`vite build`（PWA）通过；
- 独立 Strict Code Review 检出 2 P0 / 6 P1 / 7 P2 并 100% 清零+补齐回归单测；真机浏览器 QA 5/5 PASS（`console.error = 0`、登录后 HTTP `>= 400 = 0`）。

---

## [1.1.1] - 2026-12-25

### Added（微信聊天记录 100% 合法导入 + 数据可携带导出全链路）
- **后端合法聊天导入与快捷同步**：
  - 新建 `backend/app/services/chat_export_parser.py`（零 `fastapi` 依赖），支持最高 100,000 字 / 5MB 文件解析（微信多选复制文本及 `.txt / .json / .csv / .html` 开放格式），支持 `self_names` 区分 `me`/`other` 与 `said_at` 时间戳解析，自动分片接通降噪与直写 `confirmed` 链路；
  - 新增 `POST /api/ingest/chat-export`（同时支持 JSON 与 `multipart/form-data` 文件上传，强制体大小防 DoS）与 `POST /api/sync/ingest-quick`（复用 `X-Sync-Token` 最小权限鉴权，免 Cookie/CSRF，供 iOS 快捷指令与桌面全局热键 2 秒快投文本/截图）。
- **后端合法数据导出（数据可携带权）**：
  - 新建 `backend/app/services/data_export.py`（零 `fastapi` 依赖，严格 RLS，全列防 CSV 公式注入）；
  - 升级 `GET /api/persons/{person_id}/export?format=md|json` 为单人完整私域记忆档案附件导出（含 `persona_tags`、分层事实、禁忌、往来、事件与近期沟通摘要）；
  - 新增 `GET /api/settings/export-data?format=json|md&redact=false|true` 全量个人数据可移植备份导出，`redact=true` 经 `redactor` 递归确定性剥离实名/手机/微信/身份证等 PII。
- **桌面端 `desktop-sync` 升级**：
  - 修复 `engine.py` 调用 `scan_incremental()` 漏传 `watermarks` 缺陷及 `@chatroom` 计数饿死私聊问题；
  - 新建 `desktop-sync/keeper_sync/clipboard_catcher.py`，提供 OS 原生剪贴板读取与 `Cmd/Ctrl+Shift+K` 全局热键（非阻塞后台线程 + 并发防抖），直推 `/api/sync/ingest-quick`，零 SQLCipher/内存 Hook。
- **前端与手机端 PWA Level 2**：
  - `IngestPanel.vue` 新增「微信记录导入」Tab（超长粘贴 + 拖文件 + 实时消息数/发言人「我」勾选预览 + `AutoUpdateBanner`）；
  - `vite.config.ts` 升级 PWA `share_target` 至 Level 2（`POST multipart/form-data` + 120s TTL + 登出清理防跨账号泄漏）；
  - `SettingsView.vue` 新增「iOS 快捷指令 3 步一键向导」与「一键导出个人数据（含脱敏开关）」；`PersonDetailView.vue` 更多菜单新增单人 Markdown/JSON 档案导出。

### Verification
- `uv run ruff check .` 0 错、`check_api_docs.py` **169/169 端点零漂移**、后端 `pytest` **922 passed**；
- 前端 `vue-tsc` 0 错、`vitest` **115 passed**、`vite build`（PWA）通过；桌面端 `pytest` **21 passed**、`ruff` 0 错；
- 独立 Strict Code Review 检出 0 P0 / 6 P1 / 7 P2 并 100% 清零+补齐回归单测；真机浏览器 QA 4/4 PASS（`console.error = 0`、登录后 HTTP `>= 400 = 0`）。

---

## [1.1.0] - 2026-12-24

### Added（核心新功能 · Migration `0033`–`0034`）
- **极简直写与整批软撤销（Migration `0033`）**：
  - `facts` / `events` / `ledger` 新增 `extraction_log_id` 外键并扩展 `status` CHECK 约束支持 `'revoked'`，抽取结果直写 `confirmed` 态并支持单条或整批软撤销，同时脱敏回写 `extraction_logs.user_edits`；
  - 新建抽取 Prompt `backend/prompts/v8_extract.md`（保留 `v7` 回滚），强化极简直写与身份标签抽取规则。
- **人物身份小标签与偏好加权融合（Migration `0033`）**：
  - `persons` 新增 `persona_tags jsonb`（含 GIN 索引），提供预设、增删改与自动抽取合并接口，列表支持胶囊筛选；
  - 新增 `PreferenceFusionConfig` 与 `PERSONA_PRIOR_MAP`，将个人事实、人群先验加权、Embedding 与 Rerank 融合，严格保留四道硬拦截并透出双依据推荐拆解。
- **通用知识库工具与自然聊天路由**：
  - 新增 `backend/app/services/general_knowledge.py` 与 Harness 工具 `query_general_knowledge`；
  - 新建 `backend/prompts/v3_harness_task.md` 与 `backend/prompts/v4_assistant.md`，支持跨场景礼赠/沟通通用知识自然问答。
- **需求感知引擎 `R1–R8` 与静默观察（Migration `0033`）**：
  - 新建 `perception_states` 业务表（强制 RLS）与 `backend/app/services/perception.py`，落地 `R1–R8` 需求感知与关系温度降温确认、T3 轻问话术、静默观察重评；
  - 新建 `backend/prompts/v4_reminder.md` 并加越界黑名单词后置校验，`facts` 增 `scene_role` 与 `ends_at` 支撑场景衰减兜底。

### Added（数据中台、安全脱敏与统一评测中台 · Migration `0034`）
- **数据中台与 24h 只读排障审计**：
  - `agent_runs` 新增 `cache_read_tokens`、`llm_steps`、`first_step_ms`、`stop_reason` 4 列；新建 `telemetry_daily_rollups` 与 `support_access_grants`（均强制 RLS）并扩展 `admin_audit_logs.ck_admin_audit_action` 支持 `'support_inspect'`；
  - 新增 `backend/app/services/data_hub.py`（逐租户预聚合、Prompt Git 真源只读盘点）、`redactor.py`（服务端确定性 PII 脱敏，覆盖手机号/邮箱/身份证 `X`/微信号等）、`support_access.py`（`SET TRANSACTION READ ONLY` + `try...finally` 强制审计 + 错误文本脱敏）；
  - 新增 21 条 API（覆盖数据中台、评测中台、匿名 Bad Case 池、24h 只读排障与 C 端 👎 反馈/授权开关），全站端点扩至 **166 条**。
- **5 套件统一评测引擎与组件横评（`backend/eval_engine/`）**：
  - 新建 5 张 `RLS_EXEMPT` 评测表（`eval_datasets`、`eval_cases`、`eval_runs`、`eval_case_results`、`eval_bad_case_reports`，零 `user_id` 匿名 30d TTL）；
  - 完成 `sensing`、`preference`、`rag`、`extraction`、`harness` 5 大套件及组件横评矩阵，28 条真实/离线对比实验入库本地 PG `eval_runs`（`run_id 1..28`，真实 API 总费用 **¥0.259 CNY**）：
    - `sensing`（`v1 → v2`）：`0.7500 → 0.9062`（+7 improved）
    - `preference`（`tags-off → tags-on`）：`0.5500 → 0.9500`（+8 improved, `taboo=0%`）
    - `rag`（12 组矩阵含 `BAAI/bge-m3` 116 次调用）：`synthetic 0.8571 → live bge-m3 0.9286`（`taboo=0%`；`RERANK_API_KEY` 未填已优雅降级为 heuristic rerank）
    - `extraction`（`v7 → v8` 真实 DeepSeek 36 次调用）：`0.4000 → 0.9500`（+11 improved）
    - `harness`（`v2 → v3`）：离线 `k=3` `0.6071 → 1.0000`；真实 DeepSeek + `--with-judge --with-pairwise`（132 次调用）`0.4286 → 0.7857`（`taboo=0%`）

### Changed（全站 Apple HIG 双主题 UI 重构）
- 新增 `frontend/src/styles/tokens.css` 落地浅（`#F5F5F7/#FFFFFF`）/深（`#000000/#1C1C1E`）双主题 Design Tokens，兼容迁移旧 `paper/night` 主题状态；
- 重构 C 端 4 大核心页（今日页需求感知分档与降温确认/静默观察抽屉、联系人筛选与档案身份标签/温度/双依据推荐卡、AI 助理 👎 脱敏上报弹窗、设置页深色模式与 24h 只读协助开关），去除全局与今日页 `pending` 角标压迫感；
- 重构 `/admin` 为 4 大中台面板（`DataHubPanel`、`EvalHubPanel`、`BadCasePoolPanel`、`SupportAuditPanel`）及 `LegacyOpsPanel` 运维抽屉，提供只读 Prompt 表、四象限 Diff、HITL Veto 门禁签核、MD/防公式注入 CSV/JSON 导出与只读诊断抽屉。

### Fixed（独立 Code Review 缺陷清零与浏览器 QA 修复）
- **P0 修复（3 项）**：服务端 `signoff_run()` 强制校验 Veto/禁忌门禁；对齐 `extraction_logs.user_edits` 键名与 `category_diffs`/`layer_diffs` 结构（兼容 `list`/`dict`）；修复 `eval_engine/runner.py` HTTP 导入扁平载荷与 `external_run_id` 去重一致性。
- **P1 修复（8 项）**：`redactor.py` 补末尾 `X/x` 身份证与纯数字微信号脱敏；`support_access.py` `try...finally` 必写审计并脱敏错误文案；`daily.py` 同时 rollup 昨日与今日；`perception.py` 线上补传高轮次冲突特征触发 R4；Bad Case 查询/拉取过滤过期记录；前端 `recomputePerception(day?)` 透传 `day`；对齐 `ExtractionBatchRevokeOut` 字段名；`run_eval.py` 自动回退读取 `settings.database_url`。
- **P2 修复（9 项，含本次 `v1.1.0` 升版）**：对齐 `BadCaseToolTraceItem.ms`、`diff_runs` 同套校验与独有用例计数、导入幂等防重复与 `IntegrityError` 捕获、收窄 `_ADVICE_TABOO_NEGATION_PREFIX` 与 `recency_hours` 基准、`list_today_perception` 先统计后截断、修复 `first_step_ms_p95` 二次聚合偏差、CSV 公式注入 `lstrip()` 加固、`/admin/support/grants` 返回 `consent_required`、以及 `PersonsListPane.vue` 身份标签筛选胶囊改 `flex-wrap` 自动换行。

### Verification（v1.1.0 全量验收门禁）
- Alembic `0034 (head)` · **39 表（30 强制 RLS + 9 `RLS_EXEMPT`）** · `ruff` 0 错 · `check_api_docs.py` **166/166 零漂移**
- 后端 `pytest -q`：**887 passed, 0 failed**（含 `test_rls_metadata.py`、`test_architecture.py`、`test_v110_qa_regressions.py`、`test_eval_engine.py`）
- 前端 `vue-tsc --noEmit` 0 错 · `vitest` **13/13 文件, 93/93 passed** · `vite build` 零报错零警告
- 真机浏览器 QA：**6/6 全 PASS**（`console.error` / `pageerror` **0 条**，登录后 `>=400` 请求 **0 条**，QA 种子账号已 `--purge` 清场）

---

## [v1.0.8] - 2026-12-20

### Fixed & Polished（商业化门面清零、弹窗裁切根治与每日固定待办可控化 · ADR-016）
- **P0 桌面弹窗裁切根治与主链路补齐**：
  - 修复 `frontend/src/styles.css` 中 `@keyframes k-sheet-center-in` 的 `transform: translate(-50%, -50%)` 与 Tailwind v4 独立属性 `translate: -50% -50%` 叠加导致 `+ 投喂` 等居中弹窗在 `1440×900` 视口顶部溢出裁切的根因；
  - 左侧栏新增常驻「待确认」快捷入口（实时同步 `todayBadge.pendingCount`），今日页 0 待确认时保留温和灰态入口卡片，保持“投喂 → 确认 → 查看”认知完整；
  - 修复 `KEmpty.vue` 漏接 `#action` 插槽导致 `/products` 空态居中按钮消失的缺陷。
- **每日固定待办模板完整 CRUD + 场景包一键导入**：
  - 新增 `frontend/src/components/TodoTemplatesSheet.vue`，在「今日」页待办区右上角（「固定待办」）与「设置 → 提醒与推送」提供每日固定待办的新增、行内编辑标题/备注、启停开关，以及 3 套场景包一键导入（私域零售日常包 / 直播运营日常包 / 独立顾问日常包），彻底解决修改当日待办后次日又变回旧模板的痛点；
  - 清洗 `backend/app/services/todo.py::DEFAULT_TEMPLATES` 为通用私域商英语境。
- **全站开发黑话清洗与自然人话规范（`v2_harness_task.md`）**：
  - 新建 `backend/prompts/v2_harness_task.md`（保留 `v1_harness_task.md` 回滚，升 `assistant_stream.PROMPT_VERSION = "v2"`），严禁模型输出英文枚举（`core`/`new`/`pool`/`hold`）及工程师术语（基线/拉温度分/行动落点）；
  - 清洗 `/login`（改「先逛逛演示体验」+ 3 步价值副标题）、`/` 对话页（根据真实联系人动态生成推荐提问、隐藏步骤 `ms` 毫秒数）、`/persons/:id`（「导出档案」收进 `⋯` 更多菜单、修复 0 事实误显「有新事实，更新中」、全站统一「TA 付我 / 我付 TA」、往来类型订单/付款置前）、`/settings`（高级推送通道折叠、模型与 Prompt 版本收进折叠诊断信息、外观与关于页去除主播及 PRD 原文）。
- **视觉细节修复**：
  - `CalendarView.vue` 基于浏览器原生农历历法 `Intl.DateTimeFormat('zh-CN-u-ca-chinese')` 在每个月历格渲染真实农历小字（初一显月份如「腊月」）；
  - `PersonsListPane.vue` 修复窄栏「泛客池」强制折行。

---

## [v1.0.7] - 2026-12-20

### Performance & Reliability（DeepSeek Harness 亚秒级冷启动与常驻保活 · ADR-015）
- **轻量化 `sdk-minimal` Profile 与 Cordis 补丁修复**：
  - 将 `backend/app/services/harness.py` 启动参数由 `--profile sdk` 切至官方轻量 `--profile sdk-minimal`；
  - 修复 `harness/cordis.patch.yml` 旧版 `- disable:` 无效语法（此前导致 `dsh` 报 `id is required for non-insert patches` 静默忽略、17 个本机工具泄漏加载），改为规范 `- id: <id>` + `disabled: true`，激活插件数由 ~90 个压减至 **19 个**（`--dump-config` 0 warning）。
- **零外网阻塞初始化与 Node 22 V8 字节码编译缓存**：
  - 在 `harness/cordis.patch.yml` 中为 `llm-deepseek` 显式配置静态 `models` 清单，消除 `initialize` 阶段同步请求 `https://api.deepseek.com/models` 的网络阻塞；
  - `harness.py::_env()` 注入 `NODE_COMPILE_CACHE`，`backend/Dockerfile` 构建期预热 `/harness/.compile-cache`，全新空 `DSH_HOME` 冷启实测 **`0.283s`**、命中缓存 **`0.231s`**（较早期 26s 提速 ~110×），单进程常驻 RSS 由 **213.1 MB 降至 95–99 MB（-54%）**。
- **启动即预热 + 2G ECS 常驻保活**：
  - `backend/app/main.py` 在 `lifespan` 启动时自动后台预热主账号 Harness 进程；`docker-compose.2g.yml` 开启 `HARNESS_PREWARM=true` 与 `HARNESS_IDLE_TTL_S=3600`（1 小时保活），实现用户首轮 **0ms 启动等待**。

---

## [v1.0.6] - 2026-12-19（原内部 `v1.5.0`）

### Added（Week 2 · 商业化上线冲刺：风控 / 转化 / 留存 / 运营 / 安全 / 运维闭环）
- **租户级 AI 配额闸门与一次性邀请码自助注册（Day 8 · Migration `0031`）**：
  - 新增 `tenant_quotas` 与 `ai_usage_daily` 双租户表（均开 `ENABLE + FORCE RLS` + `keeper_app` 授权）及 `invite_codes` 一次性邀请码表，审计动作扩展 `create_invite` / `revoke_invite` / `update_quota`；
  - 在 `ingest`（图/文/语音）、`conversation`、`assistant_stream` 全入口落 **80% 软预警 + 100% 硬拦截（HTTP 429 `QUOTA_EXCEEDED`）**，提供 `GET /api/settings/quota` 与设置页用量面板；
  - 新增 `POST /api/auth/register`（`FOR UPDATE` 行锁防并发复用 + IP 限流 + 自动激活套餐配额）与 Owner `/api/admin/invites` 生成/作废接口；登录页支持「账号登录 / 凭邀请码注册」切换。
- **老客名单 Excel/CSV 批量导入与新手 3 步开箱引导（Day 9）**：
  - 新增 `GET /api/persons/import/template`、`POST /api/persons/import/preview`（零写库，支持中文农历生日与已有档案昵称/别名查重）与 `POST /api/persons/import/confirm`（单事务非破坏性合并/新建/跳过）；
  - 前端新增懒加载抽屉 `PersonImportSheet.vue` 与「今日」页 0 联系人 3 步开箱引导卡（入档后自动隐身）。
- **AI 抽取脱敏反馈回写、簇级递进负反馈与农历节令推品加权（Day 10）**：
  - `services/confirm.py::record_extraction_feedback` 脱敏聚合 `counts` / `by_category` / `category_diffs` / `layer_diffs`（严禁落原文与人名）；
  - `services/preference_inference.py` 接入 `lunar-python` 真实农历节令窗口（春节/中秋/端午/换季节气，剔除泛词「礼盒」误抬）与簇级递进负反馈（忽略 2 次 `-0.08`、≥3 次 `-0.15`），严格位于 M4 四道硬闸门之后；
  - `scripts/eval_rag.py` 新增 `--eval-retention` 离线回放对比（Top-1 `0.0% → 100.0%`，禁忌误推 `0.0%`）。
- **Owner 商业运营与 AI 成本驾驶舱（Day 11）**：
  - 新增 `GET /api/admin/commercial-metrics`、`PATCH /api/admin/users/{user_id}/quota`、`GET /api/admin/commercial-metrics/export`（全单元格防公式注入转义、严守零隐私原文边界与零 RLS 旁路）；
  - `AdminConsoleView.vue` 新增「运营与成本」「邀请码」双页签及「调整 AI 配额」抽屉。
- **商业级安全渗透加固与生产网关收紧（Day 12）**：
  - 强化 Webhook SSRF 防护（域名白名单 + 禁非 443/凭证 + 发送前 DNS 解析拦内网/回环/云元数据 IP + `follow_redirects=False`）；
  - 全仓 CSV/XLSX 导入导出防公式注入（`app/core/sanitize.py`）+ XLSX 解压体积/成员数上限防 ZIP 炸弹；
  - `APP_ENV=prod` 下关闭 `/docs`、`/redoc` 与 `/openapi.json`；升级 `Caddyfile` 支持 `encode zstd gzip`、`/assets/*` 不可变缓存及 `HSTS / CSP / X-Frame-Options / nosniff / Referrer-Policy / Permissions-Policy`。
- **登录限流持久化与商业化运维手册（Day 13 · Migration `0032`）**：
  - 新增 `rate_limit_buckets` 表持久化登录/注册 IP 限流窗口，发版重启不丢安全限流；`lifespan` 启动日志输出完整 `runtime posture` 安全态势；
  - 编写 `docs/运维与交接/生产上线与商业化运营手册.md`，更新 `verify_backup.sh` 覆盖 31 表 / 27 RLS 表并实跑 `backup.sh` + 恢复演练通过。

### Fixed（Day 14 Hydrogen 真机复测闭环）
- 修复设置页 AI 额度面板套餐档位徽章未渲染（`SectionHeader` 插槽名 `#right` → `#action`，`DEF-01`）；
- 优化老客名单预览角色中文化展示（`DEF-02`）与区分「命中已有档案（默认合并）」和「表内重复（默认跳过）」文案（`DEF-03`）；
- 保持 `assistant_stream.stream_events(user_id, text)` 向后兼容签名，将 80% 配额软预警 `notice` 事件前置在 `_to_sse` 发出。

### Verification（v1.0.6 全量回归门禁）
- Alembic `0032 (head)` · `ruff` 0 错 · `check_api_docs.py` **133/133** 无漂移
- 后端 `pytest -q` **791 passed** · `eval_rag.py`（Recall@1 `88.9%` / Recall@3 `100.0%` / MRR `94.4%` / 跨层噪声 `0.0%` / 禁忌误推 `0.0%` / Day 10 回放 `100.0%`）
- 前端 `vue-tsc` 0 错 / `vitest` **87 passed** / `vite build` 通过 · `desktop-sync` **8 passed** + ruff 0 错
- Hydrogen 全站真机 Chromium 复测（桌面 `1440×900` + 手机 `390×844` · 10 模块 0 console/page/5xx 错误 · 0 溢出 · 189 次 API 平均 `21ms` / P95 `64ms`）· Playwright E2E **16/16** 通过并 `--purge` 清场

---

## [v1.0.5] - 2026-12-19（原内部 `v1.4.0`）

### Performance & Architecture（Week 1 · 商业化性能与架构打磨，0 新增功能）
- **批量确认 2,000× 提速与后台并发护栏**：
  - 重构 `services/confirm.py::batch_confirm` 为单事务批量更新 + 批量派生标签 + 按去重 `person_id` 触发综述/偏好刷新 + `rag.schedule_index_facts_batch` 后台每批 20 条调用 Embedding；200 条批量确认实测从 **~110,000 ms 降至 53.4 ms**；
  - 新建 `app/core/http.py` 全局复用 `httpx.AsyncClient`（keep-alive + HTTP/2 自动探测 + 429/5xx 抖动退避），接入 `vision`/`embedding`/`rerank` 并在 FastAPI `lifespan` 优雅关闭；
  - 升级 `app/db.py` 连接池（`pool_size=10, max_overflow=10, pool_recycle=1800, pool_timeout=15`）并引入 `asyncio.Semaphore(4)` 后台抽取/刷新并发护栏。
- **高频只读 SQL 瘦身与 Prompt 治理**：
  - 合并 `temperature._is_stale()`（3→1 SQL）、`temperature._amounts()`（2 扫表→1 SQL 聚合）、`today._pending_block()`（4 COUNT→1 SQL）、`person.get_person_detail()`（9→4 SQL）及 `list_persons()` 首页免 `COUNT(*)`；
  - 将 Harness 主任务头 `_TASK_HEAD` 抽出至 `backend/prompts/v1_harness_task.md`（纳入 `PROMPT_VERSION="v1"`、写入 `keeper_temperature` 核查 SOP 并在设置页透出）；
  - 为 `profile.rebuild_tags` / `reminder.to_todo` / `facts.create_manual_fact` 强制关键字参数护栏；`assistantDisplay.ts` `create_todo` 直达 `/today`。
- **前端架构瘦身、SWR 瞬开缓存与档案级交互手感**：
  - 拆解 ~2128 行 `PersonDetailView.vue` 为 4 个高内聚子组件（`PersonTemperatureCard`、`PersonRecommendSection`、懒载 `PersonEditSheet`/`PersonLedgerSheet`）与动态导出模块；`AppShell` 懒载 `IngestPanel`/`SearchSheet`，`vite.config.ts` 拆出 vendor 包（`index.js` `278.97 kB → 33.15 kB`，`PersonDetailView` `76.22 kB → 43.20 kB`）；
  - 新增 `today`/`persons`/`products` Pinia SWR 内存缓存（切页 38–48ms 瞬开零白屏，登出/401 自动清空）；
  - 升级纸/夜档案美学骨架屏 `KSkeleton`（5 变体）、待办勾选/标签置顶删/软建议忽略 0ms 乐观更新（失败自动回滚）及克制微动效（全量尊重 `prefers-reduced-motion`）。
- **QA-001 ~ QA-008 全量闭环与运维加固**：
  - 闭环全部 8 项真机审计缺陷（四类 pending 统一口径、移动端隐藏列表不挂载与局部静默刷新、重复传图状态、并行加载、全量 `≥44px` 移动端触控热区、逾期印章红、搜索防抖）；
  - 新增 10 并发压测脚本 `backend/scripts/load_test.py`；修复生产 Docker 镜像 `uv run --no-sync` 离线启动隐患并显式锁定 `--workers 1`。

### Verification（验证基线）
- Alembic `0030 (head)` · `ruff` 0 错 · `check_api_docs.py` **122/122** 无漂移
- 后端 `pytest` **754 passed** · RAG 离线评测 `Recall@1=88.9% / Recall@3=100% / MRR=94.4% / 禁忌误推 0%`
- 前端 `vue-tsc` 0 错 / `vitest` **87 passed** / `vite build` 通过 · `desktop-sync` **8 passed** + ruff 0 错
- 10 并发压测 260 请求 **100% 成功**（`100 RPS` / P50 `60ms` / P95 `265ms` / 200 条批量确认 `53.4ms`）
- Docker `app` 镜像真机构建与离线校验通过 · `backup.sh` + `verify_backup.sh` 恢复演练通过 · Playwright E2E **16/16** 通过并 `--purge` 清场

---

## [v1.0.4] - 2026-12-17（原历史 tag `v1.3.0`）

### Added（生产级可靠性与运维治理）
- **PostgreSQL `SKIP LOCKED` 持久化后台任务队列（Migration `0029` / `0030`）**：
  - 新增 `background_jobs` 表（`ENABLE + FORCE RLS`、`keeper_app` 授权、活跃任务部分唯一索引 `uq_bg_jobs_active_dedup`）与 `backend/app/services/job_queue.py`；
  - 支持幂等入队、`FOR UPDATE SKIP LOCKED` 原子领任务、10 分钟崩溃锁（`STALE_LOCK_SECONDS=600`）自动回收及退避重试（最多 3 次）；
  - 接入 `api/ingest.py` 全部 6 个异步抽取入口（上传图/一句话/语音/强制重抽/失败重试/归属待定指派）并在 `jobs/daily.py` 注册 30 秒调度巡检 `keeper-job-queue`，服务重启或崩溃不再丢失后台抽取任务。
- **Owner 系统健康与队列治理面板**：
  - 新增 `GET /api/admin/system-health`（只返回聚合计数：队列 pending/running/failed/stale 统计、各模型/向量/ASR/Rerank 通道配置态、RAG 向量与知识卡条数，严守零 PII 与零密钥泄露）与 `POST /api/admin/jobs/retry-failed`（重置本租户失败任务为 `pending` 并记入 `admin_audit_logs`，Migration `0030` 扩展 `ck_admin_audit_action`）；
  - `AdminConsoleView.vue`「系统」页签新增「后台任务队列」与「RAG 索引状态」卡片及「一键重试失败任务」按钮。
- **可选加密数据库备份与跨平台桌面端打包**：
  - `backup.sh` 支持设置环境变量 `BACKUP_PASSPHRASE` 自动调用 OpenSSL `aes-256-cbc + pbkdf2` 生成 `.sql.enc` 并清理明文 `.sql`（未设置时保持原明文导出兼容）；
  - 新增 `desktop-sync/build_package.py` 与 `desktop-sync/tests/test_packaging.py`，支持 Win `.exe` / macOS `.app` PyInstaller 一键打包与 `--dry-run` 命令预检。

### Verification（验证基线）
- Alembic `0030 (head)` · `ruff` 0 错 · `check_api_docs.py` **122/122** 无漂移 · 安全自检 **6/6** 通过
- 后端 `pytest` **745 passed**（含 `test_job_queue_and_health.py` 与 57 项全表 RLS 元数据检查）
- 前端 `vue-tsc` 0 错 / `vitest` **84 passed** / `vite build` 通过 · `desktop-sync` **8 passed** + ruff 0 错
- `backup.sh` + `verify_backup.sh` 恢复演练通过（27 表 / 25 条 RLS 策略 / 迁移 `0030`），加密备份与解密验证通过
- Playwright E2E **16/16** 通过并 `--purge` 清场

---

## [v1.0.3] - 2026-12-17（原历史 tag `v1.2.1`）

### Added & Fixed（迭代打磨与安全自检）
- **冲突事实「一键替换旧记录」闭环**：`POST /api/confirmations/{fact_id}/confirm` 支持可选 `{replace_conflict: true}`，确认新事实的同时原子驳回同人冲突旧事实、清理旧事实 `vector_chunks` 并重算派生标签，防止新旧状态矛盾并存；`ConfirmView.vue` 冲突提示栏新增「替换旧记录并记下」一键操作。
- **全局检索深链闭环与快捷聚焦**：修复 `PersonDetailView.vue` 对 `?fact_id=N` 查询参数的响应，点击全局检索命中事实后自动切换至「事实」页签、展开出处并平滑滚动高亮定位；`SearchSheet.vue` 打开自动聚焦输入框；手机端对话页顶栏补齐全局检索按钮。
- **上线前应用层安全自检脚本**：新增 `backend/scripts/security_audit.py`（自动建临时测试账号并在 `finally` 彻底清理，零秘钥打印），实测通过全部 6 项上线红线（未登录 401、缺 CSRF 403、企微 Webhook SSRF 拦截 400、ZIP 导出零路径穿越、双账号越权全 404 与检索零串号、5 次错密码触发 `ACCOUNT_LOCKED`）。

### Verification（验证基线）
- `ruff` 0 错 · `check_api_docs.py` **120/120** 无漂移 · 安全自检 **6/6** 通过
- 后端 `pytest` **739 passed** · 前端 `vue-tsc` 0 错 / `vitest` **84 passed** / `vite build` 通过 · Playwright E2E **16/16** 通过并 `--purge` 清场

---

## [v1.0.2] - 2026-12-17（原历史 tag `v1.2.0`）

### Added（新增与优化）
- **偏好聚类「去句式模板前缀」与实测重校准**：
  - `preference_inference.strip_preference_template()` 在聚类前剥离「平时/经常/喜欢/爱吃/爱喝/常用/偏好」等高频句式前缀，解决 `BAAI/bge-m3` 因共享前缀将跨类句子拉近的问题；
  - `scripts/calibrate_cluster_tau.py --compare-strip-prefix` 在真实 `BAAI/bge-m3` 上实测：正负样本中位数间隔 `gap` 由 `0.1333` 提升至 `0.1810`（+35.8%），最优 `F1` 由 `0.8235` 提升至 **`0.9565`**，最优抗干扰 `F0.5` 由 `0.8511` 提升至 **`0.9322`**（`τ = 0.46`，`R = 100%`），桥接场景彻底将「喜欢吃土豆」隔离为独立单点；
  - `search_catalog()` 接入可选 Cross-Encoder 二阶段重排（`RERANK_ENABLED=True` 时生效，失败/未启用无缝回退）。
- **用户侧全局分层检索（`GET /api/search` + `⌘K` 抽屉）**：
  - 新增 `backend/app/api/search.py` 与 `rag.search_for_user()`（批量查人名与原图状态，零 N+1，RLS 强制隔离）；支持按 `全部 / 已确认事实 / 聊天原文 / 自有产品` 及 `排除禁忌` 过滤；
  - 新增前端 `SearchSheet.vue`（侧栏与手机顶栏入口 + `⌘K / Ctrl+K` 快捷键），点击命中结果直达对应人物档案并高亮 `fact_id` 或弹出原图灯箱。
- **簇级负反馈与节令窗口轻量加权**：`preference_inference.apply_seasonal_and_feedback_adjustments()` 在同类主题连续忽略 ≥2 次时做 `-0.08` 确定性轻降权，在临近春节/端午/中秋/秋冬换季窗口时对季节限定品与节令匹配项做 `+0.06` 轻加权（不突破四道硬拦截闸门）。
- **移动端手势与 PWA 弱网/分享增强**：
  - `KSheet.vue` 移动端支持顶部把手下拉关闭；`ImageLightbox.vue` 支持左右滑动切图、双击/双指缩放（1×–3×）与缩放按钮；
  - 新增 `useOfflineDraft()` 弱网/断网草稿自动暂存（覆盖「对话」与「投喂一句话」，严守不缓存 `/api/` 个人数据）；
  - PWA manifest 注册 `share_target`，支持从系统分享文本/链接直达 `/ingest` 预填。
- **需求感知决策登记**：按用户拍板，在 `docs/工程治理/待决策清单.md` 将 `D-36～D-39` 明确登记为 `PAUSED`（暂不开发与迭代）；Harness 多层工具裁剪与改造留待专项设计讨论后推进。

### Verification（验证基线）
- Alembic `0028 (head)` · `ruff` 0 错 · `check_api_docs.py` **120/120** 无漂移
- 后端 `pytest` **737 passed**（含新增 `test_v12_rag_and_search.py` 双账号 RLS 校验）· `desktop-sync` **7 passed**
- 前端 `vue-tsc` 0 错 / `vitest` **84 passed**（12 files）/ `vite build` 通过（含 PWA `share_target`）
- Playwright E2E **16/16**（含新增 `search.mjs`）通过并 `--purge` 清场

---

## [v1.0.1] - 2026-12-17（原历史 tag `v1.1.0`）

### Added（新增）
- **前端 v6「档案」全量重设计**：彻底移除 Naive UI，改用自建 `src/ui/` 组件体系 + `reka-ui` + Tailwind CSS 4，提供纸/夜双主题、印章红确认动画、响应式 `@container/app` 与移动端 ≥44px 热区；一级导航收口为「对话 / 今日 / 人 / 日历 / 产品」。
- **通用私域扩展（Batch M1–M6b，迁移 `0023`–`0027`）**：
  - **M1 双圈层管理**：`relationships.circle` 区分核心圈（`core`）与泛客池（`pool`），泛客池隔离非必要算力与主动提醒，支持升格信号自动检测与 30 天冷却。
  - **M2 高水分对话两级降噪**：`services/denoise.py` 实现纯水话/小额碎账前置拦截 + 语义脱水 + 向量同义防重，支持「强制重抽」与今日降噪统计。
  - **M3 / M4 自有产品库与四道硬拦截推品**：`products` 表（含 HNSW 向量）、4 步 Excel/CSV 导入向导与人工审核闸门；档案页、提醒区块 A、助理工具三触点联动，严守在售状态、全量与同义禁忌、1.5× 预算上限与近一年送礼防重四道红线。
  - **M5 / M6 PC 只读同步网关与桌面托盘助手**：`sync_devices` 表 + 一次性 `X-Sync-Token`（远程一键吊销、最小权限网关）+ 独立 [`desktop-sync/`](./desktop-sync/) Python 系统托盘客户端（只读采集、本地黑名单、默认禁群聊、断网续传与模式 B 只读副本快照）。
- **对话意图路由与统一产品 RAG 推送**：支持在「对话」首页直接拖入 `.xlsx` / `.csv` 或发送商品清单文本触发暂存审核；统一融合向量/关键词/Rerank 检索。
- **抽取 `v7` 与综述 `v2`（迁移 `0028`）**：
  - 新增 [`v7_extract.md`](./backend/prompts/v7_extract.md)（`v5`/`v6` 保留回滚）：多图同批上下文串联（`run_extraction_batch` 把前图归属与末尾 3 句传给后续图）、报价/预算与个人 `preference` 隔离、短词 `tag_hint` 派生标签、企业档案禁止产出 `attitude` 层。
  - 新增 [`v2_summary.md`](./backend/prompts/v2_summary.md)（`v1` 保留回滚）：纳入人工标签 `person_tags`、启用自定义字段、定性往来概况与近期事件，并启用 `thinking=False` 压低生成延迟。
  - 事实状态更新冲突检测（`facts.conflicts_with_fact_id`），语义查重放行关键数值/年级变化并在确认页展示「可能更新旧记录」提示；事件与往来 pending 入库防重；确认/驳回/改写自动回写 `extraction_logs.user_action` / `user_edits`。
- **一键证据溯源与待办提醒计划预览**：档案页点击事实可打开原截图 `ImageLightbox` 或查看原文转写；`TodoEditDrawer` 展示 `GET /api/todos/{id}/reminders` 已排提醒计划。
- **确认队列高频操作补齐**：支持将待确认新人合并到已有联系人（迁移材料/事实/事件/往来并记别名）、本组全记、归属待定忽略、事实行内改 `layer` 以及事件/往来行内微调再确认。
- **离线评测台与核心 E2E**：新增需求感知 v2 离线回放评测台 [`replay_sensing.py`](./backend/scripts/replay_sensing.py)（32 条冻结集，`eu_v2_shadow` 主效用 `U: 0.0000 → +0.6406`，`FA: 19.1% → 5.6%`，严格不改线上 `reminder.py` 静待 `D-36～D-39` 拍板）；补齐 `ingest.mjs`、`confirm.mjs`、`products.mjs`、`mobile-viewport.mjs` 共 15 条 Playwright E2E。

### Fixed（修复）
- 修复 `relationships.last_interaction_at` 未推进、关「保留原图」破坏归属待定重抽、非截图事实生成破损 `thumb_url`、偏好推断时间权重双重衰减、待办改期撞唯一约束与今日页最近往来被事实饿死等 v1.1 历史缺陷。
- 修复 `main.ts` 启动未注入「大号字」偏好、聊天历史未回显 `image_raw_input_id` 图片、`AppShell`/`AssistantChatView` 嵌套 `<a><button>`，以及并发偏好推断缺 `pg_advisory_xact_lock` 与 `seed_e2e.py` 清表不全问题。
- 补齐 `backend/Dockerfile` Node/`dsh` 运行时与 `deploy.sh` 容器内健康检查、`seed_catalog.py` 幂等播种及 `verify_backup.sh` 全量 26 表 / 24 条 RLS 恢复校验。

### Verification（验证基线）
- Alembic `0028 (head)` · `ruff` 0 错 · `check_api_docs.py` **119/119** 无漂移
- 后端 `pytest` **731 passed** · `desktop-sync` **7 passed** · 前端 `vue-tsc` 0 错 / `vitest` **83 passed** / `vite build` 通过
- Playwright E2E **15/15** 通过并 `--purge` 清场；`backup.sh` + `verify_backup.sh` 恢复演练通过

---

## [v1.0.0] - 2026-12-11

### Added（新增）
- 完成 Keeper 私域关系维护核心全模块：认证与 CSRF、投喂与多模态抽取（`v5`）、人工确认闸门、双层档案与标签、往来独立页、日历与农历生日/节气、双轨提醒与企微/PushPlus 推送、今日清单与待办模板、数据导出、Owner 管理后台与常驻 `dsh` Harness 助理。
- 完成 RAG 分层检索与分簇质心偏好推断（迁移 `0021`/`0022`）：硅基流动 `BAAI/bge-m3` 混合检索、Average Linkage（`τ=0.63`）分簇、96 条礼赠知识卡 `catalog_chunks` 与独立软建议表 `inferred_preferences`。
- 完成批次 5 语音输入后端（迁移 `0020`，`FunAudioLLM/SenseVoiceSmall` ASR 与失败重试免重扣费）。
- 完成五维关系温度与 2×2 落点只读计算（迁移 `0019`）。
