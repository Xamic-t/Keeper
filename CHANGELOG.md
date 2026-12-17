# Changelog

本文件记录 Keeper 所有正式版本的关键变更（格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)）。  
每次发版同步更新本文件、[`README.md`](./README.md) 顶部版本表以及 GitHub Release Tag。

---

## [v1.3.0] - 2026-12-17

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

## [v1.2.1] - 2026-12-17

### Added & Fixed（迭代打磨与安全自检）
- **冲突事实「一键替换旧记录」闭环**：`POST /api/confirmations/{fact_id}/confirm` 支持可选 `{replace_conflict: true}`，确认新事实的同时原子驳回同人冲突旧事实、清理旧事实 `vector_chunks` 并重算派生标签，防止新旧状态矛盾并存；`ConfirmView.vue` 冲突提示栏新增「替换旧记录并记下」一键操作。
- **全局检索深链闭环与快捷聚焦**：修复 `PersonDetailView.vue` 对 `?fact_id=N` 查询参数的响应，点击全局检索命中事实后自动切换至「事实」页签、展开出处并平滑滚动高亮定位；`SearchSheet.vue` 打开自动聚焦输入框；手机端对话页顶栏补齐全局检索按钮。
- **上线前应用层安全自检脚本**：新增 `backend/scripts/security_audit.py`（自动建临时测试账号并在 `finally` 彻底清理，零秘钥打印），实测通过全部 6 项上线红线（未登录 401、缺 CSRF 403、企微 Webhook SSRF 拦截 400、ZIP 导出零路径穿越、双账号越权全 404 与检索零串号、5 次错密码触发 `ACCOUNT_LOCKED`）。

### Verification（验证基线）
- `ruff` 0 错 · `check_api_docs.py` **120/120** 无漂移 · 安全自检 **6/6** 通过
- 后端 `pytest` **739 passed** · 前端 `vue-tsc` 0 错 / `vitest` **84 passed** / `vite build` 通过 · Playwright E2E **16/16** 通过并 `--purge` 清场

---

## [v1.2.0] - 2026-12-17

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

## [v1.1.0] - 2026-12-17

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
