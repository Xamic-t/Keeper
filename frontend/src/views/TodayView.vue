<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import type { PerceptionDecisionOut, RawInputOut, TaskItem, TodoOut } from '@/api/types'
import { v110Api } from '@/api/v110'
import AutoUpdateBanner from '@/components/AutoUpdateBanner.vue'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import PageHeader from '@/components/PageHeader.vue'
import ScheduleEditSheet from '@/components/ScheduleEditSheet.vue'
import CooldownInquiryCard from '@/components/perception/CooldownInquiryCard.vue'
import PerceptionTierCard from '@/components/perception/PerceptionTierCard.vue'
import SilentWatchDrawer from '@/components/perception/SilentWatchDrawer.vue'
import { formatRruleZh } from '@/lib/recurrence'
import { localTodayString, useScheduleStore } from '@/stores/schedule'
import { useTodayStore } from '@/stores/today'
import { useTodayBadgeStore } from '@/stores/todayBadge'
import { KButton, KCheck, KEmpty, KIcon, KSkeleton, useToast } from '@/ui'

const TodoTemplatesSheet = defineAsyncComponent(
  () => import('@/components/TodoTemplatesSheet.vue'),
)
const FollowupScriptSheet = defineAsyncComponent(
  () => import('@/components/person/FollowupScriptSheet.vue'),
)
const followupTarget = ref<{ id: number; name: string } | null>(null)
function openFollowupFromPerception(item: PerceptionDecisionOut) {
  followupTarget.value = { id: item.person_id, name: item.nickname }
}

const router = useRouter()
const toast = useToast()
const todayBadge = useTodayBadgeStore()
const todayStore = useTodayStore()
const schedule = useScheduleStore()

const view = computed(() => todayStore.view)
const perceptionItems = ref<PerceptionDecisionOut[]>([])
const silentWatchCount = ref(0)
const perceptionBusyId = ref<number | null>(null)
const latestAutoBatch = ref<{ logId: number; count: number } | null>(null)

const drawerOpen = ref(false)
const templatesOpen = ref(false)
const templatesMounted = ref(false)
const editingTodo = ref<TodoOut | TaskItem | null>(null)
const loading = ref(todayStore.view === null)
const error = ref('')

const badCaseOpen = ref(false)
const badCaseTarget = ref({
  sourceChannel: 'reminder' as 'reminder' | 'extract',
  rawInput: '',
  rawOutput: '',
})

const inFlightKeys = ref<Set<string>>(new Set())
const showDone = ref(false)
const ONBOARDING_DISMISS_KEY = 'keeper-onboarding-dismissed'
const onboardingDismissed = ref(window.localStorage.getItem(ONBOARDING_DISMISS_KEY) === '1')

const showOnboarding = computed(
  () => Boolean(view.value?.onboarding?.show) && !onboardingDismissed.value,
)

function dismissOnboarding() {
  onboardingDismissed.value = true
  window.localStorage.setItem(ONBOARDING_DISMISS_KEY, '1')
}

const todayIso = localTodayString()

const todayOverline = computed(() => {
  const now = new Date()
  const days = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六']
  return `${now.getMonth() + 1}月${now.getDate()}日 · ${days[now.getDay()]}`
})

const t1Items = computed(() =>
  perceptionItems.value.filter((item) => item.tier === 'T1' && item.action !== 'T3_INQUIRY'),
)
const t2Items = computed(() =>
  perceptionItems.value.filter((item) => item.tier === 'T2' && item.action !== 'T3_INQUIRY'),
)
const t3InquiryItems = computed(() =>
  perceptionItems.value.filter((item) => item.action === 'T3_INQUIRY'),
)
const t3CareItems = computed(() =>
  perceptionItems.value.filter((item) => item.tier === 'T3' && item.action !== 'T3_INQUIRY'),
)

function keyOf(task: { type: string; source_id: number | null }) {
  return `${task.type}-${task.source_id}`
}

function isTaskDone(task: TaskItem): boolean {
  if (!task.source_id) return false
  if (task.type === 'todo') return schedule.completedTodoIds.has(task.source_id)
  return schedule.completedReminderIds.has(task.source_id)
}

