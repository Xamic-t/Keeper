import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/api/client'
import type { TodayView, TodoOut } from '@/api/types'
import { SCENARIO_PACKS } from '@/lib/scenarioPacks'
import { useCalendarStore } from '@/stores/calendar'
import { localTodayString, useScheduleStore } from '@/stores/schedule'
import { useTodayStore } from '@/stores/today'

function makeTodo(overrides: Partial<TodoOut> = {}): TodoOut {
  return {
    id: 1,
    person_id: null,
    title: '联系王姐',
    detail: '发茶样物流单号',
    source: 'manual',
    source_id: null,
    ai_reason: null,
    due_date: localTodayString(),
    due_time: '10:30',
    rrule: null,
    lunar: false,
    recur_end_on: null,
    parent_todo_id: null,
    status: 'open',
    done_at: null,
    created_at: '2026-12-25T08:00:00+08:00',
    remind_policy: 'once',
    remind_offsets: [0],
    ...overrides,
  }
}

function makeTodayView(todos: TodoOut[] = []): TodayView {
  return {
    date: localTodayString(),
    tasks: todos.map((t) => ({
      type: 'todo',
      title: t.title,
      subtitle: t.detail ?? '',
      person_id: t.person_id,
      source_id: t.id,
      due: t.due_date,
      due_time: t.due_time ?? null,
      rrule: t.rrule ?? null,
      lunar: Boolean(t.lunar),
      recur_end_on: t.recur_end_on ?? null,
      parent_todo_id: t.parent_todo_id ?? null,
      priority: 5,
      detail: t.detail,
      remind_policy: t.remind_policy,
      remind_offsets: t.remind_offsets,
    })),
    tasks_more: 0,
    pending_count: 0,
    pending_preview: null,
    recent: [],
    degraded: false,
  }
}

