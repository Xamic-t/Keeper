import { defineStore } from 'pinia'
import { reactive, ref } from 'vue'

import { api } from '@/api/client'
import type { Circle, PersonListItem, PromotionCandidateOut, TagOut } from '@/api/types'

/**
 * 「人列表」轻量 SWR 内存缓存：
 * 按圈层（core / pool）缓存人列表、计数、标签与升格候选，切页 0ms 瞬开 + 后台静默更新。
 * 登出或 401 时由 auth.reset() 统一清空，绝不跨账号串数据。
 */
export const usePersonsStore = defineStore('persons', () => {
  const byCircle = reactive<Record<Circle, PersonListItem[]>>({
    core: [],
    pool: [],
  })
  const loadedCircle = reactive<Record<Circle, boolean>>({
    core: false,
    pool: false,
  })
  const coreCount = ref(0)
  const poolCount = ref(0)
  const tags = ref<TagOut[]>([])
  const tagsLoaded = ref(false)
  const promotionCandidates = ref<PromotionCandidateOut[]>([])
  const promotionsLoaded = ref(false)

  async function fetchList(opts: { circle: Circle; keyword?: string }): Promise<PersonListItem[]> {
    const kw = (opts.keyword ?? '').trim()
    const params = new URLSearchParams({ size: '100' })
    if (kw) {
      params.set('keyword', kw)
    } else {
      params.set('circle', opts.circle)
    }
    const payload = await api.raw<{
      data: PersonListItem[]
      meta: { total: number; core_count?: number; pool_count?: number }
    }>(`/persons?${params.toString()}`)

    if (typeof payload.meta.core_count === 'number') coreCount.value = payload.meta.core_count
    if (typeof payload.meta.pool_count === 'number') poolCount.value = payload.meta.pool_count
    if (!kw) {
      byCircle[opts.circle] = payload.data
      loadedCircle[opts.circle] = true
    }
    return payload.data
  }

  async function fetchTags(): Promise<TagOut[]> {
    const rows = await api.get<TagOut[]>('/tags')
    tags.value = rows
    tagsLoaded.value = true
    return rows
  }

  async function fetchPromotions(): Promise<PromotionCandidateOut[]> {
    const rows = await api.get<PromotionCandidateOut[]>('/persons/promotion-candidates')
    promotionCandidates.value = rows
    promotionsLoaded.value = true
    return rows
  }

  function removePromotionCandidate(personId: number) {
    promotionCandidates.value = promotionCandidates.value.filter((c) => c.person_id !== personId)
  }

  function reset() {
    byCircle.core = []
    byCircle.pool = []
    loadedCircle.core = false
    loadedCircle.pool = false
    coreCount.value = 0
    poolCount.value = 0
    tags.value = []
    tagsLoaded.value = false
    promotionCandidates.value = []
    promotionsLoaded.value = false
  }

  return {
    byCircle,
    loadedCircle,
    coreCount,
    poolCount,
    tags,
    tagsLoaded,
    promotionCandidates,
    promotionsLoaded,
    fetchList,
    fetchTags,
    fetchPromotions,
    removePromotionCandidate,
    reset,
  }
})
