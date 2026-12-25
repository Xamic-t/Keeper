/**
 * Keeper v1.1.8 前端接口封装：
 *  · POST /api/persons/batch         — 批量修改联系人标签/圈层
 *  · GET  /api/persons/duplicates    — 扫描疑似重复联系人
 *  · POST /api/persons/merge         — 单事务无损合并重复联系人
 *  · GET  /api/admin/slo/health      — Owner 只读 SLO 与 PostgreSQL 索引健康面板
 */

import { api } from '@/api/client'
import type { Circle } from '@/api/types'

export interface BatchPersonUpdateIn {
  person_ids: number[]
  add_persona_tags?: string[]
  remove_persona_tags?: string[]
  circle?: Circle
}

export interface BatchPersonUpdateOut {
  updated_count: number
  updated_ids: number[]
  skipped_ids: number[]
  circle: Circle | null
  added_tags: string[]
  removed_tags: string[]
}

export interface DuplicatePersonBrief {
  id: number
  nickname: string
  aliases: string[]
  circle: Circle
  stage: string
  persona_tags: string[]
  record_count: number
}

export interface DuplicateCandidateOut {
  primary: DuplicatePersonBrief
  duplicate: DuplicatePersonBrief
  reasons: string[]
  score: number
}

export interface PersonMergeOut {
  primary_id: number
  merged_from_id: number
  nickname: string
  aliases: string[]
  persona_tags: string[]
  dropped_persona_tags?: string[]
  note_truncated?: boolean
  circle: Circle
  moved: Record<string, number>
}

export type SloStatus = 'healthy' | 'degraded' | 'critical' | 'no_data'

export interface SloHealthOut {
  overall_status: SloStatus
  window_hours: number
  slo_targets: {
    api_p95_ms: number
    llm_p95_ms: number
    extraction_p95_ms: number
    error_rate_max: number
    max_pending_jobs: number
    max_stale_jobs: number
  }
  api: {
    sample_count: number
    error_count: number
    error_rate: number
    p50_ms: number | null
    p95_ms: number | null
    status: SloStatus
  }
  llm: {
    total_runs: number
    failed_runs: number
    degraded_runs: number
    error_rate: number
    p50_ms: number | null
    p95_ms: number | null
    extraction_count: number
    extraction_failed: number
    extraction_p50_ms: number | null
    extraction_p95_ms: number | null
    status: SloStatus
  }
  job_queue: {
    pending: number
    running: number
    failed: number
    stale_running: number
    oldest_pending_age_s: number
    status: SloStatus
  }
  postgres: {
    available: boolean
    cache_hit_ratio: number | null
    tables: Array<{
      table: string
      live_tuples: number
      dead_tuples: number
      dead_ratio_pct: number
      seq_scan: number
      idx_scan: number
      index_usage_pct: number | null
      seq_scan_heavy: boolean
      bloat_warning: boolean
    }>
    unused_indexes: Array<{
      table: string
      index: string
      idx_scan: number
      size_bytes: number
    }>
    slow_queries: {
      source: string
      active_slow_count: number
      top_mean_ms: Array<{
        query_id: string
        calls: number
        mean_ms: number
        max_ms: number
      }>
    }
    warnings: string[]
  }
  generated_at: string
}

export const v118Api = {
  batchUpdatePersons(payload: BatchPersonUpdateIn): Promise<BatchPersonUpdateOut> {
    return api.post<BatchPersonUpdateOut>('/persons/batch', payload)
  },

  findDuplicatePersons(): Promise<DuplicateCandidateOut[]> {
    return api.get<DuplicateCandidateOut[]>('/persons/duplicates')
  },

  mergePersons(primaryId: number, duplicateId: number): Promise<PersonMergeOut> {
    return api.post<PersonMergeOut>('/persons/merge', {
      primary_id: primaryId,
      duplicate_id: duplicateId,
    })
  },

  fetchSloHealth(windowHours = 24): Promise<SloHealthOut> {
    return api.get<SloHealthOut>('/admin/slo/health', { window_hours: windowHours })
  },
}
