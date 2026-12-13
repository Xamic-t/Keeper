<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { api } from '@/api/client'
import type { RawInputOut, TodayIngestSummary } from '@/api/types'
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import { validateUploadFiles } from '@/lib/uploadLimits'
import {
  KButton,
  KIcon,
  KSpinner,
  KTextarea,
  SectionHeader,
  useConfirm,
  useToast,
} from '@/ui'

const emit = defineEmits<{
  navigateConfirm: []
}>()

const toast = useToast()
const confirm = useConfirm()

const items = ref<RawInputOut[]>([])
const todaySummary = ref<TodayIngestSummary | null>(null)
const busyActionId = ref<number | null>(null)
const text = ref('')
const uploading = ref(false)
const sendingText = ref(false)
const statusNotice = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

interface QueueItem {
  key: string
  file: File
  preview: string
  status: 'queued' | 'uploading' | 'done' | 'failed'
  rawInputId: number | null
  error: string
}
const queue = ref<QueueItem[]>([])
const dragging = ref(false)

const lightboxShow = ref(false)
const lightboxIndex = ref(0)
const lightboxImages = computed<LightboxImage[]>(() =>
  items.value
    .filter((item) => item.kind === 'screenshot')
    .map((item) => ({
      id: item.id,
      url: `/api/raw-inputs/${item.id}/file`,
      title: displayName(item),
    })),
)

function openLightbox(rawInputId: number) {
  const index = lightboxImages.value.findIndex((image) => image.id === rawInputId)
  if (index < 0) return
  lightboxIndex.value = index
  lightboxShow.value = true
}

const POLL_INTERVAL_MS = 1500
const POLL_MAX_ROUNDS = 20
let pollTimer: number | null = null

function stopPolling() {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer)
    pollTimer = null
  }
}

function isBusy(item: RawInputOut) {
  return item.status === 'pending' || item.status === 'processing'
}

function startPolling() {
  stopPolling()
  let rounds = 0
  const tick = async () => {
    rounds += 1
    try {
      await load()
    } catch {
      stopPolling()
      return
    }
    if (!items.value.some(isBusy)) return
    if (rounds >= POLL_MAX_ROUNDS) {
      statusNotice.value = '还在识别，等一会儿刷新就能看到结果'
      return
    }
    pollTimer = window.setTimeout(tick, POLL_INTERVAL_MS)
  }
  pollTimer = window.setTimeout(tick, POLL_INTERVAL_MS)
}

async function load() {
  const payload = await api.raw<{
    data: RawInputOut[]
    meta?: { today_summary?: TodayIngestSummary }
  }>('/raw-inputs?limit=20')
  items.value = payload.data
  todaySummary.value = payload.meta?.today_summary ?? null
}

async function retryFailed(item: RawInputOut) {
  busyActionId.value = item.id
  try {
    await api.post(`/raw-inputs/${item.id}/retry`)
    toast.success('已重新排队识别')
    await load()
    startPolling()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '重试失败')
  } finally {
    busyActionId.value = null
  }
}

async function forceExtract(item: RawInputOut) {
  busyActionId.value = item.id
  try {
    await api.post(`/raw-inputs/${item.id}/force-extract`)
    toast.success('已强制重新抽取，跳过碎话过滤')
    await load()
    startPolling()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '强制重抽失败')
  } finally {
    busyActionId.value = null
  }
}

function pickFiles() {
  fileInput.value?.click()
}

