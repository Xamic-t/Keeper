<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { Circle, ConfirmationGroup, PersonListItem, RawInputOut } from '@/api/types'
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import PageHeader from '@/components/PageHeader.vue'
import {
  KButton,
  KEmpty,
  KIcon,
  KInput,
  KSegmented,
  KSelect,
  KSpinner,
  KTextarea,
  SealMark,
  Stamp,
  useToast,
} from '@/ui'

const route = useRoute()
const router = useRouter()
const toast = useToast()

const groups = ref<ConfirmationGroup[]>([])
const persons = ref<PersonListItem[]>([])
const circleFilter = ref<'all' | Circle>('all')
const newPersonCircle = ref<Record<number, Circle>>({})
const loading = ref(true)
const busy = ref<number | null>(null)
const error = ref('')
const lightboxOpen = ref(false)
const lightboxIndex = ref(0)

/** 盖章动画态：itemKey -> 'stamping' | 'collapsing' */
const animState = ref<Record<string, 'stamping' | 'collapsing'>>({})

const prefersReducedMotion = () =>
  typeof window !== 'undefined' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches

const lightboxImages = computed<LightboxImage[]>(() => {
  const seen = new Map<string, LightboxImage>()
  for (const group of groups.value) {
    for (const item of group.items) {
      if (item.thumb_url && !seen.has(item.thumb_url)) {
        seen.set(item.thumb_url, {
          id: item.raw_input_id ?? item.id,
          url: item.thumb_url,
          title: group.nickname ? `${group.nickname} · ${item.content}` : item.content,
        })
      }
    }
  }
  return [...seen.values()]
})

function openLightbox(url: string) {
  const idx = lightboxImages.value.findIndex((img) => img.url === url)
  if (idx >= 0) {
    lightboxIndex.value = idx
    lightboxOpen.value = true
  }
}

function showError(err: unknown, fallback: string) {
  error.value = err instanceof Error ? err.message : fallback
}

const rawInputId = computed(() => {
  const raw = route.query.raw_input_id
  const value = Number(Array.isArray(raw) ? raw[0] : raw)
  return Number.isFinite(value) && value > 0 ? value : null
})

async function load() {
  loading.value = true
  try {
    const query: Record<string, string | number> = {}
    if (rawInputId.value) query.raw_input_id = rawInputId.value
    if (circleFilter.value !== 'all') query.circle = circleFilter.value
    groups.value = await api.get<ConfirmationGroup[]>(
      '/confirmations',
      Object.keys(query).length ? query : undefined,
    )
    for (const group of groups.value) {
      if (group.person_id && group.person_status === 'pending' && !newPersonCircle.value[group.person_id]) {
        newPersonCircle.value[group.person_id] = group.person_circle === 'core' ? 'core' : 'pool'
      }
    }
  } catch (err) {
    showError(err, '确认列表没取到，刷新试试')
  } finally {
    loading.value = false
  }
}

const circleFilterOptions = [
  { value: 'all', label: '全部' },
  { value: 'core', label: '核心圈' },
  { value: 'pool', label: '泛客池' },
]

function onCircleFilterChange(next: string) {
  circleFilter.value = next === 'core' || next === 'pool' ? next : 'all'
  void load()
}

async function loadPersons() {
  const payload = await api.raw<{ data: PersonListItem[] }>('/persons?size=100')
  persons.value = payload.data
}

const KIND_ENDPOINTS: Record<string, string> = {
  event: 'events',
  ledger: 'ledger',
  new_person: 'persons',
}

const KIND_LABELS: Record<string, string> = {
  event: '事件',
  ledger: '往来',
  new_person: '新联系人',
  unassigned: '未归属',
}

const CATEGORY_LABELS: Record<string, string> = {
  permanent: '基本',
  taboo: '禁忌',
  structure: '结构',
  preference: '偏好',
  situation: '近况',
  mood: '情绪',
}

