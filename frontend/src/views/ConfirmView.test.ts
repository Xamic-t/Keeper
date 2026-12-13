import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '@/api/client'
import type { ConfirmationGroup } from '@/api/types'
import ConfirmView from '@/views/ConfirmView.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

async function mountConfirmView(groups: ConfirmationGroup[]) {
  vi.spyOn(api, 'get').mockResolvedValue(groups)
  vi.spyOn(api, 'raw').mockResolvedValue({ data: [{ id: 10, nickname: '王姐' }] })
  vi.spyOn(api, 'post').mockResolvedValue({ ok: true })

  // 跳过盖章 setTimeout 动画，直接同步断言状态更新
  vi.stubGlobal('matchMedia', () => ({
    matches: true,
    media: '(prefers-reduced-motion: reduce)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/confirm', name: 'confirm', component: ConfirmView },
      { path: '/today', name: 'today', component: { template: '<div />' } },
      { path: '/persons/:id', name: 'person', component: { template: '<div />' } },
    ],
  })
  await router.push('/confirm')
  await router.isReady()

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(ConfirmView)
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

describe('ConfirmView 确认队列回归测试', () => {
  it('dropItem 按 (kind, id) 精确移除，防止跨 kind 的同 ID 误删', async () => {
    const groups: ConfirmationGroup[] = [
      {
        person_id: null,
        nickname: '归属待定',
        person_status: null,
        items: [
          {
            id: 7,
            content: '未归属对话 #7',
            category: 'unassigned',
            confidence: 0,
            evidence: null,
            raw_input_id: 7,
            thumb_url: null,
            kind: 'unassigned',
            created_at: '2026-12-10T10:00:00Z',
          },
        ],
      },
      {
        person_id: 10,
        nickname: '王姐',
        person_status: 'confirmed',
        items: [
          {
            id: 7,
            content: '事实 #7：喜欢白茶',
            category: 'preference',
            confidence: 0.9,
            evidence: '平时喝白茶',
            raw_input_id: 100,
            thumb_url: null,
            kind: 'fact',
            created_at: '2026-12-10T10:01:00Z',
          },
          {
            id: 7,
            content: '事件 #7：王姐生日',
            category: 'event:birthday',
            confidence: 0,
            evidence: null,
            raw_input_id: null,
            thumb_url: null,
            kind: 'event',
            created_at: '2026-12-10T10:02:00Z',
          },
          {
            id: 7,
            content: '往来 #7：收款 500 元',
            category: 'ledger:order',
            confidence: 0,
            evidence: null,
            raw_input_id: null,
            thumb_url: null,
            kind: 'ledger',
            created_at: '2026-12-10T10:03:00Z',
          },
        ],
      },
    ]

    const root = await mountConfirmView(groups)
    expect(root.textContent).toContain('事实 #7：喜欢白茶')
    expect(root.textContent).toContain('事件 #7：王姐生日')
    expect(root.textContent).toContain('往来 #7：收款 500 元')
    expect(root.textContent).toContain('未归属对话 #7')

    // 点击 fact(id=7) 的「记下」按钮（它是同组中唯一带「改」按钮的卡片）
    const sections = Array.from(root.querySelectorAll('section'))
    const factCard = Array.from(sections[1]!.querySelectorAll(':scope > div')).find((el) =>
      el.textContent?.includes('事实 #7：喜欢白茶'),
    )!
    const confirmFactBtn = Array.from(factCard.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('记下'),
    )!
    confirmFactBtn.click()
    await flush()

    expect(api.post).toHaveBeenCalledWith('/confirmations/7/confirm')
    expect(root.textContent).not.toContain('事实 #7：喜欢白茶')
    // 其余同为 id=7 但不同 kind 的条目必须完好保留
    expect(root.textContent).toContain('事件 #7：王姐生日')
    expect(root.textContent).toContain('往来 #7：收款 500 元')
    expect(root.textContent).toContain('未归属对话 #7')
  })

  it('pending 新人不渲染会 404 的「看档案」链接，确认新人后再展示', async () => {
    const groups: ConfirmationGroup[] = [
      {
        person_id: 21,
        nickname: '陌生小赵',
        person_status: 'pending',
        items: [
          {
            id: 21,
            content: '新联系人：陌生小赵',
            category: 'new_person',
            confidence: 0.75,
            evidence: null,
            raw_input_id: null,
            thumb_url: null,
            kind: 'new_person',
            created_at: '2026-12-10T10:00:00Z',
          },
          {
            id: 301,
            content: '小赵喜欢喝手冲',
            category: 'preference',
            confidence: 0.85,
            evidence: '平时喝手冲',
            raw_input_id: 88,
            thumb_url: null,
            kind: 'fact',
            created_at: '2026-12-10T10:00:30Z',
          },
        ],
      },
      {
        person_id: 10,
        nickname: '熟客王姐',
        person_status: 'confirmed',
        items: [
          {
            id: 302,
            content: '王姐下周出差',
            category: 'situation',
            confidence: 0.9,
            evidence: '下周出差',
            raw_input_id: 89,
            thumb_url: null,
            kind: 'fact',
            created_at: '2026-12-10T09:00:00Z',
          },
        ],
      },
    ]

    const root = await mountConfirmView(groups)
    const sections = Array.from(root.querySelectorAll('section'))
    expect(sections).toHaveLength(2)

    // pending 组不渲染「看档案」链接；confirmed 组正常渲染
    expect(sections[0]!.textContent).not.toContain('看档案')
    expect(sections[1]!.textContent).toContain('看档案')

    // 确认 pending 新人后，该组还剩一条事实，此时「看档案」变为可见
    const newPersonCard = Array.from(sections[0]!.querySelectorAll(':scope > div')).find((el) =>
      el.textContent?.includes('新联系人：陌生小赵'),
    )!
    const confirmNewPersonBtn = Array.from(newPersonCard.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('记下'),
    )!
    confirmNewPersonBtn.click()
    await flush()

    expect(api.post).toHaveBeenCalledWith('/confirmations/persons/21/confirm', { circle: 'pool' })
    expect(sections[0]!.textContent).not.toContain('新联系人：陌生小赵')
    expect(sections[0]!.textContent).toContain('小赵喜欢喝手冲')
    expect(sections[0]!.textContent).toContain('看档案')
  })
})
