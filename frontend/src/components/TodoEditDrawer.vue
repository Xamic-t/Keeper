<script setup lang="ts">
/**
 * 待办编辑抽屉（`docs/50` B2/B3/E2/E3）。
 * 手机从底部弹出，桌面从右侧滑出；新建/编辑共用同一套字段。
 */
import { computed, ref, watch } from 'vue'

import { api } from '@/api/client'
import type {
  PersonListItem,
  RemindPolicy,
  TaskItem,
  TodoOut,
  TodoReminderOut,
} from '@/api/types'
import {
  KButton,
  KChip,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KTextarea,
  useConfirm,
  useToast,
} from '@/ui'

const props = defineProps<{
  show: boolean
  /** null = 新建；有值 = 改这条 */
  task: TaskItem | null
}>()

const emit = defineEmits<{
  (event: 'update:show', value: boolean): void
  (event: 'saved'): void
}>()

const toast = useToast()
const confirm = useConfirm()

const title = ref('')
const detail = ref('')
const dueDate = ref('')
const personId = ref<number>(0)
const policy = ref<RemindPolicy>('once')
const offsets = ref<number[]>([0])
const extraOffset = ref('')

const saving = ref(false)
const deleting = ref(false)
const error = ref('')

const persons = ref<PersonListItem[]>([])
const plannedReminders = ref<TodoReminderOut[]>([])
const loadingReminders = ref(false)
const personOptions = computed(() => [
  { label: '不归属任何人', value: 0 },
  ...persons.value.map((item) => ({ label: item.nickname, value: item.id })),
])

const policyOptions: { label: string; value: RemindPolicy }[] = [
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

const showsOffsets = computed(() => policy.value === 'once' || policy.value === 'custom')
const isEdit = computed(() => props.task !== null && props.task.type === 'todo')

function todayIso() {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

function reset() {
  const task = props.task
  if (task && task.type === 'todo') {
    title.value = task.title
    detail.value = task.detail ?? ''
    dueDate.value = task.due ?? ''
    personId.value = task.person_id ?? 0
    policy.value = task.remind_policy ?? 'once'
    offsets.value = task.remind_offsets?.length ? [...task.remind_offsets] : [0]
  } else {
    title.value = ''
    detail.value = ''
    dueDate.value = todayIso()
    personId.value = 0
    policy.value = 'once'
    offsets.value = [0]
  }
  extraOffset.value = ''
  error.value = ''
}

async function loadPersons() {
  try {
    persons.value = await api.get<PersonListItem[]>('/persons', { page: 1, size: 100 })
  } catch {
    persons.value = []
  }
}

async function loadReminders() {
  if (!isEdit.value || !props.task?.source_id) {
    plannedReminders.value = []
    return
  }
  loadingReminders.value = true
  try {
    plannedReminders.value = await api.get<TodoReminderOut[]>(
      `/todos/${props.task.source_id}/reminders`,
    )
  } catch {
    plannedReminders.value = []
  } finally {
    loadingReminders.value = false
  }
}

watch(
  () => props.show,
  (open) => {
    if (!open) return
    reset()
    void loadPersons()
    void loadReminders()
  },
)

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

async function save() {
  if (saving.value) return
  if (!title.value.trim()) {
    error.value = '标题不能空着'
    return
  }
  saving.value = true
  error.value = ''
  const body: Record<string, unknown> = {
    title: title.value.trim(),
    detail: detail.value.trim() || null,
    due_date: dueDate.value || null,
    person_id: personId.value ? personId.value : null,
    remind_policy: policy.value,
    remind_offsets: policy.value === 'none' ? [] : resolvedOffsets(),
  }
  try {
    if (isEdit.value && props.task?.source_id) {
      await api.patch(`/todos/${props.task.source_id}`, body)
    } else {
      await api.post<TodoOut>('/todos', body)
    }
    toast.success(isEdit.value ? '已保存' : '已加到今日')
    emit('update:show', false)
    emit('saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : '没保存上'
  } finally {
    saving.value = false
  }
}

async function askRemove() {
  if (deleting.value || !props.task?.source_id) return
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
    await api.delete(`/todos/${props.task.source_id}`)
    toast.success('已删除')
    emit('update:show', false)
    emit('saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : '删不掉'
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <KSheet
    :open="show"
    :title="isEdit ? '编辑待办' : '新建待办'"
    @update:open="emit('update:show', $event)"
  >
    <div class="space-y-4">
      <div
        v-if="error"
        role="alert"
        class="rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
      >
        {{ error }}
      </div>

      <KInput
        v-model="title"
        label="要做什么"
        placeholder="比如：周五前下单白茶礼盒"
        maxlength="200"
        data-testid="todo-title"
      />

      <KTextarea
        v-model="detail"
        label="备注（可空）"
        placeholder="要带什么、说到哪儿"
        :rows="2"
        maxlength="2000"
        data-testid="todo-detail"
      />

      <div class="grid grid-cols-2 gap-2.5">
        <KInput
          v-model="dueDate"
          label="截止日"
          type="date"
          tabular
          data-testid="todo-due"
        />
        <KSelect
          :model-value="personId"
          label="关联的人"
          :options="personOptions"
          data-testid="todo-person"
          @update:model-value="(v) => { personId = typeof v === 'number' ? v : 0 }"
        />
      </div>

      <div>
        <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">提醒</div>
        <KSegmented
          :model-value="policy"
          :options="policyOptions"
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
        v-if="isEdit && (loadingReminders || plannedReminders.length)"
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

      <p class="text-[12px] leading-relaxed text-ink-3">
        提醒要手机收得到，得先在「设置 → 提醒与推送」里配通道；没配也会记在今日页。
      </p>
    </div>

    <template #footer>
      <KButton
        v-if="isEdit"
        variant="text"
        class="!text-seal"
        :loading="deleting"
        :disabled="deleting"
        @click="askRemove"
      >
        删除
      </KButton>
      <KButton variant="line" class="flex-1" @click="emit('update:show', false)">
        取消
      </KButton>
      <KButton
        variant="primary"
        class="flex-1"
        data-testid="todo-save"
        :loading="saving"
        :disabled="saving"
        @click="save"
      >
        保存
      </KButton>
    </template>
  </KSheet>
</template>