const itemKey = (item: { kind: string; id: number }) => `${item.kind}-${item.id}`

function canViewProfile(group: ConfirmationGroup): boolean {
  if (!group.person_id) return false
  if (group.person_status === 'pending') return false
  return !group.items.some((item) => item.kind === 'new_person')
}

function dropItem(target: { kind: string; id: number }, opts?: { markConfirmed?: boolean }) {
  const next: ConfirmationGroup[] = []
  for (const group of groups.value) {
    const items = group.items.filter((item) => !(item.kind === target.kind && item.id === target.id))
    if (items.length) {
      const personStatus =
        opts?.markConfirmed && group.person_id === target.id ? 'confirmed' : group.person_status
      next.push({ ...group, person_status: personStatus, items })
    }
  }
  groups.value = next
}

function dropGroup(personId: number) {
  groups.value = groups.value.filter((group) => group.person_id !== personId)
}

/** 盖章并收起：在 prefers-reduced-motion 下直接移除 */
function runStampAndDrop(key: string, drop: () => void, stamped: boolean) {
  if (prefersReducedMotion()) {
    drop()
    return
  }
  if (stamped) {
    animState.value = { ...animState.value, [key]: 'stamping' }
    window.setTimeout(() => {
      animState.value = { ...animState.value, [key]: 'collapsing' }
    }, 650)
    window.setTimeout(() => {
      drop()
      const next = { ...animState.value }
      delete next[key]
      animState.value = next
    }, 1050)
  } else {
    animState.value = { ...animState.value, [key]: 'collapsing' }
    window.setTimeout(() => {
      drop()
      const next = { ...animState.value }
      delete next[key]
      animState.value = next
    }, 320)
  }
}

async function confirmTyped(item: ConfirmationGroup['items'][number]) {
  const path = KIND_ENDPOINTS[item.kind]
  if (!path) return
  busy.value = item.id
  error.value = ''
  try {
    let body: Record<string, unknown> | undefined
    if (item.kind === 'new_person') {
      body = { circle: newPersonCircle.value[item.id] ?? 'pool' }
    } else if (item.kind === 'event' && typedEditKey.value === itemKey(item)) {
      body = {
        occurs_on: typedEditForm.value.occurs_on || undefined,
        title: typedEditForm.value.title.trim() || undefined,
      }
    } else if (item.kind === 'ledger' && typedEditKey.value === itemKey(item)) {
      const amt = typedEditForm.value.amount.trim()
      body = {
        amount: amt || undefined,
        note: typedEditForm.value.note.trim(),
      }
    }
    await api.post(`/confirmations/${path}/${item.id}/confirm`, body)
    if (typedEditKey.value === itemKey(item)) typedEditKey.value = null
    toast.success('已记下')
    runStampAndDrop(
      itemKey(item),
      () => dropItem(item, { markConfirmed: item.kind === 'new_person' }),
      true,
    )
  } catch (err) {
    showError(err, '确认失败')
  } finally {
    busy.value = null
  }
}

async function rejectTyped(item: { kind: string; id: number }) {
  const path = KIND_ENDPOINTS[item.kind]
  if (!path) return
  busy.value = item.id
  error.value = ''
  try {
    await api.post(`/confirmations/${path}/${item.id}/reject`)
    toast.info('已跳过')
    runStampAndDrop(
      itemKey(item),
      () => (item.kind === 'new_person' ? dropGroup(item.id) : dropItem(item)),
      false,
    )
  } catch (err) {
    showError(err, '驳回失败')
  } finally {
    busy.value = null
  }
}

