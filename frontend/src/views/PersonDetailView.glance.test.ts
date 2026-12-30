import { createPinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '@/api/client'
import type { FactOut, InferredPreferenceOut, LedgerOut, PersonDetail, TemperatureOut } from '@/api/types'
import { v110Api } from '@/api/v110'
import { type PersonMemoryLayers, v120Api } from '@/api/v120'
import { useProductsStore } from '@/stores/products'
import PersonDetailView from '@/views/PersonDetailView.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
  await new Promise((resolve) => setTimeout(resolve, 0))
  await nextTick()
}

function stubMobileViewport() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }))
}

const SAMPLE_PERSON: PersonDetail = {
  id: 42,
  nickname: '陈总',
  subject_type: 'personal',
  persona_tags: ['老板', '注重效率'],
  aliases: ['陈明', 'Alex'],
  platform_ids: {},
  contact: {},
  note: '汇报前先发一页纸结论。',
  created_at: '2026-10-01T08:00:00Z',
  updated_at: '2026-12-28T10:00:00Z',
  relationship: {
    roles: ['decision_maker', '大客户'],
    circle: 'core',
    stage: 'core',
    stage_source: 'manual',
    birthday_type: 'solar',
    birthday_solar: '1982-05-18',
    birthday_lunar: null,
    gift_budget_min: '500',
    gift_budget_max: '1500',
    taboo: ['迟到', '含糊汇报'],
    total_in: '0.00',
    total_out: '1200.00',
    last_interaction_at: new Date(Date.now() - 3 * 86400000).toISOString(),
  },
  tags: [],
  counts: { facts: 4, ledger: 1, events: 1, todos: 0 },
  summary: '事业部核心决策人，极其看重交付节奏与数据支撑，沟通偏好先讲结论再展开。',
  summary_stale: false,
  person_tags: [],
  derived_tags: [],
}

const SAMPLE_FACTS: FactOut[] = [
  {
    id: 101,
    person_id: 42,
    content: '绝不接受无预案的临时延期',
    category: 'taboo',
    weight: 1.0,
    confidence: 0.96,
    evidence: '上次周会明确强调过',
    status: 'confirmed',
    layer: 'attitude',
    last_confirmed_at: '2026-12-20T09:00:00Z',
    created_at: '2026-12-20T09:00:00Z',
  },
  {
    id: 102,
    person_id: 42,
    content: '偏爱武夷岩茶，不喝美式咖啡',
    category: 'preference',
    weight: 0.95,
    confidence: 0.94,
    evidence: '茶水间聊起只喝岩茶',
    status: 'confirmed',
    layer: 'attitude',
    last_confirmed_at: '2026-12-22T09:00:00Z',
    created_at: '2026-12-22T09:00:00Z',
  },
  {
    id: 103,
    person_id: 42,
    content: '周四下午飞深圳见渠道大客户',
    category: 'situation',
    weight: 0.85,
    confidence: 0.9,
    evidence: '秘书同步了行程',
    status: 'confirmed',
    layer: 'behavior',
    last_confirmed_at: '2026-12-27T09:00:00Z',
    created_at: '2026-12-27T09:00:00Z',
  },
  {
    id: 104,
    person_id: 42,
    content: '女儿今年准备申请伦敦艺术学院',
    category: 'permanent',
    weight: 0.8,
    confidence: 0.88,
    evidence: '晚宴聊天提及',
    status: 'confirmed',
    layer: 'meta',
    last_confirmed_at: '2026-12-15T09:00:00Z',
    created_at: '2026-12-15T09:00:00Z',
  },
]

const SAMPLE_TEMPERATURE: TemperatureOut = {
  score: 82,
  insufficient: false,
  trend: 4,
  direction: 'up',
  scenario: false,
  quadrant: 'maintain',
  quadrant_label: '稳定维护',
  declining_factors: 0,
  alert_allowed: false,
  factors: {},
  history: [],
  computed_at: '2026-12-29T00:00:00Z',
}

