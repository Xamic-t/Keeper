<script lang="ts">
/**
 * 离线投喂草稿队列存储工具：
 * 仅暂存用户本地尚未成功提交的原始文本草稿，严禁写入任何 `/api/` 响应数据。
 */
export interface OfflineIngestDraft {
  id: string
  text: string
  personId?: number | null
  createdAt: string
  attempts: number
  lastError?: string
}

export const OFFLINE_QUEUE_KEY = 'keeper:offline:ingest-queue'
export const OFFLINE_QUEUE_EVENT = 'keeper:offline-queue-changed'
const MAX_OFFLINE_DRAFTS = 20

function dispatchQueueChanged(): void {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent(OFFLINE_QUEUE_EVENT))
  }
}

export function listOfflineDrafts(): OfflineIngestDraft[] {
  try {
    const raw = localStorage.getItem(OFFLINE_QUEUE_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed.filter(
      (item): item is OfflineIngestDraft =>
        Boolean(item) && typeof item.id === 'string' && typeof item.text === 'string',
    )
  } catch {
    return []
  }
}

function saveOfflineDrafts(items: OfflineIngestDraft[]): void {
  try {
    if (items.length === 0) {
      localStorage.removeItem(OFFLINE_QUEUE_KEY)
    } else {
      localStorage.setItem(OFFLINE_QUEUE_KEY, JSON.stringify(items.slice(0, MAX_OFFLINE_DRAFTS)))
    }
  } catch {
    // 隐私模式或存储配额不足时静默降级
  }
  dispatchQueueChanged()
}

export function enqueueOfflineDraft(payload: {
  text: string
  personId?: number | null
  lastError?: string
}): OfflineIngestDraft | null {
  const cleaned = payload.text.trim()
  if (!cleaned) return null
  const existing = listOfflineDrafts()
  const entry: OfflineIngestDraft = {
    id: `draft-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    text: cleaned,
    personId: payload.personId ?? null,
    createdAt: new Date().toISOString(),
    attempts: 0,
    lastError: payload.lastError,
  }
  saveOfflineDrafts([entry, ...existing])
  return entry
}

export function removeOfflineDraft(id: string): void {
  saveOfflineDrafts(listOfflineDrafts().filter((item) => item.id !== id))
}

export function clearOfflineDrafts(): void {
  saveOfflineDrafts([])
}
</script>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { api } from '@/api/client'
import { KButton, KIcon, useToast } from '@/ui'

const props = withDefaults(
  defineProps<{
    autoRetry?: boolean
    submitDraft?: (draft: OfflineIngestDraft) => Promise<void>
  }>(),
  {
    autoRetry: true,
    submitDraft: undefined,
  },
)

const emit = defineEmits<{
  flushed: [count: number]
}>()

const toast = useToast()
const isOnline = ref(typeof navigator === 'undefined' ? true : navigator.onLine)
const queue = ref<OfflineIngestDraft[]>([])
const retrying = ref(false)
const expanded = ref(false)

const visible = computed(() => !isOnline.value || queue.value.length > 0)

function refreshQueue(): void {
  queue.value = listOfflineDrafts()
}

async function defaultSubmit(draft: OfflineIngestDraft): Promise<void> {
  const body: Record<string, unknown> = { text: draft.text }
  if (draft.personId) {
    body.person_id = draft.personId
  }
  await api.post('/ingest/text', body)
}

async function retryAll(silent = false): Promise<number> {
  if (retrying.value || !isOnline.value) return 0
  refreshQueue()
  if (queue.value.length === 0) return 0

  retrying.value = true
  const snapshot = [...queue.value]
  const succeededIds = new Set<string>()
  const failureUpdates = new Map<string, { attempts: number; lastError: string }>()
  const submit = props.submitDraft ?? defaultSubmit

  try {
    for (const draft of snapshot) {
      try {
        await submit(draft)
        succeededIds.add(draft.id)
      } catch (err) {
        failureUpdates.set(draft.id, {
          attempts: draft.attempts + 1,
          lastError: err instanceof Error ? err.message : '网络仍不稳定',
        })
      }
    }
    // 重读最新队列，仅移除已成功补传的 ID，保留并发新增草稿且不复活并发丢弃草稿
    const latest = listOfflineDrafts()
    const merged: OfflineIngestDraft[] = latest
      .filter((item) => !succeededIds.has(item.id))
      .map((item) => {
        const failed = failureUpdates.get(item.id)
        return failed
          ? { ...item, attempts: failed.attempts, lastError: failed.lastError }
          : item
      })
    saveOfflineDrafts(merged)
    queue.value = merged
    const succeeded = succeededIds.size
    if (succeeded > 0) {
      emit('flushed', succeeded)
      if (!silent) {
        toast.success(`已自动补传 ${succeeded} 条离线草稿`)
      }
    }
  } finally {
    retrying.value = false
  }
  return succeededIds.size
}

function discardDraft(id: string): void {
  removeOfflineDraft(id)
  refreshQueue()
}

function onOnline(): void {
  isOnline.value = true
  refreshQueue()
  if (props.autoRetry && queue.value.length > 0) {
    void retryAll()
  }
}

function onOffline(): void {
  isOnline.value = false
  refreshQueue()
}

function onStorage(event: StorageEvent): void {
  if (event.key === null || event.key === OFFLINE_QUEUE_KEY) {
    refreshQueue()
  }
}

onMounted(() => {
  refreshQueue()
  window.addEventListener('online', onOnline)
  window.addEventListener('offline', onOffline)
  window.addEventListener(OFFLINE_QUEUE_EVENT, refreshQueue)
  window.addEventListener('storage', onStorage)
  if (props.autoRetry && isOnline.value && queue.value.length > 0) {
    void retryAll(true)
  }
})

onUnmounted(() => {
  window.removeEventListener('online', onOnline)
  window.removeEventListener('offline', onOffline)
  window.removeEventListener(OFFLINE_QUEUE_EVENT, refreshQueue)
  window.removeEventListener('storage', onStorage)
})

defineExpose({
  retryAll,
  refreshQueue,
})
</script>

<template>
  <section
    v-if="visible"
    data-testid="offline-draft-banner"
    role="status"
    aria-live="polite"
    class="mb-3 border-y border-line bg-surface px-3.5 py-2.5 text-[13px] text-ink"
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex min-w-0 items-center gap-2">
        <span
          class="inline-block h-2 w-2 shrink-0 rounded-full"
          :class="isOnline ? 'bg-ochre' : 'bg-seal'"
        />
        <span v-if="!isOnline" class="truncate">
          当前处于离线状态<template v-if="queue.length"> · 已暂存 <strong class="num">{{ queue.length }}</strong> 条待投喂草稿，联网后自动补传</template>
          <template v-else> · 新输入将暂存本机，联网后可重传</template>
        </span>
        <span v-else class="truncate">
          <template v-if="retrying">
            正在自动补传 <strong class="num">{{ queue.length }}</strong> 条离线草稿…
          </template>
          <template v-else>
            有 <strong class="num">{{ queue.length }}</strong> 条离线草稿等待同步
          </template>
        </span>
      </div>

      <div class="flex shrink-0 items-center gap-1.5">
        <KButton
          v-if="isOnline && queue.length > 0"
          variant="line"
          size="sm"
          :loading="retrying"
          data-testid="offline-draft-retry"
          @click="retryAll(false)"
        >
          <KIcon name="refresh" :size="13" />
          <span>立即重试</span>
        </KButton>
        <KButton
          v-if="queue.length > 0"
          variant="text"
          size="sm"
          @click="expanded = !expanded"
        >
          {{ expanded ? '收起' : '查看' }}
        </KButton>
      </div>
    </div>

    <div v-if="expanded && queue.length > 0" class="mt-2.5 space-y-2 border-t border-line pt-2.5">
      <div
        v-for="item in queue"
        :key="item.id"
        class="flex items-start justify-between gap-2 border-b border-line pb-2 last:border-b-0 last:pb-0"
      >
        <div class="min-w-0 flex-1">
          <p class="line-clamp-2 text-[12.5px] leading-relaxed text-ink">
            {{ item.text }}
          </p>
          <p v-if="item.lastError" class="mt-0.5 text-[11.5px] text-seal">
            上次失败：{{ item.lastError }}
          </p>
        </div>
        <button
          type="button"
          class="shrink-0 text-[12px] text-ink-3 hover:text-seal"
          @click="discardDraft(item.id)"
        >
          丢弃
        </button>
      </div>
    </div>
  </section>
</template>
