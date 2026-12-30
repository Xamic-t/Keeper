/**
 * Capacitor 双端原生桥接层（iOS / Android，Web 环境下全量零报错安全降级）。
 *
 * 职责：
 *  1. 原生端 Bearer Token 持久化（@capacitor/preferences + 内存同步缓存）
 *  2. 轻触觉反馈（@capacitor/haptics，遵守用户开关与 prefers-reduced-motion）
 *  3. 状态栏浅/深同步、软键盘 --kb-inset 注入、Android 返回键与深链/系统分享转发、启动屏平滑隐藏
 */
import { App } from '@capacitor/app'
import { Capacitor } from '@capacitor/core'
import { Haptics, ImpactStyle, NotificationType } from '@capacitor/haptics'
import { Keyboard } from '@capacitor/keyboard'
import { Preferences } from '@capacitor/preferences'
import { SplashScreen } from '@capacitor/splash-screen'
import { StatusBar, Style } from '@capacitor/status-bar'
import { watch } from 'vue'
import type { Router } from 'vue-router'

export const BEARER_TOKEN_KEY = 'akra.auth.bearer_token'
export const HAPTICS_PREF_KEY = 'akra-haptics-enabled'

export type HapticKind = 'selection' | 'light' | 'medium' | 'success' | 'warning'

export interface NativeSharePayload {
  title?: string
  text?: string
  url?: string
}

let cachedBearerToken: string | null = null
let authHydrated = false
let hydrationInflight: Promise<string | null> | null = null
let pendingNativeShare: NativeSharePayload | null = null
let shellInitialized = false

/** 当前是否运行在 Capacitor iOS / Android 原生壳内。 */
export function isNativePlatform(): boolean {
  try {
    return Capacitor.isNativePlatform()
  } catch {
    return false
  }
}

/** 同步读取当前内存中的 Bearer Token（启动时由 hydrateNativeAuth 预热）。 */
export function getBearerToken(): string | null {
  return cachedBearerToken
}

/** 启动时从原生 Preferences 水合 Bearer Token 到内存缓存（幂等，重复调用零开销）。 */
export async function hydrateNativeAuth(): Promise<string | null> {
  if (authHydrated) return cachedBearerToken
  if (!isNativePlatform()) {
    authHydrated = true
    return cachedBearerToken
  }
  if (hydrationInflight) return hydrationInflight
  hydrationInflight = Preferences.get({ key: BEARER_TOKEN_KEY })
    .then(({ value }) => {
      cachedBearerToken = value && value.trim() ? value.trim() : null
      authHydrated = true
      return cachedBearerToken
    })
    .catch(() => {
      cachedBearerToken = null
      authHydrated = true
      return null
    })
    .finally(() => {
      hydrationInflight = null
    })
  return hydrationInflight
}

/** 写入 Bearer Token（同步更新内存 + 异步落盘 Preferences）。 */
export async function setBearerToken(token: string | null): Promise<void> {
  const normalized = token && token.trim() ? token.trim() : null
  cachedBearerToken = normalized
  authHydrated = true
  if (!isNativePlatform()) return
  try {
    if (normalized) {
      await Preferences.set({ key: BEARER_TOKEN_KEY, value: normalized })
    } else {
      await Preferences.remove({ key: BEARER_TOKEN_KEY })
    }
  } catch {
    // 落盘失败不阻断内存态使用
  }
}

/** 清空 Bearer Token（登出或 401 时调用）。 */
export async function clearBearerToken(): Promise<void> {
  cachedBearerToken = null
  authHydrated = true
  if (!isNativePlatform()) return
  try {
    await Preferences.remove({ key: BEARER_TOKEN_KEY })
  } catch {
    // ignore storage removal errors
  }
}

function hapticsAllowed(): boolean {
  if (!isNativePlatform()) return false
  try {
    if (typeof localStorage !== 'undefined' && localStorage.getItem(HAPTICS_PREF_KEY) === '0') {
      return false
    }
    if (
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    ) {
      return false
    }
  } catch {
    return false
  }
  return true
}

/** 克制的原生触觉反馈；Web 端或关闭动效/触觉偏好时静默无操作。 */
export function triggerHaptic(kind: HapticKind): void {
  if (!hapticsAllowed()) return
  try {
    if (kind === 'selection') {
      void Haptics.selectionChanged().catch(() => undefined)
      return
    }
    if (kind === 'light') {
      void Haptics.impact({ style: ImpactStyle.Light }).catch(() => undefined)
      return
    }
    if (kind === 'medium') {
      void Haptics.impact({ style: ImpactStyle.Medium }).catch(() => undefined)
      return
    }
    if (kind === 'success') {
      void Haptics.notification({ type: NotificationType.Success }).catch(() => undefined)
      return
    }
    if (kind === 'warning') {
      void Haptics.notification({ type: NotificationType.Warning }).catch(() => undefined)
    }
  } catch {
    // ignore haptics error on unsupported hardware
  }
}

