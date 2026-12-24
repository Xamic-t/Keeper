<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { Circle, PersonListItem, PromotionCandidateOut, TagOut } from '@/api/types'
import { usePersonsStore } from '@/stores/persons'
import {
  KButton,
  KEmpty,
  KIcon,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KSkeleton,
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

const CORE_SOFT_LIMIT = 50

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
  { label: '全部人', value: '' },
  ...tagOptions.value,
])

const personaTagOptions = computed(() => {
  const seen = new Set<string>()
  for (const p of items.value) {
    for (const t of p.persona_tags ?? []) {
      if (t) seen.add(t)
    }
  }
  return [...seen]
})

const visibleItems = computed(() => {
  let list = items.value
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
    listError.value = err instanceof Error ? err.message : '人没取到，刷新试试'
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
    toast.success('已新建联系人')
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
  clearSearchTimer()
  searchTimer = window.setTimeout(() => {
    searchTimer = null
    void load()
  }, 250)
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
          <h1 class="font-serif text-[32px] font-bold leading-[1.15] text-ink @[900px]/app:text-[28px]">
            人
          </h1>
          <p class="num mt-1.5 flex flex-wrap items-center gap-x-2.5 text-[13px] text-ink-2">
            <span class="whitespace-nowrap">核心圈 {{ coreCount }} 位</span>
            <span class="whitespace-nowrap">泛客池 {{ poolCount }} 位</span>
          </p>
        </div>
        <div class="flex items-center gap-1.5">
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

    <!-- 搜索（跨两层全局搜索） -->
    <form class="mb-2.5 flex min-w-0 items-center gap-2" @submit.prevent="search">
      <label
        class="flex h-[42px] min-w-0 flex-1 items-center gap-2 rounded-[12px] bg-bg-2 px-3 text-ink-3"
      >
        <KIcon name="search" :size="16" class="shrink-0" />
        <input
          v-model="keyword"
          type="search"
          placeholder="搜昵称或别名"
          aria-label="搜昵称或别名"
          class="min-w-0 flex-1 border-0 bg-transparent text-[14.5px] text-ink outline-none placeholder:text-ink-3"
        />
      </label>
      <KButton variant="line" size="sm" type="submit" class="h-[42px] shrink-0">搜索</KButton>
    </form>

    <!-- 身份标签快捷筛选胶囊（v1.1.0） -->
    <div
      v-if="personaTagOptions.length"
      class="no-scrollbar mb-2.5 flex items-center gap-1.5 overflow-x-auto pb-0.5"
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
        placeholder="全部人"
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
      class="k-fade-in mt-1 overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)] @[900px]/app:bg-transparent @[900px]/app:shadow-none"
    >
      <RouterLink
        v-for="person in visibleItems"
        :key="person.id"
        :to="{ name: 'person', params: { id: person.id } }"
        data-testid="person-card"
        class="flex min-h-[56px] w-full items-center gap-3 border-b border-[var(--border-subtle)] px-4 py-3 transition-colors last:border-b-0 @[900px]/app:mb-0.5 @[900px]/app:rounded-[var(--radius-sm)] @[900px]/app:border-b-0 @[900px]/app:px-3 @[900px]/app:py-2.5 @[900px]/app:hover:bg-[var(--bg-grouped)]"
        :class="
          selectedId === person.id
            ? '@[900px]/app:bg-[var(--accent-soft)] @[900px]/app:text-[var(--accent)]'
            : ''
        "
      >
        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="truncate text-[15px] font-semibold leading-[1.3] text-[var(--text-primary)]">
              {{ person.nickname }}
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
    </div>

    <KEmpty
      v-else
      :title="tagFilter ? '没有这个标签的人' : circle === 'pool' ? '泛客池还是空的' : '核心圈还没有人'"
      :description="tagFilter ? '换个标签看看' : '先建一个人，或者直接投喂截图让系统认出来'"
    />

    <KSheet v-model:open="showCreate" title="新建联系人">
      <form id="create-person-form" class="space-y-4" @submit.prevent="create">
        <KInput
          v-model="nickname"
          label="称呼"
          placeholder="比如「王姐」"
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

    <PersonImportSheet
      v-if="importMounted"
      v-model:open="showImport"
      @imported="onImported"
    />
  </div>
</template>
