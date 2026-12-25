# 14 · PC 同步设备配对与最小权限同步网关板块 Spec

> 对应文件：`models/sync_device.py`、`services/sync.py`、`api/sync.py`
> 对应设计：`docs/67` §6.2–§6.3 / §6.5、`docs/68` Batch M5、`docs/06` §5.21、`docs/07` §5.1、`ARCHITECTURE` §16.2
> 依赖：`sync_devices`、`persons`、`relationships`、`raw_inputs`、`services/denoise.py`、`services/extract.py`、`services/person.py`

---

## 1. 这个板块解决什么问题

**一句话**：为独立桌面只读小助手提供设备配对、一键远程吊销、最小字段联系人白名单以及幂等单聊文本推送网关，做到云端绝对干净、权限严格收敛。

四条红线：
1. **最小权限绝对隔离**：`X-Sync-Token` 只能调用 `GET /api/sync/whitelist`、`POST /api/sync/messages` 与 `POST /api/sync/ingest-quick`，打任何业务接口（`/api/persons`、`/api/facts`、`/api/ledger`）必须 401。
2. **明文令牌只现一次**：数据库只存 SHA-256 哈希与展示前缀，日志严禁打印任何明文令牌或聊天原文。
3. **远程吊销即时生效**：设置 `revoked_at` 后该令牌下一次请求立刻 401。
4. **严格指纹幂等**：同批次 `fingerprint` 重复推送绝不产生重复 `raw_inputs` 或重复待确认卡片。

---

## 2. 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `sync.parse_sync_token_user_id` | 从 `ks_<uid>_<hex>` 令牌格式解析目标 `user_id`（不合法返回 None） | `api/sync.py::sync_context` |
| `sync.authenticate_device` | 在 RLS session 下按 SHA-256 哈希校验未吊销设备与账号活跃状态 | `api/sync.py::sync_context` |
| `sync.list_devices` | 列出当前用户全部同步设备（含已吊销，不回显明文令牌） | `GET /api/sync/devices` |
| `sync.create_device` | 创建配对设备并返回 `(SyncDevice, plaintext_token)`（明文仅此一次） | `POST /api/sync/devices` |
| `sync.revoke_device` | 远程吊销设备（置 `revoked_at=now()`，越权或不存在 404） | `DELETE /api/sync/devices/{device_id}` |
| `sync.get_whitelist` | 返回最小字段同步白名单（`person_id/nickname/aliases/platform_ids/circle`，零事实/往来） | `GET /api/sync/whitelist` |
| `sync.ingest_sync_messages` | 指纹幂等接收单聊批次、匹配联系人与圈层、推进互动时间并走 M2 降噪抽取 | `POST /api/sync/messages` |
| `sync.ingest_quick` | 快捷同步投喂：支持文本/微信复制文本/聊记文件或截图（≤10MB），落 `raw_inputs` 并入队抽取 | `POST /api/sync/ingest-quick` |

---

## 3. 逐函数六问

#### `sync.parse_sync_token_user_id(raw_token: str | None) -> int | None`
1) **WHAT** —— 解析 `ks_<user_id>_<32+hex>` 令牌格式提取正整数 `user_id`。
2) **WHO** —— `api/sync.py::sync_context`。
3) **INPUT** —— 请求头 `X-Sync-Token` 原始字符串。
4) **OUTPUT** —— 正整数 `user_id` 或 `None`。
5) **HAPPY** —— 正则匹配 `^ks_([1-9]\d{0,9})_([0-9a-f]{32,64})$` 返回 `int(user_id)`。
6) **EDGE** —— 缺失、前缀错误、非正整数或长度不符均返回 `None`（调用方抛 401）。

