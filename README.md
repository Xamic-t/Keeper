# 向上管理（Akra · 原 Keeper）

**面向职场向上管理（老板 / 直属领导 / 核心决策人）与高价值社交（大客户 / 贵人 / 资源方）的个人关系维护 AI Agent 系统。**

> 用户只提供原始材料（语音按住说话、微信聊天截图、一句话/长聊天记录或系统分享），系统自动完成多模态抽取、语义去重、冲突消解、双层画像、关系状态判断、高情商话术定制与主动提醒——**10 秒随手记，见面前 30 秒看懂关键人。**

**毕设题目**：基于大语言模型的私域客户画像构建及需求感知提醒系统研发  
**当前版本**：`v1.3.0`（2026-12-30） · 查看完整变更日志：[`CHANGELOG.md`](./CHANGELOG.md) · [GitHub Releases](https://github.com/Xamic-t/Keeper/releases)

---

## `v1.3.0` 大重构核心变更一览（本次大改了什么）

本次 `v1.3.0` 在 `v1.2.2` 底座之上做了**信息架构大瘦身、极简零打扰记录闭环、档案 30 秒速览、高情商话术重做以及 Capacitor iOS/Android 双端真 App 接入**，核心改动如下：

1. **品牌定位与全站语境升级**：
   - 中文品牌名切换为「**向上管理**」，英文名暂定 **`Akra`**（抽离至单一常量 `frontend/src/config/brand.ts` 与 `frontend/capacitor.config.ts`，随时可一键替换）；
   - 彻底清除全站「主播 / 下播 / 哥姐 / 直播间 / 微商卖货」旧语境，聚焦老板/领导/决策人/贵人/大客户/合作伙伴全场景。
2. **黄金 4 Tab 导航 + 今日/日历合一 + 「我的」页去极客化**：
   - 底部导航与桌面侧栏收敛为 **`对话（默认首屏 /）` ｜ `客户（/persons）` ｜ `日历（/calendar）` ｜ `我的（/settings）`**；
   - **今日 + 日历合二为一**：`/calendar` 顶部一键切换 `今日清单 / 月历 / 周历`（保留 `/today → /calendar?view=today` 兼容重定向）；
   - 原「产品与私有知识库」**完整保留不删**，收归 **「我的 → 我的产品与资料库」**；
   - `SettingsView.vue` 重构为消费级「我的」页（头卡 + 本月复盘 → 产品与资料库 / 回收站与导出 → 提醒与免打扰 / 外观与触感震动 / 账号安全），所有极客项（桌面同步助手、iOS 快捷指令、Webhook 通道、AI 配额、模型与 Prompt 版本）全部折叠进底部「进阶工具」。
3. **彻底取消「待确认」阻断队列，升级首屏 4 合 1 速记 + 弹性摘要卡秒撤**：
   - 后端全类别经**证据校验（无 evidence 丢弃、归属不明不猜）+ 语义去重 + Memory 2.0 冲突消解（`superseded_by`）**后全量直写 `confirmed`，统一返回 `written_items`（标记禁忌/生日/金额 `is_high_risk`），撤销时自动无损恢复被替代的旧事实与向量索引；
   - 首屏「对话」集成 **4 合 1 速记输入栏**（打字/长聊天自动识别、按住说话实时声波与上滑取消、多图截图/聊天导出文件直传、系统分享预填），空屏挂轻量「今日最该联系」卡片；直写结果以弹簧「已记入档案」摘要卡展示（高危项印章红高亮，1 秒单条撤销/编辑与整批撤销），全面清除全站「待确认」红点打扰。
4. **客户档案「见面前 30 秒速览」+ App 级 GPU 微动效**：
   - `PersonDetailView.vue` 首屏一屏看全：**人物头卡（含关系温度与距上次联系天数）+ 整人/近期动态双概括 + ⚠️ 雷区禁忌置顶印章红条 + 核心要点 + 「生成话术 / 记一笔 / 设提醒」动作栏**；
   - **保留「推品 / 送礼建议」展开卡（不默认隐藏）**，保留双依据透明推荐；下方清爽切 `记忆时间线 / 人情与往来 / 关联人`；补齐档案风 Shimmer 骨架屏、弹性卡片与触感震动，全量遵守 `prefers-reduced-motion`。
5. **高情商跟进话术引擎彻底重做（`v2_followup`）**：
   - 根治历史 `vision.client.extract` 调用 `AttributeError` 导致 100% 静默回退微商模板的致命 Bug，修复为 `vision.vision.extract(..., temperature=0.6, thinking=False)`；
   - 新建版本化 `backend/prompts/v2_followup.md`，全量喂入整人综述、角色/阶段/温度/联系间隔、Memory 2.0 近期情景摘要、未过时事实、带倒计时事件与人情往来（零金额对比），封杀空洞客服/微商套话；前端新增 **5 类场景快选 + 自由联系目的输入**、**`克制直接 / 借事升温 / 带礼推品`** 三风格切换与真实「切入思路」展示。
6. **Capacitor iOS + Android 双端真 App 工程与跨站 Bearer 认证**：
   - 后端新增可配 `CORS_ALLOW_ORIGINS`（生产默认空且严禁 `*` 搭配凭证）及兼容现有 Web Cookie 的移动端 **Bearer Session Token**（`Authorization: Bearer`，无效 Bearer 直接 401 不回退 Cookie，伪造 Bearer 无法绕过 CSRF，下游严格沿用 `scoped_session(user.id)` FORCE RLS）；
   - 前端全面支持 `VITE_API_BASE` 与原生 Bearer 持久化（含冷启动先水合再挂路由、SSE 流、模板下载与原生图片鉴权），接入 `@capacitor/ios`、`@capacitor/android` 与 6 个官方原生插件（`app`/`status-bar`/`keyboard`/`haptics`/`splash-screen`/`preferences`），提供 `pnpm build:mobile` 与完整 [`docs/运维与交接/手机App双端打包指南.md`](./docs/运维与交接/手机App双端打包指南.md)。

---

## 版本发布记录（Releases）

> **版本号规则（`vX.Y.Z`）**：第 1 位 `X`（总版本，当前 `1`）未经项目负责人批准不改动；第 2 位 `Y`（大版本/新功能，当前 `3`）仅在新增完整新功能或大版本升级时递增并令 `Z=0`；第 3 位 `Z`（小版本/修复，当前 `0`）用于小 Bug 修复、性能优化与体验微调。每次发版同步更新本表、[`CHANGELOG.md`](./CHANGELOG.md) 与各端工程版本号。

| 版本 | 日期 | 核心交付 | 验证基线 |
|---|---|---|---|
| **`v1.3.0`** | 2026-12-30 | **🚀 「向上管理 · Akra」体验大重构 + 高情商 `v2_followup` 话术引擎 + Capacitor iOS/Android 双端真 App**：品牌与场景切换（职场向上管理 + 高价值社交）；黄金 4 Tab（对话/客户/日历合一/我的）与「我的」去极客化（产品与资料库完整保留收归「我的」，极客项折叠进「进阶工具」）；取消待确认队列改为全量清洗直写 + 对话内弹性摘要卡 1 秒撤销/编辑；首屏 4 合 1 输入栏（声波按住说话/截图/长聊天/系统分享）；客户档案 30 秒速览（保留推品/送礼入口）；修复话术 `vision.client` 静默降级并升级 `v2_followup.md`（场景快选 + 三风格 + 切入思路）；后端 `CORS_ALLOW_ORIGINS` + Mobile Bearer Session Token（兼容 Cookie & FORCE RLS）与 Capacitor 双端工程/打包指南 | Migration `0037` · **197/197 端点**零漂移 · `ruff` 0 错 · 后端核心+Bearer RLS+话术回归全绿 · 前端 `vue-tsc` 0 错 / **`189 passed`** / PWA + `cap sync` 双端 6 插件就绪 · 两轮独立 Review（共 4 P0 / 13 P1 / 8 P2）100% 清零 · 手机 `390×844` + 桌面 `1440×900` 双视口 QA PASS（`0` console / `0` >=400 / `0` 横向溢出） |
| **`v1.2.2`** | 2026-12-26 | **【评测驱动 `v1.2.0` 第 2 轮调优 · 第二纪元收官】需求感知 EU 边界校准 + `v5_reminder.md` + Harness 2.0 多意图路由精调**：修正 Horvitz EU `c_ask = v_fa / 3.0` 随推送疲劳单调缩放与边界夹紧（`sensing-v2` 从 **`0.9062 → 1.0000`** 32/32，误打扰 `0.0%`、漏重要 `0.0%`）；新建 `backend/prompts/v5_reminder.md`（保留 `v4`，同步 30 项越界黑名单与 `wait`/`ask`/`act` 语气矩阵，固定日历事件豁免忙事清空）；精调 `harness_v2.py` 多意图轮询工具装配、正则边界防误触与未定价模型安全回退，`replay_agent_runs.py` 实测省本 **`26.85%`**、Cache 命中 **`83.11%`** | Migration `0037` · **197/197 端点**零漂移 · 后端 **`1171 passed`** · 前端 **`177 passed`** · 桌面端 **`21 passed`** · **全部 7/7 黄金评测套件满分 `1.0000`** · Taboo Veto **`0.0%`** · Review **0 P0 / 3 P1 / 3 P2 全清** |
| **`v1.2.1`** | 2026-12-26 | **【评测驱动 `v1.2.0` 第 1 轮调优】RAG 融合 / 偏好负反馈降权 / KB RRF 尺度 / 记忆冲突精调（零硬编码）**：修复 `rag.py` 核心词与同义词打分倒挂并分离安全否定词（保留 `低糖`/`无糖`/`0蔗糖`/`无坚果` 同时阻断 `无咖啡因` 误触发咖啡）；`preference_inference.py` 引入 3 次负反馈簇级乘法降权与安全否定保护；修复 `knowledge_base.py` RRF (~0.018) 与 Rerank [0,1] 50× 尺度失衡及切片重叠边界；`memory_v2.py` 过滤出差/旅游瞬时城市、拆分茶/咖啡/酒/奶茶子域（`奶茶` 不再误覆盖 `白茶`）并分离恢复标记 | Migration `0037` · **197/197 端点** · 后端 **`1160 passed`** · **6/7 套件满分 `1.0000`**（`rag-syn 0.9286→1.0000`、`pref 0.9500→1.0000` MRR `1.0`、`memory_conflict 1.0`、`knowledge_rag 1.0`） · Taboo Veto **`0.0%`** · Review **0 P0 / 3 P1 / 3 P2 全清** |
| **`v1.2.0`** | 2026-12-26 | **🚀 AI 记忆库 2.0 + 知识库 2.0 + Harness 2.0 + 实时计量配额引擎（Migration `0037` · 第二纪元大版本，零商业定价页）**：① **记忆库 2.0**：Core/Semantic/Episodic 三层记忆、`facts.superseded_by` 习惯演进冲突自愈（绝不误覆盖禁忌）、夜间整合与轻关系图谱（`episodic_memories`、`person_relations` 强制 RLS）；② **知识库 2.0 + 高阶 RAG 2.0**：多租户私有知识库（`knowledge_docs` / `knowledge_chunks` 强制 RLS，PDF/MD/TXT/CSV 标题路径语义分块 + 双路 BM25/pgvector RRF + Rerank + 四道硬拦截）与新增 `memory_conflict` / `knowledge_rag` 两大黄金评测套件；③ **Harness 2.0**：动态最小工具集（减工具 Schema Token **`70.18%`**、预估 Cache 命中 **`84.98%`**）、Plan-Act-Verify 禁忌/证据自检、多模型分级路由与 `replay_agent_runs.py` 抽样回放门禁；④ **实时计量配额引擎**：`usage_ledger` + `tenant_quotas` 滑动窗口原子计量、软预警/硬熔断与 `/admin`「用量与配额」面板 | Migration `0037`（双库可逆） · **197/197 端点**零漂移 · 后端 **`1143 passed`** · 前端 **`177 passed`** · 全 **7 套件基准入库**（`memory_conflict 1.0` / `knowledge_rag 1.0` / Taboo Veto `0.0%`） · Review **2 P0 / 7 P1 / 4 P2 全清** · 真机 QA **4/4 PASS**（`0` console.error / `0` >=400） |
| **`v1.1.8`** | 2026-12-26 | **高频效率、移动端容错、桌面分发与 SLO 加固（第一纪元收官）**：新增联系人多选批量打标/改圈层与智能查重无损合并（`POST /api/persons/batch`、`GET /api/persons/duplicates`、`POST /api/persons/merge`，单事务迁移 14 表 + `FOR UPDATE` 防死锁 + 过滤软删除）；零依赖拼音首字母快搜高亮与大列表窗口虚拟滚动；全局断网离线投喂草稿箱（`OfflineDraftBanner.vue` 并发安全重试）；GitHub Actions Win/Mac 桌面小助手自动构建分发工作流挂入设置页下载；腾讯 ClawBot 推送 + `BUSINESS_TZ` 跨午夜免打扰持久化队列；`/admin` 新增 `SLO 健康`（API/LLM/抽取延迟、任务队列与 PG 慢查询/索引体检） | Migration `0036` · **185/185 端点**零漂移 · 后端 **`1076 passed`** · 前端 **`174 passed`** · 桌面端 **`21 passed`** · Review **1 P0 / 7 P1 / 5 P2 100% 清零** · 真机 QA **4/4 PASS**（`0` console.error / `0` >=400） |
| **`v1.1.7`** | 2026-12-26 | **30 天软删除回收站 + 5 秒撤销 + 严格隔离新手样板间 + 月度维护简报（Migration `0036`）**：6 张核心业务表新增 `deleted_at` / `is_sample` 及 12 条部分索引，全链路查询自动过滤软删除并防 `ON DELETE CASCADE` 误删真实数据；新增 30 天回收站（`GET /api/trash`、软删除/一键还原与每日到期清理）、5 秒倒计时 `UndoToast.vue`；一键载入严格 `is_sample=true` 样板间（3 客 + 5 品共 16 条），清空前弹窗预览条数且 100% 不碰真数据；设置页新增克制月度维护简报 | Migration `0036`（双库可逆） · **181/181 端点**零漂移 · 后端 **`1045 passed`** · 前端 **`169 passed`** + PWA 构建绿 · Review **3 P0 / 3 P1 / P2 100% 清零** · 真机 QA PASS（`0` console.error / `0` >=400） |
| **`v1.1.6`** | 2026-12-26 | **评测飞轮自动化 + 一键双风格跟进话术**：数据中台 `user_edits` 高频纠偏自动聚类为待升格评测候选（`GET /api/admin/hub/eval-candidates` + 幂等升格 `POST .../promote`）接入 `/admin`；`rerank.py` 新增可配置 Cross-Encoder 对比通道（带 SSRF 防护与回退）；`run_eval.py` 新增 `--append-ledger` 自动写台账；新增一键双风格跟进话术（`POST /api/persons/{id}/followup-script` + 原子采纳回流，温和寒暄 / 自然推品，严守 M4 禁忌 0 穿透），同时挂载于档案页与今日待联系卡 | Migration `0035` · **174/174 端点**零漂移 · 后端 **`1022 passed`** · 前端 **`163 passed`** + PWA 构建绿 · Review **0 P0 / 6 P1 / 5 P2 100% 清零** |
| **`v1.1.5`** | 2026-12-26 | **【评测驱动第 2 轮】RAG + 知识库 + 记忆清洗迭代**：升级 BM25 词法 + pgvector 稠密向量 **RRF 倒排融合**与 Query 意图改写/硬过滤（价格区间 `COALESCE` 严滤、在售、查询侧禁忌零穿透）；`catalog_chunks` 自动增量重索引任务；通用礼仪/茶酒/商务知识库由 17→32 条；新建 `v9_extract.md`（保留 `v8`，修复否定反转 Bad Case #3 并开启生产级原句幻觉过滤）；新建 `memory_cleanup.py` 与每日记忆去重（防正负极性误合并）/半衰期整理任务 | Migration `0035` · **170/170 端点** · 后端 **`993 passed`** · RAG `Recall@5 1.0000 (+0.0741)` / `MRR 0.9259 (+0.0617)` · Pref `Recall@3 1.0000` · Extract `v9 pass@1 1.0000` · Taboo Veto **`0.0%`** · Review **0 P0 / 4 P1 / 5 P2 100% 清零** |
| **`v1.1.4`** | 2026-12-26 | **【评测驱动第 1 轮】Harness 提速翻倍 + Prompt 精准度迭代**：新增只读全景复合工具 `keeper_person_brief(person_id)`（1 跳拉齐画像/身份标签/禁忌/近一年往来/温度，4–5 跳压至 1–2 跳）；`dsh` 真逐字增量流式（实测温启 **TTFT `682ms` < 1s**）+ 前端「停止生成」（`SIGUSR2` 优雅取消零进程泄漏）+ 重复失败工具调用 3 次熔断（`TOOL_CIRCUIT_OPEN`）；新建 `v4_harness_task.md` 与 `v5_assistant.md`（保留旧版），实跑 `harness` Live + Judge + Pairwise 并入库 PG 与 `docs/评测记录/AI引擎迭代实验台账.md` | Migration `0035` · **170/170 端点**零漂移 · 后端 **`975 passed`** · 前端 **`159 passed`** · Harness Live **`pass@1: 0.7857 → 1.0000` (28/28)** · Judge **`3.54 → 4.59`** · Taboo Veto **`0.0%`** · Review **0 P0 / 3 P1 / 4 P2 100% 清零** |
| **`v1.1.3`** | 2026-12-26 | **全站 Apple 级微交互与动效体系（9 项零重依赖动效）**：纯 CSS + 轻量 Vue Composables 且严格遵守 `prefers-reduced-motion`——① Safe Triangle 安全三角防误触（`useSafeTriangle.ts` + 日历悬浮预览）；② Spring Physics CSS `linear()` 弹簧曲线；③ Sliding Pill 导航/分段器/Tab 滑动胶囊；④ FLIP 待办列表平滑重排；⑤ View Transitions API 路由转场（防竞态版本化 token）；⑥ KSheet 弹性开合退场与拖拽阻力；⑦ KCheck SVG 弹簧画勾；⑧ Tactile Press 触感微缩 `scale(0.97)`；⑨ Shimmer 微光骨架屏 | Migration `0035` · **169/169 端点** · 前端 **`159 passed`** + PWA 构建绿 · Review **2 P0 / 3 P1 / 1 P2 100% 清零** · 真机 QA **5/5 PASS**（`0` console.error / `0` >=400） |
| **`v1.1.2`** | 2026-12-25 | **日历 × 今日 × 待办三端彻底打通 + 类苹果闹钟/日历重复规则（Migration `0035`）**：`todos` 增 `rrule / lunar / recur_end_on / parent_todo_id / due_time`，`todo_templates` 增 `rrule / person_id`；新建 `services/recurrence.py`（`dateutil.rrule` + `lunar-python` 农历年复发与月末安全夹紧），勾选重复待办保留历史并原子防并发生成下一期（`FOR UPDATE` + `pg_advisory_xact_lock`）；前端合并为统一 `ScheduleEditSheet.vue` + 类苹果 `RecurrencePicker.vue`、释放设置页常驻模板表单、`CalendarView` 升级月/周/日程三视图+拖拽改期（单次/全部弹窗）与共享 `schedule` Store 三端秒同步 | Migration `0035`（双库可逆） · **169/169 端点**零漂移 · 后端 **`962 passed`** · 前端 **`135 passed`** · Review **2 P0 / 6 P1 / 7 P2 100% 清零** · 真机 QA **5/5 PASS**（`0` console.error / `0` >=400） |
| **`v1.1.1`** | 2026-12-25 | **微信聊天记录 100% 合法「导入 + 导出」全链路闭环**：新建 `chat_export_parser.py` 突破 2000 字截断（支持 100k 字 / 5MB `.txt/.json/.csv/.html` 与微信多选复制文本、发言人 `me`/`other` 区分与分片直写）；新增 `POST /api/ingest/chat-export` 与 `POST /api/sync/ingest-quick`（`X-Sync-Token` 最小权限）；新建 `data_export.py` 实现单人完整档案导出（`GET /api/persons/{id}/export?format=md|json`）与全量个人数据备份导出（`GET /api/settings/export-data?format=json|md&redact=false|true`，CSV 公式注入防护与确定性脱敏）；修复 `desktop-sync` `scan_incremental()` 漏传 `watermarks` 并新增 `Cmd/Ctrl+Shift+K` OS 原生剪贴板快投；前端新增「微信记录导入」Tab + 发言人预览、`share_target` Level 2、iOS 快捷指令 3 步向导与单人/全量导出 UI | Migration `0034` · **169/169 端点**零漂移 · 后端 **`922 passed`** · 前端 **`115 passed`** · 桌面端 **`21 passed`** · Review **0 P0 / 6 P1 / 7 P2 100% 清零** · 真机 QA **4/4 PASS**（`0` console.error / `0` >=400） |
| **`v1.1.0`** | 2026-12-24 | **极简直写、需求感知、数据与评测双中台及 Apple HIG 全站重构**（Migration `0033`–`0034`）：AI 抽取极简直写与整批软撤销（`v8_extract.md`）；人物身份小标签 `persona_tags` 与偏好加权融合 + 双依据推荐；通用知识库工具 `query_general_knowledge`（`v3_harness_task.md` / `v4_assistant.md`）；需求感知 `R1–R8` + 降温确认与静默观察（`v4_reminder.md`）；数据中台、脱敏 Bad Case 池与 24h 只读排障审计；5 套件统一评测引擎与 28 条真实实验入库（¥0.259）；全站 Apple HIG 双主题重构（C 端 4 核心页 + `/admin` 4 大中台面板）；独立 Code Review 缺陷清零与真机 QA 6/6 全 PASS | Migration `0034` · **39 表（30 强制 RLS）** · **166/166 端点**零漂移 · 后端 **`887 passed`** · 前端 **`93 passed`** · 真机 QA **`6/6 PASS`**（0 console/page/>=400 错误） |
| **`v1.0.8`** | 2026-12-20 | **商业化门面清零与每日固定待办模板可控化（ADR-016）**：根治 Tailwind v4 与 `k-sheet-center-in` 双重偏移导致的 `1440×900` `+ 投喂` 弹窗顶部裁切；侧边栏与今日页常驻「待确认」入口（0 条温和灰态不断链）；新建 `v2_harness_task.md`（禁吐英文枚举与工程师黑话，保留 `v1` 回滚）并全站清洗开发黑话与主播绑定词；新增 `TodoTemplatesSheet.vue` 支持每日固定待办完整 CRUD + 3 套场景包一键导入；修复 `KEmpty` `#action` 插槽、日历真农历小字、人列表窄栏换行、0 事实伪更新提示与全站人称统一为「TA」 | `ruff` 0 错 · **133 端点**无漂移 · `vue-tsc` 0 错 · 前端 `vitest` + `vite build` 通过 · Helium 子 Agent 真机复验通过 |
| **`v1.0.7`** | 2026-12-20 | **DeepSeek Harness 亚秒级冷启动优化与常驻保活（ADR-015）**：切换至官方轻量化 `sdk-minimal` profile 并修复 `cordis.patch.yml` 旧失效语法，将加载插件从 ~90 个裁剪至 19 个；配置静态 `models` 清单彻底消除 `initialize` 阶段外网 `/models` 阻塞请求；注入 Node 22 `NODE_COMPILE_CACHE`（镜像构建期预热）；冷启压至 **~0.23s**（较 26s 提速 ~110×）、单进程 RSS 砍半（`213MB → 96MB`）；2G ECS 重新开启启动/登录预热与 1 小时常驻保活，首轮 0ms 等待 | `dsh --dump-config` 0 warning · 冷启 `0.231s` / RSS `96MB` · `ruff` 0 错 · **133 端点**无漂移 · Harness & 架构单测 `142 passed` |
| **`v1.0.6`** | 2026-12-19 | **商业化上线冲刺与 2G ECS 首次生产部署**（原内部 `v1.5.0`）：新增租户级 AI 配额闸门（80% 软预警 + 100% 硬拦截）与一次性邀请码自助注册（Migration `0031`）；老客名单 Excel/CSV 批量导入与新手 3 步开箱引导；AI 抽取脱敏反馈回写 + 簇级递进负反馈 + 农历节令推品加权；Owner 商业运营与 AI 成本驾驶舱；DNS 级 Webhook SSRF / XLSX ZIP 炸弹 / CSV 公式注入 / prod OpenAPI 关闭 / Caddyfile 安全头加固；登录 IP 限流持久化（Migration `0032`）；`docker-compose.2g.yml` 2 核 2G 轻量化覆写与阿里云 ECS 生产部署 | Migration `0032` · **31 表（27 强制 RLS）** · **133 端点**无漂移 · 后端 **`791 passed`** · 前端 **`87 passed`** · `desktop-sync` **`8 passed`** · Hydrogen 全站复测 0×P0/P1 · Playwright E2E **`16/16`** |
| **`v1.0.5`** | 2026-12-19 | **商业化性能与体验打磨**（原内部 `v1.4.0`，0 新增功能）：QA-001~008 全量收口；200 条批量确认单事务重构（`~110s → 53.4ms`）；全局 HTTP 连接池 + 数据库连接池升级 + 并发信号量；高频 SQL 瘦身；Harness 任务 Prompt 版本化（`v1_harness_task.md`）；`PersonDetailView` 四子组件拆分 + 路由分包 + Pinia SWR 0ms 切页缓存；`KSkeleton` 骨架屏 + 乐观更新；10 并发压测脚本（100 RPS / 100% 成功率） | Migration `0030` · 122 端点 · 后端 **`754 passed`** · 前端 **`87 passed`** · 10 并发压测 P50 `60ms` / P95 `265ms` · Playwright E2E **`16/16`** |
| **[`v1.0.4`](https://github.com/Xamic-t/Keeper/releases/tag/v1.3.0)** | 2026-12-17 | **生产级可靠性与运维治理升级**（原历史 tag `v1.3.0`）：新增基于 PostgreSQL `FOR UPDATE SKIP LOCKED` 的持久化后台任务队列 `background_jobs`（Migration `0029`/`0030`）；新增 Owner 系统健康与队列治理接口及管理后台「系统」页签监控卡片与一键重试；`backup.sh` 支持可选 `BACKUP_PASSPHRASE` 加密归档；新增 `desktop-sync/build_package.py` Win/Mac 跨平台打包脚本 | Migration `0030` · 27 表（25 强制 RLS）· 122 端点 · 后端 **`745 passed`** · 前端 **`84 passed`** · `desktop-sync` **`8 passed`** · 安全自检 **`6/6`** · Playwright E2E **`16/16`** |
| **[`v1.0.3`](https://github.com/Xamic-t/Keeper/releases/tag/v1.2.1)** | 2026-12-17 | **体验闭环与安全自检迭代**（原历史 tag `v1.2.1`）：确认队列冲突事实「一键替换旧记录并记下」；全局搜索 `⌘K` 点击命中直达档案页自动切「事实」页签展开出处并高亮 `fact_id`；新增 `backend/scripts/security_audit.py` 一键安全渗透自检 | Migration `0028` · 120 端点 · 后端 **`739 passed`** · 安全自检 **`6/6`** · Playwright E2E **`16/16`** |
| **[`v1.0.2`](https://github.com/Xamic-t/Keeper/releases/tag/v1.2.0)** | 2026-12-17 | **RAG 精度与移动端/PWA 体验升级**（原历史 tag `v1.2.0`）：偏好聚类「去句式模板前缀」与 `BAAI/bge-m3` 实测重校准（`τ=0.46`，`F1: 0.824→0.957`）；`catalog_chunks` 可选 Cross-Encoder 重排；用户侧全局分层检索 `GET /api/search` 与 `⌘K` 抽屉；移动端手势缩放与 PWA 离线草稿保护、`share_target` | Migration `0028` · 26 表（24 强制 RLS）· 120 端点 · 后端 **`737 passed`** · 前端 **`84 passed`** · Playwright E2E **`16/16`** |
| **[`v1.0.1`](https://github.com/Xamic-t/Keeper/releases/tag/v1.1.0)** | 2026-12-17 | **前端「档案」重设计与通用私域扩展**（原历史 tag `v1.1.0`）：前端 v6「档案」全量重写（移除 Naive UI，纸/夜双主题）；通用私域扩展（双圈层 M1、两级降噪 M2、自有产品库与四道硬拦截推品 M3–M4、PC 只读同步网关与桌面托盘助手 `desktop-sync` M5–M6b）；抽取 `v7`、综述 `v2` 与需求感知离线回放评测台 | Migration `0028` · 26 表（24 强制 RLS）· 119 端点 · 后端 `731 passed` · 前端 `83 passed` · Playwright E2E `15/15` |
| **[`v1.0.0`](https://github.com/Xamic-t/Keeper/releases/tag/v1.0.0)** | 2026-12-11 | 私域核心闭环 V1 全模块首发（投喂/抽取/确认/人/往来/日历/提醒/待办/今日/设置/导出/Owner 后台/助理 Harness）；`BAAI/bge-m3` 混合检索 + 分簇质心偏好软建议；语音后端 `SenseVoiceSmall`；五维关系温度与 2×2 落点 | Migration `0022` · 97 端点 · 后端 `661 passed` · 96 条礼赠知识卡 `catalog_chunks` |

---

## 核心特性

- **10 秒 4 合 1 极简速记与全量清洗直写**：首屏「对话」栏直接支持按住说话（实时声波律动 + 上滑取消）、多图微信聊天截图、一句话/长聊天记录自动识别及系统分享预填。所有抽取严格执行**证据校验（无依据丢弃、归属不明不猜）+ 语义去重 + 记忆 2.0 冲突消解（`superseded_by`）**后直写 `confirmed`，在对话内以弹簧摘要卡展示（禁忌/生日/金额印章红高亮，1 秒单条或整批无损撤销/编辑）。
- **见面前 30 秒速览档案与高情商话术参谋**：档案页一屏呈现人物头卡、整人/近况双概括、⚠️ 雷区禁忌置顶红条、核心要点、推品/送礼双依据建议与 `记忆时间线 / 人情与往来 / 关联人`；内置 `v2_followup` 三风格话术抽屉（`克制直接 / 借事升温 / 带礼推品` + 5 类场景快选 + 自定义目的 + 切入思路，严格 0 禁忌穿透）。
- **三层记忆 2.0 + 知识库 2.0 + 需求感知**：Core/Semantic/Episodic 三层记忆与轻关系图谱；多租户私有知识库 + pgvector RRF 混合检索 + 四道硬拦截商品/选礼推荐；需求感知 + 固定日历/农历重复日程统一收口在「日历（今日清单 / 月历 / 周历）」。
- **多端原生形态与零信任隔离**：PostgreSQL 17 强制 RLS 行级隔离（应用连库限定非 owner 角色 `keeper_app`）；Web 同域 Cookie + CSRF 与移动端 Bearer Session Token 双轨兼容；内置 Capacitor iOS + Android 双端工程及独立只读桌面同步小助手 [`desktop-sync/`](./desktop-sync/)。

---

## 文档导航（企业分层目录）

文档总入口见 **[`docs/README.md`](./docs/README.md)**，按优先级阅读：

| 顺序 | 文档 | 内容 |
|---|---|---|
| **0** | **[`docs/CONSTITUTION.md`](./docs/CONSTITUTION.md)** | 项目宪法与不可突破红线 |
| **1** | **[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)** | 架构总纲（v4.0）：分层规则、RLS、错误码、依赖与模块全景 |
| **2** | [`docs/技术架构/数据库设计.md`](./docs/技术架构/数据库设计.md) | 39 张表 Schema（30 强制 RLS + 9 豁免）、索引、约束与迁移台账 |
| **3** | [`docs/技术架构/后端接口设计.md`](./docs/技术架构/后端接口设计.md) | 197 条 REST API 端点契约（由 `check_api_docs.py` 自动防漂移） |
| **4** | [`docs/技术架构/接口响应规范.md`](./docs/技术架构/接口响应规范.md) | 响应信封 `{data, meta}` / `{error}` 与稳定错误码 |
| **5** | [`docs/运维与交接/手机App双端打包指南.md`](./docs/运维与交接/手机App双端打包指南.md) | Capacitor Android `.apk`/`.aab` 与 iOS Xcode/TestFlight 完整打包手册 |
| **6** | [`docs/工程治理/迭代路线图.md`](./docs/工程治理/迭代路线图.md) | v1.0 → v1.1 → v1.2 → v1.3 → v2.0 全仓演进路线图 |
| **7** | [`docs/工程治理/待决策清单.md`](./docs/工程治理/待决策清单.md) | 需人工拍板与上线前待填项唯一入口 |
| **8** | [`docs/prompts/README.md`](./docs/prompts/README.md) | 全部生效 Prompt 版本索引（改 Prompt 必建 `vN` 保留旧版回滚） |

---

## 技术栈

```
前端与App Vue 3 + TypeScript + Vite + Tailwind CSS 4 + 自建组件(src/ui) + reka-ui
          + Pinia + Vue Router + FullCalendar + PWA + Capacitor 9（iOS / Android 原生壳）
后端      Python 3.13 + FastAPI + SQLModel + Alembic + APScheduler
数据      PostgreSQL 17 + pgvector（FORCE RLS 行级隔离 + SKIP LOCKED 持久化队列）
模型与RAG DeepSeek deepseek-flash（主）→ 通义 qwen-vl-max（备）
          硅基流动 BAAI/bge-m3（1024 维向量）+ FunAudioLLM/SenseVoiceSmall（语音 ASR）
助理编排  dsh --profile sdk-minimal 常驻子进程 + Cordis 插件（harness/keeper-tools/）
桌面同步  desktop-sync/（Python 系统托盘 + 本地 3 屏配置页，只读最小权限同步）
部署运维  Docker Compose（db / app / scheduler / web）+ Caddy（同域反代）+ pg_dump 备份恢复演练
```

---

## 仓库目录

```
.
├── docs/                  # 宪法、架构总纲与 4 大中文目录（产品设计/技术架构/工程治理/运维与交接）
├── specs/                 # 14 个板块函数级 Spec（01-auth … 14-pc-sync）
├── backend/               # FastAPI 后端（models / api / services / jobs / prompts / alembic / tests / scripts）
├── frontend/              # Vue 3 + Tailwind CSS 4 + reka-ui SPA / PWA + Capacitor (ios/ & android/)
├── desktop-sync/          # Win + Mac 独立只读桌面同步小助手
├── harness/               # dsh 工具插件与覆盖层（keeper-tools/）
├── e2e/                   # Playwright 真浏览器验收（含 390×844 移动端）
├── scripts/               # 上线前只读预检 preflight_deploy.sh
├── dev.sh / start.sh      # 本地前台 / 后台常驻启动脚本
├── deploy.sh / backup.sh  # 生产部署与 pg_dump 备份脚本
└── CHANGELOG.md           # 版本发布变更日志
```

---

## 快速开始（本地开发与双端打包）

```bash
# ① 一键启动本地开发（数据库 + 后端 8000 + 前端 5173 + 调度器）
cp .env.example .env            # 填入模型与向量 API Key
./dev.sh                        # 或后台常驻：./start.sh

# ② 手动分步启动（需要单独调试时）
docker compose up -d db
cd backend && uv sync && uv run alembic upgrade head
uv run uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
cd ../frontend && pnpm install && pnpm dev

# ③ 同步手机 App 双端工程（详看 docs/运维与交接/手机App双端打包指南.md）
cd frontend && cp .env.mobile.example .env.mobile  # 填入线上 HTTPS 地址 VITE_API_BASE
pnpm build:mobile                                   # 构建并同步到 android/ 与 ios/
```

手机与电脑在同一 Wi-Fi 下访问 `http://<本机局域网IP>:5173` 即可真机调试；生产上线前先跑 `./scripts/preflight_deploy.sh` 检查配置后再执行 `./deploy.sh`。

---

## 常用验收命令

```bash
# 后端规范、文档契约与全量单测
cd backend && uv run ruff check . && uv run python scripts/check_api_docs.py && uv run pytest -q

# 离线评测与安全自检：RAG 检索 / 安全渗透自检
cd backend && uv run python scripts/eval_rag.py --mode hybrid --synthetic-vectors --compare-baseline
cd backend && APP_ENV=test uv run python scripts/security_audit.py

# 桌面同步助手单测
cd desktop-sync && uv run pytest -q && uv run ruff check .

# 前端类型检查、单测、生产构建与 Capacitor 同步
cd frontend && npx vue-tsc --noEmit && npm run test && npm run build && npx cap sync

# Playwright 真浏览器全量 E2E（跑完务必 --purge 清场）
cd backend && uv run python scripts/seed_e2e.py
cd ../e2e && E2E_BASE_URL=http://127.0.0.1:5173 node run.mjs
cd ../backend && uv run python scripts/seed_e2e.py --purge
```

---

## 一条铁律

**人只做两件事：投喂和查看。** 任何要求用户「先整理好再录入」的设计都是失败的；AI 抽错比不抽更糟——无依据不落库、归属不明不乱猜、禁忌零穿透、所有自动入档内容必须支持 1 秒无损撤销。
