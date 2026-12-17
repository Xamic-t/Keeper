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

const PAPER_THEME_COLOR = '#F6F4EF'
const NIGHT_THEME_COLOR = '#131210'

function syncMetaThemeColor(mode: ThemeMode): void {
  if (typeof document === 'undefined') return
  const metas = document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')
  if (!metas.length) return
  if (mode === 'system') {
    const prefersDark =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-color-scheme: dark)').matches
    const fallback = prefersDark ? NIGHT_THEME_COLOR : PAPER_THEME_COLOR
    metas.forEach((meta) => {
      const media = meta.getAttribute('media') || ''
      if (media.includes('light')) meta.setAttribute('content', PAPER_THEME_COLOR)
      else if (media.includes('dark')) meta.setAttribute('content', NIGHT_THEME_COLOR)
      else meta.setAttribute('content', fallback)
    })
    return
  }
  const color = mode === 'night' ? NIGHT_THEME_COLOR : PAPER_THEME_COLOR
  metas.forEach((meta) => {
    meta.setAttribute('content', color)
  })
}

function applyThemeAttr(mode: ThemeMode): void {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  if (mode === 'system') {
    root.removeAttribute('data-theme')
  } else {
    root.setAttribute('data-theme', mode)
  }
  syncMetaThemeColor(mode)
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
