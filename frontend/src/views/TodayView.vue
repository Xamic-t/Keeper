<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { TaskItem, TodayView } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import { useCalendarStore } from '@/stores/calendar'
import { useTodayStore } from '@/stores/today'
import { useTodayBadgeStore } from '@/stores/todayBadge'
import {
  KBadge,
  KButton,
  KCheck,
  KEmpty,
  KIcon,
  KSkeleton,
  SealMark,
  SectionHeader,
  useToast,
} from '@/ui'

const TodoEditDrawer = defineAsyncComponent(() => import('@/components/TodoEditDrawer.vue'))
const TodoTemplatesSheet = defineAsyncComponent(
  () => import('@/components/TodoTemplatesSheet.vue'),
)

const router = useRouter()
const toast = useToast()
const todayBadge = useTodayBadgeStore()
const todayStore = useTodayStore()
const calendarStore = useCalendarStore()

const view = ref<TodayView | null>(todayStore.view)
const drawerOpen = ref(false)
const drawerMounted = ref(false)
const templatesOpen = ref(false)
const templatesMounted = ref(false)
const editingTask = ref<TaskItem | null>(null)
const loading = ref(todayStore.view === null)
const error = ref('')

/** 本地记录本次勾掉的项，勾完本地更新视图不抖动 */
const doneKeys = ref<Set<string>>(new Set())
const convertedIds = ref<Set<number>>(new Set())
const regeneratingId = ref<number | null>(null)
const inFlightKeys = ref<Set<string>>(new Set())
const showDone = ref(false)
const weekLoaded = ref(false)
const ONBOARDING_DISMISS_KEY = 'keeper-onboarding-dismissed'
const onboardingDismissed = ref(window.localStorage.getItem(ONBOARDING_DISMISS_KEY) === '1')

const showOnboarding = computed(
  () => Boolean(view.value?.onboarding?.show) && !onboardingDismissed.value,
)

function dismissOnboarding() {
  onboardingDismissed.value = true
  window.localStorage.setItem(ONBOARDING_DISMISS_KEY, '1')
}

function showError(err: unknown, fallback: string) {
  error.value = err instanceof Error ? err.message : fallback
}

