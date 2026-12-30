/** 后端返回的数据结构。与 docs/10-接口响应规范.md 一一对应。 */

export interface UserOut {
  id: number
  username: string
  display_name: string | null
  role: string
}

export type Circle = 'core' | 'pool'

export interface PersonListItem {
  id: number
  nickname: string
  subject_type?: string
  circle?: Circle
  stage: string
  stage_source: string
  tags: string[]
  persona_tags?: string[]
  last_interaction_at: string | null
}

export interface PromotionCandidateOut {
  person_id: number
  nickname: string
  reasons: string[]
  max_single_amount: string
  last_interaction_at: string | null
}

export interface RelationshipOut {
  roles: string[]
  circle?: Circle
  stage: string
  stage_source: string
  birthday_type: string | null
  birthday_solar: string | null
  birthday_lunar: { month: number; day: number; is_leap?: boolean } | null
  gift_budget_min: string | null
  gift_budget_max: string | null
  taboo: string[]
  total_in: string
  total_out: string
  last_interaction_at: string | null
}

export interface PersonOut {
  id: number
  nickname: string
  subject_type?: string
  profile?: Record<string, unknown>
  persona_tags?: string[]
  aliases: string[]
  platform_ids: Record<string, unknown>
  contact: Record<string, unknown>
  note: string | null
  created_at: string
  updated_at: string
  relationship: RelationshipOut
}

/** 人设标签（v3.8）：人工维护，可置顶 */
export interface PersonTagOut {
  id: number
  label: string
  category: 'role' | 'career' | 'age' | 'wealth' | 'custom'
  is_pinned: boolean
  created_at: string
}

/** 关系温度与需求感知落点（v3.9，ARCHITECTURE §23.12） */
export interface TemperatureFactor {
  label: string
  raw: number
  normalized: number
  weight: number
}

export interface TemperatureOut {
  score: number | null
  insufficient: boolean
  trend: number | null
  direction: 'up' | 'down' | 'flat' | 'unknown'
  scenario: boolean
  quadrant: 'act' | 'hold' | 'maintain' | 'care' | 'unknown'
  quadrant_label: string
  declining_factors: number
  alert_allowed: boolean
  factors: Record<string, TemperatureFactor>
  history: { day: string; score: number | null; trend: number | null }[]
  computed_at: string | null
}

/** 档案页事件区用（v3.8，D9 全量滚动） */
export interface PersonEventOut {
  id: number
  title: string
  type: string
  occurs_on: string
}

export interface PersonDetail extends PersonOut {
  tags: string[]
  counts: { facts: number; ledger: number; events: number; todos: number }
  summary: string | null
  summary_stale: boolean
  person_tags?: PersonTagOut[]
  derived_tags?: string[]
}

export interface FactOut {
  id: number
  person_id: number
  content: string
  category: string
  weight: number
  confidence: number
  evidence: string | null
  source_type?: 'screenshot' | 'text' | 'manual' | string
  raw_input_id?: number | null
  thumb_url?: string | null
  raw_text?: string | null
  status: string
  layer?: 'meta' | 'behavior' | 'attitude' | null
  scene_role?: 'emotional_care' | 'busy_hold' | 'advice_seek' | 'social_opening' | 'none' | null
  ends_at?: string | null
  extraction_log_id?: number | null
  captured_by?: string | null
  captured_at?: string | null
  last_confirmed_at: string | null
  created_at: string
}

export interface TagOut {
  id: number
  person_id: number
  key: string
  value: string
  confidence: number | null
  expires_at: string | null
}

export interface LedgerOut {
  id: number
  person_id: number
  person_nickname?: string | null
  direction: string
  kind: string
  amount: string
  currency: string
  occurred_at: string
  due_date: string | null
  settled_at: string | null
  note: string | null
  created_at: string
}

export interface LedgerSummaryOut {
  total_in: string
  total_out: string
  unsettled_count: number
  unsettled_amount: string
}

export interface LedgerPageMeta {
  total: number
  page: number
  size: number
  total_pages: number
  has_next: boolean
  summary: LedgerSummaryOut
}

export interface CalendarItem {
  day: string
  title: string
  type: string
  person_id: number | null
  event_id: number | null
  lunar: boolean
  rrule?: string | null
}

export type TodoPatchScope = 'single' | 'all'

export interface TodoOut {
  id: number
  person_id: number | null
  title: string
  detail: string | null
  source: string
  source_id: number | null
  ai_reason: string | null
  due_date: string | null
  due_time?: string | null
  rrule?: string | null
  lunar?: boolean
  recur_end_on?: string | null
  parent_todo_id?: number | null
  status: string
  done_at: string | null
  created_at: string
  remind_policy: RemindPolicy
  remind_offsets: number[]
  next_todo?: TodoOut | null
}

