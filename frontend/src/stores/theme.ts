import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

export type ThemeMode = 'system' | 'light' | 'dark'

const STORAGE_KEY = 'keeper-theme-mode'

const LIGHT_THEME_COLOR = '#F5F5F7'
const DARK_THEME_COLOR = '#000000'

/** 兼容迁移历史 v6 值：paper → light，night → dark */
function normalizeStoredMode(raw: string | null): ThemeMode {
  if (raw === 'light' || raw === 'paper') return 'light'
  if (raw === 'dark' || raw === 'night') return 'dark'
  return 'system'
}

function readStoredMode(): ThemeMode {
  try {
    return normalizeStoredMode(localStorage.getItem(STORAGE_KEY))
  } catch {
    return 'system'
  }
}

function prefersSystemDark(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches
  )
}

function syncMetaThemeColor(mode: ThemeMode): void {
  if (typeof document === 'undefined') return
  const metas = document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')
  if (!metas.length) return
  if (mode === 'system') {
    const fallback = prefersSystemDark() ? DARK_THEME_COLOR : LIGHT_THEME_COLOR
    metas.forEach((meta) => {
      const media = meta.getAttribute('media') || ''
      if (media.includes('light')) meta.setAttribute('content', LIGHT_THEME_COLOR)
      else if (media.includes('dark')) meta.setAttribute('content', DARK_THEME_COLOR)
      else meta.setAttribute('content', fallback)
    })
    return
  }
  const color = mode === 'dark' ? DARK_THEME_COLOR : LIGHT_THEME_COLOR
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

  const resolvedTheme = computed<'light' | 'dark'>(() => {
    if (mode.value === 'light' || mode.value === 'dark') return mode.value
    return prefersSystemDark() ? 'dark' : 'light'
  })

  function init(): void {
    applyThemeAttr(mode.value)
  }

  function setMode(next: ThemeMode | 'paper' | 'night'): void {
    const normalized = normalizeStoredMode(next)
    mode.value = normalized
    applyThemeAttr(normalized)
    try {
      localStorage.setItem(STORAGE_KEY, normalized)
    } catch {
      // ignore storage errors
    }
  }

  return { mode, resolvedTheme, init, setMode }
})
