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
    expect(host.querySelector('[data-testid="undo-toast-countdown"]')?.textContent).toContain('5 秒后移入 30 天回收站')
    // P2: near-zero border radius (.impeccable.md)
    expect(host.innerHTML).toContain('rounded-[2px]')
    expect(host.innerHTML).not.toContain('rounded-[12px]')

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

    // P1-2: autoCallRestore=true means already soft-deleted, copy must not say "移入 30 天回收站"
    expect(host.querySelector('[data-testid="undo-toast-countdown"]')?.textContent).toContain(
      '可在回收站恢复',
    )
    expect(host.querySelector('[data-testid="undo-toast-countdown"]')?.textContent).not.toContain(
      '移入 30 天回收站',
    )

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

  it('ignores stale restoreTrash resolution and resets restoring when target changes (P1-2)', async () => {
    let resolveFirst!: (val: {
      entity_type: 'person'
      entity_id: number
      title: string
      restored_at: string
    }) => void
    const restoreSpy = vi.spyOn(v117Api, 'restoreTrash').mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveFirst = resolve
        }),
    )

    const open = ref(true)
    const entityId = ref(10)
    const onUndo = vi.fn()
    const onRestored = vi.fn()

    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(UndoToast, {
            open: open.value,
            message: `已删除 #${entityId.value}`,
            entityType: 'person',
            entityId: entityId.value,
            autoCallRestore: true,
            durationMs: 5000,
            'onUpdate:open': (v: boolean) => {
              open.value = v
            },
            onUndo,
            onRestored,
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
    expect(restoreSpy).toHaveBeenCalledWith('person', 10)
    expect(btn.disabled).toBe(true)

    // Switch toast target while first request is still in-flight
    entityId.value = 20
    await flush()
    expect(btn.disabled).toBe(false)

    // Stale first request resolves -> must NOT close toast or emit stale events
    resolveFirst({
      entity_type: 'person',
      entity_id: 10,
      title: '旧联系人',
      restored_at: '2026-12-25T10:00:00Z',
    })
    await flush()
    expect(open.value).toBe(true)
    expect(onRestored).not.toHaveBeenCalled()
    expect(onUndo).not.toHaveBeenCalled()
  })

  it('restarts countdown on restoreTrash error so toast expires cleanly (P1-2)', async () => {
    vi.spyOn(v117Api, 'restoreTrash').mockRejectedValue(new Error('network error'))
    const open = ref(true)
    const onError = vi.fn()
    const onExpired = vi.fn()

    const Wrapper = defineComponent({
      setup() {
        return () =>
          h(UndoToast, {
            open: open.value,
            message: '已移入回收站',
            entityType: 'product',
            entityId: 9,
            autoCallRestore: true,
            durationMs: 5000,
            'onUpdate:open': (v: boolean) => {
              open.value = v
            },
            onError,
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
    expect(onError).toHaveBeenCalledTimes(1)
    expect(open.value).toBe(true)
    expect(btn.disabled).toBe(false)

    // Countdown was restarted so it auto-expires after 5s instead of hanging forever
    vi.advanceTimersByTime(5000)
    await flush()
    expect(onExpired).toHaveBeenCalledTimes(1)
    expect(open.value).toBe(false)
  })
})
