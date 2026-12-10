<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NCard, NInput, useDialog } from 'naive-ui'

import { api } from '@/api/client'
import type { RawInputOut } from '@/api/types'
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import PageHeader from '@/components/PageHeader.vue'
import { validateUploadFiles } from '@/lib/uploadLimits'

const router = useRouter()
const dialog = useDialog()
const items = ref<RawInputOut[]>([])
const text = ref('')
const uploading = ref(false)
// 一句话投喂的提交中标志：防止连点产生重复 raw_input 与重复抽取
const sendingText = ref(false)
const message = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

/**
 * 上传工作台（docs/50 F1）：逐张上传，**每张自己有状态**，失败能单独重试。
 * 原来是一次性把所有文件塞进一个请求：一张失败整批都说不清是哪张。
 */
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

// 原图灯箱（docs/50 F3）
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

// 轮询：识别是后台跑的，界面不主动问就永远停在「识别中…」。
// 上限 20 次 × 1.5s ≈ 30 秒：够跑完一张图，也不会因为接口异常一直打。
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

/** 有在处理的就定期重拉列表；全部落定就停。 */
function startPolling() {
  stopPolling()
  let rounds = 0

  const tick = async () => {
    rounds += 1
    try {
      await load()
    } catch {
      // 取列表失败（掉线/401 已由 client 处理）就停下，不要越攒越多请求
      stopPolling()
      return
    }
    if (!items.value.some(isBusy)) return
    if (rounds >= POLL_MAX_ROUNDS) {
      message.value = '还在识别，等一会儿刷新就能看到结果'
      return
    }
    pollTimer = window.setTimeout(tick, POLL_INTERVAL_MS)
  }

  pollTimer = window.setTimeout(tick, POLL_INTERVAL_MS)
}

async function load() {
  items.value = await api.get<RawInputOut[]>('/raw-inputs', { limit: 20 })
}

function pickFiles() {
  fileInput.value?.click()
}

function enqueue(files: File[]) {
  if (!files.length) return
  // D-33：先按张数 / 单张大小拦一次，别等 30 秒超时才报「请求超时」
  const invalid = validateUploadFiles(files)
  if (invalid) {
    message.value = invalid
    return
  }
  message.value = ''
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
    // 单张一个请求：一张失败只影响它自己，而且能单独重试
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

/** 串行跑队列：并发上传 10 张会把带宽和后端同时打满，而且失败时说不清是谁。 */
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
  if (!text.value.trim()) return
  // 没有任何 busy 守卫：请求期间按钮照样能点，连点两下就是两条 raw_input + 两次抽取。
  // 「抽错比不抽更糟」，重复投喂直接把错误量翻倍（2026-12-07，R4-04）。
  if (sendingText.value) return
  sendingText.value = true
  try {
    await api.post('/ingest/text', { text: text.value.trim() })
    text.value = ''
    message.value = '已提交，正在后台识别…'
    await load()
    startPolling()
  } catch (err) {
    message.value = err instanceof Error ? err.message : '提交失败'
  } finally {
    sendingText.value = false
  }
}

/** 有原始文件名就显示名字，老数据没存名字的退化成时间 */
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
  return sameDay ? `今天 ${clock}` : `${at.getMonth() + 1}月${at.getDate()}日 ${clock}`
}

/** 只在没完成／出错时才提示状态，正常的不打扰 */
function statusHint(item: RawInputOut) {
  if (item.status === 'ignored') return '已忽略'
  if (item.status === 'failed') return item.error_msg || '识别失败'
  if (item.status === 'processing') return '识别中…'
  if (item.status === 'pending') return '排队中…'
  return ''
}

function thumbUrl(item: RawInputOut) {
  return item.kind === 'screenshot' ? `/api/raw-inputs/${item.id}/file` : ''
}

