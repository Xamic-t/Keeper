<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { Circle, PersonListItem, PromotionCandidateOut, TagOut } from '@/api/types'
import { type DuplicateCandidateOut, v118Api } from '@/api/v118'
import { buildHighlightSpans, matchPinyinInitials } from '@/lib/pinyin'
import { usePersonsStore } from '@/stores/persons'
import {
  KBadge,
  KButton,
  KCheck,
  KEmpty,
  KIcon,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KSkeleton,
  KSpinner,
  useToast,
} from '@/ui'

const PersonImportSheet = defineAsyncComponent(() => import('@/components/PersonImportSheet.vue'))

defineProps<{
  selectedId?: number | null
}>()

const route = useRoute()
const router = useRouter()
const toast = useToast()
const personsStore = usePersonsStore()

const circle = ref<Circle>('core')
const items = ref<PersonListItem[]>(personsStore.loadedCircle.core ? personsStore.byCircle.core : [])
const tags = ref<TagOut[]>(personsStore.tagsLoaded ? personsStore.tags : [])
const coreCount = ref(personsStore.coreCount)
const poolCount = ref(personsStore.poolCount)
const promotionCandidates = ref<PromotionCandidateOut[]>(
  personsStore.promotionsLoaded ? personsStore.promotionCandidates : [],
)
const showPromotions = ref(false)
const promoBusyId = ref<number | null>(null)
const keyword = ref('')
const tagFilter = ref('')
const personaFilter = ref('')
const loading = ref(!personsStore.loadedCircle.core)
const listError = ref('')
const showCreate = ref(false)
const showImport = ref(false)
const importMounted = ref(false)
const nickname = ref('')
const createCircle = ref<Circle>('core')
const creating = ref(false)
const createError = ref('')

// v1.1.8：多选批量打标/换圈
const selectMode = ref(false)
const selectedIds = ref<number[]>([])
const batchBusy = ref(false)
const showBatchTagSheet = ref(false)
const batchAddInput = ref('')
const batchRemoveInput = ref('')

// v1.1.8：重复联系人扫描与无损合并
const showDuplicates = ref(false)
const duplicatesLoading = ref(false)
const duplicatesError = ref('')
const duplicates = ref<DuplicateCandidateOut[]>([])
const mergingPairKey = ref('')

// v1.1.8：大列表轻量窗口化渲染（超 60 位时启用，避免 DOM 节点膨胀）
const VIRTUAL_THRESHOLD = 60
const VIRTUAL_ROW_HEIGHT = 64
const VIRTUAL_OVERSCAN = 8
const VIRTUAL_VIEWPORT_HEIGHT = 560
const virtualScrollTop = ref(0)
const listContainerRef = ref<HTMLElement | null>(null)

function resetListScroll(): void {
  virtualScrollTop.value = 0
  if (listContainerRef.value) {
    listContainerRef.value.scrollTop = 0
  }
}

const CORE_SOFT_LIMIT = 50
const PRESET_BATCH_TAGS = [
  '老板',
  '直属领导',
  '核心决策人',
  '贵人',
  '大客户',
  '合作伙伴',
  '资源方',
  '同行',
  '长辈',
]

const PRIORITY_ROLE_ORDER = [
  '老板',
  '直属领导',
  '领导',
  '核心决策人',
  '决策人',
  '贵人',
  '大客户',
  '合作伙伴',
  '资源方',
]

const stageLabels: Record<string, string> = {
  new: '新识',
  familiar: '熟悉',
  core: '核心',
  cold: '冷淡',
}

const tagKeyLabels: Record<string, string> = {
  industry: '行业',
  family: '家庭',
  preference: '偏好',
  situation: '近况',
  value: '价值',
  stage: '阶段',
}

const duplicateReasonLabels: Record<string, string> = {
  exact_nickname: '昵称完全相同',
  alias_overlap: '昵称/别名重合',
  shared_platform_id: '平台账号相同',
  shared_contact: '联系方式相同',
  similar_name: '名称前缀相近',
}

const circleOptions = computed(() => [
  { value: 'core', label: `核心圈 ${coreCount.value}` },
  { value: 'pool', label: `泛客池 ${poolCount.value}` },
])

const createCircleOptions = [
  { value: 'core', label: '核心圈' },
  { value: 'pool', label: '泛客池' },
]

const isSearching = computed(() => keyword.value.trim().length > 0)

function tagLabel(tag: TagOut) {
  return `${tagKeyLabels[tag.key] ?? tag.key} · ${tag.value}`
}

const tagOptions = computed(() => {
  const seen = new Map<string, string>()
  for (const tag of tags.value) {
    const label = tagLabel(tag)
    if (!seen.has(label)) seen.set(label, `${tag.key}:${tag.value}`)
  }
  return [...seen.entries()].map(([label, value]) => ({ label, value }))
})

const tagFilterOptions = computed(() => [
  { label: '全部客户', value: '' },
  ...tagOptions.value,
])

