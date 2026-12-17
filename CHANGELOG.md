# Changelog

本文件记录 Keeper 所有正式版本的关键变更（格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)）。  
每次发版同步更新本文件、[`README.md`](./README.md) 顶部版本表以及 GitHub Release Tag。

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
