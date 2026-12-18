import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { TodayView } from '@/api/types'
import { useTodayBadgeStore } from '@/stores/todayBadge'

/**
 * 「今日」页轻量 SWR 内存缓存：
 * 切回 /today 时 0ms 立即展示上次数据，后台静默拉取最新状态，零白屏闪烁。
 * 登出或 401 时由 auth.reset() 清空，绝不跨账号串数据。
 */
export const useTodayStore = defineStore('today', () => {
  const view = ref<TodayView | null>(null)
  const loadedAt = ref(0)
  let inflight: Promise<TodayView> | null = null

  async function fetchToday(): Promise<TodayView> {
    if (inflight) return inflight
    const req = api
      .get<TodayView>('/today')
      .then((data) => {
        view.value = data
        loadedAt.value = Date.now()
        useTodayBadgeStore().syncFromToday(data)
        return data
      })
      .finally(() => {
        if (inflight === req) inflight = null
      })
    inflight = req
    return req
  }

  function reset() {
    view.value = null
    loadedAt.value = 0
    inflight = null
  }

  return { view, loadedAt, fetchToday, reset }
})