#### `sync.authenticate_device(session, user_id: int, raw_token: str) -> SyncDevice`
1) **WHAT** —— 在 `db.scoped_session(user_id)` 下验证令牌哈希对应未吊销设备且所属用户启用。
2) **WHO** —— `api/sync.py::sync_context`。
3) **INPUT** —— RLS `session`、`user_id`、`raw_token`。
4) **OUTPUT** —— 有效的 `SyncDevice` 实例。
5) **HAPPY** —— `auth_service.ensure_active(session, user_id)` → 查 `SyncDevice` 命中 `token_hash == sha256(raw_token)` 且 `revoked_at IS NULL`。
6) **EDGE** —— 哈希不存在、已吊销或账号已停用 → 统一抛 `AppError(ErrorCode.UNAUTHENTICATED, ..., 401)`。

#### `sync.list_devices(session) -> list[SyncDevice]`
1) **WHAT** —— 按创建时间倒序返回当前用户全部配对设备。
2) **WHO** —— `GET /api/sync/devices`。
3) **INPUT** —— RLS `session`。
4) **OUTPUT** —— `SyncDevice` 列表。
5) **HAPPY** —— RLS 自动隔离，返回活跃与已吊销设备供用户审计。
6) **EDGE** —— 无设备返回 `[]`。

#### `sync.create_device(session, user_id: int, *, name: str, sync_scope: str = "core_only", auto_discover_new: bool = False) -> tuple[SyncDevice, str]`
1) **WHAT** —— 生成高熵配对令牌、落 SHA-256 哈希与前缀并返回一次性明文令牌。
2) **WHO** —— `POST /api/sync/devices`。
3) **INPUT** —— `name`（1–60 字）、`sync_scope`（`core_only`/`all`）、`auto_discover_new`。
4) **OUTPUT** —— `(SyncDevice, plaintext_token)`。
5) **HAPPY** —— 生成 `ks_{user_id}_{secrets.token_hex(24)}`，落库 `token_prefix=token[:16]` 与 `token_hash=sha256(token)`。
6) **EDGE** —— 空名称或非法 `sync_scope` 抛 `VALIDATION_ERROR` (400)；日志不打印明文令牌。

#### `sync.revoke_device(session, device_id: int) -> SyncDevice`
1) **WHAT** —— 将指定设备置为已吊销（幂等）。
2) **WHO** —— `DELETE /api/sync/devices/{device_id}`。
3) **INPUT** —— `device_id`。
4) **OUTPUT** —— 更新后的 `SyncDevice`。
5) **HAPPY** —— 查不到（或跨用户 RLS 过滤）抛 404；若 `revoked_at` 为空则写 `datetime.now(UTC)` 并提交。
6) **EDGE** —— 重复吊销幂等返回 200。

#### `sync.get_whitelist(session, device: SyncDevice) -> WhitelistPayload`
1) **WHAT** —— 按设备同步范围返回最小字段联系人白名单。
2) **WHO** —— `GET /api/sync/whitelist`。
3) **INPUT** —— RLS `session`、已认证 `SyncDevice`。
4) **OUTPUT** —— `{sync_scope, auto_discover_new, items:[{person_id, nickname, aliases, platform_ids, circle}]}`。
5) **HAPPY** —— 仅查 `Person(status='confirmed')` JOIN `Relationship`；`sync_scope=='core_only'` 时仅返回 `circle=='core'`，`all` 返回全部 confirmed 联系人。
6) **EDGE** —— 绝不返回 `facts` / `ledger` / `note` / `summary` / `taboo` 等任何隐私详情。

