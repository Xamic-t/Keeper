import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '@/api/client'
import { v110Api } from '@/api/v110'
import { v111Api } from '@/api/v111'
import SettingsView from '@/views/SettingsView.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

async function mountSettings(tab: 'sync' | 'data') {
  vi.spyOn(api, 'get').mockImplementation((path: string) => {
    if (path === '/settings') {
      return Promise.resolve({ keep_original_images: true, channels: [] })
    }
    if (path === '/sync/devices') return Promise.resolve([])
    if (path === '/todo-templates') return Promise.resolve([])
    return Promise.resolve(null)
  })
  vi.spyOn(v110Api, 'getSupportAccess').mockResolvedValue({
    user_id: 1,
    consent_required: true,
    active_grant: null,
    recent_grants: [],
  })

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/settings', name: 'settings', component: SettingsView },
      { path: '/login', name: 'login', component: { template: '<div />' } },
    ],
  })
  await router.push(`/settings?tab=${tab}`)
  await router.isReady()

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(SettingsView)
  activeApp.use(createPinia())
  activeApp.use(router)
  activeApp.mount(host)
  await flush()
  return host
}

beforeEach(() => {
  vi.restoreAllMocks()
})

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('SettingsView v1.1.1 iOS 快捷指令向导与个人数据导出', () => {
  it('sync 标签页渲染 iOS 快捷指令 3 步一键向导并展示 /api/sync/ingest-quick', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('navigator', {
      ...navigator,
      clipboard: { writeText },
    })

    const root = await mountSettings('sync')
    const wizard = root.querySelector('[data-testid="ios-shortcut-wizard"]')
    expect(wizard).not.toBeNull()
    const endpointEl = root.querySelector('[data-testid="ios-shortcut-endpoint"]')
    expect(endpointEl?.textContent?.trim()).toMatch(/\/api\/sync\/ingest-quick$/)

    const copyBtn = root.querySelector(
      '[data-testid="ios-shortcut-copy-endpoint"]',
    ) as HTMLButtonElement
    copyBtn.click()
    await flush()
    expect(writeText).toHaveBeenCalledWith(expect.stringMatching(/\/api\/sync\/ingest-quick$/))
  })

  it('data 标签页支持切换 Markdown/JSON 格式与脱敏开关并触发一键导出个人数据', async () => {
    const exportSpy = vi.spyOn(v111Api, 'exportPersonalData').mockResolvedValue({
      filename: 'keeper-backup-2026-12-25-redacted.md',
      size: 1280,
      contentType: 'text/markdown',
    })

    const root = await mountSettings('data')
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
})
