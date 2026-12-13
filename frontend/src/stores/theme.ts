import { defineStore } from 'pinia'
import { ref } from 'vue'

export type ThemeMode = 'system' | 'paper' | 'night'

const STORAGE_KEY = 'keeper-theme-mode'

function readStoredMode(): ThemeMode {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw === 'paper' || raw === 'night' || raw === 'system') return raw
  } catch {
    // 隐私模式或测试环境无 localStorage 时回退跟随系统
  }
  return 'system'
}

function applyThemeAttr(mode: ThemeMode): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  if (mode === 'system') {
    root.removeAttribute('data-theme')
  } else {
    root.setAttribute('data-theme', mode)
  }
}

export const useThemeStore = defineStore('theme', () => {
  const mode = ref<ThemeMode>(readStoredMode())

  function init(): void {
    applyThemeAttr(mode.value)
  }

  function setMode(next: ThemeMode): void {
    mode.value = next
    applyThemeAttr(next)
    try {
      localStorage.setItem(STORAGE_KEY, next)
    } catch {
      // ignore storage errors
    }
  }

  return { mode, init, setMode }
})
