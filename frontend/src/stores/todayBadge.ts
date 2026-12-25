import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { TodayView } from '@/api/types'

function localTodayIso(): string {
  const d = new Date()
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

export const useTodayBadgeStore = defineStore('todayBadge', () => {
  const hasDueToday = ref(false)
  const pendingCount = ref(0)
  const loaded = ref(false)

  function syncFromToday(
    data: TodayView,
    completedTodoIds?: ReadonlySet<number>,
    completedReminderIds?: ReadonlySet<number>,
  ): void {
    const today = localTodayIso()
    hasDueToday.value = data.tasks.some((t) => {
      if (t.due !== today) return false
      if (t.type === 'todo' && t.source_id !== null && completedTodoIds?.has(t.source_id)) {
        return false
      }
      if (
        t.type === 'reminder' &&
        t.source_id !== null &&
        completedReminderIds?.has(t.source_id)
      ) {
        return false
      }
      return true
    })
    pendingCount.value = data.pending_count ?? 0
    loaded.value = true
  }

  async function ensureLoaded(): Promise<void> {
    if (loaded.value) return
    loaded.value = true
    try {
      const data = await api.get<TodayView>('/today')
      syncFromToday(data)
    } catch {
      // 静默忽略，避免未登录或弱网产生控制台噪声
    }
  }

  function reset(): void {
    hasDueToday.value = false
    pendingCount.value = 0
    loaded.value = false
  }

  return { hasDueToday, pendingCount, loaded, syncFromToday, ensureLoaded, reset }
})
