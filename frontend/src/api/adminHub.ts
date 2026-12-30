/**
 * Keeper v1.1.0 · 管理后台 API 客户端封装。
 * 统一复用 `@/api/client`（自动携带 Cookie 与 X-CSRF-Token、401 统一跳转、超时保护）。
 */

import { api, ApiError, getAuthHeaders, handleUnauthorized, resolveApiUrl } from '@/api/client'
import type {
  BadCasePromotePayload,
  BadCasePromoteResult,
  BadCaseReportItem,
  BadCaseStatus,
  DataHubOverview,
  DataHubRollupResult,
  EvalDatasetItem,
  EvalDiffReport,
  EvalExportFormat,
  EvalRunDetail,
  EvalRunImportPayload,
  EvalRunItem,
  EvalSignoffPayload,
  EvalSuite,
  PageEnvelope,
  PromptVersionItem,
  SupportGrantEntry,
  SupportInspectResult,
} from '@/api/adminTypes'
import type {
  AdminAuditLog,
  AdminCommercialMetrics,
  AdminOverview,
  AdminSystemHealth,
  AdminUserOut,
  InviteCodeOut,
} from '@/api/types'

// ── ① 数据中台（3 条） ─────────────────────────────────────

export function fetchDataHubOverview(days = 14): Promise<DataHubOverview> {
  return api.get<DataHubOverview>('/admin/data-hub/overview', { days })
}

export function triggerDataHubRollup(targetDate?: string | null): Promise<DataHubRollupResult> {
  return api.post<DataHubRollupResult>(
    '/admin/data-hub/rollup',
    targetDate ? { target_date: targetDate } : {},
  )
}

export function fetchPromptVersions(): Promise<PromptVersionItem[]> {
  return api.get<PromptVersionItem[]>('/admin/data-hub/prompts')
}

// ── ② 评测中台（8 条） ─────────────────────────────────────

export function fetchEvalDatasets(suite?: EvalSuite | ''): Promise<EvalDatasetItem[]> {
  return api.get<EvalDatasetItem[]>('/admin/eval/datasets', suite ? { suite } : undefined)
}

export function fetchEvalRuns(params?: {
  suite?: EvalSuite | ''
  prompt_version?: string
  page?: number
  size?: number
}): Promise<PageEnvelope<EvalRunItem>> {
  return api.raw<PageEnvelope<EvalRunItem>>('/admin/eval/runs', {
    suite: params?.suite || undefined,
    prompt_version: params?.prompt_version || undefined,
    page: params?.page ?? 1,
    size: params?.size ?? 50,
  })
}

export function fetchEvalRunDetail(runId: number): Promise<EvalRunDetail> {
  return api.get<EvalRunDetail>(`/admin/eval/runs/${runId}`)
}

export function importEvalRun(
  payload: EvalRunImportPayload,
): Promise<{ run: EvalRunItem; created: boolean }> {
  return api.post<{ run: EvalRunItem; created: boolean }>('/admin/eval/runs/import', payload)
}

export function fetchEvalDiff(baselineId: number, candidateId: number): Promise<EvalDiffReport> {
  return api.get<EvalDiffReport>('/admin/eval/diff', {
    baseline_id: baselineId,
    candidate_id: candidateId,
  })
}

export function signoffEvalRun(
  runId: number,
  payload: EvalSignoffPayload,
): Promise<EvalRunItem> {
  return api.post<EvalRunItem>(`/admin/eval/runs/${runId}/signoff`, payload)
}

export function pullBadCasesForEval(params?: {
  status?: BadCaseStatus | ''
  limit?: number
}): Promise<BadCaseReportItem[]> {
  return api.get<BadCaseReportItem[]>('/admin/eval/pull-bad-cases', {
    status: params?.status || undefined,
    limit: params?.limit ?? 200,
  })
}

/**
 * 下载评测导出文件（md / csv / json）。
 * 单独用原生 fetch 处理：因为 `format=json` 返回裸 JSON（无 `{ data }` 外壳），
 * `api.get()` 会误拆包；这里统一走 Blob 下载并复用 401 出口。
 */
export async function downloadEvalExport(
  runId: number,
  format: EvalExportFormat,
  baselineId?: number | null,
): Promise<string> {
  const qs = new URLSearchParams({ format })
  if (baselineId != null && baselineId > 0) qs.set('baseline_id', String(baselineId))
  const res = await fetch(resolveApiUrl(`/admin/eval/runs/${runId}/export?${qs.toString()}`), {
    method: 'GET',
    credentials: 'include',
    headers: getAuthHeaders(),
  })
  if (!res.ok) {
    if (res.status === 401) handleUnauthorized()
    let message = '导出失败'
    let code = 'EXPORT_ERROR'
    try {
      const errJson = (await res.json()) as { error?: { code?: string; message?: string } }
      if (errJson?.error?.message) message = errJson.error.message
      if (errJson?.error?.code) code = errJson.error.code
    } catch {
      // ignore non-json error body
    }
    throw new ApiError(res.status, { code, message })
  }
  const blob = await res.blob()
  const disposition = res.headers.get('content-disposition') ?? ''
  const match = disposition.match(/filename="?([^";]+)"?/i)
  const filename = match?.[1] ?? `eval-run-${runId}.${format}`

  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  return filename
}

