<script setup lang="ts">
/**
 * Keeper v1.1.2 统一新建 / 编辑抽屉（待办 × 日程 × 常驻固定待办一体化）。
 *
 * - 新建时顶部切换「待办 / 日程」；编辑时锁定为对应条目类型
 * - 内置 Apple 闹钟/日历风格 RecurrencePicker（含农历、截止日期、次数）
 * - 支持可选截止时间 due_time (HH:MM)、关联联系人、提醒策略、常驻固定待办开关与一键行业场景包
 * - 编辑重复待办时提供「仅改这一次 / 修改后续全部」scope 选择
 * - 所有写入走 useScheduleStore()，三端零 await load() 同步
 */
import { computed, ref, watch } from 'vue'

import { api } from '@/api/client'
import type {
  PersonListItem,
  RemindPolicy,
  TaskItem,
  TodoOut,
  TodoPatchScope,
  TodoReminderOut,
} from '@/api/types'
import RecurrencePicker from '@/components/RecurrencePicker.vue'
import { SCENARIO_PACKS, type ScenarioPack } from '@/lib/scenarioPacks'
import { localTodayString, useScheduleStore } from '@/stores/schedule'
import {
  KBadge,
  KButton,
  KChip,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KSwitch,
  KTextarea,
  useConfirm,
  useToast,
} from '@/ui'

export interface EditingEventTarget {
  id: number
  title: string
  occurs_on: string
  type: string
  person_id: number | null
  rrule?: string | null
  lunar?: boolean
}