function enqueue(files: File[]) {
  if (!files.length) return
  const invalid = validateUploadFiles(files)
  if (invalid) {
    toast.warning(invalid)
    return
  }
  statusNotice.value = ''
  for (const file of files) {
    queue.value.push({
      key: `${file.name}-${file.size}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      file,
      preview: URL.createObjectURL(file),
      status: 'queued',
      rawInputId: null,
      error: '',
    })
  }
  void runQueue()
}

async function uploadOne(item: QueueItem) {
  item.status = 'uploading'
  item.error = ''
  try {
    const body = new FormData()
    body.append('files', item.file)
    const result = await api.post<{ items: { raw_input_id: number | null }[]; queued: number }>(
      '/ingest/image',
      body,
      { timeoutMs: 120_000 },
    )
    item.rawInputId = result.items?.[0]?.raw_input_id ?? null
    item.status = 'done'
  } catch (err) {
    item.status = 'failed'
    item.error = err instanceof Error ? err.message : '上传失败'
  }
}

async function runQueue() {
  if (uploading.value) return
  uploading.value = true
  try {
    for (const item of queue.value) {
      if (item.status !== 'queued') continue
      await uploadOne(item)
    }
    await load()
    startPolling()
  } finally {
    uploading.value = false
  }
}

function retryOne(item: QueueItem) {
  item.status = 'queued'
  void runQueue()
}

function clearFinished() {
  queue.value = queue.value.filter((item) => item.status === 'uploading' || item.status === 'queued')
}

function onFileInput(event: Event) {
  const input = event.target as HTMLInputElement
  enqueue(Array.from(input.files ?? []))
  input.value = ''
}

function onDrop(event: DragEvent) {
  dragging.value = false
  enqueue(Array.from(event.dataTransfer?.files ?? []))
}

async function sendText() {
  if (!text.value.trim() || sendingText.value) return
  sendingText.value = true
  try {
    await api.post('/ingest/text', { text: text.value.trim() })
    text.value = ''
    toast.success('收到，正在后台识别…')
    await load()
    startPolling()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '提交失败')
  } finally {
    sendingText.value = false
  }
}

function displayName(item: RawInputOut) {
  if (item.original_filename) return item.original_filename
  return item.kind === 'text' ? '一句话投喂' : `截图 ${formatTime(item.created_at)}`
}

function formatTime(iso: string) {
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  const today = new Date()
  const sameDay =
    at.getFullYear() === today.getFullYear() &&
    at.getMonth() === today.getMonth() &&
    at.getDate() === today.getDate()
  const clock = `${pad(at.getHours())}:${pad(at.getMinutes())}`
  return sameDay ? `今天 ${clock}` : `${at.getMonth() + 1}-${pad(at.getDate())} ${clock}`
}

function statusHint(item: RawInputOut) {
  if (item.status === 'ignored') return '已忽略'
  if (item.status === 'failed') return item.error_msg || '识别失败'
  if (item.status === 'processing') return '正在看…'
  if (item.status === 'pending') return '排队中…'
  return ''
}

function thumbUrl(item: RawInputOut) {
  return item.kind === 'screenshot' ? `/api/raw-inputs/${item.id}/file` : ''
}

function canDismiss(item: RawInputOut) {
  if (item.status === 'ignored') return false
  if (item.status === 'failed') return true
  return item.status === 'done' && item.person_id === null
}

async function dismiss(item: RawInputOut) {
  const ok = await confirm({
    title: '忽略材料',
    content: '忽略这条材料？它下面待确认的内容会一起驳回。',
    confirmText: '确认',
    danger: true,
  })
  if (!ok) return
  try {
    await api.post(`/raw-inputs/${item.id}/dismiss`)
    toast.success('已忽略')
    await load()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没忽略掉')
  }
}

async function copyResultLink(rawInputId: number) {
  const url = `${window.location.origin}/confirm?raw_input_id=${rawInputId}`
  try {
    await navigator.clipboard.writeText(url)
    toast.success('链接已复制')
  } catch {
    toast.info(url)
  }
}

onMounted(async () => {
  try {
    await load()
  } catch (err) {
    statusNotice.value = err instanceof Error ? err.message : '列表没取到'
    return
  }
  if (items.value.some(isBusy)) startPolling()
})

onUnmounted(stopPolling)
</script>

<template>
  <div>
    <!-- 大号选截图区 -->
    <button
      type="button"
      data-testid="upload-dropzone"
      class="flex w-full flex-col items-center gap-2 rounded-[16px] border-[1.5px] border-dashed px-4 py-7 text-center transition-colors"
      :class="
        dragging
          ? 'border-ink bg-line'
          : 'border-line-2 hover:border-ink hover:bg-line/50'
      "
      :disabled="uploading"
      @click="pickFiles"
      @dragover.prevent="dragging = true"
      @dragleave.prevent="dragging = false"
      @drop.prevent="onDrop"
    >
      <KSpinner v-if="uploading" />
      <KIcon v-else name="photos" :size="30" :stroke-width="1.4" class="text-ink-2" />
      <b class="text-[16px] font-semibold text-ink">
        {{ uploading ? '正在上传…' : '选截图' }}
      </b>
      <span class="text-[12.5px] text-ink-3">
        一次最多 10 张、单张 ≤8MB（jpg / png / webp）。重复图片自动跳过，上传后就能离开。
      </span>
    </button>
    <input
      ref="fileInput"
      type="file"
      accept="image/png,image/jpeg,image/webp"
      multiple
      class="hidden"
      :disabled="uploading"
      @change="onFileInput"
    />

    <!-- 上传队列 -->
    <div v-if="queue.length" class="mt-3 divide-y divide-line border-t border-b border-line">
      <div
        v-for="item in queue"
        :key="item.key"
        class="flex items-center gap-3 py-2.5"
        data-testid="upload-row"
      >
        <img :src="item.preview" alt="" class="h-11 w-9 shrink-0 rounded-[6px] object-cover" />
        <div class="min-w-0 flex-1">
          <div class="truncate text-[14px] text-ink">{{ item.file.name }}</div>
          <div class="text-[12px]" :class="item.status === 'failed' ? 'text-seal' : 'text-ink-3'">
            <template v-if="item.status === 'queued'">排队中…</template>
            <template v-else-if="item.status === 'uploading'">上传中…</template>
            <template v-else-if="item.status === 'done'">已接收，正在识别</template>
            <template v-else>{{ item.error || '上传失败' }}</template>
          </div>
        </div>
        <KButton
          v-if="item.status === 'failed'"
          variant="text"
          size="sm"
          class="!text-seal"
          data-testid="upload-retry"
          @click="retryOne(item)"
        >
          重试
        </KButton>
        <RouterLink
          v-else-if="item.rawInputId"
          :to="{ name: 'confirm', query: { raw_input_id: item.rawInputId } }"
          class="shrink-0 text-[12.5px] font-semibold text-seal hover:underline"
          @click="emit('navigateConfirm')"
        >
          去确认
        </RouterLink>
      </div>
      <div
        v-if="queue.some((item) => item.status === 'done')"
        class="flex items-center justify-between py-2 text-[12px] text-ink-3"
      >
        <span class="num">
          已上传 {{ queue.filter((item) => item.status === 'done').length }} / {{ queue.length }}
        </span>
        <button type="button" class="hover:text-ink" @click="clearFinished">
          清掉已完成的
        </button>
      </div>
    </div>

    <!-- 分隔线：或者记一句 -->
    <div class="my-[18px] flex items-center gap-3 text-[12px] text-ink-3">
      <span class="h-px flex-1 bg-line" />
      <span>或者记一句</span>
      <span class="h-px flex-1 bg-line" />
    </div>

    <div class="space-y-3">
      <KTextarea
        v-model="text"
        :rows="3"
        maxlength="2000"
        placeholder="比如：陈姐家猫生病了 / 今天王姐说女儿模考进了前二十"
      />
      <div class="flex items-center justify-between gap-3">
        <span class="text-[12px] text-ink-3">
          抽出后先进「确认」，你点过才进档案。
        </span>
        <KButton
          variant="primary"
          size="sm"
          :loading="sendingText"
          :disabled="!text.trim() || sendingText"
          @click="sendText"
        >
          记下
        </KButton>
      </div>
    </div>

    <p v-if="statusNotice" class="mt-3 text-[13px] text-ochre">{{ statusNotice }}</p>

    <!-- 刚投喂的 -->
    <section v-if="items.length" class="mt-6">
      <SectionHeader title="刚投喂的" :count="items.length" />
      <p
        v-if="todaySummary && todaySummary.scanned > 0"
        data-testid="ingest-today-summary"
        class="num mb-3 rounded-[10px] bg-bg-2 px-3 py-2 text-[12.5px] text-ink-2"
      >
        今日共处理 {{ todaySummary.scanned }} 段：过滤日常碎话 {{ todaySummary.denoised }} 段，提炼 {{ todaySummary.pending_created }} 条待确认
      </p>
      <div class="divide-y divide-line">
        <div v-for="item in items" :key="item.id" class="flex items-center gap-3 py-3 text-[14px]">
          <button
            v-if="thumbUrl(item)"
            type="button"
            class="h-10 w-10 shrink-0 overflow-hidden rounded-[7px] border border-line bg-bg-2"
            :aria-label="`看原图：${displayName(item)}`"
            @click="openLightbox(item.id)"
          >
            <img :src="thumbUrl(item)" alt="" loading="lazy" class="h-full w-full object-cover" />
          </button>
          <span v-else class="grid h-10 w-10 shrink-0 place-items-center rounded-[7px] bg-bg-2 text-ink-3">
            <KIcon name="chat" :size="18" />
          </span>

          <div class="min-w-0 flex-1">
            <div class="truncate text-ink">{{ displayName(item) }}</div>
            <div class="num text-[12px] text-ink-3">{{ formatTime(item.created_at) }}</div>
          </div>

          <div class="flex shrink-0 items-center gap-2 text-[12.5px]">
            <span
              v-if="isBusy(item)"
              class="inline-flex items-center gap-1.5 text-ink-3"
            >
              <KSpinner size="sm" />
              <span>{{ statusHint(item) }}</span>
            </span>
            <template v-else-if="item.status === 'failed'">
              <span class="max-w-[120px] truncate text-seal">
                {{ statusHint(item) }}
              </span>
              <button
                type="button"
                class="font-medium text-ink hover:underline"
                :disabled="busyActionId === item.id"
                @click="retryFailed(item)"
              >
                重试
              </button>
            </template>
            <span v-else-if="item.status === 'ignored'" class="text-ink-3">已忽略</span>
            <template
              v-else-if="
                item.status === 'done' &&
                  (item.denoise_status === 'skipped_noise' ||
                    item.denoise_status === 'extracted_empty')
              "
            >
              <span class="rounded-[5px] bg-bg-2 px-1.5 py-0.5 text-[11.5px] text-ink-3">
                {{ item.denoise_status === 'skipped_noise' ? '已过滤水话' : '无高价值项' }}
              </span>
              <button
                type="button"
                class="text-ink-2 hover:text-ink hover:underline"
                :disabled="busyActionId === item.id"
                data-testid="force-extract-btn"
                @click="forceExtract(item)"
              >
                强制重抽
              </button>
              <RouterLink
                v-if="item.person_id"
                :to="{ name: 'person', params: { id: item.person_id } }"
                class="text-ink-3 hover:text-ink"
              >
                手填事实
              </RouterLink>
            </template>
            <template v-else-if="item.status === 'done'">
              <RouterLink
                :to="{ name: 'confirm', query: { raw_input_id: item.id } }"
                class="font-semibold text-seal hover:underline"
                data-testid="result-link"
                @click="emit('navigateConfirm')"
              >
                去确认
              </RouterLink>
              <button
                type="button"
                class="text-ink-3 hover:text-ink"
                data-testid="copy-link"
                @click="copyResultLink(item.id)"
              >
                复制链接
              </button>
            </template>
            <button
              v-if="canDismiss(item)"
              type="button"
              class="text-ink-3 hover:text-seal"
              @click="dismiss(item)"
            >
              忽略
            </button>
          </div>
        </div>
      </div>
    </section>

    <ImageLightbox
      v-model:show="lightboxShow"
      v-model:index="lightboxIndex"
      :images="lightboxImages"
    />
  </div>
</template>
