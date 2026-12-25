<script setup lang="ts">
/**
 * 日历页（Keeper v1.1.2）：
 * - 三视图切换：月（FullCalendar dayGridMonth，保留 .fc-daygrid / .fc-event 与拖拽红线）/ 周（自定义 7 日视图）/ 日程（按日时间轴）
 * - 任意日期格「+」打开统一 ScheduleEditSheet（预填该日）
 * - 重复待办拖拽改期弹出「仅修改这一次 / 修改所有重复项」scope 确认框
 * - 侧边日程栏支持直接勾选完成（立即呈现 next_todo）、编辑、删除，全走 useScheduleStore() 零 reload 三端同步
 */
import type {
  CalendarOptions,
  DatesSetArg,
  EventClickArg,
  EventDropArg,
  EventInput,
} from '@fullcalendar/core'
import zhCn from '@fullcalendar/core/locales/zh-cn'
import dayGridPlugin from '@fullcalendar/daygrid'
import interactionPlugin, { type DateClickArg } from '@fullcalendar/interaction'
import FullCalendar from '@fullcalendar/vue3'
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { PersonListItem, TodoOut, TodoPatchScope } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import ScheduleEditSheet, { type EditingEventTarget } from '@/components/ScheduleEditSheet.vue'
import { useSafeTriangle, type PopoverSide } from '@/composables/useSafeTriangle'
import { formatRruleZh } from '@/lib/recurrence'
import { useCalendarStore, type CalendarEvent, type Tone } from '@/stores/calendar'
import { useScheduleStore } from '@/stores/schedule'
import {
  KBadge,
  KButton,
  KCheck,
  KEmpty,
  KIcon,
  KSegmented,
  KSheet,
  KSpinner,
  SectionHeader,
  useConfirm,
  useToast,
} from '@/ui'

type CalendarMode = 'month' | 'week' | 'agenda'

const VIEW_OPTIONS = [
  { label: '月', value: 'month' },
  { label: '周', value: 'week' },
  { label: '日程', value: 'agenda' },
]

const WEEKDAY_NAMES = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']

const route = useRoute()
const router = useRouter()
const store = useCalendarStore()
const schedule = useScheduleStore()
const toast = useToast()
const confirm = useConfirm()
const calendarRef = ref<InstanceType<typeof FullCalendar> | null>(null)
const persons = ref<PersonListItem[]>([])

const coarsePointer =
  typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia('(pointer: coarse)').matches
    : false

const LUNAR_DAYS = [
  '',
  '初一',
  '初二',
  '初三',
  '初四',
  '初五',
  '初六',
  '初七',
  '初八',
  '初九',
  '初十',
  '十一',
  '十二',
  '十三',
  '十四',
  '十五',
  '十六',
  '十七',
  '十八',
  '十九',
  '二十',
  '廿一',
  '廿二',
  '廿三',
  '廿四',
  '廿五',
  '廿六',
  '廿七',
  '廿八',
  '廿九',
  '三十',
]

const lunarFmt = (() => {
  try {
    return new Intl.DateTimeFormat('zh-CN-u-ca-chinese', { month: 'short', day: 'numeric' })
  } catch {
    return null
  }
})()

const lunarCache = new Map<string, string>()

