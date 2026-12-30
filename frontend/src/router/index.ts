import { nextTick } from 'vue'
import {
  createRouter,
  createWebHistory,
  type RouteLocationNormalized,
  type Router,
} from 'vue-router'

import { useAuthStore } from '@/stores/auth'

type ViewTransitionLike = {
  ready?: Promise<unknown>
  finished?: Promise<unknown>
  skipTransition?: () => void
}

type DocumentWithViewTransition = Document & {
  startViewTransition?: (updateCallback: () => Promise<void> | void) => ViewTransitionLike
}

export type TransitionDirection = 'tab' | 'forward' | 'back'

const DETAIL_ROUTES = new Set(['person', 'confirm', 'products', 'todos', 'ledger', 'ingest'])

export function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

export function resolveTransitionDirection(
  to: Pick<RouteLocationNormalized, 'name' | 'path'>,
  from: Pick<RouteLocationNormalized, 'name' | 'path'>,
): TransitionDirection {
  const toName = String(to.name ?? '')
  const fromName = String(from.name ?? '')
  const toIsDetail = DETAIL_ROUTES.has(toName)
  const fromIsDetail = DETAIL_ROUTES.has(fromName)
  if (toIsDetail && !fromIsDetail) return 'forward'
  if (!toIsDetail && fromIsDetail) return 'back'
  return 'tab'
}

export function shouldUseViewTransition(
  to: Pick<RouteLocationNormalized, 'path' | 'matched'>,
  from: Pick<RouteLocationNormalized, 'path' | 'matched'>,
  doc: DocumentWithViewTransition | undefined = typeof document !== 'undefined'
    ? (document as DocumentWithViewTransition)
    : undefined,
): boolean {
  if (!doc || typeof doc.startViewTransition !== 'function') return false
  if (doc.visibilityState === 'hidden') return false
  if (prefersReducedMotion()) return false
  if (from.matched.length === 0) return false
  if (to.path === from.path) return false
  return true
}

const VIEW_TRANSITION_SAFETY_TIMEOUT_MS = 2000

interface ActiveViewTransition {
  token: number
  to: RouteLocationNormalized
  vt: ViewTransitionLike | null
  finishUpdate: (() => void) | null
  safeResolve: () => void
  safetyTimer: ReturnType<typeof setTimeout> | null
  cancelled: boolean
}

/**
 * 为 Vue Router 挂载原生 View Transitions API 路由过渡；
 * 浏览器不支持、标签页隐藏、开启 prefers-reduced-motion、快速连续跳转或转场抛错时零阻塞优雅降级。
 */
