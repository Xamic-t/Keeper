import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { ProductOut } from '@/api/types'

/**
 * 全局轻量产品库计数 + 列表 SWR 内存缓存：
 * - activeCount 决定全站「空库自隐」（PRD §1.2 / §2）
 * - items 缓存默认「全部商品」列表，切回 /products 时 0ms 瞬开并后台静默更新
 */
export const useProductsStore = defineStore('products', () => {
  const activeCount = ref(0)
  const loaded = ref(false)
  const items = ref<ProductOut[]>([])
  const listLoaded = ref(false)

  async function refresh() {
    try {
      const payload = await api.raw<{
        data: ProductOut[]
        meta?: { total?: number; active_count?: number }
      }>('/products')
      items.value = payload.data
      listLoaded.value = true
      activeCount.value = payload.meta?.active_count ?? 0
      loaded.value = true
    } catch {
      // 网络或权限异常时不强行显示推品入口
      activeCount.value = 0
    }
  }

  async function ensureLoaded() {
    if (loaded.value) return
    await refresh()
  }

  function setActiveCount(count: number) {
    activeCount.value = Math.max(0, count)
    loaded.value = true
  }

  function setListCache(rows: ProductOut[], count?: number) {
    items.value = rows
    listLoaded.value = true
    if (typeof count === 'number') setActiveCount(count)
  }

  function reset() {
    activeCount.value = 0
    loaded.value = false
    items.value = []
    listLoaded.value = false
  }

  return {
    activeCount,
    loaded,
    items,
    listLoaded,
    refresh,
    ensureLoaded,
    setActiveCount,
    setListCache,
    reset,
  }
})