export interface TaskItem {
  type: 'reminder' | 'todo'
  title: string
  subtitle: string
  person_id: number | null
  source_id: number | null
  due: string | null
  due_time?: string | null
  rrule?: string | null
  lunar?: boolean
  recur_end_on?: string | null
  parent_todo_id?: number | null
  priority: number
  /** 提醒没推出去（没配通道 / 通道失败）：内容在，但用户没收到推送 */
  unsent?: boolean
  unsent_reason?: string | null
  /** v3.8：待办编辑抽屉直接带出备注与提醒策略，不额外打详情接口 */
  detail?: string | null
  remind_policy?: RemindPolicy | null
  remind_offsets?: number[] | null
}

/** 待办提醒策略（docs/50 E2/E3）：none 不提醒；daily 每天；weekly 每周最多 4 次 */
export type RemindPolicy = 'none' | 'once' | 'daily' | 'weekly' | 'custom'

export interface TodoReminderOut {
  id: number
  remind_on: string
  offset_days: number
  status: 'pending' | 'sent' | 'skipped' | string
  sent_at: string | null
}

export interface TodoTemplateOut {
  id: number
  title: string
  detail: string | null
  position: number
  is_active: boolean
  rrule?: string
  person_id?: number | null
  created_at: string
}

export interface OnboardingOut {
  show: boolean
  confirmed_persons: number
  confirmed_facts: number
  has_channel: boolean
}

export interface TodayView {
  date: string
  tasks: TaskItem[]
  tasks_more: number
  pending_count: number
  pending_preview: { fact_id: number; nickname: string; content: string } | null
  recent: { kind: string; person_id: number; nickname: string; content: string; at: string }[]
  onboarding?: OnboardingOut
  degraded: boolean
}

export interface ConfirmationItem {
  id: number
  content: string
  category: string
  confidence: number
  evidence: string | null
  raw_input_id: number | null
  thumb_url: string | null
  kind: string
  layer?: 'meta' | 'behavior' | 'attitude' | null
  conflicts_with_fact_id?: number | null
  conflicts_with_content?: string | null
  extra?: Record<string, unknown> | null
  created_at: string
}

export interface ConfirmationGroup {
  person_id: number | null
  nickname: string
  person_status?: 'confirmed' | 'pending' | null
  person_circle?: Circle | null
  items: ConfirmationItem[]
}

/**
 * 管理后台概览（2026-11-03 新增）。
 *
 * 只含**数量**，不含任何用户内容——后台看的是"用得多不多"，不是"记了什么"。
 */
export interface AdminTotals {
  persons: number
  facts: number
  pending_confirmations: number
  todos_open: number
  ledger: number
  reminders_sent: number
  raw_inputs: number
  chat_messages: number
}

export interface AdminUserStats extends AdminTotals {
  id: number | null
  username: string
  display_name: string | null
  role: string
  is_active: boolean
  created_at: string
  last_login_at: string | null
  last_active_at: string | null
}

export interface AdminOverview {
  accounts: { total: number; owners: number; active: number; disabled: number }
  totals: AdminTotals
  users: AdminUserStats[]
  system: { app_env: string; app_version: string; migration: string | null; today: string }
}

export interface AdminSystemHealth {
  jobs: { pending: number; running: number; failed: number; stale_running: number }
  rag: {
    total_chunks: number
    embedded_chunks: number
    coverage_pct: number
    catalog_chunks: number
  }
  raw_inputs: { pending: number; processing: number; failed: number }
  generated_at: string
}

export interface AdminCommercialUser {
  id: number
  username: string
  display_name: string | null
  role: string
  is_active: boolean
  plan_tier: string
  daily_extract_limit: number
  monthly_extract_limit: number
  daily_chat_limit: number
  monthly_chat_limit: number
  daily_asr_limit: number
  monthly_asr_limit: number
  monthly_asr_minutes_limit: number
  active_7d: boolean
  active_30d: boolean
  active_days_30d: number
  extract_30d: number
  chat_30d: number
  asr_30d: number
  asr_minutes_30d: number
  extraction_confirmed: number
  extraction_edited: number
  extraction_rejected: number
  acceptance_rate_pct: number | null
  estimated_cost_cny: number
}

