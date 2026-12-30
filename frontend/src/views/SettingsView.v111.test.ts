import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'

import { api } from '@/api/client'
import { v110Api } from '@/api/v110'
import { v111Api } from '@/api/v111'
import { v117Api } from '@/api/v117'
import { useAuthStore } from '@/stores/auth'
import SettingsView from '@/views/SettingsView.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

interface MountOptions {
  tab?: 'sync' | 'data' | 'remind' | 'account'
  personsTotal?: number | null
  withMonthlySummary?: boolean
}

async function mountSettings(
  options: MountOptions = {},
): Promise<{ root: HTMLDivElement; router: Router }> {
  vi.spyOn(api, 'get').mockImplementation((path: string) => {
    if (path === '/settings') {
      return Promise.resolve({ keep_original_images: true, channels: [] })
    }
    if (path === '/sync/devices') return Promise.resolve([])
    if (path === '/todo-templates') return Promise.resolve([])
    if (path === '/settings/quota') {
      return Promise.resolve({
        plan_tier: 'pro',
        date: '2026-12-30',
        month: '2026-12',
        warn_ratio: 0.8,
        extract: { daily: { used: 2, limit: 100 }, monthly: { used: 18, limit: 1000 } },
        chat: { daily: { used: 5, limit: 200 }, monthly: { used: 42, limit: 2000 } },
        asr: {
          daily: { used: 0, limit: 50 },
          monthly: { used: 3, limit: 500 },
          monthly_minutes: { used: 12, limit: 300 },
        },
        warnings: [],
      })
    }
    return Promise.resolve(null)
  })

  vi.spyOn(api, 'raw').mockImplementation((path: string) => {
    if (path === '/persons') {
      if (options.personsTotal === null) {
        return Promise.reject(new Error('network error'))
      }
      return Promise.resolve({
        data: [],
        meta: { total: options.personsTotal ?? 14 },
      })
    }
    return Promise.resolve({ data: [] })
  })

  vi.spyOn(v110Api, 'getSupportAccess').mockResolvedValue({
    user_id: 1,
    consent_required: true,
    active_grant: null,
    recent_grants: [],
  })

  vi.spyOn(v117Api, 'listTrash').mockResolvedValue({
    items: [],
    total: 0,
    retention_days: 30,
  })
  vi.spyOn(v117Api, 'previewClearSample').mockResolvedValue({
    has_sample: false,
    counts: { persons: 0, facts: 0, events: 0, todos: 0, products: 0, ledger: 0 },
    total: 0,
  })

  if (options.withMonthlySummary === false) {
    vi.spyOn(v117Api, 'getMonthlySummary').mockRejectedValue(new Error('unavailable'))
  } else {
    vi.spyOn(v117Api, 'getMonthlySummary').mockResolvedValue({
      month: '2026-12',
      persons_maintained: 14,
      facts_recorded: 27,
      followups_completed: 6,
      reminders_acted_on: 4,
      ledger_entries: 2,
      note: '',
    })
  }

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/settings', name: 'settings', component: SettingsView },
      { path: '/products', name: 'products', component: { template: '<div />' } },
      { path: '/admin', name: 'admin', component: { template: '<div />' } },
      { path: '/login', name: 'login', component: { template: '<div />' } },
    ],
  })
  const query = options.tab ? `?tab=${options.tab}` : ''
  await router.push(`/settings${query}`)
  await router.isReady()

  const pinia = createPinia()
  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(SettingsView)
  activeApp.use(pinia)
  activeApp.use(router)

  const auth = useAuthStore(pinia)
  auth.user = {
    id: 1,
    username: 'alex',
    display_name: '林深',
    role: 'owner',
  }

  activeApp.mount(host)
  await flush()
  return { root: host, router }
}

