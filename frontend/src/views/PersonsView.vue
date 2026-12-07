<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NAlert, NButton, NCard, NInput, NSelect, NSpin, NTag } from 'naive-ui'

import { api } from '@/api/client'
import type { PersonListItem, TagOut } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'

const router = useRouter()
const items = ref<PersonListItem[]>([])
const tags = ref<TagOut[]>([])
const total = ref(0)
const keyword = ref('')
const tagFilter = ref('')
const loading = ref(false)
const listError = ref('')
const showCreate = ref(false)
const nickname = ref('')
const creating = ref(false)
const error = ref('')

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

/** 「全部人」value 仍是 ''，NSelect 与原来的空 option 语义一致。 */
const tagFilterOptions = computed(() => [
  { label: '全部人', value: '' },
  ...tagOptions.value,
])

/** 纯 e2e 锚点：NSelect 的选项是库生成的 div，没有 role，getByRole 定位不到。 */
function tagFilterNodeProps() {
  return { 'data-testid': 'tag-filter-option' }
}

/** 标签筛选在前端做：20 人规模不值得为它加后端联表查询；先拉全量 tags，再按 person_id 过滤。 */
const visibleItems = computed(() => {
  if (!tagFilter.value) return items.value
  const [key, ...rest] = tagFilter.value.split(':')
  const value = rest.join(':')
  const personIds = new Set(
    tags.value.filter((tag) => tag.key === key && tag.value === value).map((tag) => tag.person_id),
  )
  return items.value.filter((person) => personIds.has(person.id))
})

async function load() {
  loading.value = true
  listError.value = ''
  try {
    const payload = await api.raw<{ data: PersonListItem[]; meta: { total: number } }>(
      `/persons?size=100${keyword.value ? `&keyword=${encodeURIComponent(keyword.value)}` : ''}`,
    )
    items.value = payload.data
    total.value = payload.meta.total
  } catch (err) {
    items.value = []
    total.value = 0
    listError.value = err instanceof Error ? err.message : '人没取到，刷新试试'
  } finally {
    loading.value = false
  }
}

async function loadTags() {
  try {
    tags.value = await api.get<TagOut[]>('/tags')
  } catch {
    // 标签是增强筛选，拿不到不阻塞人列表
    tags.value = []
  }
}

async function create() {
  if (!nickname.value.trim()) return
  creating.value = true
  error.value = ''
  try {
    await api.post('/persons', { nickname: nickname.value.trim() })
    nickname.value = ''
    showCreate.value = false
    await Promise.all([load(), loadTags()])
  } catch (err) {
    error.value = err instanceof Error ? err.message : '创建失败'
  } finally {
    creating.value = false
  }
}

function search() {
  void load()
}

onMounted(() => {
  void load()
  void loadTags()
})
</script>

<template>
  <div class="mx-auto max-w-3xl">
    <PageHeader title="人" :subtitle="`共 ${visibleItems.length} 位`" action-label="新建" @action="showCreate = true" />

    <div class="mb-4 flex gap-2">
      <NInput
        v-model:value="keyword"
        class="min-w-0 flex-1"
        placeholder="搜昵称或别名"
        @keyup.enter="search"
      />
      <NButton secondary class="shrink-0" @click="search">搜索</NButton>
    </div>

    <div v-if="tagOptions.length" class="mb-4">
      <label class="block text-xs text-ink-soft">
        按标签筛，比如「谁喜欢白茶」
        <NSelect
          v-model:value="tagFilter"
          :options="tagFilterOptions"
          :node-props="tagFilterNodeProps"
          data-testid="tag-filter"
          class="mt-1"
        />
      </label>
    </div>

    <NAlert v-if="listError" type="error" class="mb-4 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">
      {{ listError }}
    </NAlert>

    <NCard v-if="showCreate" class="mb-4 p-4" :content-style="{ padding: 0 }">
      <form class="space-y-3" @submit.prevent="create">
        <NInput v-model:value="nickname" class="w-full" placeholder="称呼，比如「王姐」" maxlength="50" />
        <p v-if="error" class="text-sm text-accent-deep">{{ error }}</p>
        <div class="flex gap-2">
          <NButton type="primary" attr-type="submit" :disabled="creating" :loading="creating">
            创建
          </NButton>
          <NButton secondary attr-type="button" @click="showCreate = false">取消</NButton>
        </div>
      </form>
    </NCard>

    <div v-if="loading" class="flex items-center gap-2 text-sm text-ink-soft">
      <NSpin size="small" /> 加载中…
    </div>

    <div v-else-if="visibleItems.length" class="space-y-2">
      <RouterLink
        v-for="person in visibleItems"
        :key="person.id"
        :to="{ name: 'person', params: { id: person.id } }"
        class="block"
        data-testid="person-card"
      >
        <NCard hoverable class="px-4 py-3" :content-style="{ padding: 0 }">
          <div class="flex items-center gap-3">
            <div
              class="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-accent-soft text-sm text-accent-deep"
            >
              {{ person.nickname.slice(0, 1) }}
            </div>
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-2">
                <span class="font-medium">{{ person.nickname }}</span>
                <NTag size="small">{{ stageLabels[person.stage] ?? person.stage }}</NTag>
                <NTag v-if="person.stage_source === 'manual'" size="small">手动</NTag>
              </div>
              <div v-if="person.tags.length" class="mt-1 flex flex-wrap gap-1">
                <NTag v-for="tag in person.tags" :key="tag" size="small">{{ tag }}</NTag>
              </div>
            </div>
            <span class="text-ink-soft">→</span>
          </div>
        </NCard>
      </RouterLink>
    </div>

    <EmptyState
      v-else
      :title="tagFilter ? '没有这个标签的人' : '还没有人'"
      :hint="tagFilter ? '换个标签看看' : '先建一个人，或者直接投喂截图让系统认出来'"
    />

    <div v-if="visibleItems.length" class="mt-6 text-center">
      <NButton secondary @click="router.push({ name: 'ingest' })">投喂截图</NButton>
    </div>
  </div>
</template>
