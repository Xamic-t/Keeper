import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api } from '@/api/client'
import type { TaskItem, TodayView, TodoOut } from '@/api/types'
import { useTodayBadgeStore } from '@/stores/todayBadge'

const TODAY_WINDOW_DAYS = 3

function localTodayIso(): string {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

function addDaysIso(baseIso: string, delta: number): string {
  const [y, m, d] = baseIso.split('-').map(Number)
  const dt = new Date(y, m - 1, d + delta)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`
}

function isWithinTodayWindow(due: string | null, todayIso: string): boolean {
  if (!due) return true
  const maxDay = addDaysIso(todayIso, TODAY_WINDOW_DAYS)
  return due <= maxDay
}

function todoToTaskItem(todo: TodoOut, fallbackSubtitle?: string): TaskItem {
  return {
    type: 'todo',
    title: todo.title,
    subtitle: fallbackSubtitle !== undefined ? fallbackSubtitle : (todo.detail ?? ''),
    person_id: todo.person_id,
    source_id: todo.id,
    due: todo.due_date,
    due_time: todo.due_time ?? null,
    rrule: todo.rrule ?? null,
    lunar: Boolean(todo.lunar),
    recur_end_on: todo.recur_end_on ?? null,
    parent_todo_id: todo.parent_todo_id ?? null,
    priority: todo.due_date === null ? 6 : 5,
    detail: todo.detail,
    remind_policy: todo.remind_policy,
    remind_offsets: [...(todo.remind_offsets ?? [])],
  }
}

/**
 * 「今日」页轻量 SWR 内存缓存：
 * 切回 /today 时 0ms 立即展示上次数据，后台静默拉取最新状态，零白屏闪烁。
 * 与 useScheduleStore 联动实现零 reload 本地同步；登出或 401 时由 auth.reset() 清空。
 */
export const useTodayStore = defineStore('today', () => {
  const view = ref<TodayView | null>(null)
  const loadedAt = ref(0)
  const completedTodoIds = ref<Set<number>>(new Set())
  let inflight: Promise<TodayView> | null = null

  async function fetchToday(): Promise<TodayView> {
    if (inflight) return inflight
    const req = api
      .get<TodayView>('/today')
      .then((data) => {
        view.value = data
        loadedAt.value = Date.now()
        completedTodoIds.value = new Set()
        useTodayBadgeStore().syncFromToday(data, completedTodoIds.value)
        return data
      })
      .finally(() => {
        if (inflight === req) inflight = null
      })
    inflight = req
    return req
  }

  /**
   * 本地增量同步一条待办到今日视图（不触发 GET /today，避免列表跳动）。
   */
  function syncTodoLocal(todo: TodoOut, personNickname?: string | null): void {
    const nextDone = new Set(completedTodoIds.value)
    if (todo.status === 'done') nextDone.add(todo.id)
    else nextDone.delete(todo.id)
    completedTodoIds.value = nextDone

    if (!view.value) return
    const todayIso = view.value.date || localTodayIso()
    const tasks = [...view.value.tasks]
    const idx = tasks.findIndex((t) => t.type === 'todo' && t.source_id === todo.id)

    if (todo.status === 'dropped') {
      if (idx >= 0) {
        tasks.splice(idx, 1)
        view.value = { ...view.value, tasks }
        useTodayBadgeStore().syncFromToday(view.value, completedTodoIds.value)
      }
      return
    }

    const existing = idx >= 0 ? tasks[idx] : null
    let inheritedSubtitle: string | undefined
    if (!existing && personNickname === undefined && todo.parent_todo_id && todo.person_id !== null) {
      const sibling = tasks.find(
        (t) =>
          t.type === 'todo' &&
          t.person_id === todo.person_id &&
          (t.source_id === todo.parent_todo_id || t.parent_todo_id === todo.parent_todo_id) &&
          Boolean(t.subtitle),
      )
      if (sibling) inheritedSubtitle = sibling.subtitle
    }
    const subtitle =
      personNickname !== undefined
        ? (personNickname || todo.detail || '')
        : (existing?.subtitle || inheritedSubtitle || todo.detail || '')

    const inWindow = isWithinTodayWindow(todo.due_date, todayIso)
    if (!inWindow && todo.status === 'open') {
      if (idx >= 0) {
        tasks.splice(idx, 1)
        view.value = { ...view.value, tasks }
        useTodayBadgeStore().syncFromToday(view.value, completedTodoIds.value)
      }
      return
    }

    const mapped = todoToTaskItem(todo, subtitle)
    if (idx >= 0) {
      tasks[idx] = mapped
    } else if (todo.status === 'open') {
      // 新待办插入到第一条待办前面（保持提醒在上、待办在下）
      const firstTodoIdx = tasks.findIndex((t) => t.type === 'todo')
      if (firstTodoIdx >= 0) {
        tasks.splice(firstTodoIdx, 0, mapped)
      } else {
        tasks.push(mapped)
      }
    }
    view.value = { ...view.value, tasks }
    useTodayBadgeStore().syncFromToday(view.value, completedTodoIds.value)
  }

  /** 本地删除一条待办（不触发 GET /today）。 */
  function removeTodoLocal(todoId: number): void {
    if (completedTodoIds.value.has(todoId)) {
      const nextDone = new Set(completedTodoIds.value)
      nextDone.delete(todoId)
      completedTodoIds.value = nextDone
    }
    if (!view.value) return
    const nextTasks = view.value.tasks.filter(
      (t) => !(t.type === 'todo' && t.source_id === todoId),
    )
    if (nextTasks.length === view.value.tasks.length) return
    view.value = { ...view.value, tasks: nextTasks }
    useTodayBadgeStore().syncFromToday(view.value, completedTodoIds.value)
  }

  /** 本地移除一条已处理的日历提醒。 */
  function removeReminderLocal(reminderId: number): void {
    if (!view.value) return
    const nextTasks = view.value.tasks.filter(
      (t) => !(t.type === 'reminder' && t.source_id === reminderId),
    )
    if (nextTasks.length === view.value.tasks.length) return
    view.value = { ...view.value, tasks: nextTasks }
    useTodayBadgeStore().syncFromToday(view.value, completedTodoIds.value)
  }

  function reset() {
    view.value = null
    loadedAt.value = 0
    completedTodoIds.value = new Set()
    inflight = null
  }

  return {
    view,
    loadedAt,
    fetchToday,
    syncTodoLocal,
    removeTodoLocal,
    removeReminderLocal,
    reset,
  }
})