export interface AdminCommercialMetrics {
  totals: {
    total_users: number
    active_users_7d: number
    active_users_30d: number
    total_extract_30d: number
    total_chat_30d: number
    total_asr_minutes_30d: number
    total_estimated_cost_cny: number
    avg_acceptance_rate_pct: number | null
    active_invites: number
    used_invites: number
  }
  runtime: {
    harness_runs: number
    native_runs: number
    degraded_runs: number
    failed_runs: number
    harness_ratio_pct: number
    extraction_total: number
    extraction_fallback: number
    extraction_failed: number
    fallback_rate_pct: number
    failure_rate_pct: number
    scheduler_status: string
    last_temperature_snapshot_day: string | null
    last_reminder_sent_at: string | null
    jobs_pending: number
    jobs_failed: number
  }
  users: AdminCommercialUser[]
  generated_at: string
}

export interface AdminUserOut {
  id: number
  username: string
  display_name: string | null
  role: string
  is_active: boolean
  last_login_at: string | null
  created_at: string
}

export interface ProfileFieldOut {
  id: number
  key: string
  label: string
  type: 'text' | 'number' | 'date' | 'select' | 'multi_select' | 'bool'
  options: unknown[]
  layer: 'meta' | 'behavior' | 'attitude'
  subject_type: string | null
  required: boolean
  is_active: boolean
  created_at: string
}

export interface AdminAuditLog {
  id: number
  actor_id: number
  action: string
  target_id: number | null
  detail: Record<string, unknown>
  created_at: string
}

export interface SettingsOut {
  keep_original_images: boolean
  prompt_versions?: {
    extract: string
    assistant: string
    harness_task?: string
    reminder: string
    summary: string
    infer_preference?: string
  }
  models?: { vision: string; fallback: string }
  channels: {
    id: number
    kind: string
    name: string
    priority: number
    is_active: boolean
    has_secret: boolean
  }[]
}

export interface TodayIngestSummary {
  scanned: number
  denoised: number
  pending_created: number
}

export interface UserSearchItemOut {
  content: string
  source_type: 'fact' | 'raw_input' | 'summary' | 'product' | string
  source_id: number | null
  person_id: number | null
  person_nickname: string | null
  fact_id: number | null
  raw_input_id: number | null
  thumb_url: string | null
  scope: string
  layer: string | null
  category: string | null
  score: number
  fact_weight?: number | null
  product_meta?: Record<string, unknown> | null
}

export interface UserSearchOut {
  query: string
  semantic: boolean
  items: UserSearchItemOut[]
}

export interface WrittenItemOut {
  entity_type: 'fact' | 'event' | 'ledger' | 'todo' | string
  id: number
  person_id: number | null
  person_name?: string | null
  category?: string | null
  is_high_risk?: boolean
  summary: string
  evidence?: string | null
}

export interface RawInputOut {
  id: number
  kind: string
  status: string
  denoise_status?: 'none' | 'skipped_noise' | 'extracted_empty' | 'extracted'
  source_channel?: 'web' | 'pc_sync'
  person_id: number | null
  original_filename: string | null
  raw_text?: string | null
  error_msg: string | null
  extraction_log_id?: number | null
  auto_applied_count?: number
  applied_summary?: Record<string, unknown> | null
  written_items?: WrittenItemOut[]
  created_at: string
  processed_at: string | null
}

/**
 * 助理对话（首页多轮对话，带已执行的动作）。
 */
export interface AssistantAction {
  type:
    | 'create_todo'
    | 'create_event'
    | 'add_fact'
    | 'create_ledger'
    | 'product_import'
    | 'chat_ingest'
    | string
  ok: boolean
  summary: string
  ref_id: number | null
  reason: string | null
  meta?: Record<string, unknown> | null
}

export interface AssistantMessage {
  id: number | null
  role: 'user' | 'assistant'
  content: string
  actions: AssistantAction[]
  image_raw_input_id: number | null
  created_at: string
}

export interface AssistantTurn {
  reply: string
  actions: AssistantAction[]
  user_message_id: number | null
  assistant_message_id: number | null
  raw_input_id: number | null
  extraction_log_id?: number | null
  written_items?: WrittenItemOut[]
  intent?: string | null
}

export type ProductStatus = 'active' | 'seasonal' | 'archived'

export interface ProductOut {
  id: number
  name: string
  category: string
  price_min: string | null
  price_max: string | null
  price_label: string | null
  status: ProductStatus
  selling_points: string | null
  scene_tags: string[]
  target_audience: string | null
  avoid_taboos: string[]
  created_at: string
  updated_at: string
}

export interface ProductImportPreview {
  headers: string[]
  sample_rows: string[][]
  total_rows: number
  suggested_mapping: Record<string, string | null>
}

