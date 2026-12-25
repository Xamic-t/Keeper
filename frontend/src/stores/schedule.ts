/**
 * Keeper v1.1.2 统一日程 / 待办 / 模板共享 Store（三端双向实时同步唯一事实源）。
 *
 * 覆盖页面：CalendarView × TodayView × TodosView × SettingsView（场景包）。
 * 核心铁律：所有写操作（新建 / 勾选完成含 next_todo / 改期 / 编辑 / 删除）成功后
 * 一律只做本地响应式增量更新并同步 useTodayStore，**绝不调用 await load()** 防止列表跳动。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { api } from '@/api/client'
import type {
  CalendarItem,
  RemindPolicy,
  TodoOut,
  TodoPatchScope,
  TodoTemplateOut,
} from '@/api/types'
import type { ScenarioPack } from '@/lib/scenarioPacks'
import { useTodayStore } from '@/stores/today'

export interface DateRange {
  from: string
  to: string
}

export interface TodoCreatePayload {
  title: string
  detail?: string | null
  due_date?: string | null
  due_time?: string | null
  person_id?: number | null
  source?: 'template' | 'ai' | 'reminder' | 'manual'
  ai_reason?: string | null
  remind_policy?: RemindPolicy
  remind_offsets?: number[]
  rrule?: string | null
  lunar?: boolean
  recur_end_on?: string | null
}

export interface TodoUpdatePayload {
  title?: string
  detail?: string | null
  due_date?: string | null
  due_time?: string | null
  person_id?: number | null
  status?: 'open' | 'done' | 'dropped'
  ai_reason?: string | null
  remind_policy?: RemindPolicy
  remind_offsets?: number[]
  rrule?: string | null
  lunar?: boolean
  recur_end_on?: string | null
  scope?: TodoPatchScope
}

export interface EventCreatePayload {
  title: string
  occurs_on: string
  type: 'birthday' | 'festival' | 'payment_due' | 'custom' | string
  person_id?: number | null
  rrule?: string | null
  lunar?: { month: number; day: number; is_leap?: boolean } | null
}

export interface EventUpdatePayload {
  title?: string
  occurs_on?: string
  type?: 'birthday' | 'festival' | 'payment_due' | 'custom' | string
  person_id?: number | null
  rrule?: string | null
  lunar?: { month: number; day: number; is_leap?: boolean } | null
  is_done?: boolean
  scope?: 'all'
}

export interface EventSavedOut {
  id: number
  type: string
  title: string
  occurs_on: string
  person_id: number | null
  rrule?: string | null
  lunar?: { month: number; day: number; is_leap?: boolean } | null
  is_done?: boolean
}

export interface TemplateCreatePayload {
  title: string
  detail?: string | null
  rrule?: string
  person_id?: number | null
  position?: number
}

export interface TemplateUpdatePayload {
  title?: string
  detail?: string | null
  rrule?: string
  person_id?: number | null
  position?: number
  is_active?: boolean
}

export function localTodayString(): string {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

function diffIsoDays(fromIso: string, toIso: string): number {
  const [fy, fm, fd] = fromIso.split('-').map(Number)
  const [ty, tm, td] = toIso.split('-').map(Number)
  return Math.round((Date.UTC(ty, tm - 1, td) - Date.UTC(fy, fm - 1, fd)) / 86400000)
}

function shiftIsoDays(iso: string, delta: number): string {
  const [y, m, d] = iso.split('-').map(Number)
  const dt = new Date(Date.UTC(y, m - 1, d + delta))
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${dt.getUTCFullYear()}-${pad(dt.getUTCMonth() + 1)}-${pad(dt.getUTCDate())}`
}

export const useScheduleStore = defineStore('schedule', () => {
  const items = ref<CalendarItem[]>([])
  const todos = ref<TodoOut[]>([])
  const templates = ref<TodoTemplateOut[]>([])
  const range = ref<DateRange>({ from: '', to: '' })

  const loading = ref(false)
  const todosLoading = ref(false)
  const todosLoaded = ref(false)
  const templatesLoading = ref(false)
  const templatesLoaded = ref(false)
  const error = ref<string | null>(null)

  /** 会话内已勾选完成的待办 id（供 TodayView 与 TodosView 同步展示已完成折叠区）。 */
  const completedTodoIds = ref<Set<number>>(new Set())
  /** 会话内已处理的日历提醒 id。 */
  const completedReminderIds = ref<Set<number>>(new Set())

  let rangeRequestSeq = 0
  let todosRequestSeq = 0

  const openTodos = computed(() => todos.value.filter((t) => t.status === 'open'))
  const doneTodos = computed(() => todos.value.filter((t) => t.status === 'done'))

  const undatedCount = computed(
    () => openTodos.value.filter((todo) => !todo.due_date).length,
  )

  const overdueCount = computed(() => {
    const today = localTodayString()
    return openTodos.value.filter((todo) => todo.due_date !== null && todo.due_date < today).length
  })

  function findTodo(todoId: number | null | undefined): TodoOut | null {
    if (!todoId) return null
    return todos.value.find((t) => t.id === todoId) ?? null
  }

  function upsertTodoInMemory(todo: TodoOut): void {
    const idx = todos.value.findIndex((t) => t.id === todo.id)
    if (idx >= 0) {
      const next = [...todos.value]
      next[idx] = todo
      todos.value = next
    } else {
      todos.value = [todo, ...todos.value]
    }
    const nextDone = new Set(completedTodoIds.value)
    if (todo.status === 'done') nextDone.add(todo.id)
    else nextDone.delete(todo.id)
    completedTodoIds.value = nextDone
  }

  function removeTodoFromMemory(todoId: number): void {
    todos.value = todos.value.filter((t) => t.id !== todoId)
    if (completedTodoIds.value.has(todoId)) {
      const nextDone = new Set(completedTodoIds.value)
      nextDone.delete(todoId)
      completedTodoIds.value = nextDone
    }
  }

  /** 拉取日历区间（事件 + 未完成待办），带请求序号防快速翻月乱序。 */
  async function loadRange(next: DateRange): Promise<void> {
    const seq = ++rangeRequestSeq
    loading.value = true
    error.value = null
    try {
      const [nextItems, nextTodos] = await Promise.all([
        api.get<CalendarItem[]>('/events', { from: next.from, to: next.to }),
        api.get<TodoOut[]>('/todos', { status: 'open' }),
      ])
      if (seq !== rangeRequestSeq) return
      items.value = nextItems
      // 保留会话内刚刚完成的待办（状态为 done），同时以服务端最新 open 列表为准
      const openIds = new Set(nextTodos.map((t) => t.id))
      const sessionDone = todos.value.filter(
        (t) => t.status === 'done' && !openIds.has(t.id),
      )
      todos.value = [...nextTodos, ...sessionDone]
      todosLoaded.value = true
      range.value = next
    } catch (err) {
      if (seq !== rangeRequestSeq) return
      error.value = err instanceof Error ? err.message : '加载失败'
    } finally {
      if (seq === rangeRequestSeq) loading.value = false
    }
  }

  /** 拉取未完成待办（供 TodayView / TodosView 初始化时使用）。 */
  async function loadTodos(opts?: { force?: boolean }): Promise<TodoOut[]> {
    if (todosLoaded.value && !opts?.force && !todosLoading.value) {
      return openTodos.value
    }
    const seq = ++todosRequestSeq
    todosLoading.value = true
    try {
      const nextTodos = await api.get<TodoOut[]>('/todos', { status: 'open' })
      if (seq !== todosRequestSeq) return openTodos.value
      const openIds = new Set(nextTodos.map((t) => t.id))
      const sessionDone = todos.value.filter(
        (t) => t.status === 'done' && !openIds.has(t.id),
      )
      todos.value = [...nextTodos, ...sessionDone]
      todosLoaded.value = true
      return nextTodos
    } finally {
      if (seq === todosRequestSeq) todosLoading.value = false
    }
  }

  /** 新建待办 → 本地同步 scheduleStore + todayStore（零 reload）。 */
  async function createTodo(
    payload: TodoCreatePayload,
    opts?: { personNickname?: string | null },
  ): Promise<TodoOut> {
    const created = await api.post<TodoOut>('/todos', payload)
    upsertTodoInMemory(created)
    useTodayStore().syncTodoLocal(created, opts?.personNickname)
    return created
  }

  /** 编辑待办（支持 scope="single"|"all" 与重复规则）→ 本地同步全部三端。 */
  async function updateTodo(
    todoId: number,
    payload: TodoUpdatePayload,
    opts?: { personNickname?: string | null },
  ): Promise<TodoOut> {
    const previous = findTodo(todoId)
    const oldDue = previous?.due_date ?? null
    const oldRrule = previous?.rrule ?? null

    const updated = await api.patch<TodoOut>(`/todos/${todoId}`, payload)
    upsertTodoInMemory(updated)

    // 如果本次是 scope='all'，把同系列未完成兄弟待办的共享字段、日期偏移与提醒策略都在本地对齐
    if (payload.scope === 'all') {
      const rootId = updated.parent_todo_id ?? updated.id
      const dueDelta =
        payload.due_date !== undefined && oldDue && updated.due_date && updated.due_date !== oldDue
          ? diffIsoDays(oldDue, updated.due_date)
          : 0
      const rruleChanged = payload.rrule !== undefined || updated.rrule !== oldRrule
      const remindChanged =
        payload.remind_policy !== undefined || payload.remind_offsets !== undefined

      todos.value = todos.value.map((item) => {
        if (item.id === updated.id || item.status !== 'open') return item
        const itemRoot = item.parent_todo_id ?? item.id
        if (itemRoot !== rootId) return item
        const synced: TodoOut = {
          ...item,
          title: payload.title !== undefined ? updated.title : item.title,
          detail: payload.detail !== undefined ? updated.detail : item.detail,
          due_date: dueDelta !== 0 && item.due_date ? shiftIsoDays(item.due_date, dueDelta) : item.due_date,
          due_time: payload.due_time !== undefined ? updated.due_time : item.due_time,
          rrule: rruleChanged ? updated.rrule : item.rrule,
          lunar: payload.lunar !== undefined || rruleChanged ? updated.lunar : item.lunar,
          recur_end_on:
            payload.recur_end_on !== undefined || rruleChanged
              ? updated.recur_end_on
              : item.recur_end_on,
          person_id: payload.person_id !== undefined ? updated.person_id : item.person_id,
          remind_policy: remindChanged ? updated.remind_policy : item.remind_policy,
          remind_offsets: remindChanged
            ? [...(updated.remind_offsets ?? [])]
            : item.remind_offsets,
        }
        useTodayStore().syncTodoLocal(synced, opts?.personNickname)
        return synced
      })
    }

    const todayStore = useTodayStore()
    todayStore.syncTodoLocal(updated, opts?.personNickname)

    // 后端完成重复待办返回 next_todo 时，立刻插入本地与今日视图
    if (updated.next_todo) {
      upsertTodoInMemory(updated.next_todo)
      todayStore.syncTodoLocal(updated.next_todo, opts?.personNickname)
    }

    return updated
  }

  /** 勾选完成 / 取消完成待办（自动追加后端返回的 next_todo）。 */
  async function completeTodo(
    todoId: number,
    done = true,
    opts?: { personNickname?: string | null },
  ): Promise<TodoOut> {
    return updateTodo(todoId, { status: done ? 'done' : 'open' }, opts)
  }

  /** 改期待办（支持拖拽后选择 scope='single' | 'all'）。 */
  async function rescheduleTodo(
    todoId: number,
    dueDate: string | null,
    scope?: TodoPatchScope,
  ): Promise<TodoOut> {
    const body: TodoUpdatePayload = { due_date: dueDate }
    if (scope) body.scope = scope
    return updateTodo(todoId, body)
  }

  /** 删除待办 → 本地移除 scheduleStore + todayStore（零 reload）。 */
  async function deleteTodo(todoId: number): Promise<void> {
    await api.delete(`/todos/${todoId}`)
    removeTodoFromMemory(todoId)
    useTodayStore().removeTodoLocal(todoId)
  }

  /** 处理日历提醒（不 reload）。 */
  async function completeReminder(reminderId: number): Promise<void> {
    await api.post(`/reminders/${reminderId}/done`)
    const next = new Set(completedReminderIds.value)
    next.add(reminderId)
    completedReminderIds.value = next
    useTodayStore().removeReminderLocal(reminderId)
  }

  /** 新建日历事件 → 本地立即写入 items（不调 await load()）。 */
  async function createEvent(payload: EventCreatePayload): Promise<EventSavedOut> {
    const saved = await api.post<EventSavedOut>('/events', payload)
    const item: CalendarItem = {
      day: saved.occurs_on ?? payload.occurs_on,
      title: saved.title ?? payload.title,
      type: saved.type ?? payload.type,
      person_id: saved.person_id ?? payload.person_id ?? null,
      event_id: saved.id,
      lunar: Boolean(saved.lunar ?? payload.lunar),
      rrule: saved.rrule ?? payload.rrule ?? null,
    }
    const inRange =
      !range.value.from ||
      !range.value.to ||
      (item.day >= range.value.from && item.day <= range.value.to)
    if (inRange) {
      items.value = [...items.value, item]
    }
    return saved
  }

  /** 编辑 / 拖拽改期日历事件 → 本地增量替换；若重复日程的 rrule/occurs_on 变化则仅刷新当前区间 /events（绝不重载 todos）。 */
  async function updateEvent(
    eventId: number,
    oldDay: string | null,
    payload: EventUpdatePayload,
  ): Promise<EventSavedOut> {
    const existingForEvent = items.value.filter((item) => item.event_id === eventId)
    const wasRecurring =
      existingForEvent.length > 1 || existingForEvent.some((item) => Boolean(item.rrule))

    const saved = await api.patch<EventSavedOut>(`/events/${eventId}`, payload)
    const isNowRecurring = Boolean(saved.rrule)

    if (
      (wasRecurring || isNowRecurring) &&
      (payload.rrule !== undefined || payload.occurs_on !== undefined)
    ) {
      if (range.value.from && range.value.to) {
        items.value = await api.get<CalendarItem[]>('/events', {
          from: range.value.from,
          to: range.value.to,
        })
        return saved
      }
      if (!isNowRecurring) {
        const nextSingle: CalendarItem = {
          day: saved.occurs_on,
          title: saved.title,
          type: saved.type,
          person_id: saved.person_id,
          event_id: saved.id,
          lunar: Boolean(saved.lunar),
          rrule: null,
        }
        items.value = [...items.value.filter((item) => item.event_id !== eventId), nextSingle]
        return saved
      }
    }

    items.value = items.value.map((item) => {
      if (item.event_id !== eventId) return item
      const isMovedInstance = oldDay === null || item.day === oldDay
      return {
        ...item,
        day: isMovedInstance && payload.occurs_on ? (saved.occurs_on ?? payload.occurs_on) : item.day,
        title: payload.title !== undefined ? (saved.title ?? payload.title) : item.title,
        type: payload.type !== undefined ? (saved.type ?? payload.type) : item.type,
        person_id:
          payload.person_id !== undefined ? (saved.person_id ?? payload.person_id) : item.person_id,
        rrule: payload.rrule !== undefined ? (saved.rrule ?? payload.rrule ?? null) : item.rrule,
        lunar: payload.lunar !== undefined ? Boolean(saved.lunar ?? payload.lunar) : item.lunar,
      }
    })
    return saved
  }

  /** 拖拽改期快捷方法。 */
  async function patchEventDate(
    eventId: number,
    oldDay: string,
    newDay: string,
    scope?: 'all',
  ): Promise<void> {
    const body: EventUpdatePayload = { occurs_on: newDay }
    if (scope) body.scope = scope
    await updateEvent(eventId, oldDay, body)
  }

  /** 删除日历事件 → 本地过滤（不调 await load()）。 */
  async function deleteEvent(eventId: number): Promise<void> {
    await api.delete(`/events/${eventId}`)
    items.value = items.value.filter((item) => item.event_id !== eventId)
  }

  // ── 常驻固定待办模板 & 行业场景包 ─────────────────────────
  async function loadTemplates(opts?: { force?: boolean }): Promise<TodoTemplateOut[]> {
    if (templatesLoaded.value && !opts?.force && !templatesLoading.value) {
      return templates.value
    }
    templatesLoading.value = true
    try {
      templates.value = await api.get<TodoTemplateOut[]>('/todo-templates')
      templatesLoaded.value = true
      return templates.value
    } finally {
      templatesLoading.value = false
    }
  }

  async function createTemplate(payload: TemplateCreatePayload): Promise<TodoTemplateOut> {
    const body: Record<string, unknown> = {
      title: payload.title,
      detail: payload.detail ?? null,
    }
    if (payload.rrule) body.rrule = payload.rrule
    if (payload.person_id !== undefined) body.person_id = payload.person_id
    if (payload.position !== undefined) body.position = payload.position

    const created = await api.post<TodoTemplateOut>('/todo-templates', body)
    templates.value = [created, ...templates.value]
    templatesLoaded.value = true
    return created
  }

  async function updateTemplate(
    templateId: number,
    payload: TemplateUpdatePayload,
  ): Promise<TodoTemplateOut> {
    const updated = await api.patch<TodoTemplateOut>(`/todo-templates/${templateId}`, payload)
    templates.value = templates.value.map((t) => (t.id === templateId ? updated : t))
    return updated
  }

  async function deactivateTemplate(templateId: number): Promise<void> {
    await api.delete(`/todo-templates/${templateId}`)
    templates.value = templates.value.map((t) =>
      t.id === templateId ? { ...t, is_active: false } : t,
    )
  }

  /** 一键套用行业场景包（按标题去重，支持 rrule）。 */
  async function applyScenarioPack(pack: ScenarioPack): Promise<{ added: number; skipped: number }> {
    if (!templatesLoaded.value) {
      try {
        await loadTemplates()
      } catch {
        // 模板首次加载失败也允许继续创建
      }
    }
    const existing = new Set(templates.value.map((t) => t.title.trim()))
    let added = 0
    let skipped = 0
    for (const item of pack.items) {
      if (existing.has(item.title)) {
        skipped += 1
        continue
      }
      const created = await createTemplate({
        title: item.title,
        detail: item.detail,
        rrule: item.rrule ?? 'FREQ=DAILY',
      })
      existing.add(created.title.trim())
      added += 1
    }
    return { added, skipped }
  }

  function reset(): void {
    items.value = []
    todos.value = []
    templates.value = []
    range.value = { from: '', to: '' }
    loading.value = false
    todosLoading.value = false
    todosLoaded.value = false
    templatesLoading.value = false
    templatesLoaded.value = false
    error.value = null
    completedTodoIds.value = new Set()
    completedReminderIds.value = new Set()
    rangeRequestSeq += 1
    todosRequestSeq += 1
  }

  return {
    items,
    todos,
    openTodos,
    doneTodos,
    templates,
    range,
    loading,
    todosLoading,
    todosLoaded,
    templatesLoading,
    templatesLoaded,
    error,
    completedTodoIds,
    completedReminderIds,
    undatedCount,
    overdueCount,
    findTodo,
    loadRange,
    loadTodos,
    createTodo,
    updateTodo,
    completeTodo,
    rescheduleTodo,
    deleteTodo,
    completeReminder,
    createEvent,
    updateEvent,
    patchEventDate,
    deleteEvent,
    loadTemplates,
    createTemplate,
    updateTemplate,
    deactivateTemplate,
    applyScenarioPack,
    reset,
  }
})