const SAMPLE_MEMORY_LAYERS: PersonMemoryLayers = {
  person_id: 42,
  core: { summary: SAMPLE_PERSON.summary },
  semantic: {
    active_count: 4,
    superseded_count: 1,
    facts: [],
    superseded_facts: [
      {
        id: 99,
        content: '之前常喝手冲咖啡',
        category: 'preference',
        superseded_by: 102,
        created_at: '2026-11-01T09:00:00Z',
      },
    ],
  },
  episodic: [
    {
      id: 7,
      period_start: '2026-12-20',
      period_end: '2026-12-28',
      summary: 'Q4 复盘会后对交付质量表示认可，近期重点关注华南渠道突破。',
      key_topics: ['Q4复盘', '华南渠道'],
      source_count: 3,
    },
  ],
  relations: [
    {
      id: 501,
      source_person_id: 42,
      target_person_id: 88,
      relation_type: 'partner',
      relation_label: '合作伙伴',
      note: '华南区核心联创伙伴',
      confidence: 0.95,
      peer_person_id: 88,
      peer_nickname: '周总',
    },
  ],
}

const SAMPLE_LEDGER: LedgerOut[] = [
  {
    id: 301,
    person_id: 42,
    direction: 'out',
    kind: 'gift',
    amount: '1200.00',
    currency: 'CNY',
    occurred_at: '2026-12-24',
    due_date: null,
    settled_at: null,
    note: '武夷山肉桂茶礼盒',
    created_at: '2026-12-24T12:00:00Z',
  },
]

const SAMPLE_PREFS: InferredPreferenceOut[] = [
  {
    id: 701,
    person_id: 42,
    kind: 'gift',
    product_id: null,
    label: '武夷山正岩老枞礼盒',
    price_label: '¥880',
    reason: '契合对方偏爱岩茶且符合 500-1500 礼赠预算',
    cluster_summary: null,
    evidence_fact_ids: [102],
    persona_evidence: [{ tag: '老板', weight_note: '重视质感与体面包装' }],
    catalog_code: null,
    confidence: 0.9,
    status: 'active',
    dismissed_at: null,
    is_seasonal: false,
    created_at: '2026-12-28T09:00:00Z',
  },
]

