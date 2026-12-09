<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NCard, NInput, useDialog } from 'naive-ui'

import { api } from '@/api/client'
import type { RawInputOut } from '@/api/types'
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

async function uploadImages(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  if (!files.length) return

  // D-33：先按张数 / 单张大小拦一次，别等 30 秒超时才报「请求超时」
  const invalid = validateUploadFiles(files)
  if (invalid) {
    message.value = invalid
    input.value = ''
    return
  }

  uploading.value = true
  message.value = ''
  try {
    const body = new FormData()
    files.forEach((file) => body.append('files', file))
    // 上传 10 张可能十几 MB：默认 30 秒太短，单张读过还要落盘 + 去重
    const result = await api.post<{ items: { raw_input_id: number | null }[]; queued: number }>(
      '/ingest/image',
      body,
      { timeoutMs: 120_000 },
    )
    message.value = `已接收 ${result.queued} 张，正在后台识别…`
    input.value = ''
    await load()
    startPolling()
  } catch (err) {
    message.value = err instanceof Error ? err.message : '上传失败'
  } finally {
    uploading.value = false
  }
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
      @action="router.push({ name: 'chat' })"
    />

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-2 text-sm font-medium">批量上传截图</h2>
      <p class="mb-3 text-xs text-ink-soft">
        一次最多 10 张，单张不超过 8MB，支持 jpg / png / webp。同一张图不会重复处理。
      </p>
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
        @change="uploadImages"
      />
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
            <!-- 截图直接给缩略图，点开看原图 -->
            <a
              v-if="thumbUrl(item)"
              :href="thumbUrl(item)"
              target="_blank"
              class="block h-16 w-12 shrink-0 overflow-hidden rounded-md bg-bg-alt"
            >
              <img
                :src="thumbUrl(item)"
                alt=""
                loading="lazy"
                class="h-full w-full object-cover"
              />
            </a>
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

            <a
              v-if="thumbUrl(item)"
              :href="thumbUrl(item)"
              target="_blank"
              class="shrink-0 text-xs text-ink-soft hover:text-accent"
            >
              原图
            </a>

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
  </div>
</template>
