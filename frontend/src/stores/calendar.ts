/**
 * 日历视图派生层（委托底层数据到 useScheduleStore，实现 Calendar × Today × Todos 零 reload 同步）。
 *
 * 三条约定（ARCHITECTURE / docs/18）：
 *  1. 合并后的 id 必须带前缀 `todo-` / `event-`，防止两张表自增 id 撞车。
 *  2. 所有写操作只改本地状态，绝不重新 load()。
 *  3. 颜色不落库，前端按 type / 到期情况派生。
 */

import { defineStore, storeToRefs } from 'pinia'
import { computed } from 'vue'

import type { TodoOut, TodoPatchScope } from '@/api/types'
import { formatRruleZh } from '@/lib/recurrence'
import {
  localTodayString,
  useScheduleStore,
  type DateRange,
  type EventCreatePayload,
  type EventUpdatePayload,
} from '@/stores/schedule'

export type { DateRange }

/** 一条条目是待办还是日历事件。拖拽分流靠它。 */
export type ItemKind = 'todo' | 'event'

/** 色档。具体颜色交给 CSS 变量，这里只给档位名，不写死色值。 */
export type Tone = 'danger' | 'warn' | 'accent' | 'deep' | 'success' | 'muted'

/** 合并后喂给 FullCalendar / 周视图 / 日程视图的单条形状。 */
export interface CalendarEvent {
  id: string
  title: string
  start: string
  allDay: boolean
  backgroundColor: string
  borderColor: string
  /** 只有一个判断：能改的才能拖。派生条目（节日、节气、关系表生日）拖了没意义。 */
  editable: boolean
  extendedProps: {
    kind: ItemKind
    /** 真身 id：todo 的 id 或 event 的 id */
    rawId: number
    personId: number | null
    tone: Tone
    /** 悬停提示用：农历 / 逾期 / 重复规则这类补充说明 */
    hint: string
    /** 这条能不能删。派生条目（节日、节气、关系表生日）没有真身，删不了。 */
    canDelete: boolean
    /** 可选时间 HH:MM（仅待办） */
    dueTime: string | null
    /** 重复规则（若有） */
    rrule: string | null
    /** 是否农历重复 */
    lunar: boolean
    /** 重复截止日 */
    recurEndOn: string | null
    /** 是否属于重复序列（待办有 rrule 或 parent_todo_id） */
    isRecurring: boolean
    /** 原始事件类型（仅 event） */
    eventType?: string
  }
}

const eventTone: Record<string, Tone> = {
  birthday: 'deep',
  festival: 'success',
  solar_term: 'muted',
  payment_due: 'warn',
  custom: 'accent',
}

const eventLabel: Record<string, string> = {
  birthday: '生日',
  festival: '节日',
  solar_term: '节气',
  payment_due: '结款',
  custom: '自定义',
}

export const useCalendarStore = defineStore('calendar', () => {
  const schedule = useScheduleStore()
  const { items, todos, range, loading, error, undatedCount, overdueCount } = storeToRefs(schedule)

  async function load(next: DateRange): Promise<void> {
    await schedule.loadRange(next)
  }

  async function patchTodoDue(
    todoId: number,
    day: string | null,
    scope?: TodoPatchScope,
  ): Promise<void> {
    await schedule.rescheduleTodo(todoId, day, scope)
  }

  async function patchEventDate(
    eventId: number,
    oldDay: string,
    newDay: string,
    scope?: 'all',
  ): Promise<void> {
    await schedule.patchEventDate(eventId, oldDay, newDay, scope)
  }

  async function createEvent(payload: EventCreatePayload): Promise<void> {
    await schedule.createEvent(payload)
  }

  async function updateEvent(
    eventId: number,
    oldDay: string | null,
    payload: EventUpdatePayload,
  ): Promise<void> {
    await schedule.updateEvent(eventId, oldDay, payload)
  }

  async function deleteEvent(eventId: number): Promise<void> {
    await schedule.deleteEvent(eventId)
  }

  function todoTone(todo: TodoOut): Tone {
    if (!todo.due_date) return 'muted'
    const today = localTodayString()
    if (todo.due_date < today) return 'danger'
    if (todo.due_date === today) return 'warn'
    return 'accent'
  }

  const events = computed<CalendarEvent[]>(() => {
    const today = localTodayString()

    const fromEvents: CalendarEvent[] = items.value.map((item, index) => {
      const tone = eventTone[item.type] ?? 'accent'
      const label = eventLabel[item.type] ?? item.type
      const computedEveryYear = item.type === 'birthday' && item.lunar
      const writable = item.event_id !== null && !computedEveryYear
      const hintParts = [label]
      if (item.lunar) hintParts.push('农历')
      if (item.rrule) hintParts.push(formatRruleZh(item.rrule, { lunar: item.lunar }))

      return {
        id: writable ? `event-${item.event_id}-${item.day}` : `derived-${item.type}-${item.day}-${index}`,
        title: item.title,
        start: item.day,
        allDay: true,
        backgroundColor: 'transparent',
        borderColor: 'transparent',
        editable: writable,
        extendedProps: {
          kind: 'event',
          rawId: item.event_id ?? 0,
          personId: item.person_id,
          tone,
          hint: hintParts.join(' · '),
          canDelete: writable,
          dueTime: null,
          rrule: item.rrule ?? null,
          lunar: item.lunar,
          recurEndOn: null,
          isRecurring: Boolean(item.rrule),
          eventType: item.type,
        },
      }
    })

    // 兼容旧测试预期：唯一 event_id 时保持 event-${id} 命名（如果同一 event_id 在区间内仅出现 1 次）
    const eventIdCounts = new Map<number, number>()
    for (const item of items.value) {
      if (item.event_id !== null) {
        eventIdCounts.set(item.event_id, (eventIdCounts.get(item.event_id) ?? 0) + 1)
      }
    }
    const normalizedEvents = fromEvents.map((ev) => {
      if (ev.extendedProps.canDelete && eventIdCounts.get(ev.extendedProps.rawId) === 1) {
        return { ...ev, id: `event-${ev.extendedProps.rawId}` }
      }
      return ev
    })

    const fromTodos: CalendarEvent[] = schedule.openTodos
      .filter((todo) => todo.due_date !== null)
      .map((todo) => {
        const tone = todoTone(todo)
        const due = todo.due_date as string
        const baseHint = due < today ? '已逾期' : due === today ? '今天到期' : '待办'
        const hintParts = [baseHint]
        if (todo.due_time) hintParts.push(todo.due_time)
        if (todo.rrule) {
          hintParts.push(formatRruleZh(todo.rrule, { lunar: todo.lunar, recur_end_on: todo.recur_end_on }))
        }
        return {
          id: `todo-${todo.id}`,
          title: todo.title,
          start: due,
          allDay: true,
          backgroundColor: 'transparent',
          borderColor: 'transparent',
          editable: true,
          extendedProps: {
            kind: 'todo',
            rawId: todo.id,
            personId: todo.person_id,
            tone,
            hint: hintParts.join(' · '),
            canDelete: true,
            dueTime: todo.due_time ?? null,
            rrule: todo.rrule ?? null,
            lunar: Boolean(todo.lunar),
            recurEndOn: todo.recur_end_on ?? null,
            isRecurring: Boolean(todo.rrule || todo.parent_todo_id),
          },
        }
      })

    return [...normalizedEvents, ...fromTodos]
  })

  return {
    items,
    todos,
    range,
    loading,
    error,
    events,
    undatedCount,
    overdueCount,
    load,
    patchTodoDue,
    patchEventDate,
    createEvent,
    updateEvent,
    deleteEvent,
  }
})
