# PR Acceptance Record — Keeper `v1.1.1`

- **Branch**: `feat/v1.1.1-wechat-io` → `main` (`--no-ff`)
- **Date**: 2026-12-25
- **Theme**: 微信聊天记录 100% 合法「导入 + 导出」全链路闭环（零 SQLCipher / 零内存 Hook）
- **GitHub CLI Status**: `gh` 未安装，按规范固化 PR 级 Review & Debug 验收单至本文件并执行本地二次核验 + `--no-ff` 合入。

## 1. Scope & Architecture Compliance
- **Spec & Docs First**: 已先行更新 `specs/02-persons.md`、`specs/03-ingest.md`、`specs/14-pc-sync.md` 与 `docs/技术架构/后端接口设计.md`（169/169 端点零漂移）。
- **Architecture Redlines**: `services/` 零 `fastapi` 依赖、全部路由 `<= 30` 行、查询零手写 `where user_id`（全 PostgreSQL FORCE RLS）、零裸 `HTTPException`、零日志 PII、CSV/MD 公式注入中和生效、零不合规内存读写。

## 2. Independent Strict Code Review (`reviewer-v111`, Gemini Neon High)
- **P0**: `0`
- **P1 (6 items — 100% resolved + regression tests in `29cf281`)**:
  1. `sw-share-target.js` / `shareTarget.ts` / `auth.ts`：补齐同源校验、文件数量(≤10)与体积(≤10MB/20MB)上限、120s TTL 过期销毁与登出/401 清理防跨账号泄漏。
  2. `backend/app/services/data_export.py`：递归 `_redact_value` 脱敏 list 与嵌套 dict 下的敏感字段，同时脱敏 `persona_tags` / `products[].name` / `inferred_preferences[].label`。
  3. `backend/app/services/chat_export_parser.py`：修复 `[ts] speaker: line1` 多行续行静默丢弃。
  4. `backend/app/api/ingest.py` & `api/sync.py`：JSON 请求体前置字节上限校验（`MAX_EXPORT_BYTES + 65536`），防超大 JSON 内存 DoS。
  5. `backend/app/services/sync.py` & `job_queue.py`：捕获并发上传图片 `uq_raw_user_hash` `IntegrityError` 优雅复用已有记录，且 `enqueue_extraction_targets(..., commit=False)` 纳入同事务原子提交。
  6. `desktop-sync/keeper_sync/clipboard_catcher.py`：全局热键回调改由后台守护线程+非阻塞锁执行，消除 OS 键盘钩子阻塞风险。
- **P2 (7 items — 100% resolved in `29cf281`)**:
  1. `IngestPanel.vue` 修复 `bannerCountFor` 计数高估与关闭重算漂移。
  2. `IngestPanel.vue` 对齐后端 100k 字文件上限与分批导入提示。
  3. `api/ingest.py` & `api/sync.py` JSON `person_id` 增加 `Field(default=None, gt=0)`。
  4. `chat_export_parser.py` 校验时间前置头时间戳、修复分片 `added` +1 偏移、去除双解码。
  5. `services/sync.py` 混合图文上传时文本行不再复用图片文件名。
  6. `desktop-sync/ui_server.py` 校验 `person_id` 合法性并将 `/api/sync-clipboard` 请求上限提至 512KB。
  7. `desktop-sync/adapters/windows_local_db.py` 排除 `@chatroom` 群聊占用 `max_rows` 配额避免饿死私聊。

## 3. Automated Gates & Real Browser QA
- **Backend**: `uv run ruff check .` (0 errors) · `check_api_docs.py` (**169/169 zero drift**) · `uv run pytest -q` (**922 passed**).
- **Frontend**: `vue-tsc --noEmit` (0 errors) · `npm run test` (**18 files / 115 passed**) · `npm run build` (PWA SW generated).
- **Desktop-Sync**: `uv run pytest -q` (**21 passed**) · `ruff check .` (0 errors).
- **Real Browser QA** (`http://127.0.0.1:5173`, `keeper-e2e`, Desktop `1280x800` + Mobile `390x844`):
  - Login: **PASS**
  - `/ingest` 微信记录导入（实时预览 + 发言人「我」识别 + `POST /api/ingest/chat-export` 200 OK）: **PASS**
  - `/settings` iOS 快捷指令 3 步向导 + 全量脱敏数据导出（200 OK 下载）: **PASS**
  - `/persons/:id` 更多菜单单人 Markdown/JSON 档案导出（200 OK 下载）: **PASS**
  - `console.error = 0` · Post-login HTTP `>= 400 = 0` · E2E 数据已 `--purge` 清场。
