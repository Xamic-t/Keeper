import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'

import { v117Api } from '@/api/v117'
import TrashSampleSection from '@/components/TrashSampleSection.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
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
})

describe('TrashSampleSection.vue', () => {
  it('renders monthly summary, loads & previews before clearing sample workspace, and restores trash items', async () => {
    vi.spyOn(v117Api, 'getMonthlySummary').mockResolvedValue({
      month: '2026-12',
      persons_maintained: 4,
      facts_recorded: 9,
      followups_completed: 6,
      reminders_acted_on: 3,
      ledger_entries: 2,
      note: '2026-12 维护 4 位关系档案，沉淀 9 条事实、完成 6 次跟进。',
    })

    const previewSpy = vi
      .spyOn(v117Api, 'previewClearSample')
      .mockResolvedValueOnce({
        has_sample: false,
        counts: { persons: 0, facts: 0, events: 0, todos: 0, products: 0, ledger: 0 },
        total: 0,
      })
      .mockResolvedValueOnce({
        has_sample: true,
        counts: { persons: 3, facts: 4, events: 2, todos: 1, products: 5, ledger: 1 },
        total: 16,
      })
      .mockResolvedValueOnce({
        has_sample: false,
        counts: { persons: 0, facts: 0, events: 0, todos: 0, products: 0, ledger: 0 },
        total: 0,
      })

    const loadSpy = vi.spyOn(v117Api, 'loadSampleWorkspace').mockResolvedValue({
      already_loaded: false,
      counts: { persons: 3, facts: 4, events: 2, todos: 1, products: 5, ledger: 1 },
      total: 16,
    })

    const clearSpy = vi.spyOn(v117Api, 'clearSampleWorkspace').mockResolvedValue({
      deleted: { persons: 3, facts: 4, events: 2, todos: 1, products: 5, ledger: 1 },
      total: 16,
    })

    vi.spyOn(v117Api, 'listTrash').mockResolvedValue({
      items: [
        {
          entity_type: 'person',
          entity_id: 7,
          title: '陈姐',
          subtitle: 'personal',
          is_sample: false,
          deleted_at: '2026-12-24T10:00:00Z',
          expires_at: '2027-01-23T10:00:00Z',
          days_remaining: 29,
        },
      ],
      total: 1,
      retention_days: 30,
    })

    const restoreSpy = vi.spyOn(v117Api, 'restoreTrash').mockResolvedValue({
      entity_type: 'person',
      entity_id: 7,
      title: '陈姐',
      restored_at: '2026-12-25T10:00:00Z',
    })

    host = document.createElement('div')
    document.body.appendChild(host)
    activeApp = createApp(TrashSampleSection)
    activeApp.mount(host)
    await flush()

    // 1. 月度简报渲染
    expect(host.querySelector('[data-testid="monthly-persons"]')?.textContent?.trim()).toBe('4 位')
    expect(host.querySelector('[data-testid="monthly-facts"]')?.textContent?.trim()).toBe('9 条')
    expect(host.querySelector('[data-testid="monthly-followups"]')?.textContent?.trim()).toBe('6 次')
    expect(host.querySelector('[data-testid="monthly-reminders"]')?.textContent?.trim()).toBe('3 次')
    // P2: align tokens (tabular-nums, no font-mono, default month synced from backend)
    expect(host.innerHTML).not.toContain('font-mono')
    expect(host.querySelector('[data-testid="monthly-summary-month"]')?.textContent?.trim()).toBe(
      '2026-12',
    )

    // 2. 加载示例工作区 -> 打开清空前预览弹窗 -> 核对分表条数 -> 确认清空
    const loadBtn = host.querySelector('[data-testid="sample-load-btn"]') as HTMLButtonElement
    expect(loadBtn).not.toBeNull()
    loadBtn.click()
    await flush()
    expect(loadSpy).toHaveBeenCalledTimes(1)

    const previewBtn = host.querySelector(
      '[data-testid="sample-preview-clear-btn"]',
    ) as HTMLButtonElement
    expect(previewBtn).not.toBeNull()
    previewBtn.click()
    await flush()
    expect(previewSpy).toHaveBeenCalledTimes(2)

    // DialogPortal renders into document.body
    expect(
      document.body.querySelector('[data-testid="sample-preview-persons"]')?.textContent?.trim(),
    ).toBe('3 条')
    expect(
      document.body.querySelector('[data-testid="sample-preview-products"]')?.textContent?.trim(),
    ).toBe('5 条')
    expect(
      document.body.querySelector('[data-testid="sample-preview-total"]')?.textContent?.trim(),
    ).toBe('16 条')

    const confirmClearBtn = document.body.querySelector(
      '[data-testid="sample-confirm-clear-btn"]',
    ) as HTMLButtonElement
    expect(confirmClearBtn).not.toBeNull()
    confirmClearBtn.click()
    await flush()
    expect(clearSpy).toHaveBeenCalledTimes(1)
    expect(previewSpy).toHaveBeenCalledTimes(3)
    expect(host.querySelector('[data-testid="sample-load-btn"]')).not.toBeNull()

    // 3. 回收站一键恢复（本地更新，不重载整表）
    expect(host.querySelectorAll('[data-testid="trash-item-row"]').length).toBe(1)
    const restoreBtn = host.querySelector(
      '[data-testid="trash-restore-btn-person-7"]',
    ) as HTMLButtonElement
    restoreBtn.click()
    await flush()
    expect(restoreSpy).toHaveBeenCalledWith('person', 7)
    expect(host.querySelectorAll('[data-testid="trash-item-row"]').length).toBe(0)
    expect(host.querySelector('[data-testid="trash-empty-state"]')).not.toBeNull()
  })

  it('syncs remaining protected sample rows and trash from server after partial clear (P1-1)', async () => {
    vi.spyOn(v117Api, 'getMonthlySummary').mockResolvedValue({
      month: '2026-11',
      persons_maintained: 0,
      facts_recorded: 0,
      followups_completed: 0,
      reminders_acted_on: 0,
      ledger_entries: 0,
      note: '2026-11 暂无归档记录。',
    })
    vi.spyOn(v117Api, 'previewClearSample')
      .mockResolvedValueOnce({
        has_sample: true,
        counts: { persons: 2, facts: 0, events: 0, todos: 0, products: 1, ledger: 0 },
        total: 3,
      })
      .mockResolvedValueOnce({
        has_sample: true,
        counts: { persons: 2, facts: 0, events: 0, todos: 0, products: 1, ledger: 0 },
        total: 3,
      })
      .mockResolvedValueOnce({
        has_sample: true,
        counts: { persons: 1, facts: 0, events: 0, todos: 0, products: 0, ledger: 0 },
        total: 1,
      })
    vi.spyOn(v117Api, 'clearSampleWorkspace').mockResolvedValue({
      deleted: { persons: 1, facts: 0, events: 0, todos: 0, products: 1, ledger: 0 },
      total: 2,
    })
    const sampleTrash = {
      entity_type: 'person' as const,
      entity_id: 99,
      title: '受保护示例人',
      subtitle: 'personal',
      is_sample: true,
      deleted_at: '2026-12-24T10:00:00Z',
      expires_at: '2027-01-23T10:00:00Z',
      days_remaining: 29,
    }
    const listTrashSpy = vi.spyOn(v117Api, 'listTrash').mockResolvedValue({
      items: [sampleTrash],
      total: 1,
      retention_days: 30,
    })

    host = document.createElement('div')
    document.body.appendChild(host)
    activeApp = createApp(TrashSampleSection)
    activeApp.mount(host)
    await flush()

    const previewBtn = host.querySelector(
      '[data-testid="sample-preview-clear-btn"]',
    ) as HTMLButtonElement
    previewBtn.click()
    await flush()
    expect(document.body.innerHTML).not.toContain('text-seal')

    const confirmClearBtn = document.body.querySelector(
      '[data-testid="sample-confirm-clear-btn"]',
    ) as HTMLButtonElement
    confirmClearBtn.click()
    await flush()

    // Server still has 1 protected sample person -> badge and sample trash row stay visible
    expect(listTrashSpy).toHaveBeenCalledTimes(2)
    expect(host.querySelector('[data-testid="sample-active-badge"]')?.textContent).toContain('1 条')
    expect(host.querySelectorAll('[data-testid="trash-item-row"]').length).toBe(1)
  })
})
