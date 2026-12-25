import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'

import { v116Api, type FollowupScriptResponse } from '@/api/v116'
import FollowupScriptSheet from '@/components/person/FollowupScriptSheet.vue'

vi.mock('@/ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/ui')>()
  const StubSheet = defineComponent({
    props: { open: Boolean, title: String, description: String },
    emits: ['update:open'],
    setup(props, { slots }) {
      return () =>
        props.open
          ? h('div', { 'data-testid': 'mock-sheet' }, [
              h('h2', props.title),
              slots.default?.(),
              slots.footer?.(),
            ])
          : null
    },
  })
  return {
    ...actual,
    KSheet: StubSheet,
  }
})

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

const MOCK_RESPONSE: FollowupScriptResponse = {
  person_id: 42,
  nickname: '林姐',
  active_style: 'warm',
  persona_tags: ['公司老板娘', '爱喝茶'],
  taboos_guarded: ['坚果过敏', '不喝酒'],
  blocked_products_count: 2,
  scripts: {
    warm: {
      style: 'warm',
      label: '温和寒暄',
      text: '林姐，最近想起您之前提过新茶会，顺手问候一声，近来一切顺心吧？',
      evidence_used: ['近期事件：新茶会'],
      recommended_product: null,
      taboo_checked: true,
      source: 'template',
    },
    recommend: {
      style: 'recommend',
      label: '自然推品',
      text: '林姐，最近店里新到一款「福鼎老白茶伴手礼」，清甜回甘，顺手发您参考，不急。',
      evidence_used: ['在售商品：福鼎老白茶伴手礼'],
      recommended_product: {
        id: 7,
        name: '福鼎老白茶伴手礼',
        category: '茶饮',
        price_label: '¥298–368',
        selling_points: '清甜回甘，适合待客',
      },
      taboo_checked: true,
      source: 'template',
    },
  },
  generated_at: '2026-12-25T12:00:00Z',
}