const personaTagOptions = computed(() => {
  const seen = new Set<string>()
  for (const p of items.value) {
    for (const t of p.persona_tags ?? []) {
      if (t) seen.add(t)
    }
  }
  return [...seen].sort((a, b) => {
    const ia = PRIORITY_ROLE_ORDER.indexOf(a)
    const ib = PRIORITY_ROLE_ORDER.indexOf(b)
    if (ia !== -1 && ib !== -1) return ia - ib
    if (ia !== -1) return -1
    if (ib !== -1) return 1
    return 0
  })
})

/** 搜索时合并后端结果与本地缓存中的拼音首字母命中（例如输入 wj 瞬搜「王姐」）。 */
const mergedSearchItems = computed<PersonListItem[]>(() => {
  const kw = keyword.value.trim()
  if (!kw) return items.value

  const map = new Map<number, PersonListItem>()
  for (const person of items.value) {
    map.set(person.id, person)
  }

  const cachedPool = [...personsStore.byCircle.core, ...personsStore.byCircle.pool]
  for (const person of cachedPool) {
    if (map.has(person.id)) continue
    const nicknameHit = matchPinyinInitials(person.nickname, kw).matched
    const tagHit = (person.persona_tags ?? []).some((t) => matchPinyinInitials(t, kw).matched)
    if (nicknameHit || tagHit) {
      map.set(person.id, person)
    }
  }
  return [...map.values()]
})

const visibleItems = computed(() => {
  let list = mergedSearchItems.value
  if (personaFilter.value) {
    list = list.filter((person) => (person.persona_tags ?? []).includes(personaFilter.value))
  }
  if (!tagFilter.value) return list
  const [key, ...rest] = tagFilter.value.split(':')
  const value = rest.join(':')
  const personIds = new Set(
    tags.value.filter((tag) => tag.key === key && tag.value === value).map((tag) => tag.person_id),
  )
  return list.filter((person) => personIds.has(person.id))
})

const useVirtualized = computed(() => visibleItems.value.length > VIRTUAL_THRESHOLD)

const virtualWindow = computed(() => {
  const total = visibleItems.value.length
  if (!useVirtualized.value) {
    return {
      items: visibleItems.value,
      topPad: 0,
      bottomPad: 0,
    }
  }
  const start = Math.max(0, Math.floor(virtualScrollTop.value / VIRTUAL_ROW_HEIGHT) - VIRTUAL_OVERSCAN)
  const visibleCount = Math.ceil(VIRTUAL_VIEWPORT_HEIGHT / VIRTUAL_ROW_HEIGHT) + VIRTUAL_OVERSCAN * 2
  const end = Math.min(total, start + visibleCount)
  return {
    items: visibleItems.value.slice(start, end),
    topPad: start * VIRTUAL_ROW_HEIGHT,
    bottomPad: Math.max(0, (total - end) * VIRTUAL_ROW_HEIGHT),
  }
})

function onVirtualScroll(event: Event): void {
  const target = event.target as HTMLElement | null
  if (target) {
    virtualScrollTop.value = target.scrollTop
  }
}

const selectedSet = computed(() => new Set(selectedIds.value))

function toggleSelectMode(): void {
  selectMode.value = !selectMode.value
  if (!selectMode.value) {
    selectedIds.value = []
  }
}

function toggleSelectPerson(personId: number): void {
  if (selectedSet.value.has(personId)) {
    selectedIds.value = selectedIds.value.filter((id) => id !== personId)
  } else {
    selectedIds.value = [...selectedIds.value, personId]
  }
}

function toggleSelectAllVisible(): void {
  const visibleIds = visibleItems.value.map((p) => p.id)
  if (visibleIds.length > 0 && visibleIds.every((id) => selectedSet.value.has(id))) {
    selectedIds.value = []
  } else {
    selectedIds.value = visibleIds
  }
}

function applyLocalCircleChange(ids: Set<number>, targetCircle: Circle): void {
  const fromCircle: Circle = targetCircle === 'core' ? 'pool' : 'core'
  const known = new Map<number, PersonListItem>()
  for (const p of [...personsStore.byCircle.core, ...personsStore.byCircle.pool, ...items.value]) {
    if (ids.has(p.id)) known.set(p.id, p)
  }
  const movedItems: PersonListItem[] = []
  for (const p of known.values()) {
    if (p.circle !== targetCircle) {
      movedItems.push({ ...p, circle: targetCircle })
    }
  }
  const movedIds = new Set(movedItems.map((p) => p.id))

  personsStore.byCircle[fromCircle] = personsStore.byCircle[fromCircle].filter((p) => !movedIds.has(p.id))
  const existingTargetIds = new Set(personsStore.byCircle[targetCircle].map((p) => p.id))
  const toAdd = movedItems.filter((p) => !existingTargetIds.has(p.id))
  personsStore.byCircle[targetCircle] = [
    ...toAdd,
    ...personsStore.byCircle[targetCircle].map((p) => (ids.has(p.id) ? { ...p, circle: targetCircle } : p)),
  ]

  const delta = movedItems.length
  if (delta > 0) {
    if (targetCircle === 'core') {
      coreCount.value += delta
      poolCount.value = Math.max(0, poolCount.value - delta)
    } else {
      poolCount.value += delta
      coreCount.value = Math.max(0, coreCount.value - delta)
    }
    personsStore.coreCount = coreCount.value
    personsStore.poolCount = poolCount.value
  }

  if (!isSearching.value && circle.value !== targetCircle) {
    items.value = items.value.filter((p) => !ids.has(p.id))
  } else {
    items.value = items.value.map((p) => (ids.has(p.id) ? { ...p, circle: targetCircle } : p))
  }
}

