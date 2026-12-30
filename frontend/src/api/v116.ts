/**
 * Keeper v1.1.6 前端接口封装：
 *  · GET  /api/admin/hub/eval-candidates（高频 user_edits 评测飞轮候选聚类）
 *  · POST /api/admin/hub/eval-candidates/promote（一键升格为黄金回归用例）
 *  · POST /api/persons/{person_id}/followup-script（多风格高情商跟进话术生成，严格 M4 零禁忌穿透）
 *  · POST /api/persons/{person_id}/followup-script/adopt（跟进话术复制/采纳反馈记录）
 */
import { api } from '@/api/client'
import type { EvalSuite } from '@/api/adminTypes'

// ── ① 评测飞轮候选池 ───────────────────────────────────────

export type EvalCandidateKind =
  | 'category_drift'
  | 'layer_drift'
  | 'category_feedback'
  | 'scene_role_drift'

export interface EvalCandidateItem {
  candidate_key: string
  kind: EvalCandidateKind
  pattern_key: string
  title: string
  from_value: string
  to_value: string
  occurrence_count: number
  affected_tenants: number
  prompt_versions: string[]
  models: string[]
  last_seen_at: string | null
  suggested_suite: EvalSuite | string
  suggested_case_code: string
  suggested_tags: string[]
  status: 'pending' | 'promoted'
  promoted_case_id: number | null
}

export interface EvalCandidatesResponse {
  window_days: number
  min_count: number
  start_date: string
  end_date: string
  total_logs_scanned: number
  pending_eval_candidates: EvalCandidateItem[]
  pending_count: number
  promoted_count: number
}

export interface EvalCandidatePromotePayload {
  candidate_key: string
  pattern_key: string
  kind: EvalCandidateKind
  from_value?: string | null
  to_value?: string | null
  occurrence_count?: number
  prompt_versions?: string[]
  suite?: EvalSuite
  dataset_id?: number | null
  case_code?: string | null
  title?: string | null
  tags?: string[] | null
}

export interface EvalCandidatePromoteResult {
  promoted: boolean
  created: boolean
  dataset_id: number
  case_id: number
  case_code: string
  candidate_key: string
  status: 'promoted'
}

export function fetchEvalCandidates(params?: {
  days?: number
  min_count?: number
  limit?: number
  include_promoted?: boolean
}): Promise<EvalCandidatesResponse> {
  return api.get<EvalCandidatesResponse>('/admin/hub/eval-candidates', {
    days: params?.days ?? 30,
    min_count: params?.min_count ?? 2,
    limit: params?.limit ?? 30,
    include_promoted: params?.include_promoted ?? true,
  })
}

export function promoteEvalCandidate(
  payload: EvalCandidatePromotePayload,
): Promise<EvalCandidatePromoteResult> {
  return api.post<EvalCandidatePromoteResult>('/admin/hub/eval-candidates/promote', payload)
}

// ── ② 多风格高情商跟进话术 ─────────────────────────────────

export type FollowupScriptStyle = 'direct' | 'warm' | 'recommend'
export type FollowupScriptScene = 'icebreak' | 'report' | 'thanks' | 'meet' | 'gift'
export type FollowupAdoptAction = 'copy' | 'adopt' | 'regenerate'
export type FollowupFallbackReason =
  | 'taboo_blocked'
  | 'missing_variant'
  | 'no_provider'
  | 'upstream_error'
  | 'timeout'
  | 'empty_output'
  | 'disabled'

export interface FollowupRecommendedProduct {
  id: number
  name: string
  category: string
  price_label: string | null
  selling_points: string
}

export interface FollowupScriptVariant {
  style: FollowupScriptStyle
  label: string
  text: string
  strategy?: string
  evidence_used: string[]
  recommended_product: FollowupRecommendedProduct | null
  taboo_checked: boolean
  source: 'llm' | 'template'
  fallback_reason?: FollowupFallbackReason | null
}

export interface FollowupScriptResponse {
  person_id: number
  nickname: string
  active_style: FollowupScriptStyle
  scene?: FollowupScriptScene | null
  prompt_version?: string
  llm_fallback_reason?: FollowupFallbackReason | null
  persona_tags: string[]
  taboos_guarded: string[]
  blocked_products_count: number
  scripts: {
    direct?: FollowupScriptVariant
    warm: FollowupScriptVariant
    recommend: FollowupScriptVariant
  }
  generated_at: string
}

export interface FollowupScriptRequest {
  style?: FollowupScriptStyle | 'both' | 'all'
  scene?: FollowupScriptScene | null
  context_hint?: string | null
  use_llm?: boolean
}

export interface FollowupAdoptPayload {
  style: FollowupScriptStyle
  action?: FollowupAdoptAction
  product_id?: number | null
  edited?: boolean
}

export interface FollowupAdoptResult {
  recorded: boolean
  person_id: number
  style: FollowupScriptStyle
  action: FollowupAdoptAction
  edited: boolean
  product_id: number | null
  recorded_at: string
}

export const v116Api = {
  fetchEvalCandidates,
  promoteEvalCandidate,

  generateFollowupScript(
    personId: number,
    payload: FollowupScriptRequest = {},
  ): Promise<FollowupScriptResponse> {
    return api.post<FollowupScriptResponse>(
      `/persons/${personId}/followup-script`,
      {
        style: payload.style ?? 'all',
        ...(payload.scene ? { scene: payload.scene } : {}),
        context_hint: payload.context_hint ?? null,
        use_llm: payload.use_llm ?? true,
      },
      { timeoutMs: 45_000 },
    )
  },

  adoptFollowupScript(
    personId: number,
    payload: FollowupAdoptPayload,
  ): Promise<FollowupAdoptResult> {
    return api.post<FollowupAdoptResult>(`/persons/${personId}/followup-script/adopt`, {
      style: payload.style,
      action: payload.action ?? 'adopt',
      product_id: payload.product_id ?? null,
      edited: payload.edited ?? false,
    })
  },
}