#### `sync.ingest_sync_messages(session, user_id: int, device: SyncDevice, *, platform: str, external_id: str | None, display_name: str | None, fingerprint: str, messages: list[dict[str, Any]]) -> SyncIngestResult`
1) **WHAT** —— 接收标准化单聊纯文本批次，执行指纹幂等防重、归属与圈层过滤、推进 `last_interaction_at`、走 M2 两级降噪抽取并更新设备统计。
2) **WHO** —— `POST /api/sync/messages`。
3) **INPUT** —— `platform`（`wechat`/`wecom`）、`external_id`、`display_name`、`fingerprint`（1–64 字符）、`messages`（非空列表，含 `speaker`/`content`/`said_at`）。
4) **OUTPUT** —— `SyncIngestResult(scanned, duplicated, denoised, pending_created, skipped, raw_input_id)`。
5) **HAPPY** ——
   - 查 `RawInput.sync_fingerprint == fingerprint`：已存在直接返回 `duplicated=1`（幂等，不重复建记录/卡片）
   - 匹配已确认联系人（优先 `platform_ids[platform] == external_id`，次按 `nickname`/`aliases` 精确匹配）
   - 按 `device.sync_scope` 过滤：`core_only` 下非核心圈或陌生人直接跳过（不建记录）；`all` 下陌生人仅当 `auto_discover_new=True` 且未命中一级水话拦截才继续抽取
   - 拼接纯文本落 `RawInput(kind='text', source_channel=f'pc_{platform}', sync_fingerprint=fingerprint, person_id=matched_id)`
   - 若已归属联系人，推进 `relationships.last_interaction_at`（取 `max(messages.said_at)` 回退 `now`）
   - 走 M2 两级降噪与 `extract.run_extract`（一级纯水话落 `denoise_status='denoised'`、归档可检索、待确认 +0）
   - 更新 `device.last_sync_at` 与 `device.last_stats`
6) **EDGE** —— `messages` 为空或超 200 条抛 400；并发撞唯一约束 `uq_raw_user_sync_fp` 捕获 `IntegrityError` 视作 `duplicated=1`；日志只记 `device_id`/`person_id`/`raw_input_id`，绝不记聊天原文或人名。

#### `sync.ingest_quick(session, user_id: int, device: SyncDevice, *, text: str | None = None, file_bytes: bytes | None = None, filename: str | None = None, person_id: int | None = None, self_names: list[str] | None = None, source: str | None = None) -> QuickIngestResult`
1) **WHAT** —— 接收桌面热键/剪贴板或 iOS 快捷指令发来的纯文本、微信多选复制文本、聊天导出文件或截图（≤10MB），校验归属与配额后落 `raw_inputs(source_channel='pc_sync')`、入队后台抽取并更新设备统计。
2) **WHO** —— `POST /api/sync/ingest-quick`（仅 `X-Sync-Token` 鉴权，无 Cookie/CSRF）。
3) **INPUT** —— RLS `session`、`user_id`、`device`、可选 `text`、可选 `file_bytes`/`filename`（≤10MB）、可选 `person_id`/`self_names`/`source`。
4) **OUTPUT** —— `QuickIngestResult(raw_input_id, raw_input_ids, status, message_count, queued_targets)`。
5) **HAPPY** ——
   - 校验 `person_id`（若提供且 RLS 下查不到则 404）；
   - 若传截图（jpg/png/webp 魔数命中）：sha256 查重 → 未重复则扣配额、落盘写 `RawInput(kind='screenshot', source_channel='pc_sync')`；
   - 若传文本或文本聊天导出文件：走 `chat_export_parser` 解析分块，扣配额并落 `RawInput(kind='text', source_channel='pc_sync')`，记录 `message_count` 与最晚 `said_at`；
   - 若已归属联系人，推进 `last_interaction_at`；
   - 通过 `job_queue.enqueue_extraction_targets` 入队待抽 `raw_input_ids`，更新 `device.last_sync_at`/`last_stats` 并提交。
6) **EDGE** —— `text` 与文件皆为空 → 400 `VALIDATION_ERROR`；文件 >10MB 或文本 >100,000 字 → 413 `FILE_TOO_LARGE`；非法二进制文件 → 400 `VALIDATION_ERROR`；提交失败清理孤儿截图；日志仅记 `device_id`/`person_id`/`raw_input_ids`，不记人名、原文或令牌。