beforeEach(() => {
  vi.restoreAllMocks()
  window.localStorage.clear()
})

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('SettingsView（「我的」中心）', () => {
  it('渲染顶部个人名片、本月关系复盘条与「我的产品与资料库」入口并可跳转 /products', async () => {
    const { root, router } = await mountSettings({ personsTotal: 14, withMonthlySummary: true })

    const profileCard = root.querySelector('[data-testid="my-profile-card"]')
    expect(profileCard).not.toBeNull()
    expect(profileCard?.textContent).toContain('林深')
    expect(profileCard?.textContent).toContain('所有者')
    expect(profileCard?.textContent).toContain('向上管理 · Akra')

    const recapStrip = root.querySelector('[data-testid="my-recap-strip"]')
    expect(recapStrip).not.toBeNull()
    expect(root.querySelector('[data-testid="my-recap-persons"]')?.textContent).toContain('14')
    expect(root.querySelector('[data-testid="my-recap-completed"]')?.textContent).toContain('10')
    expect(root.querySelector('[data-testid="my-recap-memories"]')?.textContent).toContain('27')

    const pushSpy = vi.spyOn(router, 'push')
    const productsEntry = root.querySelector(
      '[data-testid="my-products-entry"]',
    ) as HTMLButtonElement | null
    expect(productsEntry).not.toBeNull()
    productsEntry!.click()
    await flush()
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(pushSpy).toHaveBeenCalledWith({ name: 'products' })
    expect(router.currentRoute.value.path).toBe('/products')
  })

  it('进阶工具默认收起，点击展开后展示 iOS 快捷指令 3 步向导与复制接口地址', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText },
    })

    const { root } = await mountSettings()
    expect(root.querySelector('[data-testid="my-advanced-tools"]')).not.toBeNull()
    expect(root.querySelector('[data-testid="ios-shortcut-wizard"]')).toBeNull()

    const toggleBtn = root.querySelector(
      '[data-testid="my-advanced-tools-toggle"]',
    ) as HTMLButtonElement
    toggleBtn.click()
    await flush()

    const wizard = root.querySelector('[data-testid="ios-shortcut-wizard"]')
    expect(wizard).not.toBeNull()
    expect(wizard?.textContent).toContain('向上管理')

    const endpointEl = root.querySelector('[data-testid="ios-shortcut-endpoint"]')
    expect(endpointEl?.textContent?.trim()).toMatch(/\/api\/sync\/ingest-quick$/)

    const copyBtn = root.querySelector(
      '[data-testid="ios-shortcut-copy-endpoint"]',
    ) as HTMLButtonElement
    copyBtn.click()
    await flush()
    expect(writeText).toHaveBeenCalledWith(expect.stringMatching(/\/api\/sync\/ingest-quick$/))
  })

  it('深链接 ?tab=sync 自动展开进阶工具与 iOS 快捷指令向导', async () => {
    const { root } = await mountSettings({ tab: 'sync' })
    expect(root.querySelector('[data-testid="ios-shortcut-wizard"]')).not.toBeNull()
    const endpointEl = root.querySelector('[data-testid="ios-shortcut-endpoint"]')
    expect(endpointEl?.textContent?.trim()).toMatch(/\/api\/sync\/ingest-quick$/)
  })

  it('回收站与数据导出（?tab=data）支持切换 Markdown/JSON 格式与脱敏开关并触发一键导出', async () => {
    const exportSpy = vi.spyOn(v111Api, 'exportPersonalData').mockResolvedValue({
      filename: 'akra-backup-2026-12-30-redacted.md',
      size: 1280,
      contentType: 'text/markdown',
    })

    const { root } = await mountSettings({ tab: 'data' })
    expect(root.querySelector('[data-testid="settings-export-panel"]')).not.toBeNull()

    // 切换到 Markdown 档案
    const segButtons = Array.from(
      root.querySelectorAll('[data-testid="settings-export-format"] button'),
    ) as HTMLButtonElement[]
    const mdBtn = segButtons.find((b) => b.textContent?.includes('Markdown'))
    expect(mdBtn).toBeDefined()
    mdBtn!.click()
    await flush()

    // 打开脱敏保护开关
    const redactSwitch = root.querySelector(
      '[data-testid="settings-export-redact"]',
    ) as HTMLButtonElement
    expect(redactSwitch).not.toBeNull()
    redactSwitch.click()
    await flush()

    // 点击一键导出个人数据
    const exportBtn = root.querySelector(
      '[data-testid="settings-export-btn"]',
    ) as HTMLButtonElement
    exportBtn.click()
    await flush()

    expect(exportSpy).toHaveBeenCalledWith({ format: 'md', redact: true })
  })

  it('触感震动反馈开关默认开启，切换后持久化到 localStorage(akra-haptics-enabled)', async () => {
    const { root } = await mountSettings()
    const hapticsSwitch = root.querySelector(
      '[data-testid="settings-haptics-switch"]',
    ) as HTMLButtonElement | null
    expect(hapticsSwitch).not.toBeNull()
    expect(hapticsSwitch?.getAttribute('aria-checked')).toBe('true')

    hapticsSwitch!.click()
    await flush()

    expect(hapticsSwitch?.getAttribute('aria-checked')).toBe('false')
    expect(window.localStorage.getItem('akra-haptics-enabled')).toBe('false')
  })
})
