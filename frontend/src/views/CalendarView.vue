<script setup lang="ts">
/**
 * 日历页：保留 FullCalendar v6 DOM 结构与拖拽改期（ARCHITECTURE §7.6.1 / §23.8 红线），
 * 仅通过 --fc-* 变量和 eventContent 插槽换皮，并附带所选日期日程栏。
 */
import type { CalendarOptions, DatesSetArg, EventClickArg, EventDropArg, EventInput } from '@fullcalendar/core'
import zhCn from '@fullcalendar/core/locales/zh-cn'
import dayGridPlugin from '@fullcalendar/daygrid'
import interactionPlugin, { type DateClickArg } from '@fullcalendar/interaction'
import FullCalendar from '@fullcalendar/vue3'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { PersonListItem } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import { useCalendarStore, type CalendarEvent, type Tone } from '@/stores/calendar'
import {
  KBadge,
  KButton,
  KEmpty,
  KInput,
  KSelect,
  KSheet,
  KSpinner,
  SectionHeader,
  useConfirm,
  useToast,
} from '@/ui'

const route = useRoute()
const router = useRouter()
const store = useCalendarStore()
const toast = useToast()
const confirm = useConfirm()
const calendarRef = ref<InstanceType<typeof FullCalendar> | null>(null)
const persons = ref<PersonListItem[]>([])

const coarsePointer = window.matchMedia('(pointer: coarse)').matches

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

