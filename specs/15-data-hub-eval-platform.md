# 15 · 数据中台、评测中台与安全排障（v1.1.0）

> 对应迁移：`0034_v110_data_hub_eval_platform.py`
> 对应表设计：`docs/技术架构/数据库设计.md` v1.9 §16.2

## 函数清单

| 函数 | 一句话 | 被谁调用 |
|---|---|---|
| `redactor.redact_text` | 确定性服务端实名实体脱敏（人名/手机/微信/邮箱/地址/长数字/金额） | `eval_hub.submit_bad_case` |
| `redactor.compute_reporter_hash` | 基于 `SECRET_KEY` 的不可逆上报者 HMAC-SHA256 哈希 | `eval_hub.submit_bad_case` |
| `data_hub.rollup_daily_telemetry` | 逐租户通过 `scoped_session` 汇总写入 `telemetry_daily_rollups` | `jobs/daily.py`、`POST /api/admin/data-hub/rollup` |
| `data_hub.purge_expired_telemetry_and_bad_cases` | 清理 30d TTL 过期 Bad Case 与超期日度聚合 | `jobs/daily.py` |
| `data_hub.get_data_hub_overview` | 零隐私跨租户聚合 DAU、AI 成本/Cache 命中率与抽取纠偏矩阵 | `GET /api/admin/data-hub/overview` |
| `data_hub.list_prompt_versions` | 只读盘点 `backend/prompts/*.md` Git 真源与 sha256 | `GET /api/admin/data-hub/prompts` |
| `support_access.get_support_access_status` | 用户查看当前 24h 只读协助授权与查阅留痕 | `GET /api/settings/support-access` |
| `support_access.enable_support_access` | 用户开启限时只读协助授权（默认 24h） | `POST /api/settings/support-access` |
| `support_access.revoke_support_access` | 用户立即撤销全部未过期只读授权 | `DELETE /api/settings/support-access` |
| `support_access.list_support_grants` | 管理员逐租户查看当前有效授权摘要 | `GET /api/admin/support/grants` |
| `support_access.inspect_user_readonly` | 强制 `SET TRANSACTION READ ONLY` + `scoped_session` 只读排障并强写审计 | `POST /api/admin/support/inspect/{target_user_id}` |
| `support_access.list_support_audit_logs` | 分页查询 `support_inspect` 审计记录 | `GET /api/admin/support/audit-logs` |
| `eval_hub.import_eval_run` | 幂等入库实验快照、组件矩阵与逐条 Case 结果 | `POST /api/admin/eval/runs/import` |
| `eval_hub.diff_runs` | 计算指标 Delta 与四象限行级 Diff（`regression/improved/both_pass/both_fail`） | `GET /api/admin/eval/diff`、`export_run` |
| `eval_hub.signoff_run` | HITL 人工签核实验（`approved` / `rejected`） | `POST /api/admin/eval/runs/{run_id}/signoff` |
| `eval_hub.export_run` | 导出 Markdown 战报、防公式注入 CSV 与图表 JSON | `GET /api/admin/eval/runs/{run_id}/export` |
| `eval_hub.submit_bad_case` | 脱敏 👎 Bad Case 入库（零原 `user_id`，30d TTL） | `POST /api/feedback/bad-case` |
| `eval_hub.promote_bad_case` | 一键升格 Bad Case 为 `eval_cases` | `POST /api/admin/bad-cases/{report_id}/promote` |
| `eval_hub.dismiss_bad_case` | 忽略 Bad Case（置 `ignored`） | `POST /api/admin/bad-cases/{report_id}/dismiss` |

## 核心六问摘要

- **WHAT**：提供零隐私线上观测（日度预聚合）、确定性脱敏 Bad Case 闭环、24h 只读排障与强制审计、以及评测中台幂等导入/四象限 Diff/签核/安全导出。
- **WHO**：`member/owner` 调用 C 端 👎 上报与自身 24h 只读授权开关；仅 `owner` 可访问 `/api/admin/*`；`jobs/daily.py` 自动执行汇总与 TTL 清理。
- **INPUT**：Pydantic 强校验请求体/查询参数；无原始 `user_id` 写入 `eval_bad_case_reports`。
- **OUTPUT**：标准 `{data, meta}` 或文件流响应；所有异常经 `AppError` 统一出口。
- **HAPPY**：重复导入同 `external_run_id` 返回 `created=false`；排障事务物理只读且必落 `admin_audit_logs(action='support_inspect')`；CSV 所有文本单元格均防公式注入。
- **EDGE**：开启 `SUPPORT_REQUIRE_USER_CONSENT=true` 时未授权/已撤销排障返 403；目标用户不存在返 404；单租户汇总异常隔离不中断全局任务。
