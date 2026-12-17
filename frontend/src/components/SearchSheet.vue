<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { UserSearchItemOut, UserSearchOut } from '@/api/types'
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import { KButton, KChip, KEmpty, KIcon, KInput, KSheet, KSpinner } from '@/ui'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const router = useRouter()

const query = ref('')
const scopeFilter = ref<'all' | 'fact' | 'raw_input' | 'product'>('all')
const excludeTaboo = ref(false)
const loading = ref(false)
const searched = ref(false)
const semantic = ref(false)
const items = ref<UserSearchItemOut[]>([])
const errorText = ref('')

const lightboxOpen = ref(false)
const lightboxImages = ref<LightboxImage[]>([])

const SOURCE_LABELS: Record<string, string> = {
  fact: '事实',
  raw_input: '原文',
  summary: '综述',
  product: '产品',
}

const CAT_LABELS: Record<string, string> = {
  permanent: '基本',
  taboo: '禁忌',
  structure: '结构',
  preference: '偏好',
  situation: '近况',
  mood: '情绪',
}

const canSearch = computed(() => query.value.trim().length > 0 && !loading.value)

let debounceTimer: number | null = null

async function runSearch() {
  const q = query.value.trim()
  if (!q) {
    items.value = []
    searched.value = false
    errorText.value = ''
    return
  }
  loading.value = true
  errorText.value = ''
  try {
    const params = new URLSearchParams()
    params.set('q', q)
    params.set('limit', '12')
    if (scopeFilter.value === 'all') {
      params.set('include_products', 'true')
    } else if (scopeFilter.value === 'product') {
      params.append('source_types', 'product')
      params.set('include_products', 'true')
    } else {
      params.append('source_types', scopeFilter.value)
      params.set('include_products', 'false')
    }
    if (excludeTaboo.value) {
      params.append('exclude_categories', 'taboo')
    }
    const res = await api.get<UserSearchOut>(`/search?${params.toString()}`)
    items.value = res.items
    semantic.value = res.semantic
    searched.value = true
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '检索失败，请稍后重试'
  } finally {
    loading.value = false
  }
}

function scheduleSearch() {
  if (debounceTimer) window.clearTimeout(debounceTimer)
  debounceTimer = window.setTimeout(() => {
    void runSearch()
  }, 260)
}

watch([scopeFilter, excludeTaboo], () => {
  if (query.value.trim()) void runSearch()
})

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) {
      if (debounceTimer) {
        window.clearTimeout(debounceTimer)
        debounceTimer = null
      }
      return
    }
    await nextTick()
    const el = document.querySelector<HTMLInputElement>('[data-testid="global-search-input"] input, input[data-testid="global-search-input"]')
    el?.focus()
  },
)

function openItem(item: UserSearchItemOut) {
  emit('update:open', false)
  if (item.source_type === 'product') {
    const name = typeof item.product_meta?.name === 'string' ? item.product_meta.name : query.value.trim()
    void router.push({ name: 'products', query: name ? { q: name } : undefined })
    return
  }
  if (item.person_id) {
    void router.push({
      name: 'person',
      params: { id: item.person_id },
      query: item.fact_id ? { fact_id: String(item.fact_id) } : undefined,
    })
  }
}

function openThumb(item: UserSearchItemOut) {
  if (!item.thumb_url) return
  lightboxImages.value = [
    {
      id: item.raw_input_id ?? item.source_id ?? 0,
      url: item.thumb_url,
      title: item.person_nickname ? `${item.person_nickname} · ${item.content}` : item.content,
    },
  ]
  lightboxOpen.value = true
}
</script>

<template>
  <KSheet
    :open="open"
    title="全局检索"
    description="按语义和关键词跨联系人、原文与自有产品查找（⌘K / Ctrl+K）"
    center
    data-testid="global-search-sheet"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-3.5">
      <form class="flex items-center gap-2" @submit.prevent="runSearch">
        <div class="min-w-0 flex-1">
          <KInput
            v-model="query"
            placeholder="搜喜好、忌口、聊过的话或自有产品…"
            maxlength="200"
            data-testid="global-search-input"
            @update:model-value="scheduleSearch"
          />
        </div>
        <KButton
          variant="primary"
          size="sm"
          type="submit"
          :loading="loading"
          :disabled="!canSearch"
          data-testid="global-search-submit"
        >
          搜索
        </KButton>
      </form>

      <div class="flex flex-wrap items-center gap-1.5">
        <KChip :active="scopeFilter === 'all'" @click="scopeFilter = 'all'">全部</KChip>
        <KChip :active="scopeFilter === 'fact'" @click="scopeFilter = 'fact'">已确认事实</KChip>
        <KChip :active="scopeFilter === 'raw_input'" @click="scopeFilter = 'raw_input'">聊天原文</KChip>
        <KChip :active="scopeFilter === 'product'" @click="scopeFilter = 'product'">自有产品</KChip>
        <KChip :active="excludeTaboo" @click="excludeTaboo = !excludeTaboo">排除禁忌</KChip>
      </div>

      <div
        v-if="errorText"
        role="alert"
        class="rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13px] text-seal"
      >
        {{ errorText }}
      </div>

      <div v-if="loading" class="flex items-center gap-2 py-8 text-[13.5px] text-ink-3">
        <KSpinner size="sm" />
        <span>正在检索…</span>
      </div>

      <div v-else-if="items.length" class="divide-y divide-line border-t border-b border-line">
        <div
          v-for="(item, idx) in items"
          :key="`${item.source_type}-${item.source_id ?? idx}`"
          class="flex items-start gap-3 py-3"
          data-testid="global-search-hit"
        >
          <button
            v-if="item.thumb_url"
            type="button"
            class="h-10 w-10 shrink-0 overflow-hidden rounded-[7px] border border-line bg-bg-2"
            aria-label="看原图"
            @click="openThumb(item)"
          >
            <img :src="item.thumb_url" alt="" class="h-full w-full object-cover" />
          </button>

          <button
            type="button"
            class="min-w-0 flex-1 text-left transition-colors hover:text-ink"
            @click="openItem(item)"
          >
            <div class="num flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[12px] text-ink-3">
              <span class="font-medium text-ink-2">
                {{ SOURCE_LABELS[item.source_type] ?? item.source_type }}
              </span>
              <span v-if="item.person_nickname" class="font-medium text-ink">
                {{ item.person_nickname }}
              </span>
              <span v-if="item.category">
                {{ CAT_LABELS[item.category] ?? item.category }}
              </span>
              <span>匹配 {{ Math.round(item.score * 100) }}%</span>
            </div>
            <div class="mt-1 line-clamp-2 text-[14px] leading-relaxed text-ink">
              {{ item.content }}
            </div>
          </button>

          <KIcon name="chev" :size="15" class="mt-1 shrink-0 text-ink-3" />
        </div>
        <div class="py-2 text-[11.5px] text-ink-3">
          {{ semantic ? '语义 + 关键词混合检索' : '当前为关键词检索模式' }}
        </div>
      </div>

      <KEmpty
        v-else-if="searched"
        title="没有找到相关记录"
        description="换个说法试试，或切到「全部」跨人、原文和产品范围查找。"
        class="py-8"
      />
    </div>
  </KSheet>

  <ImageLightbox
    v-model:show="lightboxOpen"
    :index="0"
    :images="lightboxImages"
  />
</template>
