import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { ProductOut } from '@/api/types'

/**
 * 全局轻量产品库计数：决定全站「空库自隐」（PRD §1.2 / §2）。
 * activeCount === 0 时，全站推品区块隐身，主播自用界面与 v1.0 完全一致。
 */
export const useProductsStore = defineStore('products', () => {
  const activeCount = ref(0)
  const loaded = ref(false)

  async function refresh() {
    try {
      const payload = await api.raw<{
        data: ProductOut[]
        meta?: { total?: number; active_count?: number }
      }>('/products')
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

  return { activeCount, loaded, refresh, ensureLoaded, setActiveCount }
})
