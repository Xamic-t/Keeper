/** 后端返回的数据结构。与 docs/10-接口响应规范.md 一一对应。 */

export interface UserOut {
  id: number
  username: string
  display_name: string | null
  role: string
}

export interface PersonListItem {
  id: number
  nickname: string
  subject_type?: string
  stage: string
  stage_source: string
  tags: string[]
  last_interaction_at: string | null
}

export interface RelationshipOut {
  roles: string[]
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
  status: string
  layer?: 'meta' | 'behavior' | 'attitude' | null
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
}

export interface TodoOut {
  id: number
  person_id: number | null
  title: string
  detail: string | null
  source: string
  source_id: number | null
  ai_reason: string | null
  due_date: string | null
  status: string
  done_at: string | null
  created_at: string
  remind_policy: RemindPolicy
  remind_offsets: number[]
}

export interface TaskItem {
  type: 'reminder' | 'todo'
  title: string
  subtitle: string
  person_id: number | null
  source_id: number | null
  due: string | null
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

export interface TodoTemplateOut {
  id: number
  title: string
  detail: string | null
  position: number
  is_active: boolean
  created_at: string
}

export interface TodayView {
  date: string
  tasks: TaskItem[]
  tasks_more: number
  pending_count: number
  pending_preview: { fact_id: number; nickname: string; content: string } | null
  recent: { kind: string; person_id: number; nickname: string; content: string; at: string }[]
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
  created_at: string
}

export interface ConfirmationGroup {
  person_id: number | null
  nickname: string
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
  prompt_versions?: { extract: string; assistant: string; reminder: string; summary: string }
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

export interface RawInputOut {
  id: number
  kind: string
  status: string
  person_id: number | null
  original_filename: string | null
  error_msg: string | null
  created_at: string
  processed_at: string | null
}

/** 对话接口的返回。对应 docs/07 5.1「对话」那张响应表。 */
export interface ChatFactRef {
  id: number | null
  content: string
  evidence: string | null
}

/**
 * 助理对话（2026-11-03 新增）。
 *
 * 和 ChatReply 的区别：ChatReply 是投喂对话框的返回（规则路由，没有动作），
 * 这里是主界面「助理」页的多轮对话，带已执行的动作。
 */
export interface AssistantAction {
  type: 'create_todo' | 'create_event' | 'add_fact' | 'create_ledger' | string
  ok: boolean
  summary: string
  ref_id: number | null
  reason: string | null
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
}

export interface ChatReply {
  reply: string
  /** feed = 投喂回执，query = 检索回答，clarify = 反问是谁 */
  intent: 'feed' | 'query' | 'clarify' | string
  person_id: number | null
  nickname: string | null
  facts: ChatFactRef[]
  raw_input_id: number | null
  pending_count: number
}