/** 归属待定 / 识别失败的材料可以直接扔掉，不然它会一直挂在列表里。 */
function canDismiss(item: RawInputOut) {
  if (item.status === 'ignored') return false
  if (item.status === 'failed') return true
  // 识别完成但没认出是谁：留在确认页也没法处理
  return item.status === 'done' && item.person_id === null
}

function dismiss(item: RawInputOut) {
  dialog.warning({
    title: '忽略材料',
    content: '忽略这条材料？它下面待确认的内容会一起驳回。',
    positiveText: '确认',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await api.post(`/raw-inputs/${item.id}/dismiss`)
        message.value = '已忽略'
        await load()
      } catch (err) {
        message.value = err instanceof Error ? err.message : '没忽略掉'
      }
    },
  })
}

async function copyResultLink(rawInputId: number) {
  const url = `${window.location.origin}/confirm?raw_input_id=${rawInputId}`
  try {
    await navigator.clipboard.writeText(url)
    message.value = '链接已复制，可以贴到别处'
  } catch {
    // 剪贴板不可用（无权限 / 非 https）时至少把链接给出来
    message.value = url
  }
}

onMounted(async () => {
  try {
    await load()
  } catch (err) {
    message.value = err instanceof Error ? err.message : '列表没取到'
    return
  }
  // 进页面时如果有上次没跑完的，接着盯
  if (items.value.some(isBusy)) startPolling()
})

onUnmounted(stopPolling)
</script>

