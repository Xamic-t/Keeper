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
  nickname: '林总',
  active_style: 'direct',
  scene: null,
  prompt_version: 'v2_followup',
  llm_fallback_reason: null,
  persona_tags: ['核心决策人', '爱喝茶'],
  taboos_guarded: ['坚果过敏', '不喝酒'],
  blocked_products_count: 2,
  scripts: {
    direct: {
      style: 'direct',
      label: '克制直接',
      text: '林总，Q3 方案要点已压到一页，周三下午或周四上午哪个空档方便，我提前发您看一眼。',
      strategy: '事由前置并给明确时间二选一，省去反复约时间成本',
      evidence_used: ['近期推进 Q3 合作方案'],
      recommended_product: null,
      taboo_checked: true,
      source: 'llm',
    },
    warm: {
      style: 'warm',
      label: '借事升温',
      text: '林总，刚看到一份华东茶行业最新复盘，想到您上次新茶会聊过这个方向，把重点两页发您参考。',
      strategy: '借具体行业资料衔接上次对话，不空洞寒暄',
      evidence_used: ['近期事件：新茶会'],
      recommended_product: null,
      taboo_checked: true,
      source: 'llm',
    },
    recommend: {
      style: 'recommend',
      label: '带礼 / 推品',
      text: '林总，手头刚好留了批「福鼎老白茶伴手礼」，清甜回甘很适合办公室待客，发您瞄一眼，需要随时给您留一份。',
      strategy: '结合爱喝茶偏好顺手分享合规茶礼，无推销压迫感',
      evidence_used: ['合规品：福鼎老白茶伴手礼'],
      recommended_product: {
        id: 7,
        name: '福鼎老白茶伴手礼',
        category: '茶饮',
        price_label: '¥298–368',
        selling_points: '清甜回甘，适合待客',
      },
      taboo_checked: true,
      source: 'llm',
    },
  },
  generated_at: '2026-12-30T12:00:00Z',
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
          personName: '林总',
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
    style: 'direct',
    action: 'adopt',
    edited: false,
    product_id: null,
    recorded_at: '2026-12-30T12:01:00Z',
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
  it('loads 3-style scripts with strategy, displays M4 taboo guard, and switches styles & scenes', async () => {
    const { root } = mountSheet()
    await flush()

    expect(v116Api.generateFollowupScript).toHaveBeenCalledWith(42, {
      style: 'all',
      context_hint: null,
    })

    const guard = root.querySelector('[data-testid="followup-taboo-guard"]')
    expect(guard?.textContent).toContain('坚果过敏')
    expect(guard?.textContent).toContain('已过滤 2 件')

    const strategy = root.querySelector('[data-testid="followup-strategy-note"]')
    expect(strategy?.textContent).toContain('事由前置')

    const textarea = root.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    expect(textarea.value).toContain('Q3 方案要点')
    expect(root.querySelector('[data-testid="followup-product-badge"]')).toBeNull()
    expect(root.querySelector('[data-testid="followup-fallback-notice"]')).toBeNull()

    // 切换到「带礼 / 推品」风格
    const switcher = root.querySelector('[data-testid="followup-style-switcher"]')!
    const recBtn = Array.from(switcher.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('带礼'),
    )
    expect(recBtn).toBeTruthy()
    recBtn?.click()
    await flush()

    expect(textarea.value).toContain('福鼎老白茶伴手礼')
    const badge = root.querySelector('[data-testid="followup-product-badge"]')
    expect(badge?.textContent).toContain('福鼎老白茶伴手礼')
    expect(badge?.textContent).toContain('¥298–368')

    // 点击场景快选胶囊「汇报请示」触发定制重算
    const reportChip = root.querySelector(
      '[data-testid="followup-scene-report"]',
    ) as HTMLButtonElement
    reportChip.click()
    await flush()
    expect(v116Api.generateFollowupScript).toHaveBeenLastCalledWith(42, {
      style: 'all',
      scene: 'report',
      context_hint: null,
    })
  })

  it('copies script and records adoption feedback with edited flag', async () => {
    const { root, adoptedEvents } = mountSheet()
    await flush()

    const copyBtn = root.querySelector('[data-testid="followup-copy-btn"]') as HTMLButtonElement
    copyBtn.click()
    await flush()

    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(MOCK_RESPONSE.scripts.direct!.text)
    expect(v116Api.adoptFollowupScript).toHaveBeenCalledWith(42, {
      style: 'direct',
      action: 'copy',
      product_id: null,
      edited: false,
    })

    // 切到带礼/推品并修改文案后点击采纳
    const switcher = root.querySelector('[data-testid="followup-style-switcher"]')!
    const recBtn = Array.from(switcher.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('带礼'),
    )
    recBtn?.click()
    await flush()

    const textarea = root.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    textarea.value = '林总，刚留了一批福鼎老白茶，发您看看。'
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
      { personId: 42, style: 'direct', action: 'copy' },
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
        direct: {
          ...MOCK_RESPONSE.scripts.direct!,
          text: '王总，明早九点前把报价单发您邮箱，届时请您过目。',
        },
        warm: {
          ...MOCK_RESPONSE.scripts.warm,
          text: '王总，刚看到您上次提的行业政策新解读，摘录发您。',
        },
        recommend: {
          ...MOCK_RESPONSE.scripts.recommend,
          text: '王总，刚留了批新茶，发您参考。',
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

    personId.value = 99
    await flush()

    expect(v116Api.generateFollowupScript).toHaveBeenCalledTimes(2)

    resolveSecond(secondResponse)
    await flush()
    resolveFirst(MOCK_RESPONSE)
    await flush()

    const textarea = host.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    expect(textarea.value).toBe('王总，明早九点前把报价单发您邮箱，届时请您过目。')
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

    const textarea = root.querySelector(
      '[data-testid="followup-script-textarea"]',
    ) as HTMLTextAreaElement
    const editedText = '林总，周四上午十点前把一页版发您过目。'
    textarea.value = editedText
    textarea.dispatchEvent(new Event('input'))
    await flush()
    expect(copyBtn.textContent).toContain('一键复制')

    const adoptBtn = root.querySelector('[data-testid="followup-adopt-btn"]') as HTMLButtonElement
    adoptBtn.click()
    await flush()
    expect(navigator.clipboard.writeText).toHaveBeenCalledTimes(2)
    expect(navigator.clipboard.writeText).toHaveBeenLastCalledWith(editedText)
  })

  it('shows honest fallback notice by reason, submits custom hint, and reloads when contextHint changes on reopen', async () => {
    vi.spyOn(v116Api, 'generateFollowupScript').mockResolvedValue({
      ...MOCK_RESPONSE,
      llm_fallback_reason: 'taboo_blocked',
      scripts: {
        ...MOCK_RESPONSE.scripts,
        direct: {
          ...MOCK_RESPONSE.scripts.direct!,
          source: 'template',
          fallback_reason: 'taboo_blocked',
        },
      },
    })

    const open = ref(true)
    const contextHint = ref('初次沟通')
    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(FollowupScriptSheet, {
            open: open.value,
            personId: 42,
            personName: '林总',
            contextHint: contextHint.value,
            'onUpdate:open': (v: boolean) => {
              open.value = v
            },
          })
      },
    })

    host = document.createElement('div')
    document.body.appendChild(host)
    activeApp = createApp(Wrapper)
    activeApp.mount(host)
    await flush()

    const notice = host.querySelector('[data-testid="followup-fallback-notice"]')
    expect(notice?.textContent).toContain('雷区禁忌拦截')

    // 手动输入目的并提交表单
    const input = host.querySelector('[data-testid="followup-context-input"]') as HTMLInputElement
    input.value = '约下周三喝茶聊方案'
    input.dispatchEvent(new Event('input'))
    await flush()
    const applyBtn = host.querySelector(
      '[data-testid="followup-apply-hint-btn"]',
    ) as HTMLButtonElement
    applyBtn.click()
    await flush()
    expect(v116Api.generateFollowupScript).toHaveBeenLastCalledWith(42, {
      style: 'all',
      context_hint: '约下周三喝茶聊方案',
    })

    // 关窗后带着新 contextHint 重新打开同一联系人，应触发重拉
    open.value = false
    await flush()
    contextHint.value = '生日前三天提醒'
    open.value = true
    await flush()
    expect(v116Api.generateFollowupScript).toHaveBeenLastCalledWith(42, {
      style: 'all',
      context_hint: '生日前三天提醒',
    })
  })

  it('snapshots style before async clipboard copy so mid-flight style switch does not corrupt telemetry', async () => {
    let resolveCopy!: () => void
    const delayedCopy = vi.fn().mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          resolveCopy = resolve
        }),
    )
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: delayedCopy },
    })

    const { root } = mountSheet()
    await flush()

    const copyBtn = root.querySelector('[data-testid="followup-copy-btn"]') as HTMLButtonElement
    copyBtn.click()

    // 在 clipboard Promise 尚未 resolve 时立刻切到 recommend
    const switcher = root.querySelector('[data-testid="followup-style-switcher"]')!
    const recBtn = Array.from(switcher.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('带礼'),
    )
    recBtn?.click()
    await flush()

    resolveCopy()
    await flush()

    expect(v116Api.adoptFollowupScript).toHaveBeenCalledWith(42, {
      style: 'direct',
      action: 'copy',
      product_id: null,
      edited: false,
    })
  })
})
