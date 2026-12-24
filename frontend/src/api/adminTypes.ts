/**
 * Keeper v1.1.0 · 管理后台四大中台 TypeScript 类型定义。
 * 与 `backend/app/api/admin_hub.py`、`services/data_hub.py`、
 * `services/eval_hub.py`、`services/support_access.py` 真实返回值 100% 对齐。
 */

export type EvalSuite = 'harness' | 'rag' | 'extract' | 'recommend' | 'perception'
export type EvalRunStatus = 'pending' | 'running' | 'done' | 'failed'
export type EvalSignoffStatus = 'pending' | 'approved' | 'rejected'
export type EvalExportFormat = 'md' | 'csv' | 'json'
export type EvalQuadrant = 'regression' | 'improved' | 'both_pass' | 'both_fail'
export type BadCaseStatus = 'new' | 'promoted' | 'ignored'

// ── ① 数据中台 ─────────────────────────────────────────────

export interface DataHubDauPoint {
  date: string
  dau: number
  runs: number
}

export interface DataHubAiCost {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cache_read_tokens: number
  cache_hit_rate: number | null
  avg_llm_steps: number | null
  first_step_ms_p95: number | null
  est_cost_cny: number
}

export interface DataHubAgentSlice {
  channel: 'harness' | 'native' | string
  prompt_version: string
  model: string
  run_count: number
  ok_count: number
  degraded_count: number
  failed_count: number
  total_tokens: number
  cache_read_tokens: number
  cache_hit_rate: number | null
  avg_llm_steps: number | null
  first_step_ms_p95: number | null
  avg_latency_ms: number | null
  sop_compliance_rate: number | null
  tool_business_ok_rate: number | null
  est_cost_cny: number
}

export interface DataHubExtractSlice {
  prompt_version: string
  model: string
  run_count: number
  accepted_count: number
  edited_count: number
  rejected_count: number
  revoked_count: number
  accept_rate: number | null
  edit_rate: number | null
  reject_rate: number | null
  revoke_rate: number | null
  avg_confidence: number | null
  avg_latency_ms: number | null
}

export interface DataHubConfusionEntry {
  transition: string
  count: number
}

export interface DataHubOverview {
  window_days: number
  start_date: string
  end_date: string
  rollup_rows: number
  dau_trend: DataHubDauPoint[]
  ai_cost: DataHubAiCost
  agent_slices: DataHubAgentSlice[]
  extract_slices: DataHubExtractSlice[]
  confusion_matrix: {
    category_diffs: DataHubConfusionEntry[]
    layer_diffs: DataHubConfusionEntry[]
  }
}

export interface DataHubRollupResult {
  date: string
  users_scanned: number
  rows_written: number
  failed_users: number
}

export interface PromptVersionItem {
  filename: string
  prompt_version: string
  group: string
  sha256_hash: string
  size_bytes: number
  git_commit: string | null
  readonly: boolean
}

// ── ② 评测中台 ─────────────────────────────────────────────

export interface EvalDatasetItem {
  id: number
  suite: EvalSuite | string
  name: string
  version: string
  kind: 'regression' | 'capability' | string
  description: string | null
  case_count?: number
  created_at?: string
}

export interface EvalConfigSnapshot {
  suite?: string
  prompt_version?: string
  llm_model?: string
  model?: string
  fallback_model?: string
  embedding_mode?: string
  embedding_model?: string | null
  rerank_enabled?: boolean
  rerank_model?: string | null
  persona_tags_enabled?: boolean
  k?: number
  trials_k?: number
  with_judge?: boolean
  use_llm_judge?: boolean
  live_llm?: boolean
  policy_version?: string | null
  rag_mode?: string
  harness_mode?: string
  git_commit?: string | null
  estimated_cost_cny?: number
  degraded_notes?: string[]
  budget_capped?: boolean
  config_hash?: string
  run_key?: string
  extra?: Record<string, unknown>
  [key: string]: unknown
}

export interface EvalSummaryMetrics {
  total_cases?: number
  pass_at_1?: number
  pass_at_k?: number
  pass_pow_k?: number
  taboo_violation_rate?: number
  veto_count?: number
  avg_judge_score?: number | null
  avg_latency_ms?: number
  p95_latency_ms?: number
  tokens_used?: number
  estimated_cost_cny?: number
  gate_passed?: boolean
  recall_at_1?: number
  recall_at_3?: number
  recall_at_5?: number
  mrr?: number
  cross_layer_noise_rate?: number
  retention_top1_rate?: number
  v8_schema_accuracy?: number
  dual_evidence_rate?: number
  utility?: number
  precision?: number
  recall?: number
  f1?: number
  false_alarm_rate?: number
  hard_silence_pass_rate?: number
  boundary_pass_rate?: number
  intent_macro_f1?: number
  [key: string]: unknown
}

export interface EvalRunItem {
  id: number
  dataset_id: number
  suite: EvalSuite | string
  label: string
  external_run_id: string | null
  git_commit: string | null
  config_snapshot: EvalConfigSnapshot
  status: EvalRunStatus | string
  summary_metrics: EvalSummaryMetrics
  signoff_status: EvalSignoffStatus | string
  signoff_note: string | null
  signed_off_by: number | null
  signed_off_at: string | null
  error_msg: string | null
  created_by: number | null
  started_at: string | null
  finished_at: string | null
  created_at: string
}

export interface EvalCaseResultItem {
  id: number
  run_id: number
  case_id: number
  case_code: string
  trial_index: number
  passed: boolean
  code_scores: Record<string, unknown>
  judge_score: number | null
  judge_reason: string | null
  transcript: Array<Record<string, unknown>>
  outcome_diff: Record<string, unknown>
  latency_ms: number
  tokens_used: number | null
}

