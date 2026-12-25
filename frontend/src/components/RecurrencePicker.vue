<script setup lang="ts">
/**
 * Apple Alarm / Calendar 风格重复规则选择器（Keeper v1.1.2）。
 *
 * 严格遵循「私人档案」克制视觉：细线分隔、低圆角、墨色激活态、等宽数字、单手易触控。
 */
import { computed, reactive, watch } from 'vue'

import {
  WEEKDAY_OPTIONS,
  buildRrule,
  formatRruleZh,
  parseRrule,
  sortWeekdays,
  type RecurrenceEndMode,
  type RecurrencePreset,
  type WeekdayCode,
} from '@/lib/recurrence'
import { KSegmented } from '@/ui'

const props = withDefaults(
  defineProps<{
    rrule: string | null
    lunar?: boolean
    recurEndOn?: string | null
    referenceDate?: string | null
    allowLunar?: boolean
    allowNone?: boolean
    encodeUntilInRrule?: boolean
    disabled?: boolean
  }>(),
  {
    lunar: false,
    recurEndOn: null,
    referenceDate: null,
    allowLunar: true,
    allowNone: true,
    encodeUntilInRrule: false,
    disabled: false,
  },
)

const emit = defineEmits<{
  'update:rrule': [value: string | null]
  'update:lunar': [value: boolean]
  'update:recurEndOn': [value: string | null]
}>()

const PRESET_OPTIONS: { key: RecurrencePreset; label: string }[] = [
  { key: 'none', label: '不重复' },
  { key: 'daily', label: '每天' },
  { key: 'weekdays', label: '工作日' },
  { key: 'weekly', label: '每周' },
  { key: 'monthly', label: '每月' },
  { key: 'yearly', label: '每年' },
]

const CALENDAR_MODE_OPTIONS = [
  { label: '公历', value: 'solar' },
  { label: '农历', value: 'lunar' },
]

const END_MODE_OPTIONS = [
  { label: '永不', value: 'never' },
  { label: '截止日期', value: 'until' },
  { label: '重复次数', value: 'count' },
]

const visiblePresetOptions = computed(() =>
  props.allowNone ? PRESET_OPTIONS : PRESET_OPTIONS.filter((item) => item.key !== 'none'),
)

function initialState() {
  const parsed = parseRrule(props.rrule, {
    lunar: props.lunar,
    recur_end_on: props.recurEndOn,
    fallbackDate: props.referenceDate,
  })
  if (!props.allowNone && parsed.preset === 'none') {
    parsed.preset = 'daily'
  }
  return parsed
}

const state = reactive(initialState())

function syncFromProps() {
  const parsed = parseRrule(props.rrule, {
    lunar: props.lunar,
    recur_end_on: props.recurEndOn,
    fallbackDate: props.referenceDate,
  })
  state.preset = !props.allowNone && parsed.preset === 'none' ? 'daily' : parsed.preset
  state.weekdays = parsed.weekdays
  state.monthDay = parsed.monthDay
  state.monthDays = parsed.monthDays
  state.interval = parsed.interval ?? 1
  state.lunar = props.allowLunar ? parsed.lunar : false
  state.endMode = parsed.endMode
  state.endOn = parsed.endOn
  state.count = parsed.count
}

function buildCurrent() {
  return buildRrule(
    {
      preset: state.preset,
      weekdays: state.weekdays,
      monthDay: state.monthDay,
      monthDays: state.monthDays,
      interval: state.interval,
      lunar: props.allowLunar ? state.lunar : false,
      endMode: state.endMode,
      endOn: state.endOn,
      count: state.count,
    },
    { encodeUntilInRrule: props.encodeUntilInRrule },
  )
}

watch(
  () => [props.rrule, props.lunar, props.recurEndOn, props.allowLunar],
  () => {
    const built = buildCurrent()
    const propRrule = props.rrule ?? null
    const propLunar = props.allowLunar ? Boolean(props.lunar) : false
    const propEndOn = props.encodeUntilInRrule ? null : (props.recurEndOn ?? null)
    if (
      built.rrule !== propRrule ||
      built.lunar !== propLunar ||
      built.recur_end_on !== propEndOn
    ) {
      syncFromProps()
    }
  },
)

watch(
  () => props.referenceDate,
  (nextRef) => {
    if (state.preset !== 'none') return
    const parsed = parseRrule(null, { fallbackDate: nextRef })
    state.weekdays = parsed.weekdays
    state.monthDay = parsed.monthDay
    state.monthDays = undefined
  },
)

watch(
  () => props.encodeUntilInRrule,
  () => {
    if (state.preset !== 'none' && state.endMode === 'until' && state.endOn) {
      emitCurrent()
    }
  },
)

watch(
  () => props.allowNone,
  (allowed) => {
    if (!allowed && state.preset === 'none') {
      state.preset = 'daily'
      emitCurrent()
    }
  },
)