async function confirmOne(
  item: ConfirmationGroup['items'][number],
  replaceConflict = false,
) {
  busy.value = item.id
  error.value = ''
  try {
    if (replaceConflict) {
      await api.post(`/confirmations/${item.id}/confirm`, { replace_conflict: true })
    } else {
      await api.post(`/confirmations/${item.id}/confirm`)
    }
    toast.success(replaceConflict ? '已替换旧记录并进档案' : '已记下，进档案了')
    runStampAndDrop(itemKey(item), () => dropItem(item), true)
  } catch (err) {
    showError(err, '确认失败')
  } finally {
    busy.value = null
  }
}

async function rejectOne(item: ConfirmationGroup['items'][number]) {
  busy.value = item.id
  error.value = ''
  try {
    await api.post(`/confirmations/${item.id}/reject`)
    toast.info('已跳过')
    runStampAndDrop(itemKey(item), () => dropItem(item), false)
  } catch (err) {
    showError(err, '驳回失败')
  } finally {
    busy.value = null
  }
}

const BATCH_CHUNK = 50

async function confirmAll() {
  busy.value = -1
  error.value = ''
  try {
    const factIds = groups.value
      .flatMap((group) => group.items)
      .filter((item) => item.kind === 'fact')
      .map((item) => item.id)
    if (!factIds.length) return

    let done = 0
    for (let start = 0; start < factIds.length; start += BATCH_CHUNK) {
      const slice = factIds.slice(start, start + BATCH_CHUNK)
      await api.post('/confirmations/batch', { fact_ids: slice }, { timeoutMs: 90_000 })
      done += slice.length
    }

    groups.value = groups.value
      .map((group) => ({ ...group, items: group.items.filter((item) => item.kind !== 'fact') }))
      .filter((group) => group.items.length > 0)
    toast.success(`记下了 ${done} 条`)
  } catch (err) {
    showError(err, '批量确认失败')
  } finally {
    busy.value = null
  }
}

const pickedPerson = ref<Record<number, number | null>>({})
const mergingPersonId = ref<number | null>(null)
const mergeTargetId = ref<number | null>(null)
const editingId = ref<number | null>(null)
const editForm = ref({
  content: '',
  category: 'preference',
  layer: 'attitude',
  personId: 0,
})
const typedEditKey = ref<string | null>(null)
const typedEditForm = ref({ occurs_on: '', title: '', amount: '', note: '' })
const activeTimers = new Set<number>()

function clearTimers() {
  for (const timer of activeTimers) window.clearTimeout(timer)
  activeTimers.clear()
}

async function confirmGroup(group: ConfirmationGroup) {
  const factIds = group.items.filter((item) => item.kind === 'fact').map((item) => item.id)
  if (!factIds.length || busy.value !== null) return
  busy.value = group.person_id ?? -2
  error.value = ''
  try {
    let done = 0
    for (let start = 0; start < factIds.length; start += BATCH_CHUNK) {
      const slice = factIds.slice(start, start + BATCH_CHUNK)
      await api.post('/confirmations/batch', { fact_ids: slice }, { timeoutMs: 90_000 })
      done += slice.length
    }
    const idSet = new Set(factIds)
    groups.value = groups.value
      .map((g) => ({
        ...g,
        items: g.items.filter((i) => !(i.kind === 'fact' && idSet.has(i.id))),
      }))
      .filter((g) => g.items.length > 0)
    toast.success(`已记下「${group.nickname}」的 ${done} 条事实`)
  } catch (err) {
    showError(err, '本组批量确认失败')
  } finally {
    busy.value = null
  }
}

function startMergePerson(pendingId: number) {
  mergingPersonId.value = mergingPersonId.value === pendingId ? null : pendingId
  mergeTargetId.value = null
  error.value = ''
}

async function submitMergePerson(pendingId: number) {
  const targetId = mergeTargetId.value
  if (!targetId) {
    error.value = '先选要合并进哪位已有联系人'
    return
  }
  busy.value = pendingId
  error.value = ''
  try {
    await api.post(`/confirmations/persons/${pendingId}/merge`, { target_person_id: targetId })
    mergingPersonId.value = null
    mergeTargetId.value = null
    toast.success('已合并到已有联系人，历史条目已一并迁移')
    await load()
    void loadPersons().catch(() => undefined)
  } catch (err) {
    showError(err, '合并失败')
  } finally {
    busy.value = null
  }
}