const props = withDefaults(
  defineProps<{
    open: boolean
    /** 新建时的默认类型 */
    initialKind?: 'todo' | 'event'
    /** 预填日期（例如从日历格子「+」点进来） */
    initialDate?: string | null
    /** 有值表示编辑待办 */
    editingTodo?: TodoOut | TaskItem | null
    /** 有值表示编辑日程事件 */
    editingEvent?: EditingEventTarget | null
    /** 可选复用父组件已加载的联系人列表 */
    persons?: PersonListItem[]
    /** 用于 E2E 与测试识别的根 data-testid */
    sheetTestId?: string
    /** 是否居中弹出（默认跟随 KSheet 抽屉） */
    center?: boolean
  }>(),
  {
    initialKind: 'todo',
    initialDate: null,
    editingTodo: null,
    editingEvent: null,
    persons: undefined,
    sheetTestId: 'schedule-edit-sheet',
    center: false,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: [payload: { kind: 'todo' | 'event' | 'template'; id?: number }]
  deleted: [payload: { kind: 'todo' | 'event'; id: number }]
}>()

const schedule = useScheduleStore()
const toast = useToast()
const confirm = useConfirm()

const KIND_OPTIONS = [
  { label: '待办', value: 'todo' },
  { label: '日程', value: 'event' },
]

const EVENT_TYPE_OPTIONS = [
  { label: '自定义', value: 'custom' },
  { label: '结款', value: 'payment_due' },
  { label: '生日', value: 'birthday' },
  { label: '节日', value: 'festival' },
]

const SCOPE_OPTIONS: { label: string; value: TodoPatchScope }[] = [
  { label: '仅改这一次', value: 'single' },
  { label: '修改后续全部', value: 'all' },
]

const POLICY_OPTIONS: { label: string; value: RemindPolicy }[] = [
  { label: '不提醒', value: 'none' },
  { label: '一次', value: 'once' },
  { label: '每天', value: 'daily' },
  { label: '每周', value: 'weekly' },
  { label: '自定义', value: 'custom' },
]

const PRESET_OFFSETS = [
  { label: '当天', value: 0 },
  { label: '1 天', value: 1 },
  { label: '3 天', value: 3 },
  { label: '7 天', value: 7 },
]

const activeKind = ref<'todo' | 'event'>('todo')
const title = ref('')
const detail = ref('')
const dateStr = ref('')
const originalEventDate = ref('')
const dueTime = ref('')
const personId = ref<number>(0)
const eventType = ref<string>('custom')

// 重复字段
const rrule = ref<string | null>(null)
const lunar = ref(false)
const recurEndOn = ref<string | null>(null)
const editScope = ref<TodoPatchScope>('single')

// 提醒字段（待办）
const policy = ref<RemindPolicy>('once')
const offsets = ref<number[]>([0])
const extraOffset = ref('')

// 常驻固定待办开关 & 场景包（新建待办流直接集成）
const asStandingTemplate = ref(false)
const showScenarioPacks = ref(false)
const importingPack = ref<string | null>(null)

const saving = ref(false)
const deleting = ref(false)
const error = ref('')

const localPersons = ref<PersonListItem[]>([])
const plannedReminders = ref<TodoReminderOut[]>([])
const loadingReminders = ref(false)

const effectivePersons = computed(() =>
  props.persons && props.persons.length > 0 ? props.persons : localPersons.value,
)

const personOptions = computed(() => [
  { label: '不关联特定人', value: 0 },
  ...effectivePersons.value.map((p) => ({ label: p.nickname, value: p.id })),
])

const isEditTodo = computed(() => props.editingTodo !== null)
const isEditEvent = computed(() => props.editingEvent !== null)
const isEdit = computed(() => isEditTodo.value || isEditEvent.value)

function resolveTodoId(item: TodoOut | TaskItem | null | undefined): number | null {
  if (!item) return null
  if ('id' in item && typeof item.id === 'number') return item.id
  if ('source_id' in item && typeof item.source_id === 'number') return item.source_id
  return null
}

function resolveFullTodo(item: TodoOut | TaskItem | null | undefined): TodoOut | TaskItem | null {
  if (!item) return null
  const id = resolveTodoId(item)
  if (id) {
    const cached = schedule.findTodo(id)
    if (cached) return cached
  }
  return item
}

const isRecurringTodoEdit = computed(() => {
  if (!isEditTodo.value) return false
  const full = resolveFullTodo(props.editingTodo)
  if (!full) return false
  return Boolean(full.rrule || full.parent_todo_id)
})

const showsOffsets = computed(
  () => activeKind.value === 'todo' && !asStandingTemplate.value && (policy.value === 'once' || policy.value === 'custom'),
)

const sheetTitle = computed(() => {
  if (isEditTodo.value) return '编辑待办'
  if (isEditEvent.value) return '编辑日程'
  return activeKind.value === 'todo' ? '新建待办' : '新建日程'
})

function resetForm() {
  error.value = ''
  extraOffset.value = ''
  editScope.value = 'single'
  asStandingTemplate.value = false
  showScenarioPacks.value = false

  if (props.editingTodo) {
    const full = resolveFullTodo(props.editingTodo)!
    activeKind.value = 'todo'
    title.value = full.title
    detail.value = full.detail ?? ''
    dateStr.value = 'due_date' in full ? (full.due_date ?? '') : (full.due ?? '')
    dueTime.value = full.due_time ?? ''
    personId.value = full.person_id ?? 0
    rrule.value = full.rrule ?? null
    lunar.value = Boolean(full.lunar)
    recurEndOn.value = full.recur_end_on ?? null
    policy.value = full.remind_policy ?? 'once'
    offsets.value = full.remind_offsets?.length ? [...full.remind_offsets] : [0]
    return
  }

  if (props.editingEvent) {
    activeKind.value = 'event'
    title.value = props.editingEvent.title
    detail.value = ''
    dateStr.value = props.editingEvent.occurs_on
    originalEventDate.value = props.editingEvent.occurs_on
    dueTime.value = ''
    personId.value = props.editingEvent.person_id ?? 0
    eventType.value = props.editingEvent.type || 'custom'
    rrule.value = props.editingEvent.rrule ?? null
    lunar.value = false
    recurEndOn.value = null
    return
  }

  activeKind.value = props.initialKind
  title.value = ''
  detail.value = ''
  dateStr.value = props.initialDate || localTodayString()
  originalEventDate.value = ''
  dueTime.value = ''
  personId.value = 0
  eventType.value = 'custom'
  rrule.value = null
  lunar.value = false
  recurEndOn.value = null
  policy.value = 'once'
  offsets.value = [0]
}

async function ensurePersons() {
  if (effectivePersons.value.length > 0) return
  try {
    const list = await api.get<PersonListItem[]>('/persons', { page: 1, size: 100 })
    localPersons.value = list
  } catch {
    // 联系人加载失败不阻断表单
  }
}

async function loadReminders() {
  const todoId = resolveTodoId(props.editingTodo)
  if (!isEditTodo.value || !todoId) {
    plannedReminders.value = []
    return
  }
  loadingReminders.value = true
  try {
    plannedReminders.value = await api.get<TodoReminderOut[]>(`/todos/${todoId}/reminders`)
  } catch {
    plannedReminders.value = []
  } finally {
    loadingReminders.value = false
  }
}

watch(
  () => [props.open, props.editingTodo, props.editingEvent, props.initialKind, props.initialDate],
  ([isOpen]) => {
    if (!isOpen) return
    resetForm()
    void ensurePersons()
    void loadReminders()
  },
  { immediate: true },
)

watch(asStandingTemplate, (enabled) => {
  if (enabled && !rrule.value) {
    rrule.value = 'FREQ=DAILY'
  }
})

watch(eventType, (next) => {
  if (next === 'festival') {
    personId.value = 0
  }
})

function toggleOffset(val: number) {
  if (offsets.value.includes(val)) {
    offsets.value = offsets.value.filter((x) => x !== val)
  } else if (offsets.value.length < 5) {
    offsets.value = [...offsets.value, val]
  }
}

function resolvedOffsets(): number[] {
  const merged = [...offsets.value]
  if (extraOffset.value.trim() !== '') {
    const num = Number(extraOffset.value)
    if (Number.isInteger(num) && num >= 0 && num <= 60) {
      merged.push(num)
    }
  }
  return [...new Set(merged)].slice(0, 5)
}

function selectedPersonNickname(): string | null | undefined {
  if (!personId.value) return null
  const hit = effectivePersons.value.find((p) => p.id === personId.value)
  return hit ? hit.nickname : undefined
}

async function save() {
  if (saving.value) return
  const cleanTitle = title.value.trim()
  if (!cleanTitle) {
    error.value = '标题不能空着'
    return
  }

  saving.value = true
  error.value = ''

  try {
    if (activeKind.value === 'todo') {
      // 新建常驻固定待办模板
      if (!isEditTodo.value && asStandingTemplate.value) {
        const createdTpl = await schedule.createTemplate({
          title: cleanTitle,
          detail: detail.value.trim() || null,
          rrule: rrule.value || 'FREQ=DAILY',
          person_id: personId.value > 0 ? personId.value : null,
        })
        toast.success('已设为常驻固定待办')
        emit('update:open', false)
        emit('saved', { kind: 'template', id: createdTpl.id })
        return
      }

      const todoId = resolveTodoId(props.editingTodo)
      const baseBody = {
        title: cleanTitle,
        detail: detail.value.trim() || null,
        due_date: dateStr.value || null,
        due_time: dueTime.value.trim() || null,
        person_id: personId.value > 0 ? personId.value : null,
        remind_policy: policy.value,
        remind_offsets: policy.value === 'none' ? [] : resolvedOffsets(),
        rrule: rrule.value,
        lunar: Boolean(rrule.value && lunar.value),
        recur_end_on: rrule.value ? recurEndOn.value : null,
      }

      if (isEditTodo.value && todoId) {
        const updated = await schedule.updateTodo(
          todoId,
          isRecurringTodoEdit.value ? { ...baseBody, scope: editScope.value } : baseBody,
          { personNickname: selectedPersonNickname() },
        )
        toast.success('已保存')
        emit('update:open', false)
        emit('saved', { kind: 'todo', id: updated.id })
      } else {
        const created = await schedule.createTodo(baseBody, {
          personNickname: selectedPersonNickname(),
        })
        toast.success('已加入待办')
        emit('update:open', false)
        emit('saved', { kind: 'todo', id: created.id })
      }
      return
    }

    // 日程事件模式（严格对齐 backend/app/api/events.py 字段）
    if (!dateStr.value) {
      error.value = '先选个日期'
      return
    }
    if (eventType.value === 'birthday' && personId.value <= 0) {
      error.value = '生日日程需要关联一位联系人'
      return
    }
    const baseEventPayload = {
      title: cleanTitle,
      type: eventType.value,
      person_id: eventType.value === 'festival' ? null : (personId.value > 0 ? personId.value : null),
      ...(rrule.value ? { rrule: rrule.value } : isEditEvent.value ? { rrule: null } : {}),
    }

    if (isEditEvent.value && props.editingEvent) {
      const editPayload = {
        ...baseEventPayload,
        ...(dateStr.value !== originalEventDate.value ? { occurs_on: dateStr.value } : {}),
      }
      const updated = await schedule.updateEvent(
        props.editingEvent.id,
        props.editingEvent.occurs_on,
        editPayload,
      )
      toast.success('日程已保存')
      emit('update:open', false)
      emit('saved', { kind: 'event', id: updated.id })
    } else {
      const created = await schedule.createEvent({
        ...baseEventPayload,
        occurs_on: dateStr.value,
      })
      toast.success('已加上日程')
      emit('update:open', false)
      emit('saved', { kind: 'event', id: created.id })
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '保存失败'
  } finally {
    saving.value = false
  }
}

async function askRemove() {
  if (deleting.value) return
  if (isEditTodo.value) {
    const todoId = resolveTodoId(props.editingTodo)
    if (!todoId) return
    const ok = await confirm({
      title: '删掉这条待办？',
      content: '删了没法恢复。',
      confirmText: '确定删除',
      cancelText: '取消',
      danger: true,
    })
    if (!ok) return
    deleting.value = true
    error.value = ''
    try {
      await schedule.deleteTodo(todoId)
      toast.success('已删除')
      emit('update:open', false)
      emit('deleted', { kind: 'todo', id: todoId })
    } catch (err) {
      error.value = err instanceof Error ? err.message : '删不掉'
    } finally {
      deleting.value = false
    }
    return
  }

  if (isEditEvent.value && props.editingEvent) {
    const ev = props.editingEvent
    const ok = await confirm({
      title: '删除事件',
      content: `删掉「${ev.title}」？`,
      confirmText: '确认',
      cancelText: '取消',
      danger: true,
    })
    if (!ok) return
    deleting.value = true
    error.value = ''
    try {
      await schedule.deleteEvent(ev.id)
      toast.success('已删除')
      emit('update:open', false)
      emit('deleted', { kind: 'event', id: ev.id })
    } catch (err) {
      error.value = err instanceof Error ? err.message : '没删掉'
    } finally {
      deleting.value = false
    }
  }
}

async function applyPack(pack: ScenarioPack) {
  if (importingPack.value) return
  importingPack.value = pack.key
  try {
    const res = await schedule.applyScenarioPack(pack)
    if (res.added > 0) {
      toast.success(`已套用「${pack.name}」，新增 ${res.added} 条常驻固定待办`)
      emit('saved', { kind: 'template' })
    } else {
      toast.info(`「${pack.name}」的条目已全部在你的常驻列表中`)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '套用场景包失败')
  } finally {
    importingPack.value = null
  }
}
</script>

<template>
  <KSheet
    :open="open"
    :title="sheetTitle"
    :center="center"
    :data-testid="sheetTestId"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-4">
      <!-- 顶部类型切换：新建时可切换待办/日程，编辑时锁定 -->
      <div v-if="!isEdit" data-testid="schedule-kind-switcher">
        <KSegmented
          :model-value="activeKind"
          :options="KIND_OPTIONS"
          full-width
          @update:model-value="(v) => { activeKind = v as 'todo' | 'event'; error = '' }"
        />
      </div>
      <div v-else class="flex items-center gap-2">
        <KBadge tone="mute">{{ activeKind === 'todo' ? '待办' : '日程' }}</KBadge>
        <span v-if="isRecurringTodoEdit" class="text-[12px] text-ink-3">重复待办</span>
        <span v-else-if="isEditEvent && editingEvent?.rrule" class="text-[12px] text-ink-3">
          重复日程（修改将作用于整个系列）
        </span>
      </div>

      <div
        v-if="error"
        role="alert"
        class="rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
      >
        {{ error }}
      </div>

      <!-- 标题 -->
      <KInput
        v-model="title"
        :label="activeKind === 'todo' ? '要做什么' : '日程标题'"
        :placeholder="activeKind === 'todo' ? '比如：周五前下单白茶礼盒' : '比如：给王姐送茶'"
        :maxlength="activeKind === 'todo' ? 200 : 100"
        :data-testid="activeKind === 'todo' ? 'todo-title' : 'calendar-event-title-input'"
      />

      <!-- 备注（仅待办） -->
      <KTextarea
        v-if="activeKind === 'todo'"
        v-model="detail"
        label="备注（可空）"
        placeholder="要带什么、说到哪儿"
        :rows="2"
        maxlength="2000"
        data-testid="todo-detail"
      />

      <!-- 日期 & 时间 / 事件类型 -->
      <div v-if="activeKind === 'todo' && !asStandingTemplate" class="grid grid-cols-2 gap-2.5">
        <KInput
          v-model="dateStr"
          label="日期"
          type="date"
          tabular
          data-testid="todo-due"
        />
        <KInput
          v-model="dueTime"
          label="时间（可选）"
          type="time"
          tabular
          data-testid="todo-due-time"
        />
      </div>

      <div v-else-if="activeKind === 'event'" class="grid grid-cols-2 gap-2.5">
        <KInput
          v-model="dateStr"
          label="日期"
          type="date"
          tabular
          data-testid="calendar-event-date-input"
        />
        <KSelect
          :model-value="eventType"
          label="日程类型"
          :options="EVENT_TYPE_OPTIONS"
          data-testid="calendar-event-type-select"
          @update:model-value="(v) => { eventType = String(v ?? 'custom') }"
        />
      </div>

      <!-- 关联联系人 -->
      <KSelect
        v-if="activeKind === 'todo' || eventType !== 'festival'"
        :model-value="personId"
        label="关联联系人（可选）"
        :options="personOptions"
        :data-testid="activeKind === 'todo' ? 'todo-person' : 'calendar-event-person-select'"
        @update:model-value="(v) => { personId = typeof v === 'number' ? v : Number(v ?? 0) }"
      />

      <!-- Apple 闹钟/日历风格重复规则 -->
      <RecurrencePicker
        v-model:rrule="rrule"
        v-model:lunar="lunar"
        v-model:recur-end-on="recurEndOn"
        :reference-date="dateStr"
        :allow-lunar="activeKind === 'todo' && !asStandingTemplate"
        :allow-none="!asStandingTemplate"
        :encode-until-in-rrule="activeKind === 'event' || asStandingTemplate"
      />

      <!-- 编辑重复待办时的生效范围 -->
      <div
        v-if="isRecurringTodoEdit"
        class="space-y-1.5 rounded-[10px] border border-line bg-bg-2/50 px-3.5 py-2.5"
        data-testid="todo-edit-scope"
      >
        <div class="text-[12.5px] font-medium text-ink-2">本次修改范围</div>
        <KSegmented
          :model-value="editScope"
          :options="SCOPE_OPTIONS"
          full-width
          @update:model-value="(v) => { editScope = v as TodoPatchScope }"
        />
      </div>

      <!-- 新建待办：常驻固定待办开关 + 行业场景包套用 -->
      <div
        v-if="activeKind === 'todo' && !isEdit"
        class="rounded-[10px] border border-line bg-surface"
        data-testid="standing-todo-section"
      >
        <div class="flex items-center justify-between gap-3 px-3.5 py-2.5">
          <div class="min-w-0">
            <div class="text-[13.5px] font-medium text-ink">常驻固定待办</div>
            <p class="mt-0.5 text-[12px] text-ink-3">
              按上方重复规则自动生成到每日清单，适合固定复盘与回访动作
            </p>
          </div>
          <KSwitch
            v-model="asStandingTemplate"
            aria-label="设为常驻固定待办"
            data-testid="todo-standing-toggle"
          />
        </div>

        <div class="border-t border-line px-3.5 py-2">
          <button
            type="button"
            class="flex w-full items-center justify-between py-1 text-[12.5px] font-medium text-ink-2 hover:text-ink"
            data-testid="toggle-scenario-packs"
            @click="showScenarioPacks = !showScenarioPacks"
          >
            <span>一键套用行业场景包</span>
            <span class="text-[11.5px] text-ink-3">{{ showScenarioPacks ? '收起' : '展开' }}</span>
          </button>

          <div v-if="showScenarioPacks" class="mt-2 divide-y divide-line border-t border-line">
            <div
              v-for="pack in SCENARIO_PACKS"
              :key="pack.key"
              class="flex items-center justify-between gap-3 py-2.5"
            >
              <div class="min-w-0">
                <div class="text-[13px] font-medium text-ink">{{ pack.name }}</div>
                <div class="mt-0.5 text-[11.5px] text-ink-3">{{ pack.hint }}</div>
              </div>
              <KButton
                variant="line"
                size="sm"
                class="shrink-0"
                :loading="importingPack === pack.key"
                :disabled="importingPack !== null"
                :data-testid="`sheet-apply-pack-${pack.key}`"
                @click="applyPack(pack)"
              >
                套用
              </KButton>
            </div>
          </div>
        </div>
      </div>

      <!-- 提醒策略（普通待办） -->
      <template v-if="activeKind === 'todo' && !asStandingTemplate">
        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">提醒</div>
          <KSegmented
            :model-value="policy"
            :options="POLICY_OPTIONS"
            full-width
            data-testid="todo-policy"
            @update:model-value="(v) => { policy = v as RemindPolicy }"
          />
        </div>

        <div v-if="showsOffsets" class="space-y-2.5">
          <div class="text-[12.5px] font-medium text-ink-3">提前几天（最多 5 个）</div>
          <div class="flex flex-wrap gap-2">
            <KChip
              v-for="item in PRESET_OFFSETS"
              :key="item.value"
              :active="offsets.includes(item.value)"
              @click="toggleOffset(item.value)"
            >
              {{ item.label }}
            </KChip>
          </div>
          <div class="flex items-center gap-2 text-[12.5px] text-ink-3">
            <span>自定义提前</span>
            <input
              v-model="extraOffset"
              type="number"
              min="0"
              max="60"
              placeholder="0-60"
              data-testid="todo-extra-offset"
              class="num h-8 w-20 rounded-[8px] border border-line-2 bg-surface px-2.5 text-[13px] text-ink outline-none focus:border-ink"
            />
            <span>天</span>
          </div>
        </div>

        <div
          v-if="isEditTodo && (loadingReminders || plannedReminders.length)"
          data-testid="todo-reminder-plan"
          class="rounded-[10px] border border-line bg-bg-2/70 px-3 py-2.5 text-[12.5px]"
        >
          <div class="mb-1.5 font-medium text-ink-2">已排提醒计划</div>
          <div v-if="loadingReminders" class="text-ink-3">加载计划中…</div>
          <div v-else class="flex flex-wrap gap-1.5">
            <span
              v-for="item in plannedReminders"
              :key="item.id"
              class="num inline-flex items-center gap-1 rounded-[6px] border border-line bg-surface px-2 py-0.5 text-[12px]"
              :class="item.status === 'sent' ? 'text-ink-3 line-through' : 'text-ink'"
            >
              <span>{{ item.remind_on }}</span>
              <span class="text-ink-3">
                {{ item.status === 'sent' ? '已发' : item.status === 'skipped' ? '跳过' : '待发' }}
              </span>
            </span>
          </div>
        </div>
      </template>
    </div>

    <template #footer>
      <KButton
        v-if="isEdit"
        variant="text"
        class="!text-seal"
        :loading="deleting"
        :disabled="deleting || saving"
        data-testid="schedule-delete-btn"
        @click="askRemove"
      >
        删除
      </KButton>
      <KButton
        variant="line"
        class="flex-1"
        :disabled="saving || deleting"
        @click="emit('update:open', false)"
      >
        取消
      </KButton>
      <KButton
        variant="primary"
        class="flex-1"
        data-testid="todo-save"
        :loading="saving"
        :disabled="saving || deleting"
        @click="save"
      >
        保存
      </KButton>
    </template>
  </KSheet>
</template>
