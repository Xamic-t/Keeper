/** 登录态。用户信息在 Pinia 里，cookie 由后端管理。 */

import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { UserOut } from '@/api/types'
import { clearAuthImageCache } from '@/lib/authMedia'
import { clearBearerToken, hydrateNativeAuth, isNativePlatform, setBearerToken } from '@/lib/native'
import { clearPendingSharePayload } from '@/lib/shareTarget'
import { usePersonsStore } from '@/stores/persons'
import { useProductsStore } from '@/stores/products'
import { useScheduleStore } from '@/stores/schedule'
import { useTodayStore } from '@/stores/today'
import { useTodayBadgeStore } from '@/stores/todayBadge'

export const useAuthStore = defineStore('auth', () => {
  const user = ref<UserOut | null>(null)
  const checked = ref(false)

  async function login(username: string, password: string) {
    const native = isNativePlatform()
    const data = await api.post<{ user: UserOut; csrf_token: string; access_token?: string }>(
      '/auth/login',
      {
        username,
        password,
        ...(native ? { issue_bearer: true } : {}),
      },
      native ? { headers: { 'X-Client-Platform': 'mobile' } } : undefined,
    )
    if (data.access_token) {
      await setBearerToken(data.access_token)
    }
    user.value = data.user
    checked.value = true
    return data.user
  }

  async function registerWithInvite(payload: {
    invite_code: string
    username: string
    password: string
    display_name?: string
  }) {
    const native = isNativePlatform()
    const data = await api.post<{ user: UserOut; csrf_token: string; access_token?: string }>(
      '/auth/register',
      {
        ...payload,
        ...(native ? { issue_bearer: true } : {}),
      },
      native ? { headers: { 'X-Client-Platform': 'mobile' } } : undefined,
    )
    if (data.access_token) {
      await setBearerToken(data.access_token)
    }
    user.value = data.user
    checked.value = true
    return data.user
  }

  /** 清本地登录态与视图 SWR 缓存。401 时由 client 的回调调用，logout 也走这里。 */
  function reset() {
    user.value = null
    // checked 保持 true：会话确实无效，没必要再拿 /auth/me 试一次
    checked.value = true
    void clearBearerToken()
    clearAuthImageCache()
    useTodayStore().reset()
    useScheduleStore().reset()
    usePersonsStore().reset()
    useProductsStore().reset()
    useTodayBadgeStore().reset()
    void clearPendingSharePayload()
  }

  async function logout() {
    try {
      await api.post('/auth/logout')
    } catch {
      // 登出本来就是「清掉本地态」：cookie 已经过期（401）时后端拒绝是正常的。
      // 不吞掉的话异常会继续往外抛，三个 signOut() 里的 router.push 永远不会执行，
      // 用户点了没反应也跳不回登录页（2026-12-07，R4-05）。
    } finally {
      reset()
    }
  }

  /** 启动时校验登录态：先确保原生 Token 已水合，再调 /auth/me，401 就是没登录。 */
  async function ensureSession() {
    if (checked.value) return user.value
    await hydrateNativeAuth()
    try {
      const me = await api.get<UserOut>('/auth/me')
      user.value = me
    } catch {
      user.value = null
    } finally {
      checked.value = true
    }
    return user.value
  }

  return { user, checked, login, registerWithInvite, logout, ensureSession, reset }
})
