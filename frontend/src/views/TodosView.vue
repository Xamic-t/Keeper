<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  NAlert,
  NButton,
  NCard,
  NCollapse,
  NCollapseItem,
  NDatePicker,
  NInput,
  NSelect,
  NSpin,
  NTag,
  NCheckbox,
} from 'naive-ui'

import { api } from '@/api/client'
import type { PersonListItem, TodoOut } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import { inputTestId } from '@/lib/testid'

const todos = ref<TodoOut[]>([])
const persons = ref<PersonListItem[]>([])
const loading = ref(true)
const creating = ref(false)
/** 出错要说话。以前这里没有 catch，接口一错就是静默白屏（评审 P3-1）。 */
const error = ref('')

// 新建表单：后端一直支持 due_date / person_id / detail，界面以前只给了标题
const title = ref('')
const dueDate = ref('')
const personId = ref<number | ''>('')
const detail = ref('')
const showMore = ref(false)

/** NCollapse 用数组受控，这里把它桥接回原来的 showMore 布尔，create() 里的重置不用改。 */
const expandedNames = computed<string[]>({
  get: () => (showMore.value ? ['more'] : []),
  set: (names) => {
    showMore.value = names.includes('more')
  },
})

/** 「不指定」保留成 value '' 的选项，personId 的 number | '' 语义完全不动。 */
const personSelectOptions = computed(() => [
  { label: '不指定', value: '' },
  ...persons.value.map((person) => ({ label: person.nickname, value: person.id })),
])

/**
 * NDatePicker 默认用时间戳受控，这里桥接回 dueDate 的 YYYY-MM-DD 字符串。
 * 全程用本地时间 getter（不能用 toISOString，那是 UTC，晚上会差一天），
 * 这样 dueDate 的声明、create() 里 `dueDate.value || null` 的契约都不用动。
 */
const dueDateModel = computed<number | null>({
  get: () => (dueDate.value ? new Date(`${dueDate.value}T00:00:00`).getTime() : null),
  set: (value) => {
    if (value === null) {
      dueDate.value = ''
      return
    }
    const at = new Date(value)
    const pad = (n: number) => String(n).padStart(2, '0')
    dueDate.value = `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`
  },
})

function fail(err: unknown, fallback: string) {
  error.value = err instanceof Error ? err.message : fallback
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    todos.value = await api.get<TodoOut[]>('/todos', { status: 'open' })
  } catch (err) {
    fail(err, '待办没取到，刷新试试')
  } finally {
    loading.value = false
  }
}

async function loadPersons() {
  try {
    const payload = await api.raw<{ data: PersonListItem[] }>('/persons?size=100')
    persons.value = payload.data
  } catch {
    // 人物列表拿不到不影响记待办，静默即可
    persons.value = []
  }
}

async function create() {
  if (!title.value.trim() || creating.value) return
  creating.value = true
  error.value = ''
  try {
    await api.post('/todos', {
      title: title.value.trim(),
      // 空字符串不能发给后端（due_date 要 null 或 YYYY-MM-DD）
      due_date: dueDate.value || null,
      person_id: personId.value === '' ? null : personId.value,
      detail: detail.value.trim() || null,
    })
    title.value = ''
    dueDate.value = ''
    personId.value = ''
    detail.value = ''
    showMore.value = false
    await load()
  } catch (err) {
    fail(err, '没加成功')
  } finally {
    creating.value = false
  }
}

async function toggle(todo: TodoOut) {
  error.value = ''
  try {
    await api.patch(`/todos/${todo.id}`, { status: 'done' })
    await load()
  } catch (err) {
    fail(err, '勾选没保存')
  }
}

async function remove(todo: TodoOut) {
  error.value = ''
  try {
    await api.delete(`/todos/${todo.id}`)
    await load()
  } catch (err) {
    fail(err, '没删掉')
  }
}

function personName(id: number | null) {
  if (id === null) return ''
  return persons.value.find((item) => item.id === id)?.nickname ?? ''
}