export interface StagedProductOut {
  id: number
  name: string
  category: string
  price_min: string | null
  price_max: string | null
  status: ProductStatus
  selling_points: string | null
  scene_tags: string[]
  target_audience: string | null
  avoid_taboos: string[]
  conflict_product_id: number | null
  conflict_name: string | null
}

export interface ProductImportStageOut {
  batch_id: string
  ai_degraded: boolean
  items: StagedProductOut[]
}

export interface ProductImportConfirmOut {
  created: number
  updated: number
  skipped: number
}

export interface InferredPreferenceOut {
  id: number
  person_id: number
  kind: 'gift' | 'product'
  product_id: number | null
  label: string
  price_label: string | null
  is_seasonal: boolean
  reason: string
  cluster_summary: string | null
  evidence_fact_ids: number[]
  persona_evidence?: { tag: string; weight_note: string }[]
  catalog_code: string | null
  confidence: number
  status: 'active' | 'dismissed'
  dismissed_at: string | null
  created_at: string
}

export interface SyncDeviceStats {
  scanned?: number
  duplicated?: number
  denoised?: number
  pending_created?: number
  skipped?: number
}

export interface SyncDeviceOut {
  id: number
  name: string
  token_prefix: string
  sync_scope: 'core_only' | 'all'
  auto_discover_new: boolean
  last_sync_at: string | null
  last_stats: SyncDeviceStats | null
  revoked_at: string | null
  created_at: string
}

export interface SyncDeviceCreatedOut extends SyncDeviceOut {
  token: string
}

export interface QuotaMetricOut {
  used: number
  limit: number
  remaining: number
  ratio: number
  warning: boolean
  exceeded: boolean
}

export interface QuotaPairOut {
  daily: QuotaMetricOut
  monthly: QuotaMetricOut
}

export interface QuotaStatusOut {
  plan_tier: 'trial' | 'standard' | 'pro' | 'unlimited' | string
  date: string
  month: string
  warn_ratio: number
  extract: QuotaPairOut
  chat: QuotaPairOut
  asr: QuotaPairOut & { monthly_minutes: QuotaMetricOut }
  warnings: string[]
}

export interface InviteCodeOut {
  id: number
  code: string
  plan_tier: 'trial' | 'standard' | 'pro' | string
  note: string | null
  status: 'active' | 'used' | 'expired' | 'revoked' | string
  expires_at: string | null
  created_by_username: string | null
  used_by: number | null
  used_by_username: string | null
  used_at: string | null
  revoked_at: string | null
  created_at: string
}

export interface PersonImportRowPreviewOut {
  row_index: number
  nickname: string
  aliases: string[]
  circle: Circle
  roles: string[]
  birthday_type: 'solar' | 'lunar' | null
  birthday_solar: string | null
  birthday_lunar: { month: number; day: number; is_leap?: boolean } | null
  taboo: string[]
  gift_budget_min: string | null
  gift_budget_max: string | null
  note: string | null
  matched_person_id: number | null
  matched_nickname: string | null
  match_reason: string | null
  default_action: 'create' | 'merge' | 'skip'
}

export interface PersonImportPreviewOut {
  headers: string[]
  suggested_mapping: Record<string, string | null>
  total_rows: number
  duplicate_count: number
  items: PersonImportRowPreviewOut[]
}

export interface PersonImportConfirmOut {
  created: number
  merged: number
  skipped: number
  person_ids: number[]
}

/* ============================================================================
 * Keeper v1.1.0 C 端新增类型（模块 1 / 2 / 5 / 6）
 * ============================================================================ */

export interface ExtractionFactItem {
  id: number
  person_id: number
  content: string
  category: string
  layer?: string | null
  scene_role?: string | null
  ends_at?: string | null
  evidence?: string | null
  status: string
}

export interface ExtractionEventItem {
  id: number
  person_id: number
  type: string
  title: string
  occurs_on: string
  status: string
}

export interface ExtractionLedgerItem {
  id: number
  person_id: number
  direction: string
  kind: string
  amount: string
  occurred_at: string
  note?: string | null
  status: string
}

export interface ExtractionBatchDetailOut {
  extraction_log_id: number
  raw_input_id: number | null
  person_id: number | null
  prompt_version: string
  model_name: string
  user_action: string
  auto_applied_count: number
  added_persona_tags: string[]
  user_edits: Record<string, unknown> | null
  created_at: string
  facts: ExtractionFactItem[]
  events: ExtractionEventItem[]
  ledgers: ExtractionLedgerItem[]
  written_items?: WrittenItemOut[]
}

