import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { createApp, defineComponent, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { api } from '@/api/client'
import type { TodoOut } from '@/api/types'
import type { CalendarEvent } from '@/stores/calendar'
import { useScheduleStore } from '@/stores/schedule'

// 轻量 FullCalendar stub：保留 options 引用以便断言 eventDragStart，并用真实 #eventContent 渲染事件条
let capturedOptions: Record<string, unknown> | null = null

vi.mock('@fullcalendar/vue3', () => ({
  default: defineComponent({
    name: 'FullCalendarStub',
    props: {
      options: { type: Object, required: true },
    },
    setup(props, { slots }) {
      capturedOptions = props.options as Record<string, unknown>
      return () => {
        const events = ((props.options as { events?: CalendarEvent[] }).events ?? []) as CalendarEvent[]
        return h(
          'div',
          { 'data-testid': 'fc-stub' },
          events.map((ev) =>
            h(
              'div',
              { key: ev.id, class: 'fc-event' },
              slots.eventContent?.({
                event: {
                  id: ev.id,
                  title: ev.title,
                  startStr: ev.start,
                  startEditable: ev.editable,
                  extendedProps: ev.extendedProps,
                },
              }),
            ),
          ),
        )
      }
    },
  }),
}))

import CalendarView from '@/views/CalendarView.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

function makeTodo(id: number, title: string): TodoOut {
  return {
    id,
    person_id: null,
    title,
    detail: `提示：${title}`,
    source: 'manual',
    source_id: null,
    ai_reason: null,
    due_date: '2026-12-25',
    due_time: '10:00',
    rrule: null,
    lunar: false,
    recur_end_on: null,
    status: 'open',
    done_at: null,
    created_at: '2026-12-25T00:00:00Z',
    remind_policy: 'once',
    remind_offsets: [0],
  }
}

function mockRect(el: HTMLElement, rect: { left: number; top: number; right: number; bottom: number }) {
  el.getBoundingClientRect = () =>
    ({
      ...rect,
      width: rect.right - rect.left,
      height: rect.bottom - rect.top,
      x: rect.left,
      y: rect.top,
      toJSON: () => ({}),
    }) as DOMRect
}

async function mountCalendarView(initialPath = '/calendar?view=month') {
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    media: '(pointer: coarse)',
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }))
  vi.spyOn(api, 'raw').mockResolvedValue({ data: [] })
  vi.spyOn(api, 'get').mockResolvedValue({
    date: '2026-12-25',
    tasks: [],
    pending_count: 0,
    onboarding: { show: false },
    items: [],
    silent_watch_count: 0,
  } as never)

  const pinia = createPinia()
  setActivePinia(pinia)
  const schedule = useScheduleStore()
  schedule.todos = [
    makeTodo(1, '给王姐发白茶样品'),
    makeTodo(2, '回访张总报价'),
  ]

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/calendar', name: 'calendar', component: CalendarView },
      { path: '/persons', name: 'persons', component: { template: '<div />' } },
      { path: '/persons/:id', name: 'person', component: { template: '<div />' } },
      { path: '/todos', name: 'todos', component: { template: '<div />' } },
    ],
  })
  await router.push(initialPath)
  await router.isReady()

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(CalendarView)
  activeApp.use(pinia)
  activeApp.use(router)
  activeApp.mount(host)
  await nextTick()
  await nextTick()
  return host
}

