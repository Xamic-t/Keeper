import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/api/client'
import type { PersonListItem, ProductOut, TodayView } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { usePersonsStore } from '@/stores/persons'
import { useProductsStore } from '@/stores/products'
import { useTodayStore } from '@/stores/today'
import { useTodayBadgeStore } from '@/stores/todayBadge'

describe('SWR view cache stores', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
  })

  it('useTodayStore deduplicates concurrent fetches and syncs todayBadge', async () => {
    const mockView: TodayView = {
      date: '2026-12-19',
      tasks: [],
      tasks_more: 0,
      pending_count: 3,
      pending_preview: null,
      recent: [],
      degraded: false,
    }
    const spy = vi.spyOn(api, 'get').mockResolvedValue(mockView)

    const todayStore = useTodayStore()
    const badgeStore = useTodayBadgeStore()
    const [a, b] = await Promise.all([todayStore.fetchToday(), todayStore.fetchToday()])

    expect(spy).toHaveBeenCalledTimes(1)
    expect(a.pending_count).toBe(3)
    expect(b.pending_count).toBe(3)
    expect(todayStore.view?.pending_count).toBe(3)
    expect(badgeStore.loaded).toBe(true)
  })

  it('usePersonsStore caches per circle and auth.reset clears all view caches', async () => {
    const fakePerson: PersonListItem = {
      id: 1,
      nickname: '测试甲',
      circle: 'core',
      stage: 'core',
      stage_source: 'auto',
      tags: [],
      last_interaction_at: null,
    }
    vi.spyOn(api, 'raw').mockResolvedValue({
      data: [fakePerson],
      meta: { total: 1, core_count: 1, pool_count: 2 },
    })

    const personsStore = usePersonsStore()
    const productsStore = useProductsStore()
    const todayStore = useTodayStore()

    await personsStore.fetchList({ circle: 'core' })
    expect(personsStore.loadedCircle.core).toBe(true)
    expect(personsStore.byCircle.core).toHaveLength(1)
    expect(personsStore.coreCount).toBe(1)
    expect(personsStore.poolCount).toBe(2)

    const fakeProduct: ProductOut = {
      id: 10,
      name: '白茶礼盒',
      category: '茶饮',
      price_min: '188.00',
      price_max: '268.00',
      price_label: '¥188–268',
      status: 'active',
      selling_points: null,
      scene_tags: [],
      target_audience: null,
      avoid_taboos: [],
      created_at: '2026-12-19T00:00:00Z',
      updated_at: '2026-12-19T00:00:00Z',
    }
    productsStore.setListCache([fakeProduct], 1)
    todayStore.view = {
      date: '2026-12-19',
      tasks: [],
      tasks_more: 0,
      pending_count: 1,
      pending_preview: null,
      recent: [],
      degraded: false,
    }

    // 登出 / 401 时 auth.reset() 必须清空所有 SWR 缓存，防跨账号串数据
    useAuthStore().reset()
    expect(personsStore.loadedCircle.core).toBe(false)
    expect(personsStore.byCircle.core).toHaveLength(0)
    expect(productsStore.listLoaded).toBe(false)
    expect(productsStore.items).toHaveLength(0)
    expect(todayStore.view).toBeNull()
  })
})