function pollAssignedRawInput(rawId: number) {
  let rounds = 0
  const maxRounds = 12
  const tick = async () => {
    rounds += 1
    try {
      const row = await api.get<RawInputOut>(`/raw-inputs/${rawId}`)
      if (row.status === 'done' || row.status === 'failed' || rounds >= maxRounds) {
        await load()
        return
      }
    } catch {
      await load()
      return
    }
    const id = window.setTimeout(() => {
      activeTimers.delete(id)
      void tick()
    }, 1200)
    activeTimers.add(id)
  }
  const firstId = window.setTimeout(() => {
    activeTimers.delete(firstId)
    void tick()
  }, 1200)
  activeTimers.add(firstId)
}

const CATEGORIES = [
  { value: 'permanent', label: '基本' },
  { value: 'taboo', label: '禁忌' },
  { value: 'structure', label: '结构' },
  { value: 'preference', label: '偏好' },
  { value: 'situation', label: '近况' },
  { value: 'mood', label: '情绪' },
]

const LAYERS = [
  { value: 'meta', label: '元信息 (meta)' },
  { value: 'behavior', label: '行为习惯 (behavior)' },
  { value: 'attitude', label: '偏好态度 (attitude)' },
]

function startTypedEdit(item: ConfirmationGroup['items'][number]) {
  const key = itemKey(item)
  if (typedEditKey.value === key) {
    typedEditKey.value = null
    return
  }
  const extra = item.extra ?? {}
  typedEditKey.value = key
  typedEditForm.value = {
    occurs_on: typeof extra.occurs_on === 'string' ? extra.occurs_on : '',
    title: typeof extra.title === 'string' ? extra.title : '',
    amount: typeof extra.amount === 'string' ? extra.amount : '',
    note: typeof extra.note === 'string' ? extra.note : '',
  }
  error.value = ''
}

const personOptions = computed(() =>
  persons.value.map((person) => ({ label: person.nickname, value: person.id })),
)

function startEdit(item: ConfirmationGroup['items'][number], personId: number | null) {
  editingId.value = item.id
  editForm.value = {
    content: item.content,
    category: item.category,
    layer: item.layer ?? 'attitude',
    personId: personId ?? 0,
  }
  error.value = ''
}

async function saveEdit(item: ConfirmationGroup['items'][number]) {
  if (!editForm.value.content.trim()) {
    error.value = '内容不能为空'
    return
  }
  if (!editForm.value.personId) {
    error.value = '先选归属人'
    return
  }
  busy.value = item.id
  error.value = ''
  try {
    await api.patch(`/confirmations/${item.id}`, {
      person_id: editForm.value.personId,
      content: editForm.value.content.trim(),
      category: editForm.value.category,
      layer: editForm.value.layer,
    })
    editingId.value = null
    toast.success('已修改并记下')
    runStampAndDrop(itemKey(item), () => dropItem(item), true)
  } catch (err) {
    showError(err, '修改失败')
  } finally {
    busy.value = null
  }
}

async function dismissUnassigned(rawId: number) {
  busy.value = rawId
  error.value = ''
  try {
    await api.post(`/raw-inputs/${rawId}/dismiss`)
    delete pickedPerson.value[rawId]
    toast.info('已忽略这条归属待定材料')
    runStampAndDrop(itemKey({ kind: 'unassigned', id: rawId }), () => dropItem({ kind: 'unassigned', id: rawId }), false)
  } catch (err) {
    showError(err, '忽略失败')
  } finally {
    busy.value = null
  }
}