<template>
  <div class="mx-auto max-w-2xl">
    <PageHeader
      title="投喂"
      subtitle="把聊天截图丢进来，系统替你记住"
      action-label="切换到对话"
      @action="router.push({ name: 'assistant' })"
    />

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-2 text-sm font-medium">上传截图</h2>
      <p class="mb-3 text-xs text-ink-soft">
        一次最多 10 张，单张不超过 8MB，支持 jpg / png / webp。同一张图不会重复处理。
      </p>

      <!-- 拖拽区（docs/50 F1）：手机点一下就是选图，电脑可以直接拖 -->
      <div
        class="rounded-lg border border-dashed px-4 py-6 text-center transition"
        :class="dragging ? 'border-accent bg-accent-soft/40' : 'border-border bg-bg-alt/40'"
        data-testid="upload-dropzone"
        @dragover.prevent="dragging = true"
        @dragleave.prevent="dragging = false"
        @drop.prevent="onDrop"
      >
        <p class="mb-2 text-sm">把截图拖到这里，或</p>
        <NButton type="primary" :loading="uploading" :disabled="uploading" @click="pickFiles">
          {{ uploading ? '上传中…' : '选择图片' }}
        </NButton>
        <input
          ref="fileInput"
          type="file"
          accept="image/png,image/jpeg,image/webp"
          multiple
          class="hidden"
          :disabled="uploading"
          @change="onFileInput"
        />
      </div>

      <!-- 队列：缩略图 + 每张自己的状态 + 失败重试 -->
      <div v-if="queue.length" class="mt-3 space-y-2">
        <div
          v-for="item in queue"
          :key="item.key"
          class="flex items-center gap-3 rounded-lg border border-border px-3 py-2"
          data-testid="upload-row"
        >
          <img :src="item.preview" alt="" class="h-12 w-10 shrink-0 rounded object-cover" />
          <div class="min-w-0 flex-1">
            <div class="truncate text-sm">{{ item.file.name }}</div>
            <div class="text-xs" :class="item.status === 'failed' ? 'text-danger' : 'text-ink-soft'">
              <template v-if="item.status === 'queued'">排队中…</template>
              <template v-else-if="item.status === 'uploading'">上传中…</template>
              <template v-else-if="item.status === 'done'">已接收，正在识别</template>
              <template v-else>{{ item.error || '上传失败' }}</template>
            </div>
          </div>
          <NButton
            v-if="item.status === 'failed'"
            quaternary
            size="tiny"
            class="shrink-0 text-xs text-accent"
            data-testid="upload-retry"
            @click="retryOne(item)"
          >
            重试
          </NButton>
          <RouterLink
            v-else-if="item.rawInputId"
            :to="{ name: 'confirm', query: { raw_input_id: item.rawInputId } }"
            class="shrink-0 text-xs text-accent hover:underline"
          >
            查看抽取结果
          </RouterLink>
        </div>

        <div v-if="queue.some((item) => item.status === 'done')" class="flex justify-between">
          <span class="text-xs text-ink-soft">
            已上传 {{ queue.filter((item) => item.status === 'done').length }} / {{ queue.length }}
          </span>
          <NButton quaternary size="tiny" class="text-xs text-ink-soft" @click="clearFinished">
            清掉已完成的
          </NButton>
        </div>
      </div>
    </NCard>

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-2 text-sm font-medium">或者直接说一句话</h2>
      <NInput
        v-model:value="text"
        type="textarea"
        :autosize="{ minRows: 4, maxRows: 8 }"
        placeholder="比如：今天王姐说她女儿模考进了前二十"
        maxlength="2000"
        class="w-full"
      />
      <NButton
        type="primary"
        class="mt-3"
        :loading="sendingText"
        :disabled="sendingText"
        @click="sendText"
      >
        提交
      </NButton>
    </NCard>

    <p v-if="message" class="mb-4 text-sm text-ink-soft">{{ message }}</p>

    <p class="mb-3 text-sm text-ink-soft">
      识别结果会出现在「确认」里：系统先抽出事实和往来，你点一遍 ✓ 才进档案。
    </p>

    <ul v-if="items.length" class="mt-4 space-y-2">
      <li v-for="item in items" :key="item.id">
        <NCard class="px-3 py-3" :content-style="{ padding: 0 }">
          <div class="flex items-center gap-3">
            <!-- 截图给缩略图，点开走灯箱（docs/50 F3：不跳走、关闭回到原位置） -->
            <button
              v-if="thumbUrl(item)"
              type="button"
              class="block h-16 w-12 shrink-0 overflow-hidden rounded-md bg-bg-alt"
              :aria-label="`看原图：${displayName(item)}`"
              @click="openLightbox(item.id)"
            >
              <img
                :src="thumbUrl(item)"
                alt=""
                loading="lazy"
                class="h-full w-full object-cover"
              />
            </button>
            <div
              v-else
              class="flex h-16 w-12 shrink-0 items-center justify-center rounded-md bg-bg-alt text-lg text-ink-soft"
            >
              ✎
            </div>

            <div class="min-w-0 flex-1">
              <div class="truncate text-sm">{{ displayName(item) }}</div>
              <div class="mt-0.5 text-xs text-ink-soft">{{ formatTime(item.created_at) }}</div>
              <div v-if="statusHint(item)" class="mt-1 text-xs text-warn">{{ statusHint(item) }}</div>
            </div>

            <button
              v-if="thumbUrl(item)"
              type="button"
              class="shrink-0 text-xs text-ink-soft hover:text-accent"
              @click="openLightbox(item.id)"
            >
              原图
            </button>

            <RouterLink
              v-if="item.status === 'done'"
              :to="{ name: 'confirm', query: { raw_input_id: item.id } }"
              class="shrink-0 text-xs text-accent hover:underline"
              data-testid="result-link"
            >
              查看抽取结果
            </RouterLink>
            <NButton
              v-if="item.status === 'done'"
              quaternary
              size="tiny"
              class="shrink-0 text-xs text-ink-soft"
              data-testid="copy-link"
              @click="copyResultLink(item.id)"
            >
              复制链接
            </NButton>

            <NButton
              v-if="canDismiss(item)"
              quaternary
              size="tiny"
              class="shrink-0 text-xs text-ink-soft hover:text-danger"
              @click="dismiss(item)"
            >
              忽略
            </NButton>
          </div>
        </NCard>
      </li>
    </ul>

    <ImageLightbox
      v-model:show="lightboxShow"
      v-model:index="lightboxIndex"
      :images="lightboxImages"
    />
  </div>
</template>
