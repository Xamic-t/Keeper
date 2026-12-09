<script setup lang="ts">
/**
 * 待办编辑抽屉（`docs/50` B2/B3/E2/E3）。
 *
 * 为什么是抽屉不是整页：今日页是"边看边勾"的清单，编辑要做到**不离开清单**；
 * 新建/编辑共用同一套字段，所以 `task` 为 null = 新建。
 *
 * 提醒策略（E3）刻意做成"选择 + 提前天数"，不做 rrule 文本框：
 * 用户在手机上填不出 `FREQ=WEEKLY;BYDAY=MO`，能点就行。
 */
import { computed, ref, watch } from 'vue'
import {
  NAlert,
  NButton,
  NCheckbox,
  NCheckboxGroup,
  NDatePicker,
  NDrawer,
  NDrawerContent,
  NInput,
  NInputNumber,
  NPopconfirm,
  NSelect,
  useMessage,
} from 'naive-ui'

import { api } from '@/api/client'
import type { PersonListItem, RemindPolicy, TaskItem, TodoOut } from '@/api/types'
import { inputTestId } from '@/lib/testid'

const props = defineProps<{
  show: boolean
  /** null = 新建；有值 = 改这条 */
  task: TaskItem | null
}>()

const emit = defineEmits<{
  (event: 'update:show', value: boolean): void
  (event: 'saved'): void
}>()

const message = useMessage()

const title = ref('')
const detail = ref('')
const dueDate = ref<string | null>(null)
const personId = ref<number | null>(null)
const policy = ref<RemindPolicy>('once')
const offsets = ref<number[]>([0])
const extraOffset = ref<number | null>(null)

const saving = ref(false)
const deleting = ref(false)
const error = ref('')

const persons = ref<PersonListItem[]>([])
const personOptions = computed(() => [
  { label: '不归属任何人', value: 0 },
  ...persons.value.map((item) => ({ label: item.nickname, value: item.id })),
])

const policyOptions: { label: string; value: RemindPolicy }[] = [
  { label: '不提醒', value: 'none' },
  { label: '到点提醒一次', value: 'once' },
  { label: '每天提醒（直到做完）', value: 'daily' },
  { label: '每周提醒（最多 4 次）', value: 'weekly' },
  { label: '自定义提前天数', value: 'custom' },
]

const PRESET_OFFSETS = [
  { label: '当天', value: 0 },
  { label: '提前 1 天', value: 1 },
  { label: '提前 3 天', value: 3 },
  { label: '提前 7 天', value: 7 },
]

const showsOffsets = computed(() => policy.value === 'once' || policy.value === 'custom')
const isEdit = computed(() => props.task !== null && props.task.type === 'todo')

function reset() {
  const task = props.task
  if (task && task.type === 'todo') {
    title.value = task.title
    detail.value = task.detail ?? ''
    dueDate.value = task.due ?? null
    personId.value = task.person_id ?? 0
    policy.value = task.remind_policy ?? 'once'
    offsets.value = task.remind_offsets?.length ? [...task.remind_offsets] : [0]
  } else {
    title.value = ''
    detail.value = ''
    // 新建默认落在今天：今日页加的待办，十有八九是今天要做
    dueDate.value = new Date().toISOString().slice(0, 10)
    personId.value = 0
    policy.value = 'once'
    offsets.value = [0]
  }
  extraOffset.value = null
  error.value = ''
}

async function loadPersons() {
  try {
    persons.value = await api.get<PersonListItem[]>('/persons', { page: 1, size: 100 })
  } catch {
    persons.value = []
  }
}

watch(
  () => props.show,
  (open) => {
    if (!open) return
    reset()
    void loadPersons()
  },
)

function resolvedOffsets(): number[] {
  const merged = [...offsets.value]
  if (extraOffset.value !== null && extraOffset.value >= 0) merged.push(Number(extraOffset.value))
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
    message.success(isEdit.value ? '已保存' : '已加到今日')
    emit('update:show', false)
    emit('saved')
  } catch (err) {
    error.value = err instanceof Error ? err.message : '没保存上'
  } finally {
    saving.value = false
  }
}

async function remove() {
  if (deleting.value || !props.task?.source_id) return
  deleting.value = true
  error.value = ''
  try {
    await api.delete(`/todos/${props.task.source_id}`)
    message.success('已删除')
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
  <NDrawer
    :show="show"
    :width="420"
    placement="right"
    @update:show="emit('update:show', $event)"
  >
    <NDrawerContent :title="isEdit ? '改待办' : '新建待办'" closable>
      <div class="space-y-3">
        <NAlert v-if="error" type="error" class="rounded-md text-sm">{{ error }}</NAlert>

        <label class="block text-xs text-ink-soft">标题</label>
        <NInput
          v-model:value="title"
          placeholder="要做什么"
          :input-props="inputTestId('todo-title')"
          maxlength="200"
        />

        <label class="block text-xs text-ink-soft">备注（可空）</label>
        <NInput
          v-model:value="detail"
          type="textarea"
          placeholder="要带什么、说到哪儿"
          :autosize="{ minRows: 2, maxRows: 4 }"
          :input-props="inputTestId('todo-detail')"
          maxlength="2000"
        />

        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="block text-xs text-ink-soft">哪天</label>
            <NDatePicker
              v-model:formatted-value="dueDate"
              type="date"
              value-format="yyyy-MM-dd"
              class="w-full"
              data-testid="todo-due"
            />
          </div>
          <div>
            <label class="block text-xs text-ink-soft">归谁</label>
            <NSelect
              v-model:value="personId"
              :options="personOptions"
              data-testid="todo-person"
            />
          </div>
        </div>

        <label class="block text-xs text-ink-soft">提醒</label>
        <NSelect v-model:value="policy" :options="policyOptions" data-testid="todo-policy" />

        <template v-if="showsOffsets">
          <p class="text-xs text-ink-soft">提前几天提醒（可多选，最多 5 个）</p>
          <NCheckboxGroup v-model:value="offsets">
            <div class="flex flex-wrap gap-x-4 gap-y-2">
              <NCheckbox
                v-for="item in PRESET_OFFSETS"
                :key="item.value"
                :value="item.value"
                :label="item.label"
              />
            </div>
          </NCheckboxGroup>
          <div class="flex items-center gap-2">
            <span class="text-xs text-ink-soft">再加提前</span>
            <NInputNumber
              v-model:value="extraOffset"
              :min="0"
              :max="60"
              size="small"
              class="w-24"
              data-testid="todo-extra-offset"
            />
            <span class="text-xs text-ink-soft">天</span>
          </div>
        </template>

        <p class="pt-1 text-xs text-ink-soft">
          提醒要手机收得到，得先在「设置 → 提醒与推送」里配通道；没配也会记在今日页。
        </p>
      </div>

      <template #footer>
        <div class="flex w-full items-center justify-between">
          <NPopconfirm
            v-if="isEdit"
            positive-text="确定删除"
            negative-text="取消"
            @positive-click="remove"
          >
            <template #trigger>
              <NButton quaternary :loading="deleting" :disabled="deleting">删除</NButton>
            </template>
            删掉这条待办？删了没法恢复。
          </NPopconfirm>
          <span v-else />
          <div class="flex gap-2">
            <NButton quaternary @click="emit('update:show', false)">取消</NButton>
            <NButton
              type="primary"
              data-testid="todo-save"
              :loading="saving"
              :disabled="saving"
              @click="save"
            >
              保存
            </NButton>
          </div>
        </div>
      </template>
    </NDrawerContent>
  </NDrawer>
</template>