beforeEach(() => {
  vi.useFakeTimers()
  capturedOptions = null
})

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('CalendarView 悬停预览 P1 回归测试', () => {
  it('Safe Triangle 激活期间路过相邻事件条不抢占预览；进入浮层保活；停留于相邻项超时后顺滑切换', async () => {
    const root = await mountCalendarView()
    const pills = Array.from(root.querySelectorAll<HTMLElement>('.cal-pill'))
    expect(pills).toHaveLength(2)

    mockRect(pills[0]!, { left: 40, top: 100, right: 180, bottom: 124 })
    mockRect(pills[1]!, { left: 40, top: 130, right: 180, bottom: 154 })

    // 1. 悬停事件 A，110ms 后弹出预览
    pills[0]!.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    await vi.advanceTimersByTimeAsync(110)
    await nextTick()

    const popover = document.querySelector<HTMLElement>('[data-testid="calendar-preview-popover"]')!
    expect(popover).toBeTruthy()
    expect(popover.textContent).toContain('给王姐发白茶样品')
    mockRect(popover, { left: 190, top: 94, right: 454, bottom: 242 })

    // 2. 离开事件 A 向右下方浮层斜移 -> 启动 Safe Triangle
    pills[0]!.dispatchEvent(new MouseEvent('mouseleave', { clientX: 140, clientY: 120 }))
    // 路过相邻事件 B -> 必须保留事件 A 预览，不被立即覆写
    pills[1]!.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    await nextTick()
    expect(document.querySelector('[data-testid="calendar-preview-popover"]')?.textContent).toContain(
      '给王姐发白茶样品',
    )

    // 3. 离开事件 B 并进入浮层 -> 取消待切换并保活事件 A
    pills[1]!.dispatchEvent(new MouseEvent('mouseleave', { clientX: 170, clientY: 140 }))
    popover.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    await vi.advanceTimersByTimeAsync(500)
    await nextTick()
    expect(document.querySelector('[data-testid="calendar-preview-popover"]')?.textContent).toContain(
      '给王姐发白茶样品',
    )

    // 4. 回到事件 A 再离开并真正停留在事件 B 上 -> graceMs 到期后切换为事件 B
    pills[0]!.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    pills[0]!.dispatchEvent(new MouseEvent('mouseleave', { clientX: 140, clientY: 120 }))
    pills[1]!.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    await vi.advanceTimersByTimeAsync(330)
    await nextTick()
    expect(document.querySelector('[data-testid="calendar-preview-popover"]')?.textContent).toContain(
      '回访张总报价',
    )
  })

  it('FullCalendar 挂载 eventDragStart 关闭浮层，且脱离 DOM 的 triggerEl 不会弹出幽灵浮层', async () => {
    const root = await mountCalendarView()
    const pills = Array.from(root.querySelectorAll<HTMLElement>('.cal-pill'))
    mockRect(pills[0]!, { left: 40, top: 100, right: 180, bottom: 124 })

    // eventDragStart 必须关闭已打开的悬停预览
    pills[0]!.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    await vi.advanceTimersByTimeAsync(110)
    await nextTick()
    expect(document.querySelector('[data-testid="calendar-preview-popover"]')).toBeTruthy()

    const onDragStart = capturedOptions?.eventDragStart as (() => void) | undefined
    expect(typeof onDragStart).toBe('function')
    onDragStart?.()
    await nextTick()
    expect(document.querySelector('[data-testid="calendar-preview-popover"]')).toBeNull()

    // 悬停后在 110ms 延迟触发前移除 triggerEl -> isConnected 守卫阻止弹出幽灵浮层
    pills[1]!.dispatchEvent(new MouseEvent('mouseenter', { bubbles: false }))
    pills[1]!.remove()
    await vi.advanceTimersByTimeAsync(150)
    await nextTick()
    expect(document.querySelector('[data-testid="calendar-preview-popover"]')).toBeNull()
  })

  it('默认进入 /calendar 展示合并后的「今日清单」，并提供 今日清单 / 月历 / 周历 切换', async () => {
    const root = await mountCalendarView('/calendar')
    const switcher = root.querySelector('[data-testid="calendar-view-switcher"]')
    expect(switcher?.textContent).toContain('今日清单')
    expect(switcher?.textContent).toContain('月历')
    expect(switcher?.textContent).toContain('周历')
    expect(root.querySelector('[data-testid="today-checklist-panel"]')).toBeTruthy()
  })
})