function dayOf(value: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`
}

function parseIsoDate(iso: string): Date {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, (m || 1) - 1, d || 1)
}

function addDays(iso: string, delta: number): string {
  const d = parseIsoDate(iso)
  d.setDate(d.getDate() + delta)
  return dayOf(d)
}

/** 用浏览器原生农历历法生成月历小字（初一显示月份如「腊月」，其余显示「初二」…「三十」）。 */
function lunarLabelFor(date: Date): string {
  if (!lunarFmt) return ''
  const key = dayOf(date)
  const hit = lunarCache.get(key)
  if (hit !== undefined) return hit
  try {
    const parts = lunarFmt.formatToParts(date)
    const monthPart = parts.find((p) => p.type === 'month')?.value ?? ''
    const dayRaw = Number(parts.find((p) => p.type === 'day')?.value ?? '0')
    const label = dayRaw === 1 ? monthPart : (LUNAR_DAYS[dayRaw] ?? '')
    lunarCache.set(key, label)
    return label
  } catch {
    return ''
  }
}

function parseQueryDate(raw: unknown): string | null {
  const text = Array.isArray(raw) ? raw[0] : raw
  if (typeof text === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(text)) return text
  return null
}

const todayIso = dayOf(new Date())
const initialQueryDate = parseQueryDate(route.query.date)
const selectedDate = ref(initialQueryDate ?? todayIso)
const viewMode = ref<CalendarMode>('month')

// 周视图锚点（当周周一）
function startOfWeekMonday(iso: string): string {
  const d = parseIsoDate(iso)
  const day = d.getDay() // 0=Sun..6=Sat
  const diff = day === 0 ? -6 : 1 - day
  d.setDate(d.getDate() + diff)
  return dayOf(d)
}

const weekStartIso = ref(startOfWeekMonday(selectedDate.value))
const agendaStartIso = ref(todayIso)
const agendaSpanDays = 30

async function loadPersons() {
  try {
    const payload = await api.raw<{ data: PersonListItem[] }>('/persons?size=100')
    persons.value = payload.data
  } catch {
    // 联系人下拉加载失败不阻塞日历
  }
}

function isSealEvent(tone: Tone, day: string): boolean {
  return tone === 'danger' || tone === 'deep' || tone === 'warn' || day === todayIso
}

function pillClass(kind: string, tone: Tone, day: string): string {
  const seal = isSealEvent(tone, day)
  if (kind === 'todo') {
    return seal ? 'cal-pill cal-pill-todo-seal' : 'cal-pill cal-pill-todo'
  }
  return seal ? 'cal-pill cal-pill-solid cal-pill-seal' : 'cal-pill cal-pill-solid cal-pill-ink'
}

function sortEventsForDay(list: CalendarEvent[]): CalendarEvent[] {
  return [...list].sort((a, b) => {
    const ta = a.extendedProps.dueTime ?? ''
    const tb = b.extendedProps.dueTime ?? ''
    if (ta && tb) return ta.localeCompare(tb)
    if (ta && !tb) return 1
    if (!ta && tb) return -1
    if (a.extendedProps.kind !== b.extendedProps.kind) {
      return a.extendedProps.kind === 'event' ? -1 : 1
    }
    return a.title.localeCompare(b.title)
  })
}

// ── 范围加载 ─────────────────────────────────────────────
function ensureRangeLoaded(from: string, to: string) {
  if (store.range.from && store.range.to && from >= store.range.from && to <= store.range.to) {
    return
  }
  void store.load({ from, to })
}

function handleDatesSet(arg: DatesSetArg) {
  const from = dayOf(arg.view.activeStart)
  const end = arg.view.activeEnd
  const to = dayOf(new Date(end.getFullYear(), end.getMonth(), end.getDate() - 1))
  if (from === store.range.from && to === store.range.to) return
  void store.load({ from, to })
}

function handleDateClick(arg: DateClickArg) {
  selectedDate.value = arg.dateStr
}

watch(viewMode, (mode) => {
  closePreview()
  if (mode === 'week') {
    weekStartIso.value = startOfWeekMonday(selectedDate.value)
    ensureRangeLoaded(weekStartIso.value, addDays(weekStartIso.value, 6))
  } else if (mode === 'agenda') {
    ensureRangeLoaded(agendaStartIso.value, addDays(agendaStartIso.value, agendaSpanDays))
  }
})

// ── Safe Triangle 桌面日历悬停预览 Popover ─────────────────
const previewEvent = ref<CalendarEvent | null>(null)
const previewPopoverRef = ref<HTMLElement | null>(null)
const previewTriggerRef = ref<HTMLElement | null>(null)
const previewPos = ref({ left: 0, top: 0 })
const previewSide = ref<PopoverSide>('right')
let previewOpenTimer: ReturnType<typeof setTimeout> | null = null
let pendingPreview: { ev: CalendarEvent; triggerEl: HTMLElement } | null = null

function clearPreviewTimer() {
  if (previewOpenTimer !== null) {
    clearTimeout(previewOpenTimer)
    previewOpenTimer = null
  }
}

function showPreviewNow(ev: CalendarEvent, triggerEl: HTMLElement) {
  if (!triggerEl.isConnected) return
  previewTriggerRef.value = triggerEl
  positionPreviewForElement(triggerEl)
  previewEvent.value = ev
}

function closePreview() {
  pendingPreview = null
  clearPreviewTimer()
  safeTriangle.stopTracking()
  previewEvent.value = null
  previewTriggerRef.value = null
}

function handleSafeTriangleClose() {
  const next = pendingPreview
  pendingPreview = null
  if (next && next.triggerEl.isConnected) {
    clearPreviewTimer()
    safeTriangle.stopTracking()
    showPreviewNow(next.ev, next.triggerEl)
    return
  }
  closePreview()
}

const safeTriangle = useSafeTriangle({
  targetRef: previewPopoverRef,
  triggerRef: previewTriggerRef,
  side: previewSide,
  padding: 10,
  graceMs: 320,
  onClose: handleSafeTriangleClose,
})

function positionPreviewForElement(el: HTMLElement) {
  const rect = el.getBoundingClientRect()
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1200
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800
  const popW = 264
  const popH = 148
  const gap = 10

  let left = rect.right + gap
  let side: PopoverSide = 'right'
  if (left + popW > vw - 12) {
    left = rect.left - popW - gap
    side = 'left'
  }
  if (left < 12) {
    left = Math.max(12, Math.min(rect.left, vw - popW - 12))
    side = rect.bottom + gap + popH <= vh - 12 ? 'bottom' : 'top'
  }

  let top = side === 'bottom' ? rect.bottom + gap : side === 'top' ? rect.top - popH - gap : rect.top - 6
  top = Math.max(12, Math.min(top, vh - popH - 12))

  previewPos.value = { left, top }
  previewSide.value = side
}

function openPreview(ev: CalendarEvent, triggerEl: HTMLElement) {
  if (coarsePointer) return
  if (!triggerEl.isConnected) return

  if (previewEvent.value && previewEvent.value.id === ev.id) {
    pendingPreview = null
    clearPreviewTimer()
    safeTriangle.stopTracking()
    previewTriggerRef.value = triggerEl
    return
  }

  // 鼠标正沿 Safe Triangle 斜向移动至当前预览浮层时，暂缓路过的相邻事件切换
  if (previewEvent.value && safeTriangle.isInSafeZone.value) {
    pendingPreview = { ev, triggerEl }
    return
  }

  pendingPreview = null
  clearPreviewTimer()
  safeTriangle.stopTracking()
  if (previewEvent.value) {
    showPreviewNow(ev, triggerEl)
  } else {
    previewOpenTimer = setTimeout(() => {
      previewOpenTimer = null
      showPreviewNow(ev, triggerEl)
    }, 110)
  }
}

function handleFullCalendarPillEnter(
  eventArg: {
    id: string
    title: string
    startStr: string
    startEditable: boolean
    extendedProps: Record<string, unknown>
  },
  mouseEvent: MouseEvent,
) {
  if (coarsePointer) return
  const triggerEl = mouseEvent.currentTarget as HTMLElement | null
  if (!triggerEl) return
  const props = eventArg.extendedProps as CalendarEvent['extendedProps']
  openPreview(
    {
      id: eventArg.id,
      title: eventArg.title,
      start: eventArg.startStr,
      allDay: true,
      backgroundColor: 'transparent',
      borderColor: 'transparent',
      editable: eventArg.startEditable,
      extendedProps: props,
    },
    triggerEl,
  )
}

function handlePreviewTriggerLeave(mouseEvent: MouseEvent) {
  const leavingEl = mouseEvent.currentTarget as HTMLElement | null
  if (pendingPreview && leavingEl && pendingPreview.triggerEl === leavingEl) {
    pendingPreview = null
  }
  if (!previewEvent.value) {
    clearPreviewTimer()
    return
  }
  if (leavingEl && previewTriggerRef.value && leavingEl !== previewTriggerRef.value) {
    return
  }
  clearPreviewTimer()
  safeTriangle.handleTriggerLeave(mouseEvent)
}

function handlePreviewPopoverEnter() {
  pendingPreview = null
  safeTriangle.handleTargetEnter()
}

function onPreviewKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape' && previewEvent.value) {
    closePreview()
  }
}

// ── 周视图导航与计算 ─────────────────────────────────────
const weekDays = computed(() =>
  Array.from({ length: 7 }, (_, i) => {
    const iso = addDays(weekStartIso.value, i)
    const date = parseIsoDate(iso)
    const dayEvents = sortEventsForDay(store.events.filter((ev) => ev.start === iso))
    return {
      iso,
      date,
      dayNum: date.getDate(),
      monthNum: date.getMonth() + 1,
      weekday: WEEKDAY_NAMES[date.getDay()],
      lunar: lunarLabelFor(date),
      isToday: iso === todayIso,
      isSelected: iso === selectedDate.value,
      events: dayEvents,
    }
  }),
)

const weekTitle = computed(() => {
  const start = parseIsoDate(weekStartIso.value)
  const end = parseIsoDate(addDays(weekStartIso.value, 6))
  const s = `${start.getFullYear()} 年 ${start.getMonth() + 1} 月 ${start.getDate()} 日`
  const e =
    start.getMonth() === end.getMonth()
      ? `${end.getDate()} 日`
      : `${end.getMonth() + 1} 月 ${end.getDate()} 日`
  return `${s} – ${e}`
})

function shiftWeek(deltaWeeks: number) {
  weekStartIso.value = addDays(weekStartIso.value, deltaWeeks * 7)
  ensureRangeLoaded(weekStartIso.value, addDays(weekStartIso.value, 6))
}

function jumpWeekToday() {
  selectedDate.value = todayIso
  weekStartIso.value = startOfWeekMonday(todayIso)
  ensureRangeLoaded(weekStartIso.value, addDays(weekStartIso.value, 6))
}

// ── 日程视图（Agenda）计算 ────────────────────────────────
const agendaEndIso = computed(() => addDays(agendaStartIso.value, agendaSpanDays))

const agendaRangeTitle = computed(() => {
  const s = parseIsoDate(agendaStartIso.value)
  const e = parseIsoDate(agendaEndIso.value)
  return `${s.getMonth() + 1} 月 ${s.getDate()} 日 – ${e.getMonth() + 1} 月 ${e.getDate()} 日`
})

const agendaGroups = computed(() => {
  const map = new Map<string, CalendarEvent[]>()
  for (const ev of store.events) {
    if (ev.start < agendaStartIso.value || ev.start > agendaEndIso.value) continue
    const bucket = map.get(ev.start)
    if (bucket) bucket.push(ev)
    else map.set(ev.start, [ev])
  }
  return Array.from(map.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([iso, list]) => {
      const date = parseIsoDate(iso)
      return {
        iso,
        label: `${date.getMonth() + 1} 月 ${date.getDate()} 日`,
        weekday: WEEKDAY_NAMES[date.getDay()],
        lunar: lunarLabelFor(date),
        isToday: iso === todayIso,
        events: sortEventsForDay(list),
      }
    })
})

function shiftAgenda(deltaDays: number) {
  agendaStartIso.value = addDays(agendaStartIso.value, deltaDays)
  ensureRangeLoaded(agendaStartIso.value, addDays(agendaStartIso.value, agendaSpanDays))
}

function jumpAgendaToday() {
  agendaStartIso.value = todayIso
  ensureRangeLoaded(agendaStartIso.value, addDays(agendaStartIso.value, agendaSpanDays))
}

// ── 统一编辑抽屉（ScheduleEditSheet） ─────────────────────
const sheetOpen = ref(false)
const sheetInitialKind = ref<'todo' | 'event'>('event')
const sheetInitialDate = ref<string | null>(todayIso)
const sheetEditingTodo = ref<TodoOut | null>(null)
const sheetEditingEvent = ref<EditingEventTarget | null>(null)
const sheetTestId = ref('calendar-create-modal')

function openCreate(kind: 'todo' | 'event' = 'event', date?: string) {
  sheetEditingTodo.value = null
  sheetEditingEvent.value = null
  sheetInitialKind.value = kind
  sheetInitialDate.value = date ?? (selectedDate.value || todayIso)
  sheetTestId.value = 'calendar-create-modal'
  if (!persons.value.length) void loadPersons()
  sheetOpen.value = true
}

function openCreateForDate(dayStr: string) {
  selectedDate.value = dayStr
  openCreate('todo', dayStr)
}

function openEditCalendarEvent(ev: CalendarEvent) {
  if (ev.extendedProps.kind === 'todo') {
    const full = schedule.findTodo(ev.extendedProps.rawId)
    if (full) {
      sheetEditingTodo.value = full
    } else {
      sheetEditingTodo.value = {
        id: ev.extendedProps.rawId,
        person_id: ev.extendedProps.personId,
        title: ev.title,
        detail: null,
        source: 'manual',
        source_id: null,
        ai_reason: null,
        due_date: ev.start,
        due_time: ev.extendedProps.dueTime,
        rrule: ev.extendedProps.rrule,
        lunar: ev.extendedProps.lunar,
        recur_end_on: ev.extendedProps.recurEndOn,
        status: 'open',
        done_at: null,
        created_at: '',
        remind_policy: 'once',
        remind_offsets: [0],
      }
    }
    sheetEditingEvent.value = null
    sheetTestId.value = 'schedule-edit-sheet'
    sheetOpen.value = true
    return
  }

  if (ev.extendedProps.canDelete) {
    sheetEditingTodo.value = null
    sheetEditingEvent.value = {
      id: ev.extendedProps.rawId,
      title: ev.title,
      occurs_on: ev.start,
      type: ev.extendedProps.eventType ?? 'custom',
      person_id: ev.extendedProps.personId,
      rrule: ev.extendedProps.rrule,
      lunar: ev.extendedProps.lunar,
    }
    sheetTestId.value = 'calendar-event-modal'
    sheetOpen.value = true
    return
  }

  if (ev.extendedProps.personId) {
    void router.push(`/persons/${ev.extendedProps.personId}`)
    return
  }
  toast.info(`${ev.title} · ${ev.extendedProps.hint}`)
}

function handleEventClick(arg: EventClickArg) {
  closePreview()
  const props = arg.event.extendedProps as CalendarEvent['extendedProps']
  const startDay = arg.event.start ? dayOf(arg.event.start) : selectedDate.value
  selectedDate.value = startDay
  openEditCalendarEvent({
    id: arg.event.id,
    title: arg.event.title,
    start: startDay,
    allDay: true,
    backgroundColor: 'transparent',
    borderColor: 'transparent',
    editable: arg.event.startEditable,
    extendedProps: props,
  })
}

// ── 侧栏 / 周视图 / 日程视图快捷勾选完成 & 删除 ───────────
const busyKeys = ref<Set<string>>(new Set())

async function completeTodoDirect(todoId: number) {
  const key = `todo-${todoId}`
  if (busyKeys.value.has(key)) return
  const nextBusy = new Set(busyKeys.value)
  nextBusy.add(key)
  busyKeys.value = nextBusy
  try {
    const updated = await schedule.completeTodo(todoId, true)
    if (updated.next_todo?.due_date) {
      toast.success(`已完成 · 已生成下次（${updated.next_todo.due_date}）`)
    } else {
      toast.success('已完成')
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    const cleaned = new Set(busyKeys.value)
    cleaned.delete(key)
    busyKeys.value = cleaned
  }
}

async function deleteCalendarItemDirect(ev: CalendarEvent) {
  if (!ev.extendedProps.canDelete) return
  const isTodo = ev.extendedProps.kind === 'todo'
  const ok = await confirm({
    title: isTodo ? '删掉这条待办？' : '删除事件',
    content: `删掉「${ev.title}」？`,
    confirmText: isTodo ? '确定删除' : '确认',
    cancelText: '取消',
    danger: true,
  })
  if (!ok) return
  try {
    if (isTodo) {
      await schedule.deleteTodo(ev.extendedProps.rawId)
    } else {
      await schedule.deleteEvent(ev.extendedProps.rawId)
    }
    toast.success('已删除')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没删掉')
  }
}

// ── 拖拽改期（重复待办弹 scope 确认框，重复日程弹整系列确认框） ─
interface PendingRecurringDrop {
  info: EventDropArg
  kind: 'todo' | 'event'
  rawId: number
  title: string
  oldDay: string
  newDay: string
}

const pendingRecurringDrop = ref<PendingRecurringDrop | null>(null)
const dropScopeBusy = ref(false)

async function handleEventDrop(info: EventDropArg) {
  const props = info.event.extendedProps as CalendarEvent['extendedProps']
  const start = info.event.start
  const oldStart = info.oldEvent.start
  if (!start || !oldStart) {
    info.revert()
    return
  }

  const oldDay = dayOf(oldStart)
  const nextDay = dayOf(start)
  if (props.kind === 'todo') {
    const full = schedule.findTodo(props.rawId)
    const isRecurring = props.isRecurring || Boolean(full?.rrule || full?.parent_todo_id)
    if (isRecurring) {
      pendingRecurringDrop.value = {
        info,
        kind: 'todo',
        rawId: props.rawId,
        title: info.event.title,
        oldDay,
        newDay: nextDay,
      }
      return
    }
  } else if (props.isRecurring) {
    pendingRecurringDrop.value = {
      info,
      kind: 'event',
      rawId: props.rawId,
      title: info.event.title,
      oldDay,
      newDay: nextDay,
    }
    return
  }

  try {
    if (props.kind === 'todo') {
      await store.patchTodoDue(props.rawId, nextDay)
    } else {
      await store.patchEventDate(props.rawId, oldDay, nextDay)
    }
    toast.success(`已改到 ${nextDay}`)
  } catch (err) {
    info.revert()
    toast.error(err instanceof Error ? err.message : '改期失败，已还原')
  }
}

async function confirmRecurringDrop(scope: TodoPatchScope) {
  const pending = pendingRecurringDrop.value
  if (!pending || dropScopeBusy.value) return
  dropScopeBusy.value = true
  try {
    if (pending.kind === 'event') {
      await store.patchEventDate(pending.rawId, pending.oldDay, pending.newDay, 'all')
      pendingRecurringDrop.value = null
      toast.success(`已将重复日程系列改到 ${pending.newDay}`)
      return
    }
    await store.patchTodoDue(pending.rawId, pending.newDay, scope)
    pendingRecurringDrop.value = null
    toast.success(
      scope === 'all' ? `已将重复系列改到 ${pending.newDay}` : `已将本次改到 ${pending.newDay}`,
    )
  } catch (err) {
    pending.info.revert()
    pendingRecurringDrop.value = null
    toast.error(err instanceof Error ? err.message : '改期失败，已还原')
  } finally {
    dropScopeBusy.value = false
  }
}

function cancelRecurringDrop() {
  const pending = pendingRecurringDrop.value
  if (!pending) return
  pending.info.revert()
  pendingRecurringDrop.value = null
}

// ── FullCalendar 配置（月视图红线 DOM 不改） ──────────────
const calendarOptions = reactive<CalendarOptions>({
  plugins: [dayGridPlugin, interactionPlugin],
  initialView: 'dayGridMonth',
  initialDate: initialQueryDate ?? undefined,
  locale: zhCn,
  height: 'auto',
  headerToolbar: { left: 'prev,next today', center: 'title', right: '' },
  editable: !coarsePointer,
  dayMaxEvents: 3,
  moreLinkText: (count) => `还有 ${count} 条`,
  fixedWeekCount: false,
  events: [],
  datesSet: handleDatesSet,
  dateClick: handleDateClick,
  eventDragStart: closePreview,
  eventDrop: handleEventDrop,
  eventClick: handleEventClick,
})

watch(
  () => store.events,
  (next) => {
    calendarOptions.events = next as unknown as EventInput[]
  },
  { immediate: true },
)

const selectedAgenda = computed(() =>
  sortEventsForDay(store.events.filter((ev) => ev.start === selectedDate.value)),
)

const selectedDateLabel = computed(() => {
  const parts = selectedDate.value.split('-')
  const base = parts.length === 3 ? `${Number(parts[1])} 月 ${Number(parts[2])} 日` : selectedDate.value
  return selectedDate.value === todayIso ? `${base} · 今天` : base
})

const errorText = computed(() => store.error ?? '')

watch(
  () => route.query.date,
  (raw) => {
    const next = parseQueryDate(raw)
    if (!next) return
    selectedDate.value = next
    weekStartIso.value = startOfWeekMonday(next)
    calendarRef.value?.getApi().gotoDate(next)
  },
)

onMounted(() => {
  void loadPersons()
  window.addEventListener('keydown', onPreviewKeydown)
  window.addEventListener('scroll', closePreview, true)
})

onUnmounted(() => {
  clearPreviewTimer()
  window.removeEventListener('keydown', onPreviewKeydown)
  window.removeEventListener('scroll', closePreview, true)
})
</script>

<template>
  <div class="mx-auto max-w-[1040px]">
    <PageHeader
      title="日历"
      subtitle="生日、结款、待办截止、节日节气。农历自动换算。"
    >
      <template #action>
        <div class="flex items-center gap-2">
          <KSegmented
            :model-value="viewMode"
            :options="VIEW_OPTIONS"
            data-testid="calendar-view-switcher"
            @update:model-value="(v) => { viewMode = v as CalendarMode }"
          />
          <KButton variant="line" size="sm" @click="openCreate('event')">新建</KButton>
        </div>
      </template>
    </PageHeader>

    <div class="mb-3 flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
      <span v-if="store.loading" class="inline-flex items-center gap-1.5">
        <KSpinner size="sm" />
        <span>加载中…</span>
      </span>
      <KBadge v-if="store.overdueCount" tone="seal">{{ store.overdueCount }} 条逾期</KBadge>
      <KBadge v-if="store.undatedCount" tone="mute">{{ store.undatedCount }} 条待办未设日期</KBadge>
      <KBadge v-if="coarsePointer && viewMode === 'month'" tone="mute">点圆点或日期查看日程</KBadge>
    </div>

    <div
      v-if="errorText"
      role="alert"
      class="mb-4 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13px] text-seal"
    >
      {{ errorText }}
    </div>

    <!-- 1. 月视图（保留 FullCalendar v6 DOM 结构） -->
    <div
      v-if="viewMode === 'month'"
      class="space-y-6 @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_300px] @[900px]/app:items-start @[900px]/app:gap-10 @[900px]/app:space-y-0"
    >
      <div class="min-w-0">
        <FullCalendar ref="calendarRef" :options="calendarOptions">
          <template #dayCellContent="arg">
            <div class="group flex w-full items-start justify-between gap-1 leading-tight">
              <button
                type="button"
                class="k-tactile hidden h-5 w-5 items-center justify-center rounded-[5px] text-ink-3 transition-opacity hover:bg-bg-2 hover:text-ink focus:opacity-100 group-hover:opacity-100 sm:inline-flex sm:opacity-35"
                :aria-label="`在 ${dayOf(arg.date)} 新建`"
                data-testid="calendar-cell-add"
                @click.stop="openCreateForDate(dayOf(arg.date))"
              >
                <KIcon name="plus" :size="12" :stroke-width="2.1" />
              </button>
              <div class="flex flex-col items-end">
                <span class="fc-daygrid-day-number !p-0">{{ arg.dayNumberText.replace(/日$/, '') }}</span>
                <span
                  v-if="lunarLabelFor(arg.date)"
                  class="mt-0.5 text-[10px] font-normal text-ink-3"
                  data-testid="calendar-lunar-day"
                >
                  {{ lunarLabelFor(arg.date) }}
                </span>
              </div>
            </div>
          </template>
          <template #eventContent="arg">
            <span
              v-if="coarsePointer"
              class="cal-dot"
              :style="{
                background: isSealEvent(
                  arg.event.extendedProps.tone as Tone,
                  arg.event.startStr,
                )
                  ? 'var(--color-seal)'
                  : 'var(--color-ink-3)',
              }"
              :title="arg.event.title"
            />
            <div
              v-else
              :class="[
                'k-tactile',
                pillClass(
                  arg.event.extendedProps.kind,
                  arg.event.extendedProps.tone as Tone,
                  arg.event.startStr,
                ),
              ]"
              :title="`${arg.event.title} · ${arg.event.extendedProps.hint}`"
              @mouseenter="handleFullCalendarPillEnter(arg.event, $event)"
              @mouseleave="handlePreviewTriggerLeave($event)"
            >
              <span
                v-if="arg.event.extendedProps.dueTime"
                class="num mr-1 opacity-75"
              >{{ arg.event.extendedProps.dueTime }}</span>{{ arg.event.title }}
            </div>
          </template>
        </FullCalendar>
      </div>

      <!-- 当天日程侧栏：直接勾选完成 / 编辑 / 删除 -->
      <aside class="min-w-0" data-testid="calendar-side-panel">
        <SectionHeader :title="selectedDateLabel" :count="selectedAgenda.length || ''">
          <template #action>
            <KButton
              variant="text"
              size="sm"
              data-testid="calendar-side-add"
              @click="openCreateForDate(selectedDate)"
            >
              <KIcon name="plus" :size="13" />
              <span>添加</span>
            </KButton>
          </template>
        </SectionHeader>

        <div v-if="selectedAgenda.length" class="divide-y divide-line border-t border-b border-line">
          <div
            v-for="ev in selectedAgenda"
            :key="ev.id"
            class="flex items-start gap-2.5 py-3"
            data-testid="calendar-side-item"
          >
            <KCheck
              v-if="ev.extendedProps.kind === 'todo'"
              :model-value="false"
              :disabled="busyKeys.has(ev.id)"
              :aria-label="`完成：${ev.title}`"
              :data-testid="`calendar-side-check-${ev.extendedProps.rawId}`"
              @update:model-value="completeTodoDirect(ev.extendedProps.rawId)"
            />
            <span
              v-else
              class="mt-1.5 h-3.5 w-1 shrink-0 rounded-full"
              :class="isSealEvent(ev.extendedProps.tone, ev.start) ? 'bg-seal' : 'bg-line-2'"
            />

            <button
              type="button"
              class="min-w-0 flex-1 text-left"
              @click="openEditCalendarEvent(ev)"
            >
              <div class="truncate text-[14.5px] font-medium text-ink">
                {{ ev.title }}
              </div>
              <div class="num mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[12px] text-ink-3">
                <span>{{ ev.extendedProps.hint }}</span>
              </div>
            </button>

            <div class="flex shrink-0 items-center gap-0.5">
              <KBadge v-if="ev.start === todayIso" tone="seal">今天</KBadge>
              <button
                v-if="ev.extendedProps.canDelete"
                type="button"
                class="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-ink-3 hover:bg-bg-2 hover:text-ink"
                :aria-label="`编辑：${ev.title}`"
                @click="openEditCalendarEvent(ev)"
              >
                <KIcon name="edit" :size="14" />
              </button>
              <button
                v-if="ev.extendedProps.canDelete"
                type="button"
                class="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-ink-3 hover:bg-seal-soft hover:text-seal"
                :aria-label="`删除：${ev.title}`"
                @click="deleteCalendarItemDirect(ev)"
              >
                <KIcon name="trash" :size="14" />
              </button>
            </div>
          </div>
        </div>
        <KEmpty v-else title="这天没有安排" />
        <p class="mt-3 hidden text-[12px] text-ink-3 @[900px]/app:block">
          桌面可直接把待办或自定义事件拖到另一天改期；点格子左上角「+」快速新增。
        </p>
      </aside>
    </div>

    <!-- 2. 周视图（轻量自定义 7 日视图） -->
    <section v-else-if="viewMode === 'week'" class="space-y-4" data-testid="calendar-week-view">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-1.5">
          <KButton variant="line" size="sm" @click="shiftWeek(-1)">上一周</KButton>
          <KButton variant="line" size="sm" @click="jumpWeekToday">今天</KButton>
          <KButton variant="line" size="sm" @click="shiftWeek(1)">下一周</KButton>
        </div>
        <h2 class="num font-serif text-[18px] font-bold text-ink">{{ weekTitle }}</h2>
      </div>

      <div
        class="grid grid-cols-1 divide-y divide-line border border-line bg-surface @[760px]/app:grid-cols-7 @[760px]/app:divide-x @[760px]/app:divide-y-0"
      >
        <div
          v-for="day in weekDays"
          :key="day.iso"
          class="flex min-h-[120px] flex-col @[760px]/app:min-h-[320px]"
          :class="day.isToday ? 'bg-seal-soft/35' : ''"
        >
          <div
            class="flex items-center justify-between border-b border-line px-2.5 py-2"
            :class="day.isSelected ? 'bg-bg-2/70' : ''"
          >
            <button
              type="button"
              class="flex items-baseline gap-1.5 text-left"
              @click="selectedDate = day.iso"
            >
              <span
                class="text-[12px] font-medium"
                :class="day.isToday ? 'text-seal' : 'text-ink-3'"
              >
                {{ day.weekday }}
              </span>
              <span
                class="num text-[15px] font-semibold"
                :class="day.isToday ? 'text-seal' : 'text-ink'"
              >
                {{ day.monthNum }}/{{ day.dayNum }}
              </span>
              <span v-if="day.lunar" class="text-[10.5px] text-ink-3">{{ day.lunar }}</span>
            </button>
            <button
              type="button"
              class="inline-flex h-6 w-6 items-center justify-center rounded-[5px] text-ink-3 hover:bg-bg-2 hover:text-ink"
              :aria-label="`在 ${day.iso} 新建`"
              data-testid="week-cell-add"
              @click="openCreateForDate(day.iso)"
            >
              <KIcon name="plus" :size="13" />
            </button>
          </div>

          <div class="flex-1 divide-y divide-line/60 p-1.5">
            <div
              v-for="ev in day.events"
              :key="ev.id"
              class="flex items-start gap-1.5 py-1.5"
            >
              <KCheck
                v-if="ev.extendedProps.kind === 'todo'"
                :model-value="false"
                :disabled="busyKeys.has(ev.id)"
                :aria-label="`完成：${ev.title}`"
                @update:model-value="completeTodoDirect(ev.extendedProps.rawId)"
              />
              <span
                v-else
                class="mt-1.5 h-2.5 w-1 shrink-0 rounded-full"
                :class="isSealEvent(ev.extendedProps.tone, ev.start) ? 'bg-seal' : 'bg-line-2'"
              />
              <button
                type="button"
                class="k-tactile min-w-0 flex-1 text-left"
                @mouseenter="openPreview(ev, $event.currentTarget as HTMLElement)"
                @mouseleave="handlePreviewTriggerLeave($event)"
                @click="closePreview(); openEditCalendarEvent(ev)"
              >
                <div class="truncate text-[13px] font-medium text-ink">{{ ev.title }}</div>
                <div class="num truncate text-[11px] text-ink-3">
                  <span v-if="ev.extendedProps.dueTime" class="mr-1">{{ ev.extendedProps.dueTime }}</span>
                  <span v-if="ev.extendedProps.rrule">{{
                    formatRruleZh(ev.extendedProps.rrule, {
                      lunar: ev.extendedProps.lunar,
                      recur_end_on: ev.extendedProps.recurEndOn,
                    })
                  }}</span>
                  <span v-else>{{ ev.extendedProps.hint }}</span>
                </div>
              </button>
            </div>
            <div
              v-if="!day.events.length"
              class="py-3 text-center text-[11.5px] text-ink-3/70"
            >
              —
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- 3. 日程视图（按日时间轴 Agenda） -->
    <section v-else class="space-y-4" data-testid="calendar-agenda-view">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-1.5">
          <KButton variant="line" size="sm" @click="shiftAgenda(-30)">前 30 天</KButton>
          <KButton variant="line" size="sm" @click="jumpAgendaToday">今天起</KButton>
          <KButton variant="line" size="sm" @click="shiftAgenda(30)">后 30 天</KButton>
        </div>
        <h2 class="num font-serif text-[18px] font-bold text-ink">{{ agendaRangeTitle }}</h2>
      </div>

      <div v-if="agendaGroups.length" class="space-y-5">
        <div
          v-for="group in agendaGroups"
          :key="group.iso"
          class="border-t border-line pt-3"
        >
          <div class="mb-2 flex items-center justify-between gap-2">
            <div class="flex items-baseline gap-2">
              <span
                class="num font-serif text-[16px] font-bold"
                :class="group.isToday ? 'text-seal' : 'text-ink'"
              >
                {{ group.label }}
              </span>
              <span class="text-[12.5px] text-ink-3">{{ group.weekday }}</span>
              <span v-if="group.lunar" class="text-[12px] text-ink-3">{{ group.lunar }}</span>
              <KBadge v-if="group.isToday" tone="seal">今天</KBadge>
            </div>
            <KButton
              variant="text"
              size="sm"
              @click="openCreateForDate(group.iso)"
            >
              <KIcon name="plus" :size="13" />
              <span>添加</span>
            </KButton>
          </div>

          <div class="divide-y divide-line border-t border-b border-line bg-surface">
            <div
              v-for="ev in group.events"
              :key="ev.id"
              class="flex items-center gap-3 px-3.5 py-3"
            >
              <KCheck
                v-if="ev.extendedProps.kind === 'todo'"
                :model-value="false"
                :disabled="busyKeys.has(ev.id)"
                :aria-label="`完成：${ev.title}`"
                @update:model-value="completeTodoDirect(ev.extendedProps.rawId)"
              />
              <span
                v-else
                class="h-4 w-1 shrink-0 rounded-full"
                :class="isSealEvent(ev.extendedProps.tone, ev.start) ? 'bg-seal' : 'bg-line-2'"
              />
              <span
                v-if="ev.extendedProps.dueTime"
                class="num w-12 shrink-0 text-[13px] font-medium text-ink-2"
              >
                {{ ev.extendedProps.dueTime }}
              </span>
              <button
                type="button"
                class="k-tactile min-w-0 flex-1 text-left"
                @click="openEditCalendarEvent(ev)"
              >
                <div class="truncate text-[14.5px] font-medium text-ink">{{ ev.title }}</div>
                <div class="num mt-0.5 text-[12px] text-ink-3">{{ ev.extendedProps.hint }}</div>
              </button>
              <div v-if="ev.extendedProps.canDelete" class="flex shrink-0 items-center gap-1">
                <KButton variant="text" size="sm" @click="openEditCalendarEvent(ev)">编辑</KButton>
                <KButton
                  variant="text"
                  size="sm"
                  class="!text-seal"
                  @click="deleteCalendarItemDirect(ev)"
                >
                  删除
                </KButton>
              </div>
            </div>
          </div>
        </div>
      </div>
      <div v-else class="border-t border-b border-line py-10">
        <KEmpty title="这段时间没有安排" description="点右上角「新建」或切换时间范围看看。" />
      </div>
    </section>

    <!-- 统一新建 / 编辑抽屉 -->
    <ScheduleEditSheet
      v-model:open="sheetOpen"
      :initial-kind="sheetInitialKind"
      :initial-date="sheetInitialDate"
      :editing-todo="sheetEditingTodo"
      :editing-event="sheetEditingEvent"
      :persons="persons"
      :sheet-test-id="sheetTestId"
      center
    />

    <!-- 重复待办 / 重复日程拖拽改期确认框 -->
    <KSheet
      :open="Boolean(pendingRecurringDrop)"
      :title="pendingRecurringDrop?.kind === 'event' ? '修改重复日程日期' : '修改重复待办日期'"
      :description="
        pendingRecurringDrop
          ? pendingRecurringDrop.kind === 'event'
            ? `「${pendingRecurringDrop.title}」是一条重复日程，改期将调整整个重复系列到 ${pendingRecurringDrop.newDay}（暂不支持仅改单次）：`
            : `「${pendingRecurringDrop.title}」是一条重复待办，要改到 ${pendingRecurringDrop.newDay}：`
          : ''
      "
      center
      data-testid="recurring-drop-modal"
      @update:open="(v) => { if (!v) cancelRecurringDrop() }"
    >
      <div class="space-y-2.5">
        <KButton
          v-if="pendingRecurringDrop?.kind === 'todo'"
          variant="line"
          class="w-full !justify-between"
          :loading="dropScopeBusy"
          :disabled="dropScopeBusy"
          data-testid="recurring-drop-single"
          @click="confirmRecurringDrop('single')"
        >
          <span>仅修改这一次</span>
          <span class="text-[12px] text-ink-3">后续重复节奏不变</span>
        </KButton>
        <KButton
          variant="line"
          class="w-full !justify-between"
          :loading="dropScopeBusy"
          :disabled="dropScopeBusy"
          data-testid="recurring-drop-all"
          @click="confirmRecurringDrop('all')"
        >
          <span>{{ pendingRecurringDrop?.kind === 'event' ? '修改整个重复系列' : '修改所有重复项' }}</span>
          <span class="text-[12px] text-ink-3">
            {{ pendingRecurringDrop?.kind === 'event' ? '系列起算日期将更新为新日期' : '后续重复将按新日期顺延' }}
          </span>
        </KButton>
      </div>
      <template #footer>
        <KButton variant="text" class="flex-1" :disabled="dropScopeBusy" @click="cancelRecurringDrop">
          取消
        </KButton>
      </template>
    </KSheet>

    <!-- 桌面悬停事件预览浮层（Safe Triangle 斜向防误关保护） -->
    <Teleport to="body">
      <div
        v-if="previewEvent && !coarsePointer"
        ref="previewPopoverRef"
        role="tooltip"
        data-testid="calendar-preview-popover"
        :style="{ left: `${previewPos.left}px`, top: `${previewPos.top}px` }"
        class="k-popover-spring fixed z-[55] w-[264px] rounded-[var(--radius-md)] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-3.5 text-[var(--text-primary)] shadow-[var(--shadow-popover)]"
        @mouseenter="handlePreviewPopoverEnter"
        @mouseleave="safeTriangle.handleTargetLeave"
      >
        <div class="flex items-start justify-between gap-2">
          <div class="min-w-0 flex-1">
            <div class="truncate text-[14px] font-semibold leading-snug text-[var(--text-primary)]">
              {{ previewEvent.title }}
            </div>
            <div class="num mt-1 flex flex-wrap items-center gap-1.5 text-[12px] text-[var(--text-tertiary)]">
              <span>{{ previewEvent.start }}</span>
              <span v-if="previewEvent.extendedProps.dueTime">{{ previewEvent.extendedProps.dueTime }}</span>
              <KBadge v-if="previewEvent.start === todayIso" tone="seal">今天</KBadge>
            </div>
          </div>
        </div>

        <p
          v-if="previewEvent.extendedProps.hint"
          class="mt-2 line-clamp-2 text-[12.5px] leading-relaxed text-[var(--text-secondary)]"
        >
          {{ previewEvent.extendedProps.hint }}
        </p>

        <div
          v-if="previewEvent.extendedProps.rrule"
          class="mt-1.5 text-[11.5px] text-[var(--text-tertiary)]"
        >
          重复：{{
            formatRruleZh(previewEvent.extendedProps.rrule, {
              lunar: previewEvent.extendedProps.lunar,
              recur_end_on: previewEvent.extendedProps.recurEndOn,
            })
          }}
        </div>

        <div class="mt-3 flex items-center justify-end gap-1.5 border-t border-[var(--border-subtle)] pt-2.5">
          <KButton
            v-if="previewEvent.extendedProps.kind === 'todo'"
            variant="text"
            size="sm"
            :disabled="busyKeys.has(previewEvent.id)"
            @click="
              () => {
                const rawId = previewEvent?.extendedProps.rawId
                closePreview()
                if (rawId) void completeTodoDirect(rawId)
              }
            "
          >
            完成
          </KButton>
          <KButton
            variant="line"
            size="sm"
            @click="
              () => {
                const target = previewEvent
                closePreview()
                if (target) openEditCalendarEvent(target)
              }
            "
          >
            {{ previewEvent.extendedProps.canDelete || previewEvent.extendedProps.kind === 'todo' ? '编辑' : '查看' }}
          </KButton>
        </div>
      </div>
    </Teleport>
  </div>
</template>