async function runBatchCircle(targetCircle: Circle): Promise<void> {
  if (!selectedIds.value.length || batchBusy.value) return
  batchBusy.value = true
  try {
    const res = await v118Api.batchUpdatePersons({
      person_ids: selectedIds.value,
      circle: targetCircle,
    })
    applyLocalCircleChange(new Set(res.updated_ids), targetCircle)
    selectedIds.value = []
    selectMode.value = false
    toast.success(`已将 ${res.updated_count} 位移入${targetCircle === 'core' ? '核心圈' : '泛客池'}`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '批量切换圈层失败')
  } finally {
    batchBusy.value = false
  }
}

function parseTagInput(raw: string): string[] {
  return raw
    .split(/[,，、\s]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

function appendPresetBatchTag(tag: string): void {
  const existing = parseTagInput(batchAddInput.value)
  if (!existing.includes(tag)) {
    batchAddInput.value = [...existing, tag].join('，')
  }
}

async function submitBatchTags(): Promise<void> {
  const addTags = parseTagInput(batchAddInput.value)
  const removeTags = parseTagInput(batchRemoveInput.value)
  if (!addTags.length && !removeTags.length) {
    toast.info('请输入至少一个要添加或移除的标签')
    return
  }
  batchBusy.value = true
  try {
    const res = await v118Api.batchUpdatePersons({
      person_ids: selectedIds.value,
      add_persona_tags: addTags.length ? addTags : undefined,
      remove_persona_tags: removeTags.length ? removeTags : undefined,
    })
    const updatedSet = new Set(res.updated_ids)
    const removeLower = new Set(res.removed_tags.map((t) => t.toLowerCase()))
    const updateOne = (p: PersonListItem): PersonListItem => {
      if (!updatedSet.has(p.id)) return p
      const kept = (p.persona_tags ?? []).filter((t) => !removeLower.has(t.toLowerCase()))
      const seen = new Set(kept.map((t) => t.toLowerCase()))
      for (const add of res.added_tags) {
        if (!seen.has(add.toLowerCase()) && kept.length < 12) {
          seen.add(add.toLowerCase())
          kept.push(add)
        }
      }
      return { ...p, persona_tags: kept }
    }
    items.value = items.value.map(updateOne)
    personsStore.byCircle.core = personsStore.byCircle.core.map(updateOne)
    personsStore.byCircle.pool = personsStore.byCircle.pool.map(updateOne)

    batchAddInput.value = ''
    batchRemoveInput.value = ''
    showBatchTagSheet.value = false
    selectedIds.value = []
    selectMode.value = false
    toast.success(`已批量更新 ${res.updated_count} 位客户的标签`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '批量更新标签失败')
  } finally {
    batchBusy.value = false
  }
}

async function openDuplicatesModal(): Promise<void> {
  showDuplicates.value = true
  duplicatesLoading.value = true
  duplicatesError.value = ''
  try {
    duplicates.value = await v118Api.findDuplicatePersons()
  } catch (err) {
    duplicatesError.value = err instanceof Error ? err.message : '扫描重复客户失败'
  } finally {
    duplicatesLoading.value = false
  }
}

function swapDuplicatePair(index: number): void {
  const pair = duplicates.value[index]
  if (!pair) return
  duplicates.value[index] = {
    ...pair,
    primary: pair.duplicate,
    duplicate: pair.primary,
  }
}

async function confirmMergePair(pair: DuplicateCandidateOut): Promise<void> {
  const pairKey = `${pair.primary.id}-${pair.duplicate.id}`
  mergingPairKey.value = pairKey
  try {
    const res = await v118Api.mergePersons(pair.primary.id, pair.duplicate.id)
    const movedTotal = Object.values(res.moved).reduce((acc, n) => acc + n, 0)
    // 本地移除已合并的重复人并按后端最终圈层同步缓存，避免整页重排抖动与计数偏移
    const allCached = [...personsStore.byCircle.core, ...personsStore.byCircle.pool, ...items.value]
    const prevPrimary = allCached.find((p) => p.id === res.primary_id)
    const updatedPrimary: PersonListItem | null = prevPrimary
      ? { ...prevPrimary, nickname: res.nickname, persona_tags: res.persona_tags, circle: res.circle }
      : null

    items.value = items.value
      .filter((p) => p.id !== res.merged_from_id)
      .map((p) =>
        p.id === res.primary_id
          ? { ...p, nickname: res.nickname, persona_tags: res.persona_tags, circle: res.circle }
          : p,
      )
    if (!isSearching.value && updatedPrimary && circle.value !== res.circle) {
      items.value = items.value.filter((p) => p.id !== res.primary_id)
    }

    const filterAndUpdate = (list: PersonListItem[]) =>
      list.filter((p) => p.id !== res.merged_from_id && p.id !== res.primary_id)
    const nextCore = filterAndUpdate(personsStore.byCircle.core)
    const nextPool = filterAndUpdate(personsStore.byCircle.pool)
    if (updatedPrimary) {
      if (res.circle === 'core') {
        nextCore.unshift(updatedPrimary)
      } else {
        nextPool.unshift(updatedPrimary)
      }
    }
    personsStore.byCircle.core = nextCore
    personsStore.byCircle.pool = nextPool

    // 统一按 (原 primary 圈层 + 原 duplicate 圈层) -> 最终 res.circle 差值重算计数，覆盖 pool->core 升格
    let coreDelta = res.circle === 'core' ? 1 : 0
    let poolDelta = res.circle === 'pool' ? 1 : 0
    if (pair.primary.circle === 'core') coreDelta -= 1
    else poolDelta -= 1
    if (pair.duplicate.circle === 'core') coreDelta -= 1
    else poolDelta -= 1
    coreCount.value = Math.max(0, coreCount.value + coreDelta)
    poolCount.value = Math.max(0, poolCount.value + poolDelta)
    personsStore.coreCount = coreCount.value
    personsStore.poolCount = poolCount.value
    duplicates.value = duplicates.value.filter(
      (item) =>
        item.primary.id !== res.merged_from_id && item.duplicate.id !== res.merged_from_id,
    )
    const warnings: string[] = []
    if (res.dropped_persona_tags?.length) {
      warnings.push(`超出上限未保留标签：${res.dropped_persona_tags.join('、')}`)
    }
    if (res.note_truncated) {
      warnings.push('合并后备注已截断至 2000 字')
    }
    if (warnings.length) {
      toast.info(`已合并到「${res.nickname}」（迁移 ${movedTotal} 条），${warnings.join('；')}`)
    } else {
      toast.success(`已无损合并到「${res.nickname}」（迁移 ${movedTotal} 条关联记录）`)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '合并失败')
  } finally {
    mergingPairKey.value = ''
  }
}

function relativeLast(iso: string | null): string {
  if (!iso) return ''
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  const diffDays = Math.floor((Date.now() - at.getTime()) / 86400000)
  if (diffDays <= 0) return '今天'
  if (diffDays === 1) return '昨天'
  if (diffDays < 30) return `${diffDays} 天前`
  return `${at.getMonth() + 1}-${String(at.getDate()).padStart(2, '0')}`
}

async function load(opts?: { silent?: boolean }) {
  const kw = keyword.value.trim()
  const hasCached = !kw && personsStore.loadedCircle[circle.value]
  if (hasCached) {
    items.value = personsStore.byCircle[circle.value]
    coreCount.value = personsStore.coreCount
    poolCount.value = personsStore.poolCount
  }
  const showLoader = !opts?.silent && !hasCached && items.value.length === 0
  if (showLoader) loading.value = true
  listError.value = ''
  try {
    items.value = await personsStore.fetchList({ circle: circle.value, keyword: kw })
    coreCount.value = personsStore.coreCount
    poolCount.value = personsStore.poolCount
  } catch (err) {
    if (!hasCached) items.value = []
    listError.value = err instanceof Error ? err.message : '客户列表没取到，刷新试试'
  } finally {
    loading.value = false
  }
}

async function loadPromotions() {
  try {
    promotionCandidates.value = await personsStore.fetchPromotions()
  } catch {
    if (!personsStore.promotionsLoaded) promotionCandidates.value = []
  }
}

async function loadTags() {
  try {
    tags.value = await personsStore.fetchTags()
  } catch {
    if (!personsStore.tagsLoaded) tags.value = []
  }
}

function openCreate() {
  createCircle.value = circle.value
  createError.value = ''
  showCreate.value = true
}

function openImport() {
  importMounted.value = true
  showImport.value = true
}

function onImported() {
  personsStore.reset()
  void load({ silent: true })
  void loadTags()
  void loadPromotions()
}

function switchCircle(next: string) {
  const target: Circle = next === 'pool' ? 'pool' : 'core'
  if (circle.value === target) return
  circle.value = target
  showPromotions.value = false
  resetListScroll()
  void load()
}

async function promoteCandidate(personId: number) {
  promoBusyId.value = personId
  try {
    await api.patch(`/persons/${personId}/circle`, { circle: 'core' })
    personsStore.removePromotionCandidate(personId)
    promotionCandidates.value = promotionCandidates.value.filter((c) => c.person_id !== personId)
    toast.success('已移入核心圈')
    await load({ silent: true })
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    promoBusyId.value = null
  }
}

async function dismissCandidate(personId: number) {
  promoBusyId.value = personId
  try {
    await api.post(`/persons/${personId}/promotion-dismiss`)
    personsStore.removePromotionCandidate(personId)
    promotionCandidates.value = promotionCandidates.value.filter((c) => c.person_id !== personId)
    toast.info('30 天内不再提示这位客户')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    promoBusyId.value = null
  }
}

async function create() {
  if (!nickname.value.trim()) {
    createError.value = '请填写称呼'
    return
  }
  creating.value = true
  createError.value = ''
  try {
    await api.post('/persons', {
      nickname: nickname.value.trim(),
      circle: createCircle.value,
    })
    nickname.value = ''
    showCreate.value = false
    toast.success('已新建客户档案')
    await Promise.all([load(), loadTags()])
  } catch (err) {
    createError.value = err instanceof Error ? err.message : '创建失败'
  } finally {
    creating.value = false
  }
}

let searchTimer: number | null = null

function clearSearchTimer() {
  if (searchTimer !== null) {
    window.clearTimeout(searchTimer)
    searchTimer = null
  }
}

function search() {
  clearSearchTimer()
  void load()
}

watch(keyword, () => {
  resetListScroll()
  clearSearchTimer()
  searchTimer = window.setTimeout(() => {
    searchTimer = null
    void load()
  }, 250)
})

watch([personaFilter, tagFilter], () => {
  resetListScroll()
})

onMounted(() => {
  void load()
  void loadTags()
  void loadPromotions()
  if (route.query.import === '1') {
    openImport()
    void router.replace({ query: { ...route.query, import: undefined } })
  }
})

onUnmounted(clearSearchTimer)

defineExpose({
  reload: async () => {
    await Promise.all([load(), loadPromotions()])
  },
})
</script>

<template>
  <div class="min-w-0">
    <header class="pt-2.5 pb-4 @[900px]/app:pt-10 @[900px]/app:pb-[18px]">
      <div class="flex items-end justify-between gap-3">
        <div>
          <h1 class="type-large-title text-[var(--text-primary)]">
            客户
          </h1>
          <p class="num mt-1.5 flex flex-wrap items-center gap-x-2.5 text-[13px] text-ink-2">
            <span class="whitespace-nowrap">核心圈 {{ coreCount }} 位</span>
            <span class="whitespace-nowrap">泛客池 {{ poolCount }} 位</span>
          </p>
        </div>
        <div class="flex flex-wrap items-center justify-end gap-1.5">
          <KButton
            variant="text"
            size="sm"
            data-testid="persons-duplicates-btn"
            @click="openDuplicatesModal"
          >
            <span>查重</span>
          </KButton>
          <KButton
            :variant="selectMode ? 'primary' : 'text'"
            size="sm"
            data-testid="persons-batch-toggle"
            @click="toggleSelectMode"
          >
            <span>{{ selectMode ? '完成' : '多选' }}</span>
          </KButton>
          <KButton variant="line" size="sm" data-testid="persons-import-btn" @click="openImport">
            <span>导入</span>
          </KButton>
          <KButton variant="line" size="sm" @click="openCreate">
            <KIcon name="plus" :size="15" />
            <span>新建</span>
          </KButton>
        </div>
      </div>
    </header>

    <!-- 多选批量操作条（v1.1.8） -->
    <div
      v-if="selectMode"
      data-testid="persons-batch-bar"
      class="mb-3 flex flex-wrap items-center justify-between gap-2 border-y border-line bg-surface px-3 py-2 text-[12.5px]"
    >
      <div class="flex items-center gap-2">
        <span class="num font-medium text-ink">已选 {{ selectedIds.length }} 位</span>
        <button
          type="button"
          class="text-ink-2 underline-offset-2 hover:text-ink hover:underline"
          @click="toggleSelectAllVisible"
        >
          {{
            visibleItems.length > 0 && visibleItems.every((p) => selectedSet.has(p.id))
              ? '取消全选'
              : '全选当前'
          }}
        </button>
      </div>
      <div class="flex flex-wrap items-center gap-1.5">
        <KButton
          variant="line"
          size="sm"
          :disabled="!selectedIds.length || batchBusy"
          @click="showBatchTagSheet = true"
        >
          批量标签
        </KButton>
        <KButton
          v-if="circle === 'pool' || isSearching"
          variant="line"
          size="sm"
          :disabled="!selectedIds.length || batchBusy"
          @click="runBatchCircle('core')"
        >
          移入核心圈
        </KButton>
        <KButton
          v-if="circle === 'core' || isSearching"
          variant="line"
          size="sm"
          :disabled="!selectedIds.length || batchBusy"
          @click="runBatchCircle('pool')"
        >
          移入泛客池
        </KButton>
      </div>
    </div>

    <!-- 双圈层切换 -->
    <div class="mb-3">
      <KSegmented
        :model-value="circle"
        :options="circleOptions"
        data-testid="circle-switch"
        @update:model-value="switchCircle"
      />
    </div>

    <!-- 核心圈超过 50 人温和提醒（不硬拦截） -->
    <div
      v-if="circle === 'core' && coreCount > CORE_SOFT_LIMIT"
      class="mb-3 rounded-[10px] bg-bg-2 px-3 py-2 text-[12.5px] leading-relaxed text-ink-2"
    >
      核心圈已达 {{ coreCount }} 人，建议定期把低活跃客户移回泛客池以保持每日 3 分钟聚焦。
    </div>

    <!-- 泛客池顶部升格提示条（克制单行，可展开） -->
    <div
      v-if="circle === 'pool' && promotionCandidates.length"
      data-testid="promotion-banner"
      class="mb-3 rounded-[10px] border border-line bg-surface px-3 py-2.5 text-[12.5px]"
    >
      <button
        type="button"
        class="flex w-full items-center justify-between gap-2 text-left text-ink"
        @click="showPromotions = !showPromotions"
      >
        <span>近期有 {{ promotionCandidates.length }} 位泛客出现高频或大额信号，点击查看</span>
        <KIcon name="chev" :size="13" :class="showPromotions ? 'rotate-90 transition-transform' : 'transition-transform'" />
      </button>

      <div v-if="showPromotions" class="mt-2.5 space-y-2.5 border-t border-line pt-2.5">
        <div
          v-for="cand in promotionCandidates"
          :key="cand.person_id"
          class="space-y-1.5 border-b border-line pb-2.5 last:border-b-0 last:pb-0"
        >
          <div class="flex items-baseline justify-between gap-2">
            <RouterLink
              :to="{ name: 'person', params: { id: cand.person_id } }"
              class="font-serif text-[14.5px] font-bold text-ink hover:underline"
            >
              {{ cand.nickname }}
            </RouterLink>
          </div>
          <p class="text-[12px] leading-relaxed text-ink-2">
            {{ cand.reasons.join(' · ') }}
          </p>
          <div class="flex items-center gap-2 pt-0.5">
            <KButton
              variant="line"
              size="sm"
              :disabled="promoBusyId === cand.person_id"
              @click="promoteCandidate(cand.person_id)"
            >
              移入核心圈
            </KButton>
            <KButton
              variant="text"
              size="sm"
              :disabled="promoBusyId === cand.person_id"
              @click="dismissCandidate(cand.person_id)"
            >
              暂不关注
            </KButton>
          </div>
        </div>
      </div>
    </div>

    <!-- 搜索（跨两层全局搜索 + 拼音首字母秒搜） -->
    <form class="mb-2.5 flex min-w-0 items-center gap-2" @submit.prevent="search">
      <label
        class="flex h-[42px] min-w-0 flex-1 items-center gap-2 rounded-[12px] bg-bg-2 px-3 text-ink-3"
      >
        <KIcon name="search" :size="16" class="shrink-0" />
        <input
          v-model="keyword"
          type="search"
          placeholder="搜称呼、别名或拼音首字母（如 cz）"
          aria-label="搜客户称呼或别名"
          class="min-w-0 flex-1 border-0 bg-transparent text-[14.5px] text-ink outline-none placeholder:text-ink-3"
        />
      </label>
      <KButton variant="line" size="sm" type="submit" class="h-[42px] shrink-0">搜索</KButton>
    </form>

    <!-- 身份标签快捷筛选胶囊（v1.1.0） -->
    <div
      v-if="personaTagOptions.length"
      class="mb-2.5 flex flex-wrap items-center gap-1.5 pb-0.5"
      data-testid="persona-filter-bar"
    >
      <button
        type="button"
        class="shrink-0 rounded-full px-3 py-1 text-[12px] font-medium transition-colors"
        :class="
          !personaFilter
            ? 'bg-[var(--accent)] text-white'
            : 'bg-[var(--bg-grouped)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
        "
        @click="personaFilter = ''"
      >
        全部
      </button>
      <button
        v-for="pt in personaTagOptions"
        :key="pt"
        type="button"
        class="shrink-0 rounded-full px-3 py-1 text-[12px] font-medium transition-colors"
        :class="
          personaFilter === pt
            ? 'bg-[var(--accent)] text-white'
            : 'bg-[var(--bg-grouped)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
        "
        @click="personaFilter = personaFilter === pt ? '' : pt"
      >
        {{ pt }}
      </button>
    </div>

    <!-- 标签筛选 -->
    <div v-if="tagOptions.length" class="mb-3">
      <KSelect
        :model-value="tagFilter"
        variant="chip"
        :active="Boolean(tagFilter)"
        :options="tagFilterOptions"
        placeholder="全部客户"
        option-test-id="tag-filter-option"
        data-testid="tag-filter"
        @update:model-value="(v) => { tagFilter = String(v ?? '') }"
      />
    </div>

    <div
      v-if="listError"
      role="alert"
      class="mb-3 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
    >
      {{ listError }}
    </div>

    <KSkeleton v-if="loading" variant="list" />

    <div
      v-else-if="visibleItems.length"
      ref="listContainerRef"
      class="k-fade-in mt-1 overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)] @[900px]/app:bg-transparent @[900px]/app:shadow-none"
      :class="useVirtualized ? 'overflow-y-auto' : ''"
      :style="useVirtualized ? { maxHeight: `${VIRTUAL_VIEWPORT_HEIGHT}px` } : undefined"
      @scroll.passive="onVirtualScroll"
    >
      <div v-if="virtualWindow.topPad > 0" :style="{ height: `${virtualWindow.topPad}px` }" aria-hidden="true" />

      <template v-for="person in virtualWindow.items" :key="person.id">
        <div
          v-if="selectMode"
          data-testid="person-card"
          role="button"
          tabindex="0"
          class="flex w-full cursor-pointer items-center gap-3 border-b border-[var(--border-subtle)] px-4 transition-colors last:border-b-0 @[900px]/app:mb-0.5 @[900px]/app:rounded-[var(--radius-sm)] @[900px]/app:border-b-0 @[900px]/app:px-3 @[900px]/app:hover:bg-[var(--bg-grouped)]"
          :class="useVirtualized ? 'h-[64px] overflow-hidden py-2' : 'min-h-[56px] py-3 @[900px]/app:py-2.5'"
          @click="toggleSelectPerson(person.id)"
          @keydown.enter.prevent="toggleSelectPerson(person.id)"
          @keydown.space.prevent="toggleSelectPerson(person.id)"
        >
          <KCheck
            :model-value="selectedSet.has(person.id)"
            :aria-label="`选择 ${person.nickname}`"
            @click.stop
            @update:model-value="toggleSelectPerson(person.id)"
          />
          <div class="min-w-0 flex-1">
            <div
              class="flex items-center gap-1.5"
              :class="useVirtualized ? 'flex-nowrap overflow-hidden' : 'flex-wrap'"
            >
              <span class="truncate text-[15px] font-semibold leading-[1.3] text-[var(--text-primary)]">
                <template v-for="(seg, si) in buildHighlightSpans(person.nickname, keyword)" :key="si">
                  <mark v-if="seg.highlight" class="rounded-[3px] bg-seal-soft px-0.5 text-seal">{{ seg.text }}</mark>
                  <template v-else>{{ seg.text }}</template>
                </template>
              </span>
              <span
                v-for="pt in (person.persona_tags ?? []).slice(0, 2)"
                :key="pt"
                class="shrink-0 rounded-full bg-[var(--semantic-neutral-fill)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]"
              >
                {{ pt }}
              </span>
            </div>
            <div class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
              <span>{{ stageLabels[person.stage] ?? person.stage }}</span>
              <span v-if="person.stage_source === 'manual'"> · 手动</span>
            </div>
          </div>
          <span class="num shrink-0 whitespace-nowrap text-[12px] text-[var(--text-tertiary)]">
            {{ relativeLast(person.last_interaction_at) }}
          </span>
        </div>

        <RouterLink
          v-else
          :to="{ name: 'person', params: { id: person.id } }"
          data-testid="person-card"
          class="flex w-full items-center gap-3 border-b border-[var(--border-subtle)] px-4 transition-colors last:border-b-0 @[900px]/app:mb-0.5 @[900px]/app:rounded-[var(--radius-sm)] @[900px]/app:border-b-0 @[900px]/app:px-3 @[900px]/app:hover:bg-[var(--bg-grouped)]"
          :class="[
            useVirtualized ? 'h-[64px] overflow-hidden py-2' : 'min-h-[56px] py-3 @[900px]/app:py-2.5',
            selectedId === person.id
              ? '@[900px]/app:bg-[var(--accent-soft)] @[900px]/app:text-[var(--accent)]'
              : '',
          ]"
        >
          <div class="min-w-0 flex-1">
            <div
              class="flex items-center gap-1.5"
              :class="useVirtualized ? 'flex-nowrap overflow-hidden' : 'flex-wrap'"
            >
              <span class="truncate text-[15px] font-semibold leading-[1.3] text-[var(--text-primary)]">
                <template v-for="(seg, si) in buildHighlightSpans(person.nickname, keyword)" :key="si">
                  <mark v-if="seg.highlight" class="rounded-[3px] bg-seal-soft px-0.5 text-seal">{{ seg.text }}</mark>
                  <template v-else>{{ seg.text }}</template>
                </template>
              </span>
              <span
                v-for="pt in (person.persona_tags ?? []).slice(0, 2)"
                :key="pt"
                class="shrink-0 rounded-full bg-[var(--semantic-neutral-fill)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-secondary)]"
              >
                {{ pt }}
              </span>
              <span
                v-if="isSearching && person.circle"
                class="shrink-0 rounded-[5px] border border-[var(--border-hairline)] px-1.5 py-0.5 text-[10.5px] text-[var(--text-tertiary)]"
              >
                {{ person.circle === 'pool' ? '泛客' : '核心' }}
              </span>
            </div>
            <div class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
              <span>{{ stageLabels[person.stage] ?? person.stage }}</span>
              <span v-if="person.stage_source === 'manual'"> · 手动</span>
              <span v-if="!(person.persona_tags ?? []).length && person.tags.length">
                · {{ person.tags.slice(0, 2).join(' / ') }}
              </span>
            </div>
          </div>
          <span class="num shrink-0 whitespace-nowrap text-[12px] text-[var(--text-tertiary)]">
            {{ relativeLast(person.last_interaction_at) }}
          </span>
        </RouterLink>
      </template>

      <div v-if="virtualWindow.bottomPad > 0" :style="{ height: `${virtualWindow.bottomPad}px` }" aria-hidden="true" />
    </div>

    <KEmpty
      v-else
      :title="tagFilter ? '没有这个标签的客户' : circle === 'pool' ? '泛客池还是空的' : '核心圈还没有客户'"
      :description="tagFilter ? '换个标签看看' : '先新建一位客户，或直接语音、截图随手记让系统自动归档'"
    />

    <!-- 新建客户抽屉 -->
    <KSheet v-model:open="showCreate" title="新建客户">
      <form id="create-person-form" class="space-y-4" @submit.prevent="create">
        <KInput
          v-model="nickname"
          label="称呼"
          placeholder="比如「陈总」「王总监」"
          maxlength="50"
          :error="createError"
        />
        <div>
          <label class="mb-1.5 block text-[13px] font-medium text-ink-2">所属圈层</label>
          <KSegmented
            :model-value="createCircle"
            :options="createCircleOptions"
            @update:model-value="(v) => { createCircle = v === 'pool' ? 'pool' : 'core' }"
          />
        </div>
      </form>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="showCreate = false">取消</KButton>
        <KButton
          variant="primary"
          type="submit"
          form="create-person-form"
          class="flex-1"
          :loading="creating"
        >
          创建
        </KButton>
      </template>
    </KSheet>

    <!-- 批量打标抽屉（v1.1.8） -->
    <KSheet v-model:open="showBatchTagSheet" :title="`批量编辑标签（已选 ${selectedIds.length} 位）`">
      <div class="space-y-4">
        <KInput
          v-model="batchAddInput"
          label="添加身份小标签（逗号分隔）"
          placeholder="如：老板，核心决策人，大客户"
        />
        <div class="flex flex-wrap gap-1.5">
          <button
            v-for="preset in PRESET_BATCH_TAGS"
            :key="preset"
            type="button"
            class="rounded-full border border-line px-2.5 py-1 text-[12px] text-ink-2 hover:border-ink hover:text-ink"
            @click="appendPresetBatchTag(preset)"
          >
            + {{ preset }}
          </button>
        </div>
        <KInput
          v-model="batchRemoveInput"
          label="移除身份小标签（可选，逗号分隔）"
          placeholder="填写要从已选客户移除的标签"
        />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="showBatchTagSheet = false">取消</KButton>
        <KButton variant="primary" class="flex-1" :loading="batchBusy" @click="submitBatchTags">
          确认更新
        </KButton>
      </template>
    </KSheet>

    <!-- 重复客户查重与无损合并抽屉（v1.1.8） -->
    <KSheet v-model:open="showDuplicates" title="重复客户查重与无损合并">
      <div v-if="duplicatesLoading" class="flex items-center justify-center py-8">
        <KSpinner />
      </div>
      <div v-else-if="duplicatesError" class="rounded-[10px] bg-seal-soft px-3 py-2.5 text-[13px] text-seal">
        {{ duplicatesError }}
      </div>
      <div v-else-if="!duplicates.length" class="py-6 text-center text-[13.5px] text-ink-2">
        未发现疑似重复的客户档案。
      </div>
      <div v-else class="divide-y divide-line">
        <div
          v-for="(pair, idx) in duplicates"
          :key="`${pair.primary.id}-${pair.duplicate.id}`"
          class="space-y-2.5 py-3 first:pt-0 last:pb-0"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <KBadge v-for="r in pair.reasons" :key="r" tone="ochre">
                {{ duplicateReasonLabels[r] ?? r }}
              </KBadge>
            </div>
            <span class="num text-[12px] text-ink-3">匹配度 {{ Math.round(pair.score * 100) }}%</span>
          </div>

          <div class="grid grid-cols-1 gap-2 text-[13px] sm:grid-cols-2">
            <div class="border border-line bg-bg-2/50 px-3 py-2">
              <div class="text-[11px] font-semibold text-ink-3">保留为主档案</div>
              <div class="mt-0.5 font-serif text-[15px] font-bold text-ink">
                {{ pair.primary.nickname }}
              </div>
              <div class="num mt-0.5 text-[12px] text-ink-2">
                {{ pair.primary.circle === 'core' ? '核心圈' : '泛客池' }} · {{ pair.primary.record_count }} 条记录
              </div>
            </div>
            <div class="border border-line px-3 py-2">
              <div class="text-[11px] font-semibold text-seal">并入后删除</div>
              <div class="mt-0.5 font-serif text-[15px] font-bold text-ink">
                {{ pair.duplicate.nickname }}
              </div>
              <div class="num mt-0.5 text-[12px] text-ink-2">
                {{ pair.duplicate.circle === 'core' ? '核心圈' : '泛客池' }} · {{ pair.duplicate.record_count }} 条记录
              </div>
            </div>
          </div>

          <div class="flex items-center justify-end gap-2">
            <KButton variant="text" size="sm" @click="swapDuplicatePair(idx)">
              互换主次
            </KButton>
            <KButton
              variant="seal"
              size="sm"
              :loading="mergingPairKey === `${pair.primary.id}-${pair.duplicate.id}`"
              @click="confirmMergePair(pair)"
            >
              无损合并
            </KButton>
          </div>
        </div>
      </div>
    </KSheet>

    <PersonImportSheet
      v-if="importMounted"
      v-model:open="showImport"
      @imported="onImported"
    />
  </div>
</template>