/** 融合 scheduleStore 最新详情（due_time / rrule / lunar 等 v1.1.2 字段） */
function enrichedTask(task: TaskItem): TaskItem {
  if (task.type !== 'todo' || !task.source_id) return task
  const full = schedule.findTodo(task.source_id)
  if (!full) return task
  return {
    ...task,
    title: full.title,
    due: full.due_date,
    due_time: full.due_time !== undefined ? full.due_time : (task.due_time ?? null),
    rrule: full.rrule !== undefined ? full.rrule : (task.rrule ?? null),
    lunar: full.lunar !== undefined ? full.lunar : (task.lunar ?? false),
    recur_end_on: full.recur_end_on !== undefined ? full.recur_end_on : (task.recur_end_on ?? null),
    parent_todo_id:
      full.parent_todo_id !== undefined ? full.parent_todo_id : (task.parent_todo_id ?? null),
    detail: full.detail,
    remind_policy: full.remind_policy,
    remind_offsets: full.remind_offsets,
  }
}

const openReminders = computed(() =>
  (view.value?.tasks ?? []).filter((t) => t.type === 'reminder' && !isTaskDone(t)),
)

const openTodos = computed(() =>
  (view.value?.tasks ?? [])
    .filter((t) => t.type === 'todo' && !isTaskDone(t))
    .map(enrichedTask),
)

const doneTodos = computed(() =>
  (view.value?.tasks ?? [])
    .filter((t) => t.type === 'todo' && isTaskDone(t))
    .map(enrichedTask),
)

const summaryLine = computed(() => {
  const total =
    perceptionItems.value.length + openReminders.value.length + openTodos.value.length
  if (total === 0) return '今天没有迫切要联系或处理的事。'
  const parts: string[] = []
  if (perceptionItems.value.length > 0) parts.push(`${perceptionItems.value.length} 条关系感知`)
  if (openReminders.value.length > 0) parts.push(`${openReminders.value.length} 条日历提醒`)
  if (openTodos.value.length > 0) parts.push(`${openTodos.value.length} 件待办`)
  return parts.join(' · ')
})

function dueInfo(due: string | null): { text: string; urgent: boolean } | null {
  if (!due) return null
  const at = new Date(`${due}T00:00:00`)
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const diff = Math.round((at.getTime() - today.getTime()) / 86400000)
  if (diff === 0) return { text: '今天', urgent: true }
  if (diff === 1) return { text: '明天', urgent: false }
  if (diff < 0) return { text: `逾期 ${-diff} 天`, urgent: true }
  return { text: `${at.getMonth() + 1}-${String(at.getDate()).padStart(2, '0')}`, urgent: false }
}

async function loadToday(opts?: { silent?: boolean }) {
  const showLoader = !opts?.silent && view.value === null
  if (showLoader) loading.value = true
  try {
    const data = await todayStore.fetchToday()
    todayBadge.syncFromToday(data, schedule.completedTodoIds, schedule.completedReminderIds)
    const hasMissingTodo = data.tasks.some(
      (t) => t.type === 'todo' && t.source_id !== null && !schedule.findTodo(t.source_id),
    )
    if (hasMissingTodo) {
      void schedule.loadTodos({ force: true }).catch(() => undefined)
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '今日数据没取到，刷新试试'
  } finally {
    loading.value = false
  }
}

async function loadPerception() {
  try {
    const data = await v110Api.getTodayPerception()
    perceptionItems.value = data.items ?? []
    silentWatchCount.value = data.silent_watch_count ?? 0
  } catch {
    // 需求感知异常不阻断独立日历与待办主区
  }
}

async function loadLatestAutoBatch() {
  try {
    const inputs: RawInputOut[] = await v110Api.listRawInputs(10)
    const hit = inputs.find(
      (r) =>
        r.status === 'done' &&
        typeof r.extraction_log_id === 'number' &&
        (r.auto_applied_count ?? 0) > 0,
    )
    if (hit && hit.extraction_log_id) {
      const dismissedKey = `keeper-autoupdate-dismissed-${hit.extraction_log_id}`
      if (window.localStorage.getItem(dismissedKey) !== '1') {
        latestAutoBatch.value = {
          logId: hit.extraction_log_id,
          count: hit.auto_applied_count ?? 1,
        }
      }
    }
  } catch {
    // 非阻断提示条，静默失败
  }
}

function removePerceptionLocal(personId: number) {
  perceptionItems.value = perceptionItems.value.filter((item) => item.person_id !== personId)
}

async function handlePerceptionDone(item: PerceptionDecisionOut) {
  perceptionBusyId.value = item.person_id
  try {
    await v110Api.respondPerception(item.person_id, 'done')
    removePerceptionLocal(item.person_id)
    toast.success('已处理')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    perceptionBusyId.value = null
  }
}

async function handlePerceptionIgnore(item: PerceptionDecisionOut) {
  perceptionBusyId.value = item.person_id
  try {
    await v110Api.respondPerception(item.person_id, 'ignore')
    removePerceptionLocal(item.person_id)
    toast.info('已忽略，近期降低打扰频率')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    perceptionBusyId.value = null
  }
}

async function handlePerceptionToTodo(item: PerceptionDecisionOut) {
  perceptionBusyId.value = item.person_id
  try {
    await schedule.createTodo(
      {
        title: item.headline || `联系${item.nickname}`,
        person_id: item.person_id,
        detail: item.script || item.suggestion || undefined,
      },
      { personNickname: item.nickname },
    )
    await v110Api.respondPerception(item.person_id, 'to_todo')
    removePerceptionLocal(item.person_id)
    toast.success('已转为待办')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '转待办失败')
  } finally {
    perceptionBusyId.value = null
  }
}

