/**
 * Keeper v1.2.0 前端类型化接口封装：
 *  · Memory 2.0（三层记忆装配、人物关系图谱、睡眠记忆巩固）
 *  · Knowledge Base 2.0（私有文档管理、BM25 + 向量混合语义检索）
 *  · Real-Time Metering & Quotas（滑动窗实时计量、跨租户缓存命中率与单位成本、配额阈值热更新）
 *
 * 定位：纯企业级 AI 引擎与运维配额治理接口（无任何商业订阅/售卖逻辑）。
 */
import { api } from '@/api/client'

// ── Memory 2.0 ─────────────────────────────────────────────

export interface MemoryFactItem {
  id: number
  content: string
  category: string
  weight?: number
  confidence?: number | null
  layer?: string | null
  scene_role?: string | null
  superseded_by?: number | null
  conflicts_with_fact_id?: number | null
  created_at?: string | null
}

export interface SemanticMemoryLayer {
  active_count: number
  superseded_count: number
  facts: MemoryFactItem[]
  superseded_facts?: MemoryFactItem[]
}

export interface EpisodicMemoryItem {
  id: number
  person_id?: number
  period_start: string
  period_end: string
  summary: string
  key_topics: string[]
  source_count: number
  created_at?: string | null
  updated_at?: string | null
}

export interface PersonMemoryLayers {
  person_id: number
  core: Record<string, unknown>
  semantic: SemanticMemoryLayer
  episodic: EpisodicMemoryItem[]
  relations: PersonRelationItem[]
}

export interface PersonRelationItem {
  id: number
  source_person_id: number
  target_person_id: number
  direction?: 'outgoing' | 'incoming'
  relation_type: string
  relation_label?: string
  note: string
  confidence: number
  peer_person_id?: number
  peer_nickname?: string
  peer_subject_type?: string
  peer_persona_tags?: string[]
  peer_summary?: string
  created_at?: string | null
}

export interface PersonRelationCreateIn {
  target_person_id: number
  relation_type: string
  note?: string
  confidence?: number
}

export interface MemoryConsolidateIn {
  person_id?: number
  window_days?: number
  as_of?: string
}

export interface MemoryConsolidateOut {
  consolidated_count: number
  episodes: EpisodicMemoryItem[]
}

// ── Knowledge Base 2.0 ─────────────────────────────────────

export type KnowledgeDocType = 'markdown' | 'txt' | 'csv' | 'pdf'

export interface KnowledgeDocItem {
  id: number
  title: string
  doc_type: KnowledgeDocType | string
  source_filename: string | null
  chunk_count: number
  byte_size: number
  status: string
  created_at: string | null
  updated_at: string | null
}

export interface KnowledgeDocCreateIn {
  title: string
  doc_type?: KnowledgeDocType
  content: string
  source_filename?: string
}

export interface KnowledgeSearchIn {
  query: string
  limit?: number
  doc_ids?: number[]
  doc_type?: KnowledgeDocType
  person_id?: number
  max_snippet_chars?: number
}

export interface KnowledgeSearchHit {
  id: number
  doc_id: number
  doc_title: string
  chunk_index: number
  heading_path: string
  content: string
  compressed_context: string
  score: number
  bm25_score: number
  vector_score: number
}

export interface KnowledgeGateStats {
  total_candidates: number
  blocked_status: number
  blocked_taboo: number
  blocked_budget: number
  blocked_feedback: number
}

export interface KnowledgeSearchOut {
  query: string
  mode: string
  reranked: boolean
  items: KnowledgeSearchHit[]
  gate_stats: KnowledgeGateStats
  searched_at?: string
}

// ── Real-Time Metering & Quotas ────────────────────────────

export interface QuotaMetricBlock {
  used: number
  limit: number
  remaining: number
  ratio: number
  soft_warn: boolean
  exceeded: boolean
}

export interface TenantQuotaConfig {
  user_id: number
  daily_token_limit: number
  monthly_token_limit: number
  daily_vision_limit: number
  monthly_asr_seconds_limit: number
  kb_max_bytes: number
  soft_warn_ratio: number
  hard_stop_enabled: boolean
  updated_at: string | null
}

export interface MeteringModelShare {
  model_name: string
  tokens: number
  cache_read_tokens: number
  cache_hit_rate: number
  cost_yuan: number
  share?: number
}

