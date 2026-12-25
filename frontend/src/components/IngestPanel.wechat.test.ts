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

  it('P2-1 回归：auto_written 小于分段数时绝不高估横幅计数（0 条分段自动隐藏）', async () => {
    vi.spyOn(v111Api, 'importChatExportText').mockResolvedValue({
      raw_input_ids: [401, 402, 403],
      chunk_count: 3,
      message_count: 6,
      speakers: ['陈姐', '小林'],
      extraction_ids: [91, 92, 93],
      auto_written: 1,
      pending_confirmations: 0,
      status: 'done',
    })

    const root = await mountIngestPanel('/ingest?tab=wechat')
    const textarea = root.querySelector(
      '[data-testid="wechat-paste-textarea"]',
    ) as HTMLTextAreaElement
    textarea.value = '陈姐 10:00\n喝白茶\n小林 10:01\n收到'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flush()

    const submitBtn = root.querySelector('[data-testid="chat-export-submit"]') as HTMLButtonElement
    submitBtn.click()
    await flush()

    const banners = root.querySelectorAll('[data-testid="auto-update-banner"]')
    expect(banners).toHaveLength(1)
    expect(banners[0]?.textContent).toContain('AI 已自动更新 1 条信息')
  })

  it('P2-2 回归：上传超过 100,000 字的导出文件时禁用提交按钮并提示分批导入', async () => {
    const root = await mountIngestPanel('/ingest?tab=wechat')
    const input = root.querySelector('[data-testid="wechat-file-input"]') as HTMLInputElement
    const hugeText = '陈姐 10:00\n' + '茶'.repeat(100_050)
    const hugeFile = new File([hugeText], 'huge.txt', { type: 'text/plain' })
    Object.defineProperty(hugeFile, 'text', {
      value: async () => hugeText,
    })

    Object.defineProperty(input, 'files', {
      value: [hugeFile],
      configurable: true,
    })
    input.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()

    const submitBtn = root.querySelector('[data-testid="chat-export-submit"]') as HTMLButtonElement
    expect(submitBtn.disabled).toBe(true)
    expect(root.textContent).toContain('分批导入')
    expect(root.textContent).not.toContain('改用导出文件上传')
  })
})