function dayOf(value: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`
}

function parseQueryDate(raw: unknown): string | null {
  const text = Array.isArray(raw) ? raw[0] : raw
  if (typeof text === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(text)) return text
  return null
}

const todayIso = dayOf(new Date())
const initialQueryDate = parseQueryDate(route.query.date)
const selectedDate = ref(initialQueryDate ?? todayIso)

const personOptions = computed(() => [
  { label: '不关联特定人', value: 0 },
  ...persons.value.map((p) => ({ label: p.nickname, value: p.id })),
])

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

// ── 数据加载 ─────────────────────────────────────────────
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

// ── 拖拽改期 ─────────────────────────────────────────────
async function handleEventDrop(info: EventDropArg) {
  const { kind, rawId } = info.event.extendedProps as CalendarEvent['extendedProps']
  const start = info.event.start
  const oldStart = info.oldEvent.start
  if (!start || !oldStart) {
    info.revert()
    return
  }

  try {
    if (kind === 'todo') {
      await store.patchTodoDue(rawId, dayOf(start))
    } else {
      await store.patchEventDate(rawId, dayOf(oldStart), dayOf(start))
    }
    toast.success(`已改到 ${dayOf(start)}`)
  } catch (err) {
    info.revert()
    toast.error(err instanceof Error ? err.message : '改期失败，已还原')
  }
}

// ── 点击条目 ─────────────────────────────────────────────
const sheetOpen = ref(false)
const sheetDeadline = ref('')
const sheetSaving = ref(false)
const sheetTarget = ref<{ id: number; title: string; due: string | null } | null>(null)

function handleEventClick(arg: EventClickArg) {
  const props = arg.event.extendedProps as CalendarEvent['extendedProps']
  if (arg.event.start) selectedDate.value = dayOf(arg.event.start)

  if (props.kind === 'todo') {
    sheetTarget.value = {
      id: props.rawId,
      title: arg.event.title,
      due: arg.event.start ? dayOf(arg.event.start) : null,
    }
    sheetDeadline.value = arg.event.start ? dayOf(arg.event.start) : ''
    sheetOpen.value = true
    return
  }

  if (props.canDelete) {
    eventTarget.value = { id: props.rawId, title: arg.event.title }
    return
  }

  if (props.personId) {
    void router.push(`/persons/${props.personId}`)
    return
  }
  toast.info(`${arg.event.title} · ${props.hint}`)
}

function openAgendaItem(ev: CalendarEvent) {
  if (ev.extendedProps.kind === 'todo') {
    sheetTarget.value = { id: ev.extendedProps.rawId, title: ev.title, due: ev.start }
    sheetDeadline.value = ev.start
    sheetOpen.value = true
    return
  }
  if (ev.extendedProps.canDelete) {
    eventTarget.value = { id: ev.extendedProps.rawId, title: ev.title }
    return
  }
  if (ev.extendedProps.personId) {
    void router.push(`/persons/${ev.extendedProps.personId}`)
    return
  }
  toast.info(`${ev.title} · ${ev.extendedProps.hint}`)
}

// ── 新建 / 删除事件 ──────────────────────────────────────
const createOpen = ref(false)
const createForm = reactive({ title: '', occurs_on: '', type: 'custom', person_id: 0 })
const eventTarget = ref<{ id: number; title: string } | null>(null)
const eventBusy = ref(false)

const EVENT_TYPES = [
  { value: 'custom', label: '自定义' },
  { value: 'payment_due', label: '结款' },
]

function openCreate() {
  createForm.title = ''
  createForm.occurs_on = selectedDate.value || todayIso
  createForm.type = 'custom'
  createForm.person_id = 0
  if (!persons.value.length) void loadPersons()
  createOpen.value = true
}

async function saveCreate() {
  if (!createForm.title.trim()) {
    toast.warning('先写个标题')
    return
  }
  if (!createForm.occurs_on) {
    toast.warning('先选个日期')
    return
  }
  eventBusy.value = true
  try {
    await store.createEvent({
      title: createForm.title.trim(),
      occurs_on: createForm.occurs_on,
      type: createForm.type,
      person_id: createForm.person_id > 0 ? createForm.person_id : null,
    })
    createOpen.value = false
    toast.success('已加上')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没加上')
  } finally {
    eventBusy.value = false
  }
}

async function deleteEvent() {
  const target = eventTarget.value
  if (!target) return
  const ok = await confirm({
    title: '删除事件',
    content: `删掉「${target.title}」？`,
    confirmText: '确认',
    cancelText: '取消',
    danger: true,
  })
  if (!ok) return
  eventBusy.value = true
  try {
    await store.deleteEvent(target.id)
    eventTarget.value = null
    toast.success('已删除')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没删掉')
  } finally {
    eventBusy.value = false
  }
}

function closeSheet() {
  sheetOpen.value = false
  sheetTarget.value = null
}

async function saveSheet(clear = false) {
  const target = sheetTarget.value
  if (!target) return
  const nextDay = clear ? null : sheetDeadline.value || null
  if (!clear && !nextDay) {
    toast.warning('先选个日期')
    return
  }
  sheetSaving.value = true
  try {
    await store.patchTodoDue(target.id, nextDay)
    toast.success(nextDay ? `已改到 ${nextDay}` : '日期已清掉')
    closeSheet()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    sheetSaving.value = false
  }
}

// ── FullCalendar 配置 ────────────────────────────────────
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
  store.events.filter((ev) => ev.start === selectedDate.value),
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
    calendarRef.value?.getApi().gotoDate(next)
  },
)

onMounted(() => {
  void loadPersons()
})
</script>

<template>
  <div class="mx-auto max-w-[1040px]">
    <PageHeader
      title="日历"
      subtitle="生日、结款、待办截止、节日节气。农历自动换算。"
    >
      <template #action>
        <KButton variant="line" size="sm" @click="openCreate">新建</KButton>
      </template>
    </PageHeader>

    <div class="mb-3 flex flex-wrap items-center gap-2 text-[12px] text-ink-3">
      <span v-if="store.loading" class="inline-flex items-center gap-1.5">
        <KSpinner size="sm" />
        <span>加载中…</span>
      </span>
      <KBadge v-if="store.overdueCount" tone="seal">{{ store.overdueCount }} 条逾期</KBadge>
      <KBadge v-if="store.undatedCount" tone="mute">{{ store.undatedCount }} 条待办未设日期</KBadge>
      <KBadge v-if="coarsePointer" tone="mute">点圆点或日期查看日程</KBadge>
    </div>

    <div
      v-if="errorText"
      role="alert"
      class="mb-4 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13px] text-seal"
    >
      {{ errorText }}
    </div>

    <div
      class="space-y-6 @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_280px] @[900px]/app:items-start @[900px]/app:gap-10 @[900px]/app:space-y-0"
    >
      <!-- FullCalendar 网格（DOM 结构不改） -->
      <div class="min-w-0">
        <FullCalendar ref="calendarRef" :options="calendarOptions">
          <template #dayCellContent="arg">
            <div class="flex flex-col items-end leading-tight">
              <span class="fc-daygrid-day-number !p-0">{{ arg.dayNumberText.replace(/日$/, '') }}</span>
              <span
                v-if="lunarLabelFor(arg.date)"
                class="mt-0.5 text-[10px] font-normal text-ink-3"
                data-testid="calendar-lunar-day"
              >
                {{ lunarLabelFor(arg.date) }}
              </span>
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
              :class="
                pillClass(
                  arg.event.extendedProps.kind,
                  arg.event.extendedProps.tone as Tone,
                  arg.event.startStr,
                )
              "
              :title="`${arg.event.title} · ${arg.event.extendedProps.hint}`"
            >
              {{ arg.event.title }}
            </div>
          </template>
        </FullCalendar>
      </div>

      <!-- 当天日程栏 -->
      <aside class="min-w-0">
        <SectionHeader :title="selectedDateLabel" :count="selectedAgenda.length || ''" />
        <div v-if="selectedAgenda.length" class="divide-y divide-line">
          <button
            v-for="ev in selectedAgenda"
            :key="ev.id"
            type="button"
            class="flex w-full items-center gap-3 py-3 text-left transition-colors hover:bg-line/50"
            @click="openAgendaItem(ev)"
          >
            <span
              class="w-1 self-stretch rounded-full"
              :class="
                isSealEvent(ev.extendedProps.tone, ev.start) ? 'bg-seal' : 'bg-line-2'
              "
            />
            <div class="min-w-0 flex-1">
              <div class="truncate text-[14.5px] font-medium text-ink">{{ ev.title }}</div>
              <div class="text-[12px] text-ink-3">{{ ev.extendedProps.hint }}</div>
            </div>
            <KBadge v-if="ev.start === todayIso" tone="seal">今天</KBadge>
          </button>
        </div>
        <KEmpty v-else title="这天没有安排" />
        <p class="mt-3 hidden text-[12px] text-ink-3 @[900px]/app:block">
          桌面可直接把待办或自定义事件拖到另一天改期。
        </p>
      </aside>
    </div>

    <!-- 点开待办：改日期 -->
    <KSheet
      :open="sheetOpen && Boolean(sheetTarget)"
      :title="sheetTarget?.title ?? ''"
      description="改一下这条待办的截止日"
      center
      @update:open="(v) => { if (!v) closeSheet() }"
    >
      <div class="space-y-4">
        <KInput v-model="sheetDeadline" label="截止日" type="date" tabular />
        <div class="text-[12.5px]">
          <RouterLink :to="{ name: 'today' }" class="text-ink-2 underline underline-offset-4 hover:text-ink">
            去「今日」看全部待办
          </RouterLink>
        </div>
      </div>
      <template #footer>
        <KButton variant="text" :disabled="sheetSaving" @click="saveSheet(true)">清掉日期</KButton>
        <KButton variant="line" class="flex-1" @click="closeSheet">关闭</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="sheetSaving"
          @click="saveSheet(false)"
        >
          保存
        </KButton>
      </template>
    </KSheet>

    <!-- 新建事件 -->
    <KSheet
      :open="createOpen"
      title="新建一个日子"
      center
      data-testid="calendar-create-modal"
      @update:open="(v) => { if (!v) createOpen = false }"
    >
      <div class="space-y-4">
        <KInput
          v-model="createForm.title"
          label="标题"
          placeholder="比如：给王姐送茶"
          maxlength="100"
          data-testid="calendar-event-title-input"
        />
        <KInput v-model="createForm.occurs_on" label="日期" type="date" tabular />
        <KSelect
          :model-value="createForm.type"
          label="类型"
          :options="EVENT_TYPES"
          @update:model-value="(v) => { createForm.type = String(v ?? 'custom') }"
        />
        <KSelect
          v-if="persons.length"
          :model-value="createForm.person_id"
          label="关联联系人（可选）"
          :options="personOptions"
          data-testid="calendar-event-person-select"
          @update:model-value="(v) => { createForm.person_id = Number(v ?? 0) }"
        />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" :disabled="eventBusy" @click="createOpen = false">
          取消
        </KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="eventBusy"
          @click="saveCreate"
        >
          保存
        </KButton>
      </template>
    </KSheet>

    <!-- 点开自己建的事件：可删 -->
    <KSheet
      :open="Boolean(eventTarget)"
      :title="eventTarget?.title ?? ''"
      description="自己建的事件可以删掉"
      center
      data-testid="calendar-event-modal"
      @update:open="(v) => { if (!v) eventTarget = null }"
    >
      <p class="text-[13.5px] text-ink-2">
        如需调整日期，可以直接在桌面网格上拖动这条日程。
      </p>
      <template #footer>
        <KButton
          variant="line"
          class="flex-1 !text-seal"
          :disabled="eventBusy"
          @click="deleteEvent"
        >
          删除
        </KButton>
        <KButton variant="primary" class="flex-1" @click="eventTarget = null">
          关闭
        </KButton>
      </template>
    </KSheet>
  </div>
</template>