function emitCurrent() {
  const next = buildCurrent()
  emit('update:rrule', next.rrule)
  emit('update:lunar', next.lunar)
  emit('update:recurEndOn', next.recur_end_on)
}

function selectPreset(preset: RecurrencePreset) {
  if (props.disabled) return
  if (preset === 'none' && !props.allowNone) return
  state.preset = preset
  state.interval = 1
  state.monthDays = undefined
  if (preset === 'none') {
    state.lunar = false
    state.endMode = 'never'
    state.endOn = null
    state.count = null
  } else if (preset === 'weekdays') {
    state.weekdays = ['MO', 'TU', 'WE', 'TH', 'FR']
    state.lunar = false
  } else if (preset === 'weekly') {
    if (state.weekdays.length === 0) {
      const parsed = parseRrule(null, { fallbackDate: props.referenceDate })
      state.weekdays = parsed.weekdays
    }
    state.lunar = false
  } else if (preset === 'monthly') {
    if (!state.monthDay || state.monthDay < 1 || state.monthDay > 31) {
      const parsed = parseRrule(null, { fallbackDate: props.referenceDate })
      state.monthDay = parsed.monthDay
    }
    state.lunar = false
  } else if (preset !== 'yearly') {
    state.lunar = false
  }
  emitCurrent()
}

function toggleWeekday(code: WeekdayCode) {
  if (props.disabled) return
  const exists = state.weekdays.includes(code)
  if (exists) {
    // 至少保留一天，保证 RRULE 合法
    if (state.weekdays.length <= 1) return
    state.weekdays = state.weekdays.filter((d) => d !== code)
  } else {
    state.weekdays = sortWeekdays([...state.weekdays, code])
  }
  emitCurrent()
}

function onMonthDayInput(event: Event) {
  const val = Number((event.target as HTMLInputElement).value)
  if (!Number.isFinite(val)) return
  state.monthDay = Math.max(1, Math.min(31, Math.trunc(val)))
  state.monthDays = undefined
  emitCurrent()
}

function setCalendarMode(mode: string) {
  if (props.disabled || !props.allowLunar) return
  state.lunar = mode === 'lunar'
  emitCurrent()
}