describe('useScheduleStore 3-way sync (Calendar × Today × Todos)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
  })

  it('createTodo syncs to schedule, calendar, and todayStore locally without any GET reload', async () => {
    const todayStore = useTodayStore()
    const schedule = useScheduleStore()
    const calendar = useCalendarStore()
    todayStore.view = makeTodayView([])

    const created = makeTodo({
      id: 101,
      title: '给张哥发新茶试喝装',
      rrule: 'FREQ=WEEKLY;BYDAY=MO,FR',
      due_time: '14:00',
    })
    const getSpy = vi.spyOn(api, 'get')
    const postSpy = vi.spyOn(api, 'post').mockResolvedValue(created)

    await schedule.createTodo({
      title: created.title,
      due_date: created.due_date,
      due_time: '14:00',
      rrule: 'FREQ=WEEKLY;BYDAY=MO,FR',
    })

    expect(postSpy).toHaveBeenCalledWith(
      '/todos',
      expect.objectContaining({ title: created.title, rrule: 'FREQ=WEEKLY;BYDAY=MO,FR', due_time: '14:00' }),
    )
    // ZERO GET reloads!
    expect(getSpy).not.toHaveBeenCalled()
    expect(schedule.openTodos).toHaveLength(1)
    expect(calendar.events.some((ev) => ev.id === 'todo-101' && ev.extendedProps.isRecurring)).toBe(true)
    expect(todayStore.view?.tasks.some((t) => t.source_id === 101 && t.due_time === '14:00')).toBe(true)
  })

  it('completeTodo appends returned next_todo instantaneously across all 3 views without reload', async () => {
    const todayStore = useTodayStore()
    const schedule = useScheduleStore()
    const calendar = useCalendarStore()

    const current = makeTodo({
      id: 10,
      title: '每周一复盘客户',
      rrule: 'FREQ=WEEKLY;BYDAY=MO',
      due_date: localTodayString(),
    })
    const nextTodo = makeTodo({
      id: 11,
      title: '每周一复盘客户',
      rrule: 'FREQ=WEEKLY;BYDAY=MO',
      parent_todo_id: 10,
      due_date: localTodayString(),
    })

    schedule.todos = [current]
    todayStore.view = makeTodayView([current])

    const getSpy = vi.spyOn(api, 'get')
    vi.spyOn(api, 'patch').mockResolvedValue({
      ...current,
      status: 'done',
      done_at: '2026-12-25T10:00:00Z',
      next_todo: nextTodo,
    })

    const res = await schedule.completeTodo(10, true)

    expect(res.next_todo?.id).toBe(11)
    expect(getSpy).not.toHaveBeenCalled()
    expect(schedule.completedTodoIds.has(10)).toBe(true)
    expect(schedule.openTodos.map((t) => t.id)).toEqual([11])
    expect(calendar.events.some((e) => e.id === 'todo-10')).toBe(false)
    expect(calendar.events.some((e) => e.id === 'todo-11')).toBe(true)
    expect(todayStore.view?.tasks.some((t) => t.source_id === 11)).toBe(true)
  })

  it('rescheduleTodo passes scope=all and updates sibling recurring todos locally', async () => {
    const schedule = useScheduleStore()
    const todayStore = useTodayStore()
    const root = makeTodo({ id: 20, title: '每日对账', rrule: 'FREQ=DAILY', due_date: '2026-12-25' })
    const child = makeTodo({
      id: 21,
      title: '每日对账',
      rrule: 'FREQ=DAILY',
      parent_todo_id: 20,
      due_date: '2026-12-26',
    })
    schedule.todos = [root, child]
    todayStore.view = makeTodayView([root])

    const patchSpy = vi.spyOn(api, 'patch').mockResolvedValue({
      ...child,
      title: '每日对账（晚间）',
      due_date: '2026-12-27',
    })

    await schedule.updateTodo(21, {
      title: '每日对账（晚间）',
      due_date: '2026-12-27',
      scope: 'all',
    })

    expect(patchSpy).toHaveBeenCalledWith(
      '/todos/21',
      expect.objectContaining({ scope: 'all', due_date: '2026-12-27' }),
    )
    expect(schedule.findTodo(20)?.title).toBe('每日对账（晚间）')
    expect(schedule.findTodo(21)?.due_date).toBe('2026-12-27')
  })

  it('deleteTodo and event CRUD mutate local state with zero GET reloads', async () => {
    const schedule = useScheduleStore()
    const todayStore = useTodayStore()
    const calendar = useCalendarStore()
    const todo = makeTodo({ id: 33, title: '待删待办' })
    schedule.todos = [todo]
    schedule.range = { from: '2026-12-01', to: '2026-12-31' }
    todayStore.view = makeTodayView([todo])

    const getSpy = vi.spyOn(api, 'get')
    vi.spyOn(api, 'delete').mockResolvedValue(undefined)
    vi.spyOn(api, 'post').mockResolvedValue({
      id: 55,
      type: 'custom',
      title: '茶会拜访',
      occurs_on: '2026-12-28',
      person_id: null,
      rrule: null,
      lunar: null,
    })
    vi.spyOn(api, 'patch').mockResolvedValue({
      id: 55,
      type: 'custom',
      title: '茶会拜访（改期）',
      occurs_on: '2026-12-29',
      person_id: null,
      rrule: null,
      lunar: null,
    })

    await schedule.deleteTodo(33)
    expect(schedule.openTodos).toHaveLength(0)
    expect(todayStore.view?.tasks).toHaveLength(0)

    await schedule.createEvent({ title: '茶会拜访', occurs_on: '2026-12-28', type: 'custom' })
    expect(calendar.events.some((e) => e.id === 'event-55' && e.start === '2026-12-28')).toBe(true)

    await schedule.updateEvent(55, '2026-12-28', { title: '茶会拜访（改期）', occurs_on: '2026-12-29' })
    expect(calendar.events.some((e) => e.id === 'event-55' && e.start === '2026-12-29' && e.title === '茶会拜访（改期）')).toBe(true)

    await schedule.deleteEvent(55)
    expect(calendar.events.some((e) => e.extendedProps.rawId === 55)).toBe(false)
    expect(getSpy).not.toHaveBeenCalled()
  })

  it('applyScenarioPack deduplicates by title and passes rrule to /todo-templates', async () => {
    const schedule = useScheduleStore()
    schedule.templatesLoaded = true
    const pack = SCENARIO_PACKS[2] // advisor pack (3 items, includes weekdays & weekly)
    schedule.templates = [
      {
        id: 1,
        title: pack.items[0].title,
        detail: null,
        position: 0,
        is_active: true,
        rrule: 'FREQ=DAILY',
        created_at: '2026-12-25T00:00:00Z',
      },
    ]

    let nextId = 2
    const postSpy = vi.spyOn(api, 'post').mockImplementation((_path, body) => {
      const b = body as Record<string, unknown>
      return Promise.resolve({
        id: nextId++,
        title: String(b.title),
        detail: (b.detail as string | null) ?? null,
        position: 0,
        is_active: true,
        rrule: String(b.rrule ?? 'FREQ=DAILY'),
        created_at: '2026-12-25T00:00:00Z',
      })
    })

    const res = await schedule.applyScenarioPack(pack)
    expect(res.skipped).toBe(1)
    expect(res.added).toBe(pack.items.length - 1)
    expect(postSpy).toHaveBeenCalledWith(
      '/todo-templates',
      expect.objectContaining({ rrule: 'FREQ=WEEKLY;BYDAY=MO' }),
    )
  })
})
