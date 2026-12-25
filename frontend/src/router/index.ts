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

const DETAIL_ROUTES = new Set(['person', 'confirm', 'settings', 'todos', 'ledger', 'ingest'])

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
  if (prefersReducedMotion()) return false
  if (from.matched.length === 0) return false
  if (to.path === from.path) return false
  return true
}

/**
 * 为 Vue Router 挂载原生 View Transitions API 路由过渡；
 * 浏览器不支持、开启 prefers-reduced-motion、或转场抛错时零阻塞优雅降级。
 */
export function setupViewTransitions(
  targetRouter: Router,
  doc: DocumentWithViewTransition | undefined = typeof document !== 'undefined'
    ? (document as DocumentWithViewTransition)
    : undefined,
) {
  let finishUpdate: (() => void) | null = null

  function releasePending() {
    if (finishUpdate) {
      const done = finishUpdate
      finishUpdate = null
      done()
    }
  }

  targetRouter.beforeResolve((to, from) => {
    releasePending()
    if (!shouldUseViewTransition(to, from, doc) || !doc?.startViewTransition) {
      return true
    }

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

      try {
        const vt = doc.startViewTransition!(
          () =>
            new Promise<void>((done) => {
              finishUpdate = done
              safeResolve()
            }),
        )
        vt.ready?.catch(() => {
          releasePending()
          safeResolve()
        })
        vt.finished?.finally(() => {
          if (doc.documentElement?.dataset.vtDirection === direction) {
            delete doc.documentElement.dataset.vtDirection
          }
        })
      } catch {
        if (doc.documentElement) {
          delete doc.documentElement.dataset.vtDirection
        }
        releasePending()
        safeResolve()
      }
    })
  })

  targetRouter.afterEach(async () => {
    if (!finishUpdate) return
    await nextTick()
    releasePending()
  })

  targetRouter.onError(() => {
    releasePending()
  })
}

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: () => import('@/views/LoginView.vue') },
    // D-26：首页 = 对话。今日清单退到 /today，仍是一级菜单。
    { path: '/', name: 'assistant', component: () => import('@/views/AssistantChatView.vue') },
    { path: '/today', name: 'today', component: () => import('@/views/TodayView.vue') },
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
    // PWA Share Target 降级兜底：若以 GET 访问 /share-target，保留参数转入投喂页
    { path: '/share-target', redirect: (to) => ({ name: 'ingest', query: to.query }) },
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