function defaultUntilDate(): string {
  const base =
    props.referenceDate && /^\d{4}-\d{2}-\d{2}$/.test(props.referenceDate)
      ? new Date(`${props.referenceDate}T00:00:00`)
      : new Date()
  base.setDate(base.getDate() + 30)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${base.getFullYear()}-${pad(base.getMonth() + 1)}-${pad(base.getDate())}`
}

function setEndMode(mode: string) {
  if (props.disabled) return
  const nextMode = mode as RecurrenceEndMode
  state.endMode = nextMode
  if (nextMode === 'never') {
    state.endOn = null
    state.count = null
  } else if (nextMode === 'until') {
    state.count = null
    if (!state.endOn) state.endOn = defaultUntilDate()
  } else if (nextMode === 'count') {
    state.endOn = null
    if (!state.count || state.count < 1) state.count = 10
  }
  emitCurrent()
}

function onEndDateInput(event: Event) {
  const val = (event.target as HTMLInputElement).value
  state.endOn = val || null
  emitCurrent()
}

function onCountInput(event: Event) {
  const val = Number((event.target as HTMLInputElement).value)
  if (!Number.isFinite(val)) return
  state.count = Math.max(1, Math.min(999, Math.trunc(val)))
  emitCurrent()
}

const summaryText = computed(() => {
  const built = buildCurrent()
  return formatRruleZh(built.rrule, {
    lunar: built.lunar,
    recur_end_on: built.recur_end_on,
  })
})
</script>

<template>
  <div
    class="rounded-[10px] border border-line bg-surface"
    data-testid="recurrence-picker"
  >
    <!-- 顶部摘要行 -->
    <div class="flex items-center justify-between gap-2 px-3.5 py-2.5">
      <span class="text-[12.5px] font-medium text-ink-3">重复</span>
      <span
        class="num truncate text-[13px] font-medium"
        :class="state.preset === 'none' ? 'text-ink-3' : 'text-ink'"
        data-testid="recurrence-summary"
      >
        {{ summaryText }}
      </span>
    </div>

    <!-- 预设规则选择（5/6 项单手网格） -->
    <div
      class="grid grid-cols-3 gap-1.5 border-t border-line px-3 py-2.5"
      :class="allowNone ? 'sm:grid-cols-6' : 'sm:grid-cols-5'"
    >
      <button
        v-for="item in visiblePresetOptions"
        :key="item.key"
        type="button"
        :disabled="disabled"
        :data-testid="`recurrence-preset-${item.key}`"
        :aria-pressed="state.preset === item.key"
        class="h-9 rounded-[8px] border text-[13px] transition-colors disabled:opacity-45"
        :class="
          state.preset === item.key
            ? 'border-ink bg-ink font-medium text-bg'
            : 'border-line bg-bg-2/50 text-ink-2 hover:border-line-2 hover:text-ink'
        "
        @click="selectPreset(item.key)"
      >
        {{ item.label }}
      </button>
    </div>

    <!-- 每周：星期多选胶囊（Apple 闹钟风格 一二三四五六日） -->
    <div
      v-if="state.preset === 'weekly'"
      class="border-t border-line px-3.5 py-3"
      data-testid="recurrence-weekly-row"
    >
      <div class="mb-2 text-[12px] text-ink-3">选择重复的星期（可多选）</div>
      <div class="grid grid-cols-7 gap-1.5">
        <button
          v-for="wd in WEEKDAY_OPTIONS"
          :key="wd.code"
          type="button"
          :disabled="disabled"
          :data-testid="`recurrence-weekday-${wd.code}`"
          :aria-label="wd.label"
          :aria-pressed="state.weekdays.includes(wd.code)"
          class="flex h-9 items-center justify-center rounded-[8px] border text-[13.5px] transition-colors disabled:opacity-45"
          :class="
            state.weekdays.includes(wd.code)
              ? 'border-ink bg-ink font-semibold text-bg'
              : 'border-line bg-surface text-ink-2 hover:border-line-2 hover:text-ink'
          "
          @click="toggleWeekday(wd.code)"
        >
          {{ wd.short }}
        </button>
      </div>
    </div>

    <!-- 每月：每月几号 -->
    <div
      v-else-if="state.preset === 'monthly'"
      class="flex items-center justify-between gap-3 border-t border-line px-3.5 py-2.5"
      data-testid="recurrence-monthly-row"
    >
      <span class="text-[13px] text-ink-2">每月固定日期</span>
      <div class="flex items-center gap-1.5 text-[13px] text-ink">
        <span>第</span>
        <input
          :value="state.monthDay"
          type="number"
          min="1"
          max="31"
          :disabled="disabled"
          aria-label="每月几号"
          data-testid="recurrence-month-day"
          class="num h-8 w-16 rounded-[8px] border border-line-2 bg-surface px-2 text-center text-[13.5px] text-ink outline-none focus:border-ink"
          @input="onMonthDayInput"
        />
        <span>号</span>
      </div>
    </div>

    <!-- 每年：公历 / 农历切换 -->
    <div
      v-else-if="state.preset === 'yearly' && allowLunar"
      class="flex items-center justify-between gap-3 border-t border-line px-3.5 py-2.5"
      data-testid="recurrence-yearly-row"
    >
      <span class="text-[13px] text-ink-2">每年重复历法</span>
      <KSegmented
        :model-value="state.lunar ? 'lunar' : 'solar'"
        :options="CALENDAR_MODE_OPTIONS"
        :disabled="disabled"
        data-testid="recurrence-lunar-toggle"
        @update:model-value="setCalendarMode"
      />
    </div>

    <!-- 结束条件（任意重复规则均支持：永不 / 截止日期 / 重复 N 次） -->
    <div
      v-if="state.preset !== 'none'"
      class="space-y-2.5 border-t border-line px-3.5 py-3"
      data-testid="recurrence-end-section"
    >
      <div class="flex items-center justify-between gap-2">
        <span class="text-[12px] text-ink-3">结束条件</span>
        <KSegmented
          :model-value="state.endMode"
          :options="END_MODE_OPTIONS"
          :disabled="disabled"
          data-testid="recurrence-end-mode"
          @update:model-value="setEndMode"
        />
      </div>

      <div
        v-if="state.endMode === 'until'"
        class="flex items-center justify-between gap-3 pt-0.5"
      >
        <span class="text-[12.5px] text-ink-2">截止到</span>
        <input
          :value="state.endOn ?? ''"
          type="date"
          :disabled="disabled"
          aria-label="重复截止日期"
          data-testid="recurrence-end-date"
          class="num h-9 rounded-[8px] border border-line-2 bg-surface px-2.5 text-[13.5px] text-ink outline-none focus:border-ink"
          @input="onEndDateInput"
        />
      </div>

      <div
        v-else-if="state.endMode === 'count'"
        class="flex items-center justify-between gap-3 pt-0.5"
      >
        <span class="text-[12.5px] text-ink-2">总计重复</span>
        <div class="flex items-center gap-1.5 text-[13px] text-ink">
          <input
            :value="state.count ?? 10"
            type="number"
            min="1"
            max="999"
            :disabled="disabled"
            aria-label="重复次数"
            data-testid="recurrence-end-count"
            class="num h-8 w-20 rounded-[8px] border border-line-2 bg-surface px-2 text-center text-[13.5px] text-ink outline-none focus:border-ink"
            @input="onCountInput"
          />
          <span>次后结束</span>
        </div>
      </div>
    </div>
  </div>
</template>