async function flush() {
  for (let i = 0; i < 4; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

function mountSheet() {
  const open = ref(true)
  const adoptedEvents: Array<{ personId: number; style: string; action: string }> = []
  const Wrapper = defineComponent({
    setup() {
      return () =>
        h(FollowupScriptSheet, {
          open: open.value,
          personId: 42,
          personName: '林姐',
          'onUpdate:open': (v: boolean) => {
            open.value = v
          },
          onAdopted: (payload: { personId: number; style: string; action: string }) => {
            adoptedEvents.push(payload)
          },
        })
    },
  })

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(Wrapper)
  activeApp.mount(host)
  return { root: host, open, adoptedEvents }
}

beforeEach(() => {
  vi.spyOn(v116Api, 'generateFollowupScript').mockResolvedValue(MOCK_RESPONSE)
  vi.spyOn(v116Api, 'adoptFollowupScript').mockResolvedValue({
    recorded: true,
    person_id: 42,
    style: 'warm',
    action: 'adopt',
    edited: false,
    product_id: null,
    recorded_at: '2026-12-25T12:01:00Z',
  })
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
})

describe('FollowupScriptSheet.vue', () => {
  it('loads dual-style scripts, displays M4 taboo guard, and switches between warm and recommend', async () => {
    const { root } = mountSheet()
    await flush()

    expect(v116Api.generateFollowupScript).toHaveBeenCalledWith(42, {
      style: 'both',
      context_hint: null,
    })

    const guard = root.querySelector('[data-testid="followup-taboo-guard"]')
    expect(guard?.textContent).toContain('坚果过敏')
    expect(guard?.textContent).toContain('已过滤 2 件')

    const textarea = root.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    expect(textarea.value).toContain('顺手问候一声')
    expect(root.querySelector('[data-testid="followup-product-badge"]')).toBeNull()

    // 切换到「自然推品」风格
    const buttons = Array.from(root.querySelectorAll('button'))
    const recBtn = buttons.find((b) => b.textContent?.includes('自然推品'))
    expect(recBtn).toBeTruthy()
    recBtn?.click()
    await flush()

    expect(textarea.value).toContain('福鼎老白茶伴手礼')
    const badge = root.querySelector('[data-testid="followup-product-badge"]')
    expect(badge?.textContent).toContain('福鼎老白茶伴手礼')
    expect(badge?.textContent).toContain('¥298–368')
  })

  it('copies script and records adoption feedback with edited flag', async () => {
    const { root, adoptedEvents } = mountSheet()
    await flush()

    const copyBtn = root.querySelector('[data-testid="followup-copy-btn"]') as HTMLButtonElement
    copyBtn.click()
    await flush()

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(MOCK_RESPONSE.scripts.warm.text)
    expect(v116Api.adoptFollowupScript).toHaveBeenCalledWith(42, {
      style: 'warm',
      action: 'copy',
      product_id: null,
      edited: false,
    })

    // 切到自然推品并修改文案后点击采纳
    const recBtn = Array.from(root.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('自然推品'),
    )
    recBtn?.click()
    await flush()

    const textarea = root.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    textarea.value = '林姐，刚到了新一批福鼎老白茶，顺手发您看看。'
    textarea.dispatchEvent(new Event('input'))
    await flush()

    const adoptBtn = root.querySelector('[data-testid="followup-adopt-btn"]') as HTMLButtonElement
    adoptBtn.click()
    await flush()

    expect(v116Api.adoptFollowupScript).toHaveBeenLastCalledWith(42, {
      style: 'recommend',
      action: 'adopt',
      product_id: 7,
      edited: true,
    })
    expect(adoptedEvents).toEqual([
      { personId: 42, style: 'warm', action: 'copy' },
      { personId: 42, style: 'recommend', action: 'adopt' },
    ])
  })

  it('ignores stale response when personId changes mid-load', async () => {
    let resolveFirst!: (val: FollowupScriptResponse) => void
    let resolveSecond!: (val: FollowupScriptResponse) => void

    const firstPromise = new Promise<FollowupScriptResponse>((resolve) => {
      resolveFirst = resolve
    })
    const secondPromise = new Promise<FollowupScriptResponse>((resolve) => {
      resolveSecond = resolve
    })

    const secondResponse: FollowupScriptResponse = {
      ...MOCK_RESPONSE,
      person_id: 99,
      nickname: '王总',
      scripts: {
        warm: {
          ...MOCK_RESPONSE.scripts.warm,
          text: '王总，近来忙得怎么样？',
        },
        recommend: {
          ...MOCK_RESPONSE.scripts.recommend,
          text: '王总，刚到了新茶，发您参考。',
        },
      },
    }

    vi.spyOn(v116Api, 'generateFollowupScript').mockImplementation((pid) =>
      pid === 42 ? firstPromise : secondPromise,
    )

    const personId = ref(42)
    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(FollowupScriptSheet, {
            open: true,
            personId: personId.value,
          })
      },
    })
    host = document.createElement('div')
    document.body.appendChild(host)
    activeApp = createApp(Wrapper)
    activeApp.mount(host)
    await flush()

    // 在 person 42 请求尚未返回时切换到 person 99
    personId.value = 99
    await flush()

    expect(v116Api.generateFollowupScript).toHaveBeenCalledTimes(2)
    expect(v116Api.generateFollowupScript).toHaveBeenNthCalledWith(1, 42, {
      style: 'both',
      context_hint: null,
    })
    expect(v116Api.generateFollowupScript).toHaveBeenNthCalledWith(2, 99, {
      style: 'both',
      context_hint: null,
    })

    // 先返回第二个响应，再晚到返回第一个过期响应
    resolveSecond(secondResponse)
    await flush()
    resolveFirst(MOCK_RESPONSE)
    await flush()

    const textarea = host.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    expect(textarea.value).toBe('王总，近来忙得怎么样？')
    expect(host.querySelector('h2')?.textContent).toContain('王总')
  })

  it('resets copiedStyle and adoptedStyle when currentText is edited so adopt re-copies', async () => {
    const { root } = mountSheet()
    await flush()

    const copyBtn = root.querySelector('[data-testid="followup-copy-btn"]') as HTMLButtonElement
    copyBtn.click()
    await flush()
    expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(1)
    expect(copyBtn.textContent).toContain('已复制')

    // 编辑当前话术正文，已复制状态必须重置
    const textarea = root.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    const editedText = '林姐，最近还好吗？顺手问候一下。'
    textarea.value = editedText
    textarea.dispatchEvent(new Event('input'))
    await flush()
    expect(copyBtn.textContent).toContain('一键复制')

    // 点击「复制并采纳」必须重新复制编辑后的正文
    const adoptBtn = root.querySelector('[data-testid="followup-adopt-btn"]') as HTMLButtonElement
    adoptBtn.click()
    await flush()
    expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(2)
    expect(navigator.clipboard.writeText).toHaveBeenLastCalledWith(editedText)
  })
})
