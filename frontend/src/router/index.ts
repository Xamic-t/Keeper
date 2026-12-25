import { createRouter, createWebHistory } from 'vue-router'

import { useAuthStore } from '@/stores/auth'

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

export default router