export interface MyMeteringStatus {
  status: 'normal' | 'warning' | 'exceeded'
  max_ratio: number
  soft_warn_ratio: number
  hard_stop_enabled: boolean
  window_hours: number
  month_days: number
  as_of: string
  metrics: {
    daily_tokens: QuotaMetricBlock
    monthly_tokens: QuotaMetricBlock
    daily_vision: QuotaMetricBlock
    monthly_asr_seconds: QuotaMetricBlock
    kb_bytes: QuotaMetricBlock
  }
  warnings: string[]
  cache_read_tokens: number
  cache_hit_rate: number
  cost_yuan: number
  unit_cost_per_1k_tokens: number
  quota: TenantQuotaConfig
  model_distribution: MeteringModelShare[]
}

export interface AdminMeteringTenantRow {
  user_id: number
  username: string
  role: string
  is_active: boolean
  status: 'normal' | 'warning' | 'exceeded'
  max_ratio: number
  daily_tokens: number
  daily_token_limit: number
  monthly_tokens: number
  monthly_token_limit: number
  daily_vision: number
  daily_vision_limit: number
  monthly_asr_seconds: number
  monthly_asr_seconds_limit: number
  kb_bytes: number
  kb_max_bytes: number
  cache_read_tokens: number
  cache_hit_rate: number
  cost_yuan: number
  unit_cost_per_1k_tokens: number
  soft_warn_ratio: number
  hard_stop_enabled: boolean
  warnings: string[]
}

export interface AdminMeteringOverview {
  window_days: number
  as_of: string
  total_tenants: number
  active_tenants: number
  warning_tenants: number
  exceeded_tenants: number
  total_tokens: number
  total_cache_read_tokens: number
  cache_hit_rate: number
  total_vision_calls: number
  total_asr_seconds: number
  total_kb_bytes: number
  total_cost_yuan: number
  avg_unit_cost_per_1k_tokens: number
  avg_cost_per_active_tenant: number
  model_distribution: MeteringModelShare[]
  tenants: AdminMeteringTenantRow[]
}

export interface TenantQuotaPatchIn {
  daily_token_limit?: number
  monthly_token_limit?: number
  daily_vision_limit?: number
  monthly_asr_seconds_limit?: number
  kb_max_bytes?: number
  soft_warn_ratio?: number
  hard_stop_enabled?: boolean
}

export const v120Api = {
  // Memory 2.0
  getPersonMemoryLayers(personId: number): Promise<PersonMemoryLayers> {
    return api.get<PersonMemoryLayers>(`/persons/${personId}/memory-layers`)
  },

  listPersonRelations(personId: number): Promise<PersonRelationItem[]> {
    return api.get<PersonRelationItem[]>(`/persons/${personId}/relations`)
  },

  addPersonRelation(
    personId: number,
    payload: PersonRelationCreateIn,
  ): Promise<PersonRelationItem> {
    return api.post<PersonRelationItem>(`/persons/${personId}/relations`, payload)
  },

  deletePersonRelation(personId: number, relationId: number): Promise<void> {
    return api.delete<void>(`/persons/${personId}/relations/${relationId}`)
  },

  consolidateMemories(payload?: MemoryConsolidateIn): Promise<MemoryConsolidateOut> {
    return api.post<MemoryConsolidateOut>('/memory/consolidate', payload ?? {})
  },

  // Knowledge Base 2.0
  listKnowledgeDocs(): Promise<KnowledgeDocItem[]> {
    return api.get<KnowledgeDocItem[]>('/knowledge/docs')
  },

  uploadKnowledgeDoc(payload: KnowledgeDocCreateIn | FormData): Promise<KnowledgeDocItem> {
    return api.post<KnowledgeDocItem>('/knowledge/docs', payload, { timeoutMs: 90_000 })
  },

  deleteKnowledgeDoc(docId: number): Promise<void> {
    return api.delete<void>(`/knowledge/docs/${docId}`)
  },

  searchKnowledgeBase(payload: KnowledgeSearchIn): Promise<KnowledgeSearchOut> {
    return api.post<KnowledgeSearchOut>('/knowledge/search', payload)
  },

  // Real-Time Metering & Quotas
  getMyMetering(params?: { window_hours?: number; month_days?: number }): Promise<MyMeteringStatus> {
    return api.get<MyMeteringStatus>('/metering/me', params)
  },

  getAdminMeteringOverview(days = 30): Promise<AdminMeteringOverview> {
    return api.get<AdminMeteringOverview>('/admin/metering/overview', { days })
  },

  updateAdminTenantQuota(
    targetUserId: number,
    payload: TenantQuotaPatchIn,
  ): Promise<TenantQuotaConfig> {
    return api.patch<TenantQuotaConfig>(`/admin/metering/quotas/${targetUserId}`, payload)
  },
}