/** 本地今天，格式 YYYY-MM-DD。不能用 toISOString()，那是 UTC，晚上会差一天。 */
function todayString() {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

/** 今天/明天/逾期，比裸日期好读 */
function dueLabel(due: string | null) {
  if (!due) return ''
  const todayText = todayString()
  if (due === todayText) return '今天'
  const tomorrow = new Date()
  tomorrow.setDate(tomorrow.getDate() + 1)
  const pad = (n: number) => String(n).padStart(2, '0')
  const tomorrowText = `${tomorrow.getFullYear()}-${pad(tomorrow.getMonth() + 1)}-${pad(
    tomorrow.getDate(),
  )}`
  if (due === tomorrowText) return '明天'
  return due < todayText ? `逾期 · ${due}` : due
}

/** 逾期 tag 交给 NTag 的 type 表达，不再返回拼好的 class 字符串。 */
function dueTagType(due: string | null): 'default' | 'error' {
  return due && due < todayString() ? 'error' : 'default'
}

onMounted(async () => {
  await Promise.all([load(), loadPersons()])
})
</script>

<template>
  <div class="mx-auto max-w-2xl">
    <PageHeader title="待办" subtitle="想到什么记什么" />

    <form class="mb-4 space-y-2" @submit.prevent="create">
      <div class="flex gap-2">
        <NInput
          v-model:value="title"
          class="min-w-0 flex-1"
          placeholder="要做什么？"
          maxlength="200"
          :input-props="inputTestId('todo-title-input')"
        />
        <NButton
          type="primary"
          attr-type="submit"
          class="shrink-0"
          :disabled="creating"
          :loading="creating"
        >
          添加
        </NButton>
      </div>
    </form>

    <NCollapse v-model:expanded-names="expandedNames" display-directive="if" class="mb-4">
      <NCollapseItem :title="showMore ? '收起' : '加截止日 / 挂人 / 备注'" name="more">
        <NCard class="space-y-2 p-3" :content-style="{ padding: 0 }">
          <label class="block text-xs text-ink-soft">
            截止日
            <NDatePicker v-model:value="dueDateModel" type="date" class="mt-1 w-full" />
          </label>
          <label class="block text-xs text-ink-soft">
            跟谁有关
            <NSelect v-model:value="personId" :options="personSelectOptions" class="mt-1" />
          </label>
          <label class="block text-xs text-ink-soft">
            备注
            <NInput v-model:value="detail" class="mt-1 w-full" maxlength="2000" placeholder="可空" />
          </label>
        </NCard>
      </NCollapseItem>
    </NCollapse>

    <NAlert v-if="error" type="error" class="mb-4 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">
      {{ error }}
    </NAlert>

    <div v-if="loading" class="flex items-center gap-2 text-sm text-ink-soft">
      <NSpin size="small" /> 加载中…
    </div>

    <NCard v-else-if="todos.length" :content-style="{ padding: 0 }">
      <div class="divide-y divide-border">
        <div
          v-for="todo in todos"
          :key="todo.id"
          class="flex items-center gap-3 px-4 py-3"
          data-testid="todo-row"
        >
          <NCheckbox
            class="shrink-0"
            :checked="false"
            :aria-label="`完成：${todo.title}`"
            @update:checked="toggle(todo)"
          />
          <div class="min-w-0 flex-1">
            <div class="text-sm">{{ todo.title }}</div>
            <div v-if="todo.detail" class="truncate text-xs text-ink-soft">{{ todo.detail }}</div>
            <div v-if="todo.ai_reason" class="truncate text-xs text-ink-soft">
              依据：{{ todo.ai_reason }}
            </div>
            <div class="mt-1 flex flex-wrap items-center gap-2">
              <NTag v-if="todo.due_date" size="small" :type="dueTagType(todo.due_date)">
                {{ dueLabel(todo.due_date) }}
              </NTag>
              <RouterLink
                v-if="todo.person_id"
                :to="{ name: 'person', params: { id: todo.person_id } }"
                class="hover:text-accent"
              >
                <NTag size="small">{{ personName(todo.person_id) || '看档案' }}</NTag>
              </RouterLink>
            </div>
          </div>
          <NButton
            quaternary
            size="tiny"
            class="text-xs text-ink-soft hover:text-accent-deep"
            @click="remove(todo)"
          >
            删除
          </NButton>
        </div>
      </div>
    </NCard>

    <EmptyState v-else title="没有待办" hint="今天的事都做完了" />
  </div>
</template>
