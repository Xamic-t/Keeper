/**
 * Keeper v1.1.0 C 端增量接口封装（模块 1 / 2 / 5 / 6）。
 * 所有路径均已与 backend/app/api/ 路由表一一核对。
 */
import { api } from '@/api/client'
import type {
  BadCaseSubmitIn,
  BadCaseSubmitOut,
  ExtractionBatchDetailOut,
  ExtractionBatchRevokeOut,
  FactOut,
  PerceptionAnswer,
  PerceptionRespondOut,
  PerceptionTodayOut,
  PersonOut,
  RawInputOut,
  SilentWatchItemOut,
  SupportAccessStatusOut,
} from '@/api/types'

export const v110Api = {
  // 模块 1：自动入档批次详情 & 单条/整批软撤销
  listRawInputs: (limit = 20) => api.get<RawInputOut[]>('/raw-inputs', { limit }),
  getExtractionDetail: (logId: number) =>
    api.get<ExtractionBatchDetailOut>(`/extractions/${logId}`),
  revokeExtractionBatch: (logId: number) =>
    api.post<ExtractionBatchRevokeOut>(`/extractions/${logId}/revoke`),
  revokeFact: (factId: number) =>
    api.post<{ fact_id: number; status: string; cascaded: Record<string, unknown> }>(
      `/facts/${factId}/revoke`,
    ),
  revokeEvent: (eventId: number) =>
    api.post<{ event_id: number; status: string; cascaded: Record<string, unknown> }>(
      `/events/${eventId}/revoke`,
    ),
  revokeLedger: (ledgerId: number) =>
    api.post<{ ledger_id: number; status: string; cascaded: Record<string, unknown> }>(
      `/ledger/${ledgerId}/revoke`,
    ),
  patchFact: (
    factId: number,
    payload: {
      content?: string
      category?: string
      layer?: 'meta' | 'behavior' | 'attitude' | null
    },
  ) => api.patch<FactOut>(`/facts/${factId}`, payload),

  // 模块 2：人物身份/人群小标签
  getPersonaTagPresets: () => api.get<string[]>('/persons/persona-tag-presets'),
  setPersonaTags: (personId: number, personaTags: string[]) =>
    api.put<PersonOut>(`/persons/${personId}/persona-tags`, { persona_tags: personaTags }),

  // 模块 5：需求感知引擎
  getTodayPerception: (day?: string, limit = 20) =>
    api.get<PerceptionTodayOut>('/perception/today', { day, limit }),
  respondPerception: (personId: number, answer: PerceptionAnswer, day?: string) =>
    api.post<PerceptionRespondOut>(`/perception/${personId}/respond`, { answer, day }),
  getSilentWatch: (day?: string) => api.get<SilentWatchItemOut[]>('/perception/silent-watch', { day }),
  recomputePerception: (day?: string) =>
    api.post<Record<string, number>>(
      day ? `/perception/recompute?day=${encodeURIComponent(day)}` : '/perception/recompute',
      undefined,
    ),

  // 模块 6：脱敏 Bad Case 上报 & 24h 只读协助授权
  submitBadCase: (payload: BadCaseSubmitIn) => api.post<BadCaseSubmitOut>('/feedback/bad-case', payload),
  getSupportAccess: () => api.get<SupportAccessStatusOut>('/settings/support-access'),
  enableSupportAccess: (hours = 24, note?: string) =>
    api.post<SupportAccessStatusOut>('/settings/support-access', { hours, note }),
  revokeSupportAccess: () => api.delete<SupportAccessStatusOut>('/settings/support-access'),
}