function localTodayIso(): string {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

function addDaysIso(base: Date, delta: number): string {
  const d = new Date(base.getFullYear(), base.getMonth(), base.getDate() + delta)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

const todayOverline = computed(() => {
  const now = new Date()
  const days = ['星期日', '星期一', '星期二', '星期三', '星期四', '星期五', '星期六']
  return `${now.getMonth() + 1} 月 ${now.getDate()} 日 · ${days[now.getDay()]}`
})

async function load(opts?: { silent?: boolean }) {
  const showLoader = !opts?.silent && view.value === null
  if (showLoader) loading.value = true
  try {
    const data = await todayStore.fetchToday()
    view.value = data
    doneKeys.value = new Set()
    todayBadge.syncFromToday(data)
  } catch (err) {
    showError(err, '今天的数据没取到，刷新试试')
  } finally {
    loading.value = false
  }
}

async function loadWeek() {
  const now = new Date()
  const mondayOffset = (now.getDay() + 6) % 7
  const start = addDaysIso(now, -mondayOffset)
  const end = addDaysIso(now, 6 - mondayOffset)
  try {
    await calendarStore.load({ from: start, to: end })
    weekLoaded.value = !calendarStore.error
  } catch {
    weekLoaded.value = false
  }
}

function keyOf(task: { type: string; source_id: number | null }) {
  return `${task.type}-${task.source_id}`
}

const allReminders = computed(() =>
  (view.value?.tasks ?? []).filter((t) => t.type === 'reminder'),
)
const openReminders = computed(() =>
  allReminders.value.filter((t) => !doneKeys.value.has(keyOf(t))),
)

const allTodos = computed(() =>
  (view.value?.tasks ?? []).filter((t) => t.type === 'todo'),
)
const openTodos = computed(() =>
  allTodos.value.filter((t) => !doneKeys.value.has(keyOf(t))),
)
const doneTodos = computed(() =>
  allTodos.value.filter((t) => doneKeys.value.has(keyOf(t))),
)

const summaryLine = computed(() => {
  if (!view.value) return '今天要做的事'
  const r = openReminders.value.length
  const t = openTodos.value.length
  if (r === 0 && t === 0 && view.value.pending_count === 0) {
    return '今天没有迫切要处理的事。'
  }
  const parts: string[] = []
  if (r > 0) parts.push(`${r} 条提醒`)
  if (t > 0) parts.push(`${t} 件待办`)
  if (view.value.pending_count > 0) parts.push(`${view.value.pending_count} 条待确认`)
  return parts.join('，') + '。'
})

const weekDays = computed(() => {
  const now = new Date()
  const todayStr = localTodayIso()
  const mondayOffset = (now.getDay() + 6) % 7
  const labels = ['一', '二', '三', '四', '五', '六', '日']
  const byDate = new Map<string, { seal: boolean }[]>()
  for (const ev of calendarStore.items) {
    const list = byDate.get(ev.day) ?? []
    list.push({ seal: ev.day === todayStr || ev.type === 'birthday' || ev.type === 'payment_due' })
    byDate.set(ev.day, list)
  }
  for (const td of calendarStore.todos) {
    if (!td.due_date || td.status === 'done') continue
    const list = byDate.get(td.due_date) ?? []
    list.push({ seal: td.due_date === todayStr })
    byDate.set(td.due_date, list)
  }
  return labels.map((wd, idx) => {
    const iso = addDaysIso(now, idx - mondayOffset)
    const dayNum = Number(iso.slice(8, 10))
    return {
      iso,
      wd,
      dayNum,
      isToday: iso === todayStr,
      dots: (byDate.get(iso) ?? []).slice(0, 3),
    }
  })
})

function dueInfo(due: string | null): { text: string; tone: 'seal' | 'ochre' | 'mute' } | null {
  if (!due) return null
  const at = new Date(`${due}T00:00:00`)
  const today = new Date()
  today.setHours(0, 0, 0, 0)
  const diff = Math.round((at.getTime() - today.getTime()) / 86400000)
  if (diff === 0) return { text: '今天', tone: 'ochre' }
  if (diff === 1) return { text: '明天', tone: 'mute' }
  if (diff === -1) return { text: '逾期 1 天', tone: 'seal' }
  if (diff < 0) return { text: `逾期 ${-diff} 天`, tone: 'seal' }
  return { text: `${at.getMonth() + 1}-${String(at.getDate()).padStart(2, '0')}`, tone: 'mute' }
}

function remindLabel(task: TaskItem): string {
  const p = task.remind_policy
  if (!p || p === 'none') return ''
  if (p === 'daily') return '每天'
  if (p === 'weekly') return '每周'
  const offsets = task.remind_offsets ?? []
  if (offsets.length === 1 && offsets[0] === 0) return '当天'
  if (offsets.length > 0) return `提前 ${offsets.join('/')} 天`
  return '提醒'
}

async function toggleDone(task: TaskItem) {
  if (!task.source_id) return
  const key = keyOf(task)
  if (inFlightKeys.value.has(key)) return

  const wasDone = doneKeys.value.has(key)
  if (wasDone && task.type !== 'todo') return

  // 乐观更新：零延迟即时生效，接口失败自动回滚并 Toast 提示
  const prevDone = new Set(doneKeys.value)
  const optimistic = new Set(doneKeys.value)
  if (wasDone) {
    optimistic.delete(key)
  } else {
    optimistic.add(key)
  }
  doneKeys.value = optimistic
  inFlightKeys.value = new Set(inFlightKeys.value).add(key)
  error.value = ''

  try {
    if (wasDone) {
      await api.patch(`/todos/${task.source_id}`, { status: 'open' })
    } else if (task.type === 'todo') {
      await api.patch(`/todos/${task.source_id}`, { status: 'done' })
      toast.success('做完了')
    } else {
      await api.post(`/reminders/${task.source_id}/done`)
      toast.success('做完了')
    }
  } catch (err) {
    doneKeys.value = prevDone
    const msg = err instanceof Error ? err.message : wasDone ? '改回未完成失败' : '标记完成失败'
    toast.error(msg)
  } finally {
    const nextFlight = new Set(inFlightKeys.value)
    nextFlight.delete(key)
    inFlightKeys.value = nextFlight
  }
}

function openCreate() {
  editingTask.value = null
  drawerMounted.value = true
  drawerOpen.value = true
}

function openTemplates() {
  templatesMounted.value = true
  templatesOpen.value = true
}

function openEdit(task: TaskItem) {
  if (task.type !== 'todo') return
  editingTask.value = task
  drawerMounted.value = true
  drawerOpen.value = true
}

async function onSaved() {
  await load({ silent: true })
}

async function toTodo(sourceId: number | null) {
  if (!sourceId || convertedIds.value.has(sourceId)) return
  error.value = ''
  try {
    await api.post(`/reminders/${sourceId}/to-todo`)
    convertedIds.value = new Set(convertedIds.value).add(sourceId)
    toast.success('已转成待办')
    await load()
  } catch (err) {
    showError(err, '转待办失败')
  }
}

async function regenerateReminder(sourceId: number | null) {
  if (!sourceId || regeneratingId.value !== null) return
  regeneratingId.value = sourceId
  error.value = ''
  try {
    await api.post(`/reminders/${sourceId}/regenerate`, undefined, { timeoutMs: 60_000 })
    toast.success('已换一句建议')
    await load()
  } catch (err) {
    showError(err, '换一句失败，稍后试试')
  } finally {
    regeneratingId.value = null
  }
}

onMounted(() => {
  void load()
  void loadWeek()
})
</script>

<template>
  <div class="mx-auto max-w-[1040px]">
    <PageHeader :overline="todayOverline" title="今日" :subtitle="summaryLine" />

    <!-- 错误提示放在链外（R4-02） -->
    <div
      v-if="error"
      role="alert"
      class="mb-4 rounded-[10px] bg-ochre-soft px-3.5 py-2.5 text-[13.5px] text-ochre"
    >
      {{ error }}
    </div>

    <KSkeleton v-if="loading" variant="today" />

    <div
      v-else-if="view"
      class="k-fade-in flex flex-col @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_300px] @[900px]/app:items-start @[900px]/app:gap-14"
    >
      <!-- 主栏 -->
      <div class="contents @[900px]/app:block">
        <!-- 新手 3 步开箱引导卡（仅 0 联系人账号展示，入档后自动隐身） -->
        <section
          v-if="showOnboarding"
          data-testid="today-onboarding-card"
          class="order-0 mb-6 rounded-[12px] border border-line bg-surface p-5"
        >
          <div class="flex items-start justify-between gap-3">
            <div>
              <p class="text-[11.5px] font-semibold tracking-[0.06em] text-seal">开箱指引</p>
              <h2 class="mt-1 font-serif text-[20px] font-bold leading-snug text-ink">
                三步上手，把老客装进档案
              </h2>
              <p class="mt-1 text-[13px] text-ink-2">
                已有联系人入档后本指引会自动隐身，绝不打扰日常使用。
              </p>
            </div>
            <button
              type="button"
              class="shrink-0 text-[12.5px] text-ink-3 hover:text-ink"
              @click="dismissOnboarding"
            >
              暂不显示
            </button>
          </div>

          <ol class="mt-4 divide-y divide-line border-t border-line text-[13.5px]">
            <li class="flex flex-wrap items-center justify-between gap-3 py-3">
              <div>
                <span class="font-medium text-ink">① 导入老客表或传 1 张聊天截图</span>
                <p class="mt-0.5 text-[12.5px] text-ink-3">
                  支持 Excel / CSV 批量导入查重，或直接上传微信截图让系统抽取。
                </p>
              </div>
              <div class="flex shrink-0 items-center gap-2">
                <KButton
                  variant="primary"
                  size="sm"
                  data-testid="onboarding-import-persons"
                  @click="router.push({ name: 'persons', query: { import: '1' } })"
                >
                  导入名单
                </KButton>
                <KButton
                  variant="line"
                  size="sm"
                  @click="router.push({ name: 'ingest' })"
                >
                  传 1 张图
                </KButton>
              </div>
            </li>

            <li class="flex flex-wrap items-center justify-between gap-3 py-3">
              <div>
                <span class="font-medium text-ink">② 确认页核对并盖章入档</span>
                <p class="mt-0.5 text-[12.5px] text-ink-3">
                  {{
                    view.pending_count > 0
                      ? `当前已有 ${view.pending_count} 条待确认，点开即可一键入档。`
                      : 'AI 抽取的所有新人与事实都会先进确认队列，经你点头才算数。'
                  }}
                </p>
              </div>
              <KButton
                variant="line"
                size="sm"
                @click="router.push({ name: 'confirm' })"
              >
                去确认
              </KButton>
            </li>

            <li class="flex flex-wrap items-center justify-between gap-3 py-3">
              <div>
                <span class="font-medium text-ink">③ 配置企微 / PushPlus 推送</span>
                <p class="mt-0.5 text-[12.5px] text-ink-3">
                  {{
                    view.onboarding?.has_channel
                      ? '已配置推送通道，生日与结款到期会自动提醒。'
                      : '配好推送通道后，重要客人生日、结款与回访提醒会自动送达。'
                  }}
                </p>
              </div>
              <KButton
                variant="line"
                size="sm"
                @click="router.push({ name: 'settings', query: { tab: 'remind' } })"
              >
                {{ view.onboarding?.has_channel ? '已配置' : '去配置' }}
              </KButton>
            </li>
          </ol>
        </section>
        <!-- 该联系的（提醒） -->
        <section v-if="openReminders.length" class="order-1 mt-6 @[900px]/app:mt-0">
          <SectionHeader title="该联系的" :count="openReminders.length" />
          <TransitionGroup name="k-list" tag="div" class="divide-y divide-line">
            <article v-for="task in openReminders" :key="keyOf(task)" class="py-[18px]">
              <div
                class="flex items-center gap-2 text-[12px] font-semibold tracking-[0.05em]"
                :class="
                  dueInfo(task.due)?.tone === 'seal' || dueInfo(task.due)?.text === '今天'
                    ? 'text-seal'
                    : 'text-ink-3'
                "
              >
                <span class="h-3 w-[3px] rounded-sm bg-current" />
                <span>提醒</span>
                <span v-if="dueInfo(task.due)" class="num">
                  · {{ dueInfo(task.due)?.text === '今天' ? '今天到期' : dueInfo(task.due)?.text }}
                </span>
              </div>

              <h3 class="mt-2 font-serif text-[18.5px] font-bold leading-[1.45] text-ink">
                {{ task.title }}
              </h3>
              <p v-if="task.subtitle" class="mt-1.5 text-[14.5px] leading-[1.75] text-ink-2">
                {{ task.subtitle }}
              </p>

              <div class="mt-3 flex flex-wrap items-center gap-2">
                <KButton
                  variant="line"
                  size="sm"
                  :disabled="Boolean(task.source_id && convertedIds.has(task.source_id))"
                  @click="toTodo(task.source_id)"
                >
                  {{ task.source_id && convertedIds.has(task.source_id) ? '已转待办' : '转待办' }}
                </KButton>
                <RouterLink
                  v-if="task.person_id"
                  :to="{ name: 'person', params: { id: task.person_id } }"
                  class="inline-flex h-8 items-center rounded-[8px] px-3 text-[13px] font-medium text-ink-2 transition-colors hover:bg-line hover:text-ink"
                >
                  看档案
                </RouterLink>
                <KButton
                  variant="text"
                  size="sm"
                  :loading="regeneratingId === task.source_id"
                  :disabled="inFlightKeys.has(keyOf(task)) || regeneratingId !== null"
                  @click="regenerateReminder(task.source_id)"
                >
                  换一句
                </KButton>
                <KButton
                  variant="text"
                  size="sm"
                  :disabled="inFlightKeys.has(keyOf(task))"
                  @click="toggleDone(task)"
                >
                  已处理
                </KButton>
                <KBadge
                  v-if="task.unsent"
                  tone="ochre"
                  class="ml-auto"
                  :title="task.unsent_reason ?? '没有推送出去'"
                >
                  未推送
                </KBadge>
              </div>
            </article>
          </TransitionGroup>
        </section>

        <!-- 待办 -->
        <section
          class="order-2 mt-7"
          :class="openReminders.length ? '@[900px]/app:mt-8' : '@[900px]/app:mt-0'"
        >
          <SectionHeader title="待办" :count="openTodos.length">
            <template #action>
              <div class="flex items-center gap-1">
                <button
                  type="button"
                  data-testid="today-manage-templates"
                  class="relative inline-flex items-center gap-1 rounded-[6px] px-2 py-1 text-[13px] text-ink-3 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-y-2 before:-inset-x-1 before:content-[''] sm:before:hidden"
                  @click="openTemplates"
                >
                  <span>固定待办</span>
                </button>
                <button
                  type="button"
                  data-testid="today-new-todo"
                  class="relative inline-flex items-center gap-1 rounded-[6px] px-2 py-1 text-[13px] text-ink-2 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-y-2 before:-inset-x-1 before:content-[''] sm:before:hidden"
                  @click="openCreate"
                >
                  <KIcon name="plus" :size="14" />
                  <span>新建</span>
                </button>
              </div>
            </template>
          </SectionHeader>

          <TransitionGroup v-if="openTodos.length" name="k-list" tag="div" class="divide-y divide-line">
            <div
              v-for="task in openTodos"
              :key="keyOf(task)"
              class="flex items-start gap-3.5 py-[15px]"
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
                <div class="text-[15.5px] leading-[1.5] text-ink">{{ task.title }}</div>
                <div v-if="task.detail" class="mt-0.5 truncate text-[13px] text-ink-3">
                  {{ task.detail }}
                </div>
                <div class="num mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12.5px] text-ink-3">
                  <RouterLink
                    v-if="task.person_id"
                    :to="{ name: 'person', params: { id: task.person_id } }"
                    class="text-ink-2 hover:text-ink hover:underline"
                    @click.stop
                  >
                    {{ task.subtitle || '看档案' }}
                  </RouterLink>
                  <span
                    v-else-if="task.subtitle && task.subtitle !== task.detail"
                    class="text-ink-2"
                  >
                    {{ task.subtitle }}
                  </span>
                  <span
                    v-if="dueInfo(task.due)"
                    :class="
                      dueInfo(task.due)?.tone === 'seal'
                        ? 'font-semibold text-seal'
                        : dueInfo(task.due)?.tone === 'ochre'
                          ? 'font-semibold text-ochre'
                          : ''
                    "
                  >
                    {{ dueInfo(task.due)?.text }}
                  </span>
                  <span v-if="remindLabel(task)" class="inline-flex items-center gap-1">
                    <KIcon name="bell" :size="12" />
                    <span>{{ remindLabel(task) }}</span>
                  </span>
                </div>
              </div>
            </div>
          </TransitionGroup>

          <KEmpty
            v-else
            :title="doneTodos.length ? '今天的待办都做完了。' : '今天没有待办'"
            :description="doneTodos.length ? '' : '点右上角「新建」，或去投喂几张截图'"
          />

          <div v-if="doneTodos.length" class="border-t border-line">
            <button
              type="button"
              class="flex items-center gap-1 py-3 text-[13px] text-ink-3 hover:text-ink-2"
              @click="showDone = !showDone"
            >
              <KIcon :name="showDone ? 'down' : 'chev'" :size="14" />
              <span class="num">已完成 {{ doneTodos.length }}</span>
            </button>
            <div v-if="showDone" class="divide-y divide-line">
              <div
                v-for="task in doneTodos"
                :key="keyOf(task)"
                class="flex items-start gap-3.5 py-3 opacity-65"
              >
                <KCheck
                  :model-value="true"
                  :disabled="inFlightKeys.has(keyOf(task))"
                  :aria-label="`取消完成：${task.title}`"
                  @update:model-value="toggleDone(task)"
                />
                <div class="min-w-0 flex-1">
                  <div class="text-[15px] text-ink-3 line-through decoration-line-2">
                    {{ task.title }}
                  </div>
                </div>
              </div>
            </div>
          </div>

          <p v-if="view.tasks_more > 0" class="mt-3 text-[12.5px] text-ink-3">
            还有 {{ view.tasks_more }} 条没收进来，可去「日历」查看。
          </p>
        </section>
      </div>

      <!-- 侧栏（桌面右侧固定 / 手机按序混排） -->
      <aside class="contents @[900px]/app:sticky @[900px]/app:top-6 @[900px]/app:block @[900px]/app:space-y-8">
        <!-- 待确认印章条（常驻入口，0 条时也保留温和灰态入口，防三步主链断档） -->
        <section class="order-0">
          <RouterLink
            v-if="view.pending_count > 0"
            :to="{ name: 'confirm' }"
            data-testid="today-confirm-entry"
            class="flex w-full items-center gap-3.5 rounded-[14px] bg-seal-soft px-4 py-3.5 transition-transform active:scale-[0.99]"
          >
            <SealMark :text="String(view.pending_count)" size="md" />
            <div class="min-w-0 flex-1">
              <div class="text-[15px] font-semibold text-ink">条新记录等你确认</div>
              <div class="truncate text-[12.5px] text-ink-2">
                {{ view.pending_preview?.content ?? 'AI 抽出来的事实与往来' }}
              </div>
            </div>
            <KIcon name="chev" :size="18" class="shrink-0 text-seal" />
          </RouterLink>
          <RouterLink
            v-else
            :to="{ name: 'confirm' }"
            data-testid="today-confirm-entry"
            class="flex w-full items-center justify-between gap-3 rounded-[12px] border border-line bg-surface/70 px-4 py-3 transition-colors hover:border-line-2 hover:bg-surface"
          >
            <div class="min-w-0">
              <div class="text-[13.5px] font-medium text-ink-2">待确认队列 · 0</div>
              <div class="mt-0.5 text-[12px] text-ink-3">投喂后提取的新信息会先到这里等你盖章</div>
            </div>
            <KIcon name="chev" :size="16" class="shrink-0 text-ink-3" />
          </RouterLink>
        </section>

        <!-- 本周条 -->
        <section v-if="weekLoaded" class="order-3 mt-7 @[900px]/app:mt-0">
          <SectionHeader title="本周">
            <template #action>
              <RouterLink
                :to="{ name: 'calendar' }"
                class="inline-flex items-center gap-0.5 text-[13px] text-ink-2 hover:text-ink"
              >
                <span>看日历</span>
                <KIcon name="chev" :size="13" />
              </RouterLink>
            </template>
          </SectionHeader>
          <div class="grid grid-cols-7 pt-3 pb-1 text-center">
            <button
              v-for="day in weekDays"
              :key="day.iso"
              type="button"
              class="flex flex-col items-center gap-1 rounded-[10px] py-1.5 transition-colors hover:bg-line"
              @click="router.push({ name: 'calendar', query: { date: day.iso } })"
            >
              <span class="text-[11px] text-ink-3">{{ day.wd }}</span>
              <span
                class="num grid h-8 w-8 place-items-center rounded-full text-[15px] font-medium"
                :class="day.isToday ? 'bg-seal font-semibold text-white' : 'text-ink'"
              >
                {{ day.dayNum }}
              </span>
              <span class="flex h-1.5 items-center gap-[3px]">
                <i
                  v-for="(dot, di) in day.dots"
                  :key="di"
                  class="block h-1 w-1 rounded-full"
                  :class="dot.seal ? 'bg-seal' : 'bg-ink-3'"
                />
              </span>
            </button>
          </div>
        </section>

        <!-- 最近记下的 -->
        <section class="order-4 mt-7 @[900px]/app:mt-0">
          <SectionHeader title="最近记下的">
            <template #action>
              <RouterLink
                :to="{ name: 'persons' }"
                class="inline-flex items-center gap-0.5 text-[13px] text-ink-2 hover:text-ink"
              >
                <span>全部</span>
                <KIcon name="chev" :size="13" />
              </RouterLink>
            </template>
          </SectionHeader>
          <div v-if="view.recent.length" class="max-h-[320px] divide-y divide-line overflow-y-auto">
            <RouterLink
              v-for="(item, index) in view.recent"
              :key="index"
              :to="{ name: 'person', params: { id: item.person_id } }"
              class="flex items-baseline gap-3 py-3 transition-colors hover:bg-line/40"
            >
              <span class="min-w-[44px] shrink-0 font-serif text-[14.5px] font-bold text-ink">
                {{ item.nickname }}
              </span>
              <span class="min-w-0 flex-1 truncate text-[14px] text-ink-2">
                {{ item.content }}
              </span>
            </RouterLink>
          </div>
          <KEmpty v-else title="还没有记录" description="投喂后这里会显示你记住的事" />
        </section>
      </aside>
    </div>

    <div v-else class="py-8 text-[14px] text-ink-3">今天的数据没取到。</div>

    <p v-if="view?.degraded" class="mt-6 text-[12.5px] text-ochre">
      部分数据没能取全，稍后刷新看看。
    </p>

    <TodoEditDrawer
      v-if="drawerMounted"
      v-model:show="drawerOpen"
      :task="editingTask"
      @saved="onSaved"
    />

    <TodoTemplatesSheet
      v-if="templatesMounted"
      v-model:open="templatesOpen"
      @changed="load({ silent: true })"
    />
  </div>
</template>
