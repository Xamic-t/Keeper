import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'

import { v117Api } from '@/api/v117'
import UndoToast from '@/components/UndoToast.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('UndoToast.vue', () => {
  it('auto-expires after 5 seconds and emits expired + update:open(false)', async () => {
    const open = ref(true)
    const expired = vi.fn()

    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(UndoToast, {
            open: open.value,
            message: '已删除「张总」',
            durationMs: 5000,
            'onUpdate:open': (v: boolean) => {
              open.value = v
            },
            onExpired: expired,
          })
      },
    })

    host = document.createElement('div')
    document.body.appendChild(host)
    activeApp = createApp(Wrapper)
    activeApp.mount(host)
    await flush()

    expect(host.querySelector('[data-testid="undo-toast"]')).not.toBeNull()
    expect(host.querySelector('[data-testid="undo-toast-countdown"]')?.textContent).toContain('5 秒')

    vi.advanceTimersByTime(5000)
    await flush()

    expect(expired).toHaveBeenCalledTimes(1)
    expect(open.value).toBe(false)
    expect(host.querySelector('[data-testid="undo-toast"]')).toBeNull()
  })

  it('clicking undo cancels expiry timer and calls restoreTrash when autoCallRestore is true', async () => {
    const restoreSpy = vi.spyOn(v117Api, 'restoreTrash').mockResolvedValue({
      entity_type: 'person',
      entity_id: 42,
      title: '张总',
      restored_at: '2026-12-25T10:00:00Z',
    })
    const open = ref(true)
    const onUndo = vi.fn()
    const onRestored = vi.fn()
    const onExpired = vi.fn()

    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(UndoToast, {
            open: open.value,
            message: '已移入回收站',
            entityType: 'person',
            entityId: 42,
            autoCallRestore: true,
            durationMs: 5000,
            'onUpdate:open': (v: boolean) => {
              open.value = v
            },
            onUndo,
            onRestored,
            onExpired,
          })
      },
    })

    host = document.createElement('div')
    document.body.appendChild(host)
    activeApp = createApp(Wrapper)
    activeApp.mount(host)
    await flush()

    const btn = host.querySelector('[data-testid="undo-toast-btn"]') as HTMLButtonElement
    btn.click()
    await flush()

    expect(restoreSpy).toHaveBeenCalledWith('person', 42)
    expect(onRestored).toHaveBeenCalledTimes(1)
    expect(onUndo).toHaveBeenCalledTimes(1)
    expect(open.value).toBe(false)

    // Advancing timers past 5s must NOT fire expired
    vi.advanceTimersByTime(6000)
    await flush()
    expect(onExpired).not.toHaveBeenCalled()
  })
})