export interface EvalRunDetail {
  run: EvalRunItem
  dataset: EvalDatasetItem | null
  results: EvalCaseResultItem[]
}

export interface EvalConfigDiffEntry {
  baseline: unknown
  candidate: unknown
  changed: boolean
}

export interface EvalMetricDelta {
  metric: string
  baseline: number
  candidate: number
  delta: number
  direction: 'higher_is_better' | 'lower_is_better' | string
  is_improved: boolean | null
}

export interface EvalCaseAggregateSide {
  case_code: string
  trials: number
  passed: boolean
  any_passed: boolean
  pass_rate: number
  avg_latency_ms: number
  avg_judge_score: number | null
  tokens_used: number | null
  code_scores: Record<string, unknown>
  transcript: Array<Record<string, unknown>>
  outcome_diff: Record<string, unknown>
}

export interface EvalCaseDiffRow {
  case_code: string
  quadrant: EvalQuadrant
  baseline_passed: boolean
  candidate_passed: boolean
  baseline_pass_rate: number
  candidate_pass_rate: number
  latency_delta_ms: number
  baseline: EvalCaseAggregateSide
  candidate: EvalCaseAggregateSide
}

export interface EvalDiffReport {
  baseline: EvalRunItem
  candidate: EvalRunItem
  dataset_mismatch?: boolean
  only_in_baseline?: string[]
  only_in_candidate?: string[]
  config_diff: Record<string, EvalConfigDiffEntry>
  metric_deltas: EvalMetricDelta[]
  quadrant_counts: Record<EvalQuadrant, number>
  cases: EvalCaseDiffRow[]
}

export interface EvalRunImportPayload {
  suite: EvalSuite
  label: string
  external_run_id?: string | null
  git_commit?: string | null
  dataset?: Record<string, unknown> | null
  dataset_name?: string | null
  dataset_version?: string | null
  config_snapshot?: Record<string, unknown>
  status?: EvalRunStatus
  summary_metrics?: Record<string, unknown>
  cases?: Array<Record<string, unknown>>
  results?: Array<Record<string, unknown>>
  error_msg?: string | null
  started_at?: string | null
  finished_at?: string | null
}

export interface EvalSignoffPayload {
  decision: 'approved' | 'rejected'
  note?: string | null
}

// ── ③ Bad Case 脱敏池 ──────────────────────────────────────

export interface BadCaseToolTraceItem {
  tool?: string
  ok?: boolean
  business_ok?: boolean
  ms?: number
  step?: number
  result_chars?: number
  [key: string]: unknown
}

export interface BadCaseReportItem {
  id: number
  reporter_hash: string
  source_channel: string
  feedback_type: string
  redacted_input: string
  redacted_output: string
  note: string | null
  tool_trace_summary: BadCaseToolTraceItem[] | null
  prompt_version: string | null
  model: string | null
  status: BadCaseStatus | string
  promoted_case_id: number | null
  expires_at: string
  created_at: string
}

export interface BadCasePromotePayload {
  dataset_id?: number | null
  suite?: EvalSuite
  case_code?: string | null
  title?: string | null
  tags?: string[] | null
}

export interface BadCasePromoteResult {
  report: BadCaseReportItem
  case_id: number
  case_code: string
}

// ── ④ 24h 只读排障与审计 ───────────────────────────────────

export interface SupportGrantDetail {
  id: number
  scope: string
  note: string | null
  is_active: boolean
  expires_at: string
  revoked_at: string | null
  last_inspected_at: string | null
  last_inspected_by: number | null
  created_at: string
}

export interface SupportGrantEntry {
  user_id: number
  username: string
  display_name: string | null
  consent_required: boolean
  grant: SupportGrantDetail
}

export interface SupportInspectAgentRun {
  run_id: string
  channel: string
  model: string | null
  prompt_version: string | null
  tool_count: number
  latency_ms: number | null
  first_step_ms: number | null
  llm_steps: number | null
  prompt_tokens: number | null
  completion_tokens: number | null
  total_tokens: number | null
  cache_read_tokens: number | null
  stop_reason: string | null
  status: string
  error: string | null
  tool_calls: BadCaseToolTraceItem[] | null
  started_at: string
}

export interface SupportInspectExtractionLog {
  id: number
  raw_input_id: number | null
  model_name: string | null
  prompt_version: string | null
  confidence_avg: number | null
  user_action: string | null
  user_edits_counts: Record<string, number> | null
  latency_ms: number | null
  created_at: string
}

export interface SupportInspectRawInput {
  id: number
  kind: string
  status: string
  denoise_status: string | null
  source_channel: string | null
  error_msg: string | null
  created_at: string
  processed_at: string | null
}

export interface SupportInspectPerceptionState {
  person_id: number
  state: string
  reason_code: string | null
  recheck_on: string | null
  ignore_streak: number
  cooldown_until: string | null
  updated_at: string
}

export interface SupportInspectResult {
  target_user_id: number
  username: string
  display_name: string | null
  readonly_tx: boolean
  grant_id: number | null
  consent_required: boolean
  inspected_at: string
  agent_runs: SupportInspectAgentRun[]
  extraction_logs: SupportInspectExtractionLog[]
  raw_inputs: SupportInspectRawInput[]
  perception_states: SupportInspectPerceptionState[]
}

export interface PageMeta {
  page: number
  size: number
  total: number
  total_pages?: number
  has_next?: boolean
}

export interface PageEnvelope<T> {
  data: T[]
  meta?: PageMeta
}