async function mountDetailView(opts?: { prefs?: InferredPreferenceOut[]; activeCatalog?: boolean }) {
  stubMobileViewport()

  vi.spyOn(api, 'get').mockImplementation((path: string) => {
    if (path === '/persons/42') return Promise.resolve(SAMPLE_PERSON)
    if (path === '/persons/42/facts') return Promise.resolve(SAMPLE_FACTS)
    if (path === '/persons/42/timeline') return Promise.resolve([])
    if (path === '/persons/42/temperature') return Promise.resolve(SAMPLE_TEMPERATURE)
    if (path === '/persons/42/inferred-preferences') return Promise.resolve(opts?.prefs ?? SAMPLE_PREFS)
    if (path === '/persons/42/ledger') return Promise.resolve(SAMPLE_LEDGER)
    if (path === '/persons/42/events') return Promise.resolve([])
    if (path === '/profile-fields') return Promise.resolve([])
    return Promise.resolve([])
  })

  vi.spyOn(v110Api, 'getPersonaTagPresets').mockResolvedValue(['老板', '贵人', '大客户'])
  vi.spyOn(v120Api, 'getPersonMemoryLayers').mockResolvedValue(SAMPLE_MEMORY_LAYERS)
  vi.spyOn(v120Api, 'listPersonRelations').mockResolvedValue(SAMPLE_MEMORY_LAYERS.relations)

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/persons', name: 'persons', component: { template: '<div />' } },
      { path: '/persons/:id', name: 'person', component: PersonDetailView },
      { path: '/products', name: 'products', component: { template: '<div />' } },
      { path: '/ingest', name: 'ingest', component: { template: '<div />' } },
    ],
  })
  await router.push('/persons/42')
  await router.isReady()

  const pinia = createPinia()
  const productsStore = useProductsStore(pinia)
  vi.spyOn(productsStore, 'ensureLoaded').mockResolvedValue(undefined)
  if (opts?.activeCatalog) {
    productsStore.items = [
      {
        id: 1,
        name: '正岩茶礼',
        category: '茶',
        status: 'active',
        price_min: '500',
        price_max: '1000',
        tags: [],
        selling_points: '',
        taboo_notes: '',
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ] as never
  }

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(PersonDetailView)
  activeApp.use(pinia)
  activeApp.use(router)
  activeApp.mount(host)
  await flush()
  return { root: host, router }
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

describe('PersonDetailView 见面前 30 秒速览与 3 段 Tab', () => {
  it('渲染人物头卡、整体概括、最近动态、置顶雷区红条、核心要点与 3 个一键动作按钮', async () => {
    const { root } = await mountDetailView()

    // 人物头卡 + 最近互动天数 + 关系温度
    const header = root.querySelector('[data-testid="person-header-card"]')
    expect(header).not.toBeNull()
    expect(header?.textContent).toContain('陈总')
    expect(header?.textContent).toContain('核心圈')
    expect(root.querySelector('[data-testid="person-last-contact"]')?.textContent).toContain('3 天前联系')
    expect(header?.textContent).toContain('82')

    // 30s 概括 + 最近动态
    const brief = root.querySelector('[data-testid="person-30s-brief"]')
    expect(brief).not.toBeNull()
    expect(root.querySelector('[data-testid="person-overall-summary"]')?.textContent).toContain(
      '事业部核心决策人',
    )
    expect(root.querySelector('[data-testid="person-recent-dynamics"]')?.textContent).toContain(
      'Q4 复盘会后对交付质量表示认可',
    )

    // ⚠️ 雷区 / 禁忌置顶红条（合并 relationship.taboo + taboo 事实）
    const tabooBanner = root.querySelector('[data-testid="person-taboo-banner"]')
    expect(tabooBanner).not.toBeNull()
    expect(tabooBanner?.textContent).toContain('雷区禁忌')
    expect(tabooBanner?.textContent).toContain('迟到')
    expect(tabooBanner?.textContent).toContain('绝不接受无预案的临时延期')

    // 核心画像要点
    const highlights = root.querySelector('[data-testid="person-core-highlights"]')
    expect(highlights).not.toBeNull()
    expect(highlights?.textContent).toContain('偏爱武夷岩茶')

    // 一键动作栏：生成话术 · 记一笔 · 设提醒
    const actions = root.querySelector('[data-testid="person-quick-actions"]')
    expect(actions).not.toBeNull()
    expect(root.querySelector('[data-testid="person-action-script"]')?.textContent).toContain('生成话术')
    expect(root.querySelector('[data-testid="person-action-note"]')?.textContent).toContain('记一笔')
    expect(root.querySelector('[data-testid="person-action-remind"]')?.textContent).toContain('设提醒')
  })

  it('推品 / 送礼建议入口始终可见（即使无产品库或暂无建议也不隐藏），并展示双依据建议', async () => {
    const { root } = await mountDetailView({ prefs: SAMPLE_PREFS, activeCatalog: false })
    const rec = root.querySelector('[data-testid="person-recommend-entry"]')
    expect(rec).not.toBeNull()
    expect(rec?.textContent).toContain('推品 / 送礼建议')
    expect(rec?.textContent).toContain('武夷山正岩老枞礼盒')
    expect(rec?.textContent).toContain('个人事实依据')
    expect(rec?.textContent).toContain('人群身份加权依据')
  })

  it('下方 3 段 Tab（记忆时间线 / 人情与往来 / 关联人）切换顺畅并展示记忆演进与关联跳转', async () => {
    const { root } = await mountDetailView()

    // 默认在记忆时间线，展示「已更新」徽章与历史记忆折叠入口
    expect(root.querySelector('[data-testid="person-panel-timeline"]')).not.toBeNull()
    expect(root.querySelector('[data-testid="memory-evolution-badge"]')?.textContent).toContain('已更新')
    const supersededToggle = root.querySelector(
      '[data-testid="memory-superseded-toggle"]',
    ) as HTMLButtonElement
    expect(supersededToggle).not.toBeNull()
    supersededToggle.click()
    await flush()
    expect(root.textContent).toContain('之前常喝手冲咖啡')

    const activateTab = (el: HTMLButtonElement) => {
      el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0 }))
      el.click()
    }

    // 切换到「人情与往来」
    const ledgerTab = root.querySelector('[data-testid="person-tab-ledger"]') as HTMLButtonElement
    expect(ledgerTab).not.toBeNull()
    activateTab(ledgerTab)
    await flush()
    const ledgerPanel = root.querySelector('[data-testid="person-panel-ledger"]')
    expect(ledgerPanel).not.toBeNull()
    expect(ledgerPanel?.textContent).toContain('送礼')
    expect(ledgerPanel?.textContent).toContain('武夷山肉桂茶礼盒')

    // 切换到「关联人」
    const relationsTab = root.querySelector(
      '[data-testid="person-tab-relations"]',
    ) as HTMLButtonElement
    expect(relationsTab).not.toBeNull()
    activateTab(relationsTab)
    await flush()
    const relationsPanel = root.querySelector('[data-testid="person-panel-relations"]')
    expect(relationsPanel).not.toBeNull()
    expect(relationsPanel?.textContent).toContain('周总')
    expect(relationsPanel?.textContent).toContain('合作伙伴')
  })
})
