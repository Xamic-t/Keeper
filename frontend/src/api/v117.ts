/**
 * Keeper v1.1.7 前端接口封装：
 *  · GET    /api/trash
 *  · POST   /api/trash/{entity_type}/{entity_id}
 *  · POST   /api/trash/{entity_type}/{entity_id}/restore
 *  · POST   /api/workspace/sample/load
 *  · GET    /api/workspace/sample/preview-clear
 *  · DELETE /api/workspace/sample
 *  · GET    /api/workspace/monthly-summary
 */
import { api } from '@/api/client'

export type TrashEntityType = 'person' | 'fact' | 'event' | 'todo' | 'product' | 'ledger'

export interface TrashItemOut {
  entity_type: TrashEntityType
  entity_id: number
  title: string
  subtitle: string | null
  is_sample: boolean
  deleted_at: string
  expires_at: string
  days_remaining: number
}

export interface TrashListOut {
  items: TrashItemOut[]
  total: number
  retention_days: number
}

export interface RestoredItemOut {
  entity_type: TrashEntityType
  entity_id: number
  title: string
  restored_at: string
}

export interface SampleCountsOut {
  persons: number
  facts: number
  events: number
  todos: number
  products: number
  ledger: number
}

export interface SampleLoadOut {
  already_loaded: boolean
  counts: SampleCountsOut
  total: number
}

export interface SamplePreviewOut {
  has_sample: boolean
  counts: SampleCountsOut
  total: number
}

export interface SampleClearOut {
  deleted: SampleCountsOut
  total: number
}

export interface MonthlySummaryOut {
  month: string
  persons_maintained: number
  facts_recorded: number
  followups_completed: number
  reminders_acted_on: number
  ledger_entries: number
  note: string
}

export const v117Api = {
  /** 查看 30 天回收站列表 */
  listTrash(params?: { entityType?: TrashEntityType; limit?: number }): Promise<TrashListOut> {
    return api.get<TrashListOut>('/trash', {
      entity_type: params?.entityType,
      limit: params?.limit,
    })
  },

  /** 软删除一条记录移入 30 天回收站 */
  softDelete(entityType: TrashEntityType, entityId: number): Promise<TrashItemOut> {
    return api.post<TrashItemOut>(`/trash/${entityType}/${entityId}`)
  },

  /** 从回收站一键恢复（5 秒撤销 Toast 与回收站列表共用） */
  restoreTrash(entityType: TrashEntityType, entityId: number): Promise<RestoredItemOut> {
    return api.post<RestoredItemOut>(`/trash/${entityType}/${entityId}/restore`)
  },

  /** 一键加载严格隔离的示例工作区 */
  loadSampleWorkspace(): Promise<SampleLoadOut> {
    return api.post<SampleLoadOut>('/workspace/sample/load')
  },

  /** 清空示例数据前的分表数量预览 */
  previewClearSample(): Promise<SamplePreviewOut> {
    return api.get<SamplePreviewOut>('/workspace/sample/preview-clear')
  },

  /** 清空示例工作区（仅删 is_sample=true，绝不碰真实数据） */
  clearSampleWorkspace(): Promise<SampleClearOut> {
    return api.delete<SampleClearOut>('/workspace/sample')
  },

  /** 获取克制的月度维护简报 */
  getMonthlySummary(month?: string): Promise<MonthlySummaryOut> {
    return api.get<MonthlySummaryOut>(
      '/workspace/monthly-summary',
      month ? { month } : undefined,
    )
  },
}
