/**
 * PWA 弱网/断网草稿保护：仅把未发出的输入草稿暂存到本机 localStorage，
 * 严禁缓存任何 `/api/` 返回数据；发送成功后立刻清理。
 */
import { onMounted, onUnmounted, ref, watch, type Ref } from 'vue'

export function useOfflineDraft(storageKey: string, model: Ref<string>) {
  const isOnline = ref(typeof navigator === 'undefined' ? true : navigator.onLine)

  function syncOnline() {
    isOnline.value = typeof navigator === 'undefined' ? true : navigator.onLine
  }

  onMounted(() => {
    try {
      if (!model.value.trim()) {
        const saved = localStorage.getItem(storageKey)
        if (saved) model.value = saved
      }
    } catch {
      // 隐私浏览或配额不足时静默降级
    }
    window.addEventListener('online', syncOnline)
    window.addEventListener('offline', syncOnline)
  })

  onUnmounted(() => {
    window.removeEventListener('online', syncOnline)
    window.removeEventListener('offline', syncOnline)
  })

  watch(model, (val) => {
    try {
      if (val.trim()) {
        localStorage.setItem(storageKey, val)
      } else {
        localStorage.removeItem(storageKey)
      }
    } catch {
      // 忽略存储不可用
    }
  })

  function clearDraft() {
    try {
      localStorage.removeItem(storageKey)
    } catch {
      // ignore
    }
  }

  return { isOnline, clearDraft }
}