async function assignOne(rawId: number) {
  const personId = pickedPerson.value[rawId]
  if (!personId) {
    error.value = '先选一个人'
    return
  }
  busy.value = rawId
  error.value = ''
  try {
    await api.post(`/raw-inputs/${rawId}/assign`, { person_id: personId })
    delete pickedPerson.value[rawId]
    dropItem({ kind: 'unassigned', id: rawId })
    toast.success('已指派，正在按这个人重新抽取')
    pollAssignedRawInput(rawId)
  } catch (err) {
    showError(err, '指派失败')
  } finally {
    busy.value = null
  }
}

const totalCount = computed(() =>
  groups.value.reduce((sum, group) => sum + group.items.length, 0),
)

const factTotal = computed(() =>
  groups.value.reduce(
    (sum, group) => sum + group.items.filter((item) => item.kind === 'fact').length,
    0,
  ),
)

const headerSubtitle = computed(() =>
  totalCount.value > 0
    ? `还有 ${totalCount.value} 条历史待核对或归属待定条目，核对后即可归档。`
    : '已全部归档，当前无待核对条目。',
)

onMounted(async () => {
  await Promise.all([load(), loadPersons().catch(() => undefined)])
})

onUnmounted(clearTimers)
</script>

<template>
  <div class="mx-auto max-w-[720px]">
    <!-- 返回日历 -->
    <div
      class="akra-safe-top sticky top-0 z-10 -mx-2 flex min-h-[48px] items-center bg-[var(--bg-canvas)]/95 backdrop-blur-md @[900px]/app:static @[900px]/app:bg-transparent @[900px]/app:pt-6 @[900px]/app:backdrop-blur-none"
    >
      <button
        type="button"
        class="inline-flex min-h-[44px] items-center gap-0.5 rounded-[8px] px-2 py-1.5 text-[14.5px] text-ink-2 hover:bg-line hover:text-ink"
        @click="router.push({ name: 'today' })"
      >
        <KIcon name="back" :size="19" />
        <span>日历</span>
      </button>
    </div>

    <PageHeader title="记录核对" :subtitle="headerSubtitle">
      <template v-if="factTotal > 0" #action>
        <KButton
          variant="line"
          size="sm"
          :disabled="busy !== null"
          @click="confirmAll"
        >
          全部记下
        </KButton>
      </template>
    </PageHeader>

    <div
      class="mb-4 rounded-[var(--radius-md)] bg-[var(--accent-soft)] px-3.5 py-2.5 text-[13px] leading-relaxed text-[var(--text-primary)]"
    >
      已升级为零确认自动入档：语音、截图或文字随手录入后会自动清洗去重并直接写入客户档案，可在「今日」或档案页通过提示条一键撤销。本页仅保留历史兼容入口，用于处理少量归属待定或历史待核对条目。
    </div>

    <div v-if="!rawInputId" class="mb-4 max-w-[260px]">
      <KSegmented
        :model-value="circleFilter"
        :options="circleFilterOptions"
        data-testid="confirm-circle-filter"
        @update:model-value="onCircleFilterChange"
      />
    </div>

    <div
      v-if="rawInputId"
      class="mb-4 flex items-center justify-between rounded-[10px] bg-bg-2 px-3.5 py-2.5 text-[13px] text-ink-2"
    >
      <span>只显示材料 #{{ rawInputId }} 抽出来的东西。</span>
      <RouterLink :to="{ name: 'confirm' }" class="font-medium text-ink underline underline-offset-4">
        看全部
      </RouterLink>
    </div>

    <div
      v-if="error"
      role="alert"
      class="mb-4 rounded-[10px] bg-ochre-soft px-3.5 py-2.5 text-[13.5px] text-ochre"
    >
      {{ error }}
    </div>

    <div v-if="loading" class="flex items-center gap-2 py-10 text-[14px] text-ink-3">
      <KSpinner size="sm" />
      <span>加载中…</span>
    </div>

    <template v-else-if="groups.length">
      <section v-for="group in groups" :key="group.person_id ?? 'unknown'" class="mb-4">
        <div class="flex items-baseline justify-between border-b border-line pt-6 pb-2">
          <div class="font-serif text-[20px] font-bold text-ink">
            {{ group.nickname || '没认出是谁' }}
            <small class="num ml-2 font-sans text-[12.5px] font-medium text-ink-3">
              {{ group.items.length }} 条
            </small>
          </div>
          <div class="flex items-center gap-3">
            <button
              v-if="group.items.filter((i) => i.kind === 'fact').length >= 2"
              type="button"
              class="relative text-[12.5px] font-medium text-ink-2 hover:text-ink hover:underline before:absolute before:-inset-y-3 before:-inset-x-1 before:content-[''] sm:before:hidden disabled:opacity-40"
              :disabled="busy !== null"
              data-testid="confirm-group-all"
              @click="confirmGroup(group)"
            >
              本组全记
            </button>
            <RouterLink
              v-if="group.person_id && canViewProfile(group)"
              :to="{ name: 'person', params: { id: group.person_id } }"
              class="inline-flex items-center gap-0.5 text-[13px] text-ink-2 hover:text-ink"
            >
              <span>看档案</span>
              <KIcon name="chev" :size="13" />
            </RouterLink>
          </div>
        </div>

        <div
          v-for="item in group.items"
          :key="itemKey(item)"
          class="relative overflow-hidden border-b border-line transition-all duration-350"
          :class="
            animState[itemKey(item)] === 'collapsing'
              ? 'max-h-0 border-b-0 py-0 opacity-0'
              : 'max-h-[460px] py-4 opacity-100'
          "
        >
          <div class="num flex items-center gap-2 text-[12px] font-medium text-ink-3">
            <span>{{ KIND_LABELS[item.kind] ?? CATEGORY_LABELS[item.category] ?? item.category }}</span>
            <span
              v-if="item.kind === 'fact'"
              :class="item.confidence < 0.7 ? 'font-semibold text-ochre' : ''"
            >
              置信 {{ item.confidence.toFixed(2) }}{{ item.confidence < 0.7 ? ' · 请留意' : '' }}
            </span>
          </div>

          <div class="mt-1.5 font-serif text-[17px] leading-[1.65] text-ink">
            {{ item.content }}
          </div>

          <div
            v-if="item.conflicts_with_content"
            data-testid="fact-conflict-hint"
            class="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-[8px] border border-ochre/30 bg-ochre-soft px-2.5 py-1.5 text-[12.5px] text-ochre"
          >
            <span class="min-w-0 flex-1">可能更新旧记录：{{ item.conflicts_with_content }}</span>
            <button
              v-if="item.kind === 'fact'"
              type="button"
              data-testid="confirm-replace-conflict"
              class="shrink-0 font-semibold underline underline-offset-2 hover:opacity-80 disabled:opacity-40"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="confirmOne(item, true)"
            >
              替换旧记录并记下
            </button>
          </div>

          <div v-if="item.evidence || item.thumb_url" class="mt-2.5 flex items-center gap-2.5 text-[12.5px] text-ink-3">
            <button
              v-if="item.thumb_url"
              type="button"
              class="h-[38px] w-[38px] shrink-0 overflow-hidden rounded-[7px] border border-line bg-bg-2"
              aria-label="看原图"
              @click="openLightbox(item.thumb_url)"
            >
              <img :src="item.thumb_url" alt="" class="h-full w-full object-cover" />
            </button>
            <span v-if="item.evidence" class="min-w-0 flex-1 leading-relaxed">
              出处：{{ item.evidence }}
            </span>
            <button
              v-if="item.thumb_url"
              type="button"
              class="shrink-0 text-[12.5px] text-ink-2 hover:text-ink hover:underline"
              @click="openLightbox(item.thumb_url)"
            >
              看原图
            </button>
          </div>

          <!-- 归属待定 -->
          <div v-if="item.kind === 'unassigned'" class="mt-3.5 flex gap-2">
            <div class="min-w-0 flex-1">
              <KSelect
                :model-value="pickedPerson[item.id] ?? null"
                :options="personOptions"
                placeholder="归给谁…"
                :disabled="busy !== null"
                @update:model-value="(v) => { pickedPerson[item.id] = typeof v === 'number' ? v : null }"
              />
            </div>
            <KButton
              variant="text"
              size="sm"
              :disabled="busy !== null"
              data-testid="dismiss-unassigned"
              @click="dismissUnassigned(item.id)"
            >
              忽略
            </KButton>
            <KButton
              variant="primary"
              :disabled="busy !== null || !pickedPerson[item.id]"
              @click="assignOne(item.id)"
            >
              指派
            </KButton>
          </div>

          <!-- 事件 / 往来 / 新联系人 -->
          <div
            v-else-if="KIND_ENDPOINTS[item.kind]"
            class="mt-3.5 flex flex-wrap items-center gap-2 @[900px]/app:justify-end"
          >
            <div v-if="item.kind === 'new_person'" class="mr-auto flex items-center gap-1.5 text-[12.5px] text-ink-2">
              <span>落入</span>
              <button
                type="button"
                class="rounded-[6px] border px-2 py-1 text-[12px]"
                :class="(newPersonCircle[item.id] ?? 'pool') === 'pool' ? 'border-ink bg-ink text-bg' : 'border-line text-ink-2'"
                @click="newPersonCircle[item.id] = 'pool'"
              >
                泛客池
              </button>
              <button
                type="button"
                class="rounded-[6px] border px-2 py-1 text-[12px]"
                :class="newPersonCircle[item.id] === 'core' ? 'border-ink bg-ink text-bg' : 'border-line text-ink-2'"
                @click="newPersonCircle[item.id] = 'core'"
              >
                核心圈
              </button>
            </div>
            <KButton
              v-if="item.kind === 'new_person' && personOptions.length"
              variant="line"
              size="sm"
              class="flex-1 @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              data-testid="merge-pending-person-toggle"
              @click="startMergePerson(item.id)"
            >
              合并到已有
            </KButton>
            <KButton
              v-if="item.kind === 'event' || item.kind === 'ledger'"
              variant="line"
              size="sm"
              class="flex-1 @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="startTypedEdit(item)"
            >
              <KIcon name="edit" :size="14" />
              <span>{{ typedEditKey === itemKey(item) ? '收起微调' : '微调' }}</span>
            </KButton>
            <KButton
              variant="text"
              size="sm"
              class="flex-1 @[900px]/app:min-w-[88px] @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="rejectTyped(item)"
            >
              <KIcon name="x" :size="15" />
              <span>不记</span>
            </KButton>
            <KButton
              variant="seal"
              size="sm"
              class="flex-1 @[900px]/app:min-w-[88px] @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="confirmTyped(item)"
            >
              <KIcon name="check" :size="15" :stroke-width="2.2" />
              <span>记下</span>
            </KButton>
            <div
              v-if="item.kind === 'event' && typedEditKey === itemKey(item)"
              class="mt-2 grid w-full grid-cols-1 gap-2 border-t border-line pt-2.5 sm:grid-cols-2"
            >
              <KInput v-model="typedEditForm.title" placeholder="事件标题" />
              <KInput v-model="typedEditForm.occurs_on" type="date" />
            </div>
            <div
              v-if="item.kind === 'ledger' && typedEditKey === itemKey(item)"
              class="mt-2 grid w-full grid-cols-1 gap-2 border-t border-line pt-2.5 sm:grid-cols-2"
            >
              <KInput v-model="typedEditForm.amount" type="number" step="0.01" placeholder="金额" />
              <KInput v-model="typedEditForm.note" placeholder="备注（可选）" />
            </div>
            <div
              v-if="item.kind === 'new_person' && mergingPersonId === item.id"
              class="mt-2 flex w-full items-center gap-2 border-t border-line pt-2.5"
              data-testid="merge-pending-person-panel"
            >
              <div class="min-w-0 flex-1">
                <KSelect
                  :model-value="mergeTargetId"
                  :options="personOptions"
                  placeholder="选择要合并进哪位已有联系人…"
                  :disabled="busy !== null"
                  @update:model-value="(v) => { mergeTargetId = typeof v === 'number' ? v : null }"
                />
              </div>
              <KButton
                variant="primary"
                size="sm"
                :disabled="busy !== null || !mergeTargetId"
                data-testid="merge-pending-person-submit"
                @click="submitMergePerson(item.id)"
              >
                确认合并
              </KButton>
            </div>
          </div>

          <!-- 就地编辑 -->
          <div v-else-if="editingId === item.id" class="mt-3.5 space-y-2.5">
            <KTextarea v-model="editForm.content" :rows="3" maxlength="2000" />
            <div class="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <KSelect
                :model-value="editForm.personId || null"
                :options="personOptions"
                placeholder="归属给谁…"
                @update:model-value="(v) => { editForm.personId = typeof v === 'number' ? v : 0 }"
              />
              <KSelect
                :model-value="editForm.category"
                :options="CATEGORIES"
                @update:model-value="(v) => { editForm.category = String(v ?? 'preference') }"
              />
              <KSelect
                :model-value="editForm.layer"
                :options="LAYERS"
                @update:model-value="(v) => { editForm.layer = String(v ?? 'attitude') }"
              />
            </div>
            <div class="flex justify-end gap-2">
              <KButton variant="line" size="sm" :disabled="busy !== null" @click="editingId = null">
                取消
              </KButton>
              <KButton variant="seal" size="sm" :disabled="busy !== null" @click="saveEdit(item)">
                保存并记下
              </KButton>
            </div>
          </div>

          <!-- 事实：不记 / 改 / 记下 -->
          <div v-else class="mt-3.5 flex gap-2 @[900px]/app:justify-end">
            <KButton
              variant="text"
              size="sm"
              class="flex-1 @[900px]/app:min-w-[88px] @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="rejectOne(item)"
            >
              <KIcon name="x" :size="15" />
              <span>不记</span>
            </KButton>
            <KButton
              variant="line"
              size="sm"
              class="flex-1 @[900px]/app:min-w-[88px] @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="startEdit(item, group.person_id)"
            >
              <KIcon name="edit" :size="14" />
              <span>改</span>
            </KButton>
            <KButton
              variant="seal"
              size="sm"
              class="flex-1 @[900px]/app:min-w-[88px] @[900px]/app:flex-none"
              :disabled="busy !== null || Boolean(animState[itemKey(item)])"
              @click="confirmOne(item)"
            >
              <KIcon name="check" :size="15" :stroke-width="2.2" />
              <span>记下</span>
            </KButton>
          </div>

          <!-- 盖章动画 -->
          <div
            v-if="animState[itemKey(item)] === 'stamping'"
            class="pointer-events-none absolute top-1/2 right-4 -translate-y-1/2"
          >
            <Stamp text="已记" />
          </div>
        </div>
      </section>
    </template>

    <KEmpty
      v-else
      title="当前没有待核对的历史条目"
      description="新录入的语音、截图或文字会自动整理并直接写入客户档案；如需撤回，可在「今日」或客户档案页的提示条一键撤销。"
      class="py-16"
    >
      <template #icon>
        <div class="mb-4 flex justify-center">
          <SealMark text="毕" size="lg" />
        </div>
      </template>
    </KEmpty>

    <ImageLightbox
      v-model:show="lightboxOpen"
      v-model:index="lightboxIndex"
      :images="lightboxImages"
    />
  </div>
</template>