export function setupViewTransitions(
  targetRouter: Router,
  doc: DocumentWithViewTransition | undefined = typeof document !== 'undefined'
    ? (document as DocumentWithViewTransition)
    : undefined,
  options?: { safetyTimeoutMs?: number },
) {
  const safetyTimeoutMs = options?.safetyTimeoutMs ?? VIEW_TRANSITION_SAFETY_TIMEOUT_MS
  let activeToken = 0
  let activeVt: { token: number; vt: ViewTransitionLike } | null = null
  let pendingEntry: ActiveViewTransition | null = null

  function clearEntryTimer(entry: ActiveViewTransition) {
    if (entry.safetyTimer !== null) {
      clearTimeout(entry.safetyTimer)
      entry.safetyTimer = null
    }
  }

  function skipViewTransition(vt: ViewTransitionLike | null | undefined) {
    try {
      vt?.skipTransition?.()
    } catch {
      // ignore skipTransition errors
    }
  }

  function finishPendingUpdate(entry: ActiveViewTransition) {
    clearEntryTimer(entry)
    if (entry.finishUpdate) {
      const done = entry.finishUpdate
      entry.finishUpdate = null
      done()
    }
    entry.safeResolve()
    if (pendingEntry === entry) {
      pendingEntry = null
    }
  }

  function cancelPendingEntry(entry: ActiveViewTransition, clearDirection: boolean) {
    entry.cancelled = true
    finishPendingUpdate(entry)
    skipViewTransition(entry.vt)
    if (activeVt?.token === entry.token) {
      activeVt = null
    }
    if (clearDirection && activeToken === entry.token && doc?.documentElement) {
      delete doc.documentElement.dataset.vtDirection
    }
  }

  function cancelPreviousTransition(clearDirection: boolean) {
    if (pendingEntry) {
      cancelPendingEntry(pendingEntry, clearDirection)
    }
    if (activeVt) {
      const prev = activeVt
      activeVt = null
      skipViewTransition(prev.vt)
      if (clearDirection && activeToken === prev.token && doc?.documentElement) {
        delete doc.documentElement.dataset.vtDirection
      }
    }
  }

  targetRouter.beforeResolve((to, from) => {
    const canTransition = shouldUseViewTransition(to, from, doc) && Boolean(doc?.startViewTransition)
    cancelPreviousTransition(!canTransition)
    if (!canTransition || !doc?.startViewTransition) {
      return true
    }

    const token = ++activeToken
    const direction = resolveTransitionDirection(to, from)
    if (doc.documentElement) {
      doc.documentElement.dataset.vtDirection = direction
    }

    return new Promise<boolean>((resolve) => {
      let resolved = false
      const safeResolve = () => {
        if (!resolved) {
          resolved = true
          resolve(true)
        }
      }

      const entry: ActiveViewTransition = {
        token,
        to,
        vt: null,
        finishUpdate: null,
        safeResolve,
        safetyTimer: null,
        cancelled: false,
      }
      pendingEntry = entry

      entry.safetyTimer = setTimeout(() => {
        if (pendingEntry === entry) {
          cancelPendingEntry(entry, true)
        }
      }, safetyTimeoutMs)

      try {
        const vt = doc.startViewTransition!(
          () =>
            new Promise<void>((done) => {
              if (entry.cancelled || activeToken !== token || pendingEntry !== entry) {
                done()
                safeResolve()
                return
              }
              entry.finishUpdate = done
              safeResolve()
            }),
        )
        entry.vt = vt
        if (entry.cancelled || activeToken !== token) {
          skipViewTransition(vt)
        } else {
          activeVt = { token, vt }
        }

        vt.ready?.catch(() => {
          if (pendingEntry === entry) {
            cancelPendingEntry(entry, true)
          } else {
            safeResolve()
          }
        })

        vt.finished
          ?.catch(() => undefined)
          .finally(() => {
            if (activeToken === token && doc.documentElement) {
              delete doc.documentElement.dataset.vtDirection
            }
            if (activeVt?.token === token) {
              activeVt = null
            }
            if (pendingEntry === entry) {
              finishPendingUpdate(entry)
            }
          })
      } catch {
        cancelPendingEntry(entry, true)
      }
    })
  })

  targetRouter.afterEach(async (to, _from, failure) => {
    const entry = pendingEntry
    if (!entry || entry.to !== to) return
    if (failure) {
      cancelPendingEntry(entry, true)
      return
    }
    const token = entry.token
    await nextTick()
    if (pendingEntry === entry && activeToken === token && !entry.cancelled) {
      finishPendingUpdate(entry)
    }
  })

  targetRouter.onError((_err, to) => {
    if (pendingEntry && (!to || pendingEntry.to === to)) {
      cancelPendingEntry(pendingEntry, true)
    }
  })
}

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: () => import('@/views/LoginView.vue') },
    // 首页 = 对话；/today 兼容重定向至「日历 → 今日清单」
    { path: '/', name: 'assistant', component: () => import('@/views/AssistantChatView.vue') },
    {
      path: '/today',
      name: 'today',
      redirect: (to) => ({ name: 'calendar', query: { ...to.query, view: 'today' } }),
    },
    { path: '/ingest', name: 'ingest', component: () => import('@/views/IngestView.vue') },
    { path: '/persons', name: 'persons', component: () => import('@/views/PersonsView.vue') },
    {
      path: '/persons/:id',
      name: 'person',
      component: () => import('@/views/PersonDetailView.vue'),
    },
    { path: '/products', name: 'products', component: () => import('@/views/ProductsView.vue') },
    { path: '/confirm', name: 'confirm', component: () => import('@/views/ConfirmView.vue') },
    { path: '/calendar', name: 'calendar', component: () => import('@/views/CalendarView.vue') },
    { path: '/ledger', name: 'ledger', component: () => import('@/views/LedgerView.vue') },
    { path: '/todos', name: 'todos', component: () => import('@/views/TodosView.vue') },
    { path: '/settings', name: 'settings', component: () => import('@/views/SettingsView.vue') },
    {
      path: '/admin',
      name: 'admin',
      component: () => import('@/views/AdminConsoleView.vue'),
      // 独立后台：不套业务外壳（见 App.vue），只有 owner 能进
      meta: { layout: 'admin', ownerOnly: true },
    },
    // 旧链接兼容：/assistant 直接回到首页，不留重复入口
    { path: '/assistant', redirect: { name: 'assistant' } },
    // PWA / 原生系统分享直达首页 4 合 1 输入栏
    { path: '/share-target', redirect: (to) => ({ name: 'assistant', query: to.query }) },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

router.beforeEach(async (to) => {
  if (to.name === 'login') return true

  const auth = useAuthStore()
  const user = await auth.ensureSession()
  if (!user) return { name: 'login', query: { redirect: to.fullPath } }

  // 管理后台只给 owner：非 owner 直接回业务首页，别留一个 403 白页
  // D-26：首页是对话，非 owner 撞 /admin 回首页而不是今日页
  if (to.meta.ownerOnly && user.role !== 'owner') return { name: 'assistant' }
  return true
})

setupViewTransitions(router)

export default router