export interface ExtractionBatchRevokeOut {
  extraction_log_id?: number
  revoked_facts?: number
  revoked_events?: number
  revoked_ledgers?: number
  removed_persona_tags?: string[]
  total_revoked?: number
  [key: string]: unknown
}

export type PerceptionTier = 'T1' | 'T2' | 'T3'

export type PerceptionAction =
  | 'T1_CARE'
  | 'T2_OPENING'
  | 'T2_POST_CARE'
  | 'T2_ADVICE'
  | 'T3_INQUIRY'
  | 'T3_CARE'
  | 'SILENT_HOLD'
  | 'MAINTAIN'
  | 'NONE'
  | string

export interface PerceptionDecisionOut {
  person_id: number
  nickname: string
  status: 'emit' | 'silent_watch' | 'cooldown' | 'maintain' | 'dormant' | string
  action: PerceptionAction
  tier: PerceptionTier | null
  next_state: string
  reason_code: string | null
  recheck_on: string | null
  ignore_streak: number
  cooldown_until: string | null
  cooldown_reset: boolean
  source_fact_id: number | null
  signal_role: string | null
  headline: string
  suggestion: string
  reasons: string[]
  script: string
  degraded: boolean
  high_turn_conflict: boolean
  temp_score: number | null
  temp_trend: number | null
  recency_hours: number
  inactive_days: number | null
  allow_push: boolean
  inquiry_prompt: string | null
  rules_hit: string[]
}

export interface PerceptionTodayOut {
  day: string
  items: PerceptionDecisionOut[]
  counts_by_tier: { T1: number; T2: number; T3: number }
  silent_watch_count: number
  cooldown_count: number
  dormant_count: number
  push_plan?: Record<string, unknown>
}

export interface SilentWatchItemOut {
  person_id: number
  nickname: string
  state: string
  reason_code: string | null
  source_fact_id: number | null
  recheck_on: string | null
  is_due: boolean
  ignore_streak: number
  updated_at: string | null
}

export type PerceptionAnswer =
  | 'busy'
  | 'not_busy'
  | 'yes'
  | 'no'
  | 'done'
  | 'to_todo'
  | 'ignore'

export interface GentleT3CareOut {
  headline?: string
  suggestion?: string
  script?: string
  reasons?: string[]
  [key: string]: unknown
}

export interface PerceptionRespondOut {
  person_id: number
  answer: string
  state: string
  action?: string
  tier?: string
  recheck_on?: string | null
  ignore_streak?: number
  cooldown_until?: string | null
  t3_care: GentleT3CareOut | null
}

export type BadCaseSourceChannel = 'assistant' | 'extract' | 'recommend' | 'reminder'

export type BadCaseFeedbackType =
  | 'off_topic'
  | 'missed_profile'
  | 'hallucination'
  | 'taboo_hit'
  | 'wrong_action'
  | 'other'

export interface BadCaseSubmitIn {
  source_channel: BadCaseSourceChannel
  feedback_type: BadCaseFeedbackType
  raw_input: string
  raw_output?: string
  note?: string
  tool_trace?: Record<string, unknown>[]
  prompt_version?: string
  model?: string
}

export interface BadCaseSubmitOut {
  id: number
  status: string
  expires_at: string
  redacted_input: string
}

export interface SupportAccessGrantOut {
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

export interface SupportAccessStatusOut {
  user_id: number
  consent_required: boolean
  active_grant: SupportAccessGrantOut | null
  recent_grants: SupportAccessGrantOut[]
  revoked_count?: number
}

/* ============================================================================
 * Keeper v1.1.1 微信记录导入 & 数据便携导出类型
 * ============================================================================ */

export type ChatExportSourceFormat = 'auto' | 'wechat_text' | 'txt' | 'json' | 'csv' | 'html'

export interface ChatExportJsonIn {
  content: string
  person_id?: number | string
  self_names?: string[]
  filename?: string
  source_format?: ChatExportSourceFormat
}

export interface ChatExportFileIn {
  file: File
  person_id?: number | string
  self_names?: string[]
  source_format?: ChatExportSourceFormat
}

export interface ChatExportOut {
  raw_input_ids: number[]
  chunk_count: number
  message_count: number
  speakers: string[]
  extraction_ids: number[]
  auto_written: number
  pending_confirmations: number
  written_items?: WrittenItemOut[]
  status: string
}

export type ExportFormat = 'md' | 'json'

export interface DownloadResult {
  filename: string
  size: number
  contentType: string
}