// ── ③ Bad Case 脱敏池（3 条） ──────────────────────────────

export function fetchBadCases(params?: {
  status?: BadCaseStatus | ''
  page?: number
  size?: number
}): Promise<PageEnvelope<BadCaseReportItem>> {
  return api.raw<PageEnvelope<BadCaseReportItem>>('/admin/bad-cases', {
    status: params?.status || undefined,
    page: params?.page ?? 1,
    size: params?.size ?? 30,
  })
}

export function promoteBadCase(
  reportId: number,
  payload: BadCasePromotePayload,
): Promise<BadCasePromoteResult> {
  return api.post<BadCasePromoteResult>(`/admin/bad-cases/${reportId}/promote`, payload)
}

export function dismissBadCase(reportId: number): Promise<BadCaseReportItem> {
  return api.post<BadCaseReportItem>(`/admin/bad-cases/${reportId}/dismiss`)
}

// ── ④ 24h 只读排障与审计（3 条） ───────────────────────────

export function fetchSupportGrants(): Promise<SupportGrantEntry[]> {
  return api.get<SupportGrantEntry[]>('/admin/support/grants')
}

export function fetchSupportGrantsWithMeta(): Promise<{
  data: SupportGrantEntry[]
  meta?: { consent_required?: boolean }
}> {
  return api.raw<{
    data: SupportGrantEntry[]
    meta?: { consent_required?: boolean }
  }>('/admin/support/grants')
}

export function inspectUserReadonly(
  targetUserId: number,
  payload?: { reason?: string | null; limit?: number },
): Promise<SupportInspectResult> {
  return api.post<SupportInspectResult>(`/admin/support/inspect/${targetUserId}`, payload ?? {})
}

export function fetchSupportAuditLogs(params?: {
  page?: number
  size?: number
}): Promise<PageEnvelope<AdminAuditLog>> {
  return api.raw<PageEnvelope<AdminAuditLog>>('/admin/support/audit-logs', {
    page: params?.page ?? 1,
    size: params?.size ?? 20,
  })
}

// ── 既有运维接口（完整保留，挂入运维抽屉/子视图） ───────────

export function fetchAdminOverview(): Promise<AdminOverview> {
  return api.get<AdminOverview>('/admin/overview')
}

export function fetchAdminUsers(): Promise<AdminUserOut[]> {
  return api.get<AdminUserOut[]>('/admin/users')
}

export function fetchAdminHealth(): Promise<{ status: string }> {
  return api.get<{ status: string }>('/health')
}

export function fetchAdminSystemHealth(): Promise<AdminSystemHealth> {
  return api.get<AdminSystemHealth>('/admin/system-health')
}

export function retryAdminFailedJobs(): Promise<{ requeued: number }> {
  return api.post<{ requeued: number }>('/admin/jobs/retry-failed')
}

export function fetchAdminCommercialMetrics(): Promise<AdminCommercialMetrics> {
  return api.get<AdminCommercialMetrics>('/admin/commercial-metrics')
}

export function fetchAdminInvites(): Promise<InviteCodeOut[]> {
  return api.get<InviteCodeOut[]>('/admin/invites')
}

export function createAdminInvites(payload: {
  count: number
  plan_tier: string
  expires_in_days: number
  note: string | null
}): Promise<InviteCodeOut[]> {
  return api.post<InviteCodeOut[]>('/admin/invites', payload)
}

export function revokeAdminInvite(inviteId: number): Promise<void> {
  return api.post<void>(`/admin/invites/${inviteId}/revoke`)
}

export function createAdminUser(payload: {
  username: string
  display_name: string | null
  password: string
  role: string
}): Promise<AdminUserOut> {
  return api.post<AdminUserOut>('/admin/users', payload)
}

export function updateAdminUser(
  userId: number,
  payload: { is_active?: boolean; password?: string; role?: string },
): Promise<AdminUserOut> {
  return api.patch<AdminUserOut>(`/admin/users/${userId}`, payload)
}

export function updateAdminUserQuota(
  userId: number,
  payload: {
    plan_tier: string
    daily_extract_limit: number
    monthly_extract_limit: number
    daily_chat_limit: number
    monthly_chat_limit: number
    monthly_asr_minutes_limit: number
  },
): Promise<void> {
  return api.patch<void>(`/admin/users/${userId}/quota`, payload)
}

export function fetchAdminAuditLogs(params?: {
  page?: number
  size?: number
}): Promise<PageEnvelope<AdminAuditLog>> {
  return api.raw<PageEnvelope<AdminAuditLog>>('/admin/audit-logs', {
    page: params?.page ?? 1,
    size: params?.size ?? 20,
  })
}