async function handleInquiryToTodo(payload: { personId: number; nickname: string; title: string }) {
  try {
    await schedule.createTodo(
      {
        title: payload.title,
        person_id: payload.personId,
      },
      { personNickname: payload.nickname },
    )
    await v110Api.respondPerception(payload.personId, 'to_todo')
    removePerceptionLocal(payload.personId)
    toast.success('已转为待办')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '转待办失败')
  }
}

function handleMovedToSilent(personId: number) {
  removePerceptionLocal(personId)
  silentWatchCount.value += 1
}

function handleUnwatched() {
  silentWatchCount.value = Math.max(0, silentWatchCount.value - 1)
}

function openBadCaseFromPerception(item: PerceptionDecisionOut) {
  badCaseTarget.value = {
    sourceChannel: 'reminder',
    rawInput: `${item.nickname} · ${(item.reasons ?? []).join('；')}`,
    rawOutput: `${item.headline} ${item.script}`.trim(),
  }
  badCaseOpen.value = true
}

function openBadCaseFromBanner(payload: { rawInput: string; rawOutput: string }) {
  badCaseTarget.value = {
    sourceChannel: 'extract',
    rawInput: payload.rawInput,
    rawOutput: payload.rawOutput,
  }
  badCaseOpen.value = true
}

function onAutoBatchDismissed(logId: number) {
  window.localStorage.setItem(`keeper-autoupdate-dismissed-${logId}`, '1')
  latestAutoBatch.value = null
}

function onAutoBatchRevoked() {
  latestAutoBatch.value = null
  void loadPerception()
}