/** 暂存并广播原生深链/系统分享载荷给首页对话栏。 */
export function dispatchNativeShare(payload: NativeSharePayload): void {
  const cleaned: NativeSharePayload = {
    title: payload.title?.trim() || undefined,
    text: payload.text?.trim() || undefined,
    url: payload.url?.trim() || undefined,
  }
  if (!cleaned.title && !cleaned.text && !cleaned.url) return
  pendingNativeShare = cleaned
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('akra:native-share', { detail: cleaned }))
  }
}

/** 消费一次暂存的原生分享载荷（读完即清空）。 */
export function consumePendingNativeShare(): NativeSharePayload | null {
  const current = pendingNativeShare
  pendingNativeShare = null
  return current
}

function parseDeepLinkShare(rawUrl: string): NativeSharePayload | null {
  try {
    const parsed = new URL(rawUrl)
    const title = parsed.searchParams.get('title') ?? undefined
    const text = parsed.searchParams.get('text') ?? undefined
    const sharedUrl = parsed.searchParams.get('url') ?? undefined
    if (title || text || sharedUrl) {
      return { title, text, url: sharedUrl }
    }
    return null
  } catch {
    return null
  }
}

function setKeyboardInset(heightPx: number): void {
  if (typeof document === 'undefined') return
  const safeHeight = Math.max(0, Math.round(heightPx))
  document.documentElement.style.setProperty('--kb-inset', `${safeHeight}px`)
}

async function syncStatusBar(resolvedTheme: 'light' | 'dark'): Promise<void> {
  if (!isNativePlatform()) return
  try {
    // Capacitor StatusBar: Style.Dark = 浅色文字配深色底；Style.Light = 深色文字配浅色底
    await StatusBar.setStyle({
      style: resolvedTheme === 'dark' ? Style.Dark : Style.Light,
    })
    if (Capacitor.getPlatform() === 'android') {
      await StatusBar.setBackgroundColor({
        color: resolvedTheme === 'dark' ? '#000000' : '#F5F5F7',
      })
    }
  } catch {
    // ignore StatusBar failures on devices without overlay support
  }
}

/**
 * 初始化原生壳能力（仅在 iOS / Android 原生环境执行，幂等）。
 */
export async function initNativeShell(
  router: Router,
  themeStore: { resolvedTheme: 'light' | 'dark' },
): Promise<void> {
  if (!isNativePlatform() || shellInitialized) return
  shellInitialized = true

  // 1. 状态栏与浅/深主题同步
  await syncStatusBar(themeStore.resolvedTheme)
  watch(
    () => themeStore.resolvedTheme,
    (next) => {
      void syncStatusBar(next)
    },
  )

  // 2. 软键盘高度写入 CSS 变量 --kb-inset，避免底部对话栏被遮挡
  try {
    await Keyboard.addListener('keyboardWillShow', (info) => {
      setKeyboardInset(info.keyboardHeight ?? 0)
    })
    await Keyboard.addListener('keyboardDidShow', (info) => {
      setKeyboardInset(info.keyboardHeight ?? 0)
    })
    await Keyboard.addListener('keyboardWillHide', () => {
      setKeyboardInset(0)
    })
    await Keyboard.addListener('keyboardDidHide', () => {
      setKeyboardInset(0)
    })
  } catch {
    // ignore if Keyboard plugin unavailable
  }

  // 3. Android 硬件返回键 & 深链/系统分享入口
  try {
    await App.addListener('backButton', ({ canGoBack }) => {
      const currentName = String(router.currentRoute.value.name ?? '')
      if (canGoBack && currentName !== 'assistant' && currentName !== 'login') {
        router.back()
      } else {
        void App.minimizeApp().catch(() => undefined)
      }
    })

    await App.addListener('appUrlOpen', ({ url }) => {
      if (!url) return
      const payload = parseDeepLinkShare(url)
      if (payload) {
        dispatchNativeShare(payload)
        void router.push({ name: 'assistant', query: { shared: 'native' } })
        return
      }
      try {
        const parsed = new URL(url)
        const isHttp = parsed.protocol === 'http:' || parsed.protocol === 'https:'
        const targetPath = isHttp
          ? parsed.pathname
          : `/${[parsed.hostname, parsed.pathname.replace(/^\/+/, '')].filter(Boolean).join('/')}`
        if (targetPath && targetPath !== '/') {
          void router.push(`${targetPath}${parsed.search}`)
        }
      } catch {
        // ignore invalid deep link
      }
    })
  } catch {
    // ignore if App plugin unavailable
  }

  // 4. 应用首帧就绪后平滑隐藏 SplashScreen
  try {
    await SplashScreen.hide({ fadeOutDuration: 220 })
  } catch {
    // ignore if SplashScreen already hidden
  }
}
