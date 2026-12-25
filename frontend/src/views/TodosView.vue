<script setup lang="ts">
/**
 * 待办清单页（Keeper v1.1.2）：
 * 与「今日」「日历」共享 useScheduleStore() 与 ScheduleEditSheet，三端双向即时同步，
 * 同时保留 `/todos` 路由与「去今日」快捷入口（兼容既有导航与 E2E）。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import type { TodoOut } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import ScheduleEditSheet from '@/components/ScheduleEditSheet.vue'
import { formatRruleZh } from '@/lib/recurrence'
import { localTodayString, useScheduleStore } from '@/stores/schedule'
import { KButton, KCheck, KEmpty, KIcon, KSegmented, KSpinner, useToast } from '@/ui'

type TodoFilter = 'all' | 'due' | 'recurring' | 'done'

const FILTER_OPTIONS = [
  { label: '未完成', value: 'all' },
  { label: '今日与逾期', value: 'due' },
  { label: '重复待办', value: 'recurring' },
  { label: '已完成', value: 'done' },
]

const router = useRouter()
const schedule = useScheduleStore()
const toast = useToast()

const filter = ref<TodoFilter>('all')
const sheetOpen = ref(false)
const editingTodo = ref<TodoOut | null>(null)
const busyIds = ref<Set<number>>(new Set())

const todayIso = localTodayString()

const filteredTodos = computed<TodoOut[]>(() => {
  if (filter.value === 'done') return schedule.doneTodos
  const list = schedule.openTodos
  if (filter.value === 'due') {
    return list.filter((t) => t.due_date !== null && t.due_date <= todayIso)
  }
  if (filter.value === 'recurring') {
    return list.filter((t) => Boolean(t.rrule || t.parent_todo_id))
  }
  return list
})

const summary = computed(() => {
  if (schedule.todosLoading && !schedule.todosLoaded) return '正在加载…'
  const count = schedule.openTodos.length
  if (count === 0) return '现在没有未完成的待办'
  const overdue = schedule.overdueCount
  return overdue > 0
    ? `共 ${count} 条未完成 · 其中 ${overdue} 条逾期`
    : `共 ${count} 条未完成，与「今日」「日历」实时同步`
})

function dueBadge(due: string | null): { text: string; urgent: boolean } | null {
  if (!due) return null
  if (due < todayIso) return { text: `逾期 · ${due}`, urgent: true }
  if (due === todayIso) return { text: '今天', urgent: true }
  return { text: due, urgent: false }
}

function openCreate() {
  editingTodo.value = null
  sheetOpen.value = true
}

function openEdit(todo: TodoOut) {
  editingTodo.value = todo
  sheetOpen.value = true
}

async function toggleComplete(todo: TodoOut) {
  if (busyIds.value.has(todo.id)) return
  const nextBusy = new Set(busyIds.value)
  nextBusy.add(todo.id)
  busyIds.value = nextBusy
  const willBeDone = todo.status !== 'done'
  try {
    const updated = await schedule.completeTodo(todo.id, willBeDone)
    if (willBeDone) {
      if (updated.next_todo?.due_date) {
        toast.success(`已完成 · 已生成下次（${updated.next_todo.due_date}）`)
      } else {
        toast.success('已完成')
      }
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    const cleaned = new Set(busyIds.value)
    cleaned.delete(todo.id)
    busyIds.value = cleaned
  }
}

onMounted(() => {
  void schedule.loadTodos().catch(() => undefined)
})
</script>

<template>
  <div class="mx-auto max-w-[720px] space-y-5">
    <PageHeader title="待办" :subtitle="summary">
      <template #action>
        <div class="flex items-center gap-1.5">
          <KButton
            variant="line"
            size="sm"
            data-testid="todos-go-today"
            @click="router.push({ name: 'today' })"
          >
            去今日
          </KButton>
          <KButton variant="line" size="sm" @click="router.push({ name: 'calendar' })">
            看日历
          </KButton>
          <KButton variant="primary" size="sm" data-testid="todos-new-btn" @click="openCreate">
            <KIcon name="plus" :size="14" :stroke-width="2.2" />
            <span>新建</span>
          </KButton>
        </div>
      </template>
    </PageHeader>

    <KSegmented
      :model-value="filter"
      :options="FILTER_OPTIONS"
      full-width
      data-testid="todos-filter"
      @update:model-value="(v) => { filter = v as TodoFilter }"
    />

    <div
      v-if="schedule.todosLoading && !schedule.todosLoaded"
      class="flex items-center justify-center gap-2 border-t border-b border-line py-10 text-[13.5px] text-ink-3"
    >
      <KSpinner size="sm" />
      <span>正在加载待办…</span>
    </div>

    <div
      v-else-if="filteredTodos.length"
      class="divide-y divide-line border-t border-b border-line bg-surface"
      data-testid="todos-list"
    >
      <div
        v-for="todo in filteredTodos"
        :key="todo.id"
        class="flex items-start gap-3 px-4 py-3.5"
        :data-testid="`todos-item-${todo.id}`"
      >
        <KCheck
          :model-value="todo.status === 'done'"
          :disabled="busyIds.has(todo.id)"
          :aria-label="todo.status === 'done' ? `取消完成：${todo.title}` : `完成：${todo.title}`"
          @update:model-value="toggleComplete(todo)"
        />
        <button
          type="button"
          class="min-w-0 flex-1 text-left"
          @click="openEdit(todo)"
        >
          <div
            class="text-[15px] leading-snug"
            :class="todo.status === 'done' ? 'text-ink-3 line-through' : 'font-medium text-ink'"
          >
            {{ todo.title }}
          </div>
          <div class="num mt-0.5 flex flex-wrap items-center gap-x-2 text-[12.5px] text-ink-3">
            <span
              v-if="dueBadge(todo.due_date)"
              :class="dueBadge(todo.due_date)?.urgent && todo.status !== 'done' ? 'font-medium text-seal' : ''"
            >
              {{ dueBadge(todo.due_date)?.text }}
            </span>
            <span v-else>未设日期</span>
            <span v-if="todo.due_time">{{ todo.due_time }}</span>
            <span v-if="todo.rrule">
              {{ formatRruleZh(todo.rrule, { lunar: todo.lunar, recur_end_on: todo.recur_end_on }) }}
            </span>
          </div>
          <p v-if="todo.detail" class="mt-1 line-clamp-1 text-[12.5px] text-ink-2">
            {{ todo.detail }}
          </p>
        </button>
      </div>
    </div>

    <div v-else class="border-t border-b border-line py-10">
      <KEmpty
        :title="filter === 'done' ? '本次还没有已完成的待办' : '当前分组没有待办'"
        description="点右上角「新建」添加待办，改动会即时同步到「今日」和「日历」。"
      />
    </div>

    <ScheduleEditSheet
      v-model:open="sheetOpen"
      initial-kind="todo"
      :initial-date="todayIso"
      :editing-todo="editingTodo"
    />
  </div>
</template>