async function toggleDone(task: TaskItem) {
  if (!task.source_id) return
  const key = keyOf(task)
  if (inFlightKeys.value.has(key)) return

  const wasDone = isTaskDone(task)
  if (wasDone && task.type !== 'todo') return

  inFlightKeys.value = new Set(inFlightKeys.value).add(key)

  try {
    if (task.type === 'todo') {
      const updated = await schedule.completeTodo(task.source_id, !wasDone)
      if (!wasDone) {
        if (updated.next_todo?.due_date) {
          toast.success(`已完成 · 已生成下次（${updated.next_todo.due_date}）`)
        } else {
          toast.success('已完成')
        }
      }
    } else {
      await schedule.completeReminder(task.source_id)
      toast.success('已处理')
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    const nextFlight = new Set(inFlightKeys.value)
    nextFlight.delete(key)
    inFlightKeys.value = nextFlight
  }
}

function openCreate() {
  editingTodo.value = null
  drawerOpen.value = true
}

function openTemplates() {
  templatesMounted.value = true
  templatesOpen.value = true
}

function openEdit(task: TaskItem) {
  if (task.type !== 'todo') return
  editingTodo.value = schedule.findTodo(task.source_id) ?? task
  drawerOpen.value = true
}

/**
 * FLIP 离场前锁定元素当前几何位置与宽度，
 * 避免 position: absolute 造成行宽塌陷或页面滚动跳动。
 */
function onBeforeListLeave(el: Element) {
  const htmlEl = el as HTMLElement
  const { width } = htmlEl.getBoundingClientRect()
  htmlEl.style.top = `${htmlEl.offsetTop}px`
  htmlEl.style.left = `${htmlEl.offsetLeft}px`
  htmlEl.style.width = `${width}px`
}

function onCleanListLeave(el: Element) {
  const htmlEl = el as HTMLElement
  htmlEl.style.top = ''
  htmlEl.style.left = ''
  htmlEl.style.width = ''
}

onMounted(() => {
  void loadToday()
  void schedule.loadTodos().catch(() => undefined)
  void loadPerception()
  void loadLatestAutoBatch()
})
</script>

<template>
  <div class="mx-auto max-w-[720px] space-y-5">
    <PageHeader :overline="todayOverline" title="今日" :subtitle="summaryLine">
      <template #action>
        <div class="flex items-center gap-1.5">
          <button
            type="button"
            class="k-tactile inline-flex h-[44px] items-center rounded-[var(--radius-sm)] px-2.5 text-[13px] text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
            data-testid="today-manage-templates"
            @click="openTemplates"
          >
            模板
          </button>
          <button
            type="button"
            class="k-tactile inline-flex h-[40px] items-center gap-1 rounded-full bg-[var(--accent-soft)] px-3.5 text-[13.5px] font-semibold text-[var(--accent)] hover:opacity-85"
            data-testid="today-new-todo"
            @click="openCreate"
          >
            <KIcon name="plus" :size="15" :stroke-width="2.2" />
            <span>待办</span>
          </button>
        </div>
      </template>
    </PageHeader>

    <div
      v-if="error"
      role="alert"
      class="rounded-[var(--radius-md)] bg-[var(--semantic-warning-soft)] px-4 py-2.5 text-[13.5px] text-[var(--semantic-warning)]"
    >
      {{ error }}
    </div>

    <!-- 单行轻提示（替代旧重开箱卡） -->
    <div
      v-if="showOnboarding"
      class="flex items-center justify-between gap-3 rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 py-2.5 text-[13px] shadow-[var(--shadow-card)]"
    >
      <span class="text-[var(--text-secondary)]">
        先
        <button
          type="button"
          class="font-medium text-[var(--accent)] hover:underline"
          @click="router.push({ name: 'persons', query: { import: '1' } })"
        >
          导入老客表
        </button>
        或去投喂一张聊天截图，AI 会自动帮你建档。
      </span>
      <button
        type="button"
        class="shrink-0 text-[12px] text-[var(--text-tertiary)] hover:text-[var(--text-primary)]"
        @click="dismissOnboarding"
      >
        知道了
      </button>
    </div>

    <!-- 轻量自动更新撤销条（替代旧 pending 印章审批卡） -->
    <AutoUpdateBanner
      v-if="latestAutoBatch"
      :log-id="latestAutoBatch.logId"
      :count="latestAutoBatch.count"
      @revoked="onAutoBatchRevoked"
      @dismissed="onAutoBatchDismissed"
      @report="openBadCaseFromBanner"
    />

    <KSkeleton v-if="loading" variant="today" />

    <div v-else class="k-fade-in space-y-6">
      <!-- 1. 需求感知分档流：T1 > T2 > T3（降温确认卡） -->
      <section v-if="t1Items.length" class="space-y-2.5" data-testid="today-tier-t1">
        <div class="type-caption px-1 text-[var(--semantic-urgent)]">优先关心 · T1</div>
        <PerceptionTierCard
          v-for="item in t1Items"
          :key="`p-${item.person_id}`"
          :item="item"
          :busy="perceptionBusyId === item.person_id"
          @done="handlePerceptionDone"
          @to-todo="handlePerceptionToTodo"
          @ignore="handlePerceptionIgnore"
          @report="openBadCaseFromPerception"
          @script="openFollowupFromPerception"
        />
      </section>

      <section v-if="t2Items.length" class="space-y-2.5" data-testid="today-tier-t2">
        <div class="type-caption px-1 text-[var(--text-tertiary)]">适合聊聊 · T2</div>
        <PerceptionTierCard
          v-for="item in t2Items"
          :key="`p-${item.person_id}`"
          :item="item"
          :busy="perceptionBusyId === item.person_id"
          @done="handlePerceptionDone"
          @to-todo="handlePerceptionToTodo"
          @ignore="handlePerceptionIgnore"
          @report="openBadCaseFromPerception"
          @script="openFollowupFromPerception"
        />
      </section>

      <section
        v-if="t3InquiryItems.length || t3CareItems.length"
        class="space-y-2.5"
        data-testid="today-tier-t3"
      >
        <div class="type-caption px-1 text-[var(--text-tertiary)]">温和留意 · T3</div>
        <CooldownInquiryCard
          v-for="item in t3InquiryItems"
          :key="`inq-${item.person_id}`"
          :item="item"
          @moved-to-silent="handleMovedToSilent"
          @resolved="removePerceptionLocal"
          @to-todo="handleInquiryToTodo"
        />
        <PerceptionTierCard
          v-for="item in t3CareItems"
          :key="`p-${item.person_id}`"
          :item="item"
          :busy="perceptionBusyId === item.person_id"
          @done="handlePerceptionDone"
          @to-todo="handlePerceptionToTodo"
          @ignore="handlePerceptionIgnore"
          @report="openBadCaseFromPerception"
          @script="openFollowupFromPerception"
        />
      </section>

      <!-- 2. 独立通道：固定日历提醒（不受静默观察拦截） -->
      <section v-if="openReminders.length" class="space-y-2">
        <div class="flex items-center justify-between px-1">
          <span class="type-caption text-[var(--text-tertiary)]">日历提醒</span>
          <RouterLink
            :to="{ name: 'calendar' }"
            class="inline-flex items-center gap-0.5 text-[12.5px] font-medium text-[var(--accent)]"
          >
            <span>查看日历</span>
            <KIcon name="chev" :size="13" />
          </RouterLink>
        </div>

        <TransitionGroup
          name="k-flip-list"
          tag="div"
          class="k-flip-list-container divide-y divide-[var(--border-subtle)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
          @before-leave="onBeforeListLeave"
          @after-leave="onCleanListLeave"
          @leave-cancelled="onCleanListLeave"
        >
          <div
            v-for="task in openReminders"
            :key="keyOf(task)"
            class="flex items-start justify-between gap-3 px-4 py-3.5"
          >
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="type-headline text-[var(--text-primary)]">{{ task.title }}</span>
                <span
                  v-if="dueInfo(task.due)"
                  class="num rounded-full px-2 py-0.5 text-[11px] font-medium"
                  :class="
                    dueInfo(task.due)?.urgent
                      ? 'bg-[var(--semantic-urgent-soft)] text-[var(--semantic-urgent)]'
                      : 'bg-[var(--bg-grouped)] text-[var(--text-tertiary)]'
                  "
                >
                  {{ dueInfo(task.due)?.text }}
                </span>
              </div>
              <p v-if="task.subtitle" class="type-subhead mt-0.5 text-[var(--text-secondary)]">
                {{ task.subtitle }}
              </p>
            </div>
            <KButton
              variant="line"
              size="sm"
              class="shrink-0"
              :disabled="inFlightKeys.has(keyOf(task))"
              @click="toggleDone(task)"
            >
              已处理
            </KButton>
          </div>
        </TransitionGroup>
      </section>

      <!-- 3. 今日待办 -->
      <section class="space-y-2">
        <div class="flex items-center justify-between px-1">
          <span class="type-caption text-[var(--text-tertiary)]">
            今日待办
            <span v-if="openTodos.length" class="num ml-1">{{ openTodos.length }}</span>
          </span>
          <div class="flex items-center gap-3">
            <RouterLink
              :to="{ name: 'todos' }"
              class="text-[12.5px] text-[var(--text-tertiary)] hover:text-[var(--text-primary)]"
            >
              全部待办
            </RouterLink>
            <RouterLink
              v-if="!openReminders.length"
              :to="{ name: 'calendar' }"
              class="inline-flex items-center gap-0.5 text-[12.5px] font-medium text-[var(--accent)]"
            >
              <span>查看日历</span>
              <KIcon name="chev" :size="13" />
            </RouterLink>
          </div>
        </div>

        <TransitionGroup
          v-if="openTodos.length"
          name="k-flip-list"
          tag="div"
          data-testid="today-open-todos-list"
          class="k-flip-list-container divide-y divide-[var(--border-subtle)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
          @before-leave="onBeforeListLeave"
          @after-leave="onCleanListLeave"
          @leave-cancelled="onCleanListLeave"
        >
          <div
            v-for="task in openTodos"
            :key="keyOf(task)"
            class="flex items-start gap-3 px-4 py-3.5"
          >
            <KCheck
              :model-value="false"
              :disabled="inFlightKeys.has(keyOf(task))"
              :aria-label="`完成：${task.title}`"
              @update:model-value="toggleDone(task)"
            />
            <div
              class="min-w-0 flex-1 cursor-pointer"
              :data-testid="`today-todo-${task.source_id}`"
              @click="openEdit(task)"
            >
              <div class="text-[15px] leading-snug text-[var(--text-primary)]">
                {{ task.title }}
              </div>
              <div
                v-if="task.subtitle || dueInfo(task.due) || task.due_time || task.rrule"
                class="num mt-0.5 flex flex-wrap items-center gap-x-2 text-[12.5px] text-[var(--text-tertiary)]"
              >
                <span v-if="task.subtitle">{{ task.subtitle }}</span>
                <span
                  v-if="dueInfo(task.due)"
                  :class="dueInfo(task.due)?.urgent ? 'font-medium text-[var(--semantic-urgent)]' : ''"
                >
                  {{ dueInfo(task.due)?.text }}
                </span>
                <span v-if="task.due_time">{{ task.due_time }}</span>
                <span v-if="task.rrule">
                  {{ formatRruleZh(task.rrule, { lunar: task.lunar, recur_end_on: task.recur_end_on }) }}
                </span>
              </div>
            </div>
          </div>
        </TransitionGroup>

        <div
          v-else-if="perceptionItems.length === 0 && openReminders.length === 0"
          class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] py-8 shadow-[var(--shadow-card)]"
        >
          <KEmpty
            title="今天清清爽爽"
            description="没有待处理的感知提醒或待办，安心准备下播或去和客户聊聊天。"
          />
        </div>

        <div v-if="doneTodos.length" class="pt-1">
          <button
            type="button"
            class="k-tactile flex items-center gap-1 px-1 py-1.5 text-[12.5px] text-[var(--text-tertiary)] hover:text-[var(--text-secondary)]"
            @click="showDone = !showDone"
          >
            <KIcon :name="showDone ? 'down' : 'chev'" :size="13" />
            <span class="num">已完成 {{ doneTodos.length }}</span>
          </button>
          <Transition name="k-collapse">
            <div v-if="showDone" class="mt-1">
              <TransitionGroup
                name="k-flip-list"
                tag="div"
                data-testid="today-done-todos-list"
                class="k-flip-list-container divide-y divide-[var(--border-subtle)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] opacity-70 shadow-[var(--shadow-card)]"
                @before-leave="onBeforeListLeave"
                @after-leave="onCleanListLeave"
                @leave-cancelled="onCleanListLeave"
              >
                <div
                  v-for="task in doneTodos"
                  :key="keyOf(task)"
                  class="flex items-center gap-3 px-4 py-3"
                >
                  <KCheck
                    :model-value="true"
                    :disabled="inFlightKeys.has(keyOf(task))"
                    :aria-label="`取消完成：${task.title}`"
                    @update:model-value="toggleDone(task)"
                  />
                  <span class="text-[14.5px] text-[var(--text-tertiary)] line-through">
                    {{ task.title }}
                  </span>
                </div>
              </TransitionGroup>
            </div>
          </Transition>
        </div>
      </section>

      <!-- 4. 静默观察折叠抽屉 -->
      <SilentWatchDrawer :count="silentWatchCount" @unwatched="handleUnwatched" />
    </div>

    <!-- 统一新建 / 编辑抽屉（写入自动三端同步，无需 reload） -->
    <ScheduleEditSheet
      v-model:open="drawerOpen"
      initial-kind="todo"
      :initial-date="todayIso"
      :editing-todo="editingTodo"
    />

    <TodoTemplatesSheet
      v-if="templatesMounted"
      v-model:open="templatesOpen"
    />

    <BadCaseReportModal
      v-model:open="badCaseOpen"
      :source-channel="badCaseTarget.sourceChannel"
      :raw-input="badCaseTarget.rawInput"
      :raw-output="badCaseTarget.rawOutput"
    />

    <FollowupScriptSheet
      v-if="followupTarget"
      :open="true"
      :person-id="followupTarget.id"
      :person-name="followupTarget.name"
      @update:open="(v: boolean) => { if (!v) followupTarget = null }"
    />
  </div>
</template>
