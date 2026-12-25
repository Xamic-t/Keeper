import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '@/api/client'
import { v111Api } from '@/api/v111'
import IngestPanel from '@/components/IngestPanel.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

async function mountIngestPanel(initialPath = '/ingest') {
  vi.spyOn(api, 'raw').mockImplementation((path: string) => {
    if (path.startsWith('/persons')) {
      return Promise.resolve({ data: [{ id: 10, nickname: '陈姐', stage: 'core', stage_source: 'ai', tags: [], last_interaction_at: null }] })
    }
    return Promise.resolve({ data: [], meta: {} })
  })

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/ingest', name: 'ingest', component: IngestPanel },
      { path: '/confirm', name: 'confirm', component: { template: '<div />' } },
      { path: '/persons/:id', name: 'person', component: { template: '<div />' } },
    ],
  })
  await router.push(initialPath)
  await router.isReady()

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(IngestPanel)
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

describe('IngestPanel 微信记录导入 Tab', () => {
  it('切换 Tab、粘贴记录实时预览、点选「我」并提交后挂载 AutoUpdateBanner', async () => {
    const importSpy = vi.spyOn(v111Api, 'importChatExportText').mockResolvedValue({
      raw_input_ids: [301],
      chunk_count: 1,
      message_count: 3,
      speakers: ['陈姐', '小林'],
      extraction_ids: [88],
      auto_written: 2,
      pending_confirmations: 1,
      status: 'done',
    })

    const root = await mountIngestPanel('/ingest?tab=wechat')
    expect(root.querySelector('[data-testid="wechat-import-panel"]')).not.toBeNull()

    const textarea = root.querySelector(
      '[data-testid="wechat-paste-textarea"]',
    ) as HTMLTextAreaElement
    expect(textarea).not.toBeNull()

    textarea.value = [
      '陈姐 2026-12-20 14:30:05',
      '最近爱喝老白茶',
      '小林 2026-12-20 14:31:00',
      '好的姐我给你留两饼',
      '陈姐 2026-12-20 14:32:10',
      '下周三我过生日',
    ].join('\n')
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()

    // 即时预览应识别 3 条对话与 2 位发言人
    expect(root.querySelector('[data-testid="wechat-preview-count"]')?.textContent).toContain('3')
    const selfChip = root.querySelector('[data-testid="speaker-chip-小林"]') as HTMLButtonElement
    expect(selfChip).not.toBeNull()
    selfChip.click()
    await flush()
    expect(selfChip.getAttribute('aria-pressed')).toBe('true')

    const submitBtn = root.querySelector('[data-testid="chat-export-submit"]') as HTMLButtonElement
    submitBtn.click()
    await flush()

    expect(importSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        self_names: ['小林'],
        source_format: 'auto',
      }),
    )

    // 导入后渲染 AutoUpdateBanner 与待确认跳转链接
    const banner = root.querySelector('[data-testid="auto-update-banner"]')
    expect(banner).not.toBeNull()
    expect(banner?.textContent).toContain('2')
    const pendingLink = root.querySelector('[data-testid="wechat-pending-link"]')
    expect(pendingLink?.textContent).toContain('1 条待确认')
  })
})
