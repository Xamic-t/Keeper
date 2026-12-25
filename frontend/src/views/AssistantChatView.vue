<script setup lang="ts">
/**
 * 助理对话（首页 /）。
 * 严格保留原有 SSE 链路（ReadableStream / AbortController / callId 配对）与
 * lib/markdown.ts 单一 v-html 出口（html:false）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { ApiError, api, csrfToken, handleUnauthorized } from '@/api/client'
import type { AssistantAction, AssistantMessage, AssistantTurn, PersonListItem } from '@/api/types'
import { demoEnabled } from '@/demo/flag'
import {
  describeAction,
  describeArgs,
  failureText,
  stepOutcome,
  stepTitle,
  stepsSummary,
  type TimelineStep,
} from '@/lib/assistantDisplay'
import { renderMarkdown, type PersonRef } from '@/lib/markdown'
import { useOfflineDraft } from '@/lib/offlineDraft'
import AutoUpdateBanner from '@/components/AutoUpdateBanner.vue'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import { KButton, KChip, KIcon, KIconButton, KSpinner, useToast } from '@/ui'

type Step = TimelineStep

const STREAM_IDLE_TIMEOUT_MS = 120_000

interface Bubble {
  key: string
  role: 'user' | 'assistant'
  content: string
  actions: AssistantAction[]
  steps: Step[]
  status: 'ok' | 'sending' | 'failed'
  streaming?: boolean
  notice?: string
  degraded?: boolean
  seconds?: number
  truncated?: boolean
  imageUrl?: string
  attachmentName?: string
  file?: File | null
  serverId?: number
}

const messages = ref<Bubble[]>([])
const input = ref('')
const { isOnline } = useOfflineDraft('keeper:draft:chat', input)
const router = useRouter()
const toast = useToast()

const persons = ref<PersonRef[]>([])

async function loadPersons() {
  try {
    const items = await api.get<PersonListItem[]>('/persons', { page: 1, size: 100 })
    persons.value = items.map((item) => ({ name: item.nickname, id: item.id }))
  } catch {
    persons.value = []
  }
}

const openSteps = ref<Record<string, boolean>>({})
const badCaseOpen = ref(false)
const badCaseTarget = ref({
  rawInput: '',
  rawOutput: '',
  sourceChannel: 'assistant' as 'assistant' | 'extract',
  toolTrace: undefined as Record<string, unknown>[] | undefined,
})

function extractionLogIdsOf(bubble: Bubble): { logId: number; count: number }[] {
  const seen = new Map<number, number>()
  for (const act of bubble.actions) {
    const rawLogId = Number(
      (act.meta as Record<string, unknown> | null | undefined)?.extraction_log_id ?? 0,
    )
    if (act.ok && Number.isFinite(rawLogId) && rawLogId > 0) {
      seen.set(rawLogId, (seen.get(rawLogId) ?? 0) + 1)
    }
  }
  return [...seen.entries()].map(([logId, count]) => ({ logId, count }))
}

function openAssistantBadCase(bubble: Bubble) {
  const idx = messages.value.findIndex((m) => m.key === bubble.key)
  const prevUser =
    idx > 0
      ? [...messages.value.slice(0, idx)].reverse().find((m) => m.role === 'user')
      : undefined
  badCaseTarget.value = {
    sourceChannel: 'assistant',
    rawInput: prevUser?.content || '（用户上一轮提问）',
    rawOutput: bubble.content || '',
    toolTrace: bubble.steps.length
      ? bubble.steps.map((s) => ({
          tool: s.tool,
          ok: s.ok,
          business_ok: s.businessOk,
          ms: s.ms,
        }))
      : undefined,
  }
  badCaseOpen.value = true
}

async function copyBubbleReply(bubble: Bubble) {
  if (!bubble.content) return
  try {
    await navigator.clipboard.writeText(bubble.content)
    toast.success('已复制回答')
  } catch {
    toast.info('复制失败，请手动选中复制')
  }
}

function openGlobalSearch() {
  window.dispatchEvent(new CustomEvent('keeper:open-search'))
}

function stepsOpen(bubble: Bubble): boolean {
  return bubble.streaming === true || openSteps.value[bubble.key] === true
}

function toggleSteps(bubble: Bubble) {
  openSteps.value = { ...openSteps.value, [bubble.key]: !stepsOpen(bubble) }
}

function assistantHtml(bubble: Bubble): string {
  return renderMarkdown(bubble.content, { persons: persons.value })
}

/** 处理人名链接跳转 + 引用块话术复制 */
async function onBodyClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const copyBtn = target?.closest('[data-copy-quote]') as HTMLElement | null
  if (copyBtn) {
    event.preventDefault()
    const quote = copyBtn.closest('blockquote')
    if (quote) {
      const clone = quote.cloneNode(true) as HTMLElement
      clone.querySelectorAll('[data-copy-quote]').forEach((el) => el.remove())
      const text = (clone.textContent ?? '').trim()
      if (text) {
        try {
          await navigator.clipboard.writeText(text)
          toast.success('话术已复制')
        } catch {
          toast.info('复制失败，请手动选中复制')
        }
      }
    }
    return
  }

  const link = target?.closest('[data-person-link]') as HTMLAnchorElement | null
  if (!link) return
  const id = link.getAttribute('data-person-link')
  if (!id) return
  event.preventDefault()
  void router.push(`/persons/${id}`)
}

let alive = true
let activeController: AbortController | null = null
const userStoppedControllers = new WeakSet<AbortController>()
function abortActiveStream() {
  activeController?.abort()
  activeController = null
}
function stopGenerating() {
  if (!activeController) return
  userStoppedControllers.add(activeController)
  abortActiveStream()
}
onUnmounted(() => {
  alive = false
  abortActiveStream()
})

const pendingFile = ref<File | null>(null)
const pendingPreview = ref('')
const isDragging = ref(false)
const sending = ref(false)

function isSpreadsheetFile(file: File | null | undefined): boolean {
  if (!file) return false
  const name = file.name.toLowerCase()
  return name.endsWith('.xlsx') || name.endsWith('.csv')
}

function isSupportedChatFile(file: File): boolean {
  const name = file.name.toLowerCase()
  if (isSpreadsheetFile(file)) return true
  return (
    file.type === 'image/png' ||
    file.type === 'image/jpeg' ||
    file.type === 'image/webp' ||
    name.endsWith('.png') ||
    name.endsWith('.jpg') ||
    name.endsWith('.jpeg') ||
    name.endsWith('.webp')
  )
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function attachFile(file: File) {
  if (!isSupportedChatFile(file)) {
    toast.warning('仅支持图片（png/jpg/webp）或产品表格（.xlsx/.csv）')
    return
  }
  clearFile()
  pendingFile.value = file
  if (!isSpreadsheetFile(file)) {
    pendingPreview.value = URL.createObjectURL(file)
  }
}
const loading = ref(true)
const clearing = ref(false)
const errorText = ref('')
const listEl = ref<HTMLElement | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)

let seq = 0
const nextKey = () => `m${++seq}`

const SUGGESTIONS = computed(() => {
  const first = persons.value[0]?.name
  if (first) {
    return [
      '今天该联系谁？',
      `${first}最近有哪些喜好或禁忌？`,
      `帮我看看最近该怎么维护${first}`,
      '这周还有哪些重要日子要准备？',
    ]
  }
  return [
    '今天该联系谁？',
    '帮我建一条明天回访老客的待办',
    '我店里现在有哪些在售产品？',
    '这周还有哪些重要日子要准备？',
  ]
})

const canSend = computed(
  () => !sending.value && (input.value.trim().length > 0 || pendingFile.value !== null),
)

function nearBottom(): boolean {
  const el = listEl.value
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight < 96
}

async function scrollToBottom(force = false) {
  const follow = force || nearBottom()
  await nextTick()
  if (follow && listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
}

type StoredRow = AssistantAction &
  Step & {
    business_ok?: boolean | null
  }

function toBubble(item: AssistantMessage): Bubble {
  const rows = (item.actions ?? []) as StoredRow[]
  return {
    key: item.id ? `srv-${item.id}` : nextKey(),
    role: item.role,
    content: item.content,
    imageUrl: item.image_raw_input_id ? `/api/raw-inputs/${item.image_raw_input_id}/file` : undefined,
    actions: rows.filter((row) => row.type !== 'tool') as AssistantAction[],
    steps: rows
      .filter((row) => row.type === 'tool')
      .map((row) => ({
        tool: row.tool,
        label: row.label,
        ok: row.ok,
        businessOk: row.business_ok ?? null,
        reason: row.reason ?? null,
        summary: row.summary,
        callId: row.callId ?? null,
        ms: row.ms ?? null,
        args: row.args ?? null,
      })),
    status: 'ok',
  }
}

async function loadHistory() {
  loading.value = true
  errorText.value = ''
  try {
    const history = await api.get<AssistantMessage[]>('/conversation/messages', { limit: 50 })
    messages.value = history.map(toBubble)
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '历史没加载出来'
  } finally {
    loading.value = false
    await scrollToBottom(true)
  }
}

function pickFile(event: Event) {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  target.value = ''
  if (!file) return
  attachFile(file)
}

function onDragOver(event: DragEvent) {
  if (event.dataTransfer?.types.includes('Files')) {
    event.preventDefault()
    isDragging.value = true
  }
}

function onDragLeave(event: DragEvent) {
  const current = event.currentTarget as HTMLElement | null
  const related = event.relatedTarget as Node | null
  if (current && related && current.contains(related)) return
  isDragging.value = false
}

function onDropFile(event: DragEvent) {
  event.preventDefault()
  isDragging.value = false
  const file = event.dataTransfer?.files?.[0] ?? null
  if (file) attachFile(file)
}

function clearFile() {
  if (pendingPreview.value) URL.revokeObjectURL(pendingPreview.value)
  pendingPreview.value = ''
  pendingFile.value = null
}

async function deliverWithImage(bubble: Bubble) {
  const body = new FormData()
  if (bubble.content) body.append('text', bubble.content)
  if (bubble.file) {
    if (isSpreadsheetFile(bubble.file)) {
      body.append('file', bubble.file)
    } else {
      body.append('image', bubble.file)
    }
  }

  const turn = await api.post<AssistantTurn>('/conversation/messages', body, {
    timeoutMs: 120_000,
  })
  bubble.status = 'ok'
  bubble.serverId = turn.user_message_id ?? bubble.serverId
  messages.value.push({
    key: turn.assistant_message_id ? `srv-${turn.assistant_message_id}` : nextKey(),
    role: 'assistant',
    content: turn.reply,
    actions: turn.actions ?? [],
    steps: [],
    status: 'ok',
  })
}

async function deliverStream(bubble: Bubble) {
  if (demoEnabled()) {
    await deliverWithImage(bubble)
    return
  }

  const csrf = csrfToken()
  const controller = new AbortController()
  activeController = controller
  const wasStopped = () => userStoppedControllers.has(controller)
  let idleTimer = window.setTimeout(() => controller.abort(), STREAM_IDLE_TIMEOUT_MS)
  const resetIdle = () => {
    window.clearTimeout(idleTimer)
    idleTimer = window.setTimeout(() => controller.abort(), STREAM_IDLE_TIMEOUT_MS)
  }
  const release = () => {
    window.clearTimeout(idleTimer)
    if (activeController === controller) activeController = null
  }

  let response: Response
  try {
    response = await fetch('/api/conversation/turn/stream', {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...(csrf ? { 'X-CSRF-Token': csrf } : {}),
      },
      body: JSON.stringify({ text: bubble.content }),
      signal: controller.signal,
    })
  } catch (err) {
    release()
    if (err instanceof DOMException && err.name === 'AbortError') {
      if (wasStopped()) {
        bubble.status = 'ok'
        return
      }
      throw new ApiError(408, { code: 'REQUEST_TIMEOUT', message: '助理这轮没有回应，请重试' })
    }
    throw err
  }

  if (response.status === 401) {
    release()
    handleUnauthorized()
    throw new ApiError(401, { code: 'UNAUTHENTICATED', message: '登录已过期，请重新登录' })
  }
  if (!response.ok || !response.body) {
    release()
    const payload = await response.json().catch(() => ({}))
    throw new ApiError(
      response.status,
      payload?.error ?? { code: 'HTTP_ERROR', message: '助理这条没接上' },
    )
  }

  messages.value.push({
    key: nextKey(),
    role: 'assistant',
    content: '',
    actions: [],
    steps: [],
    status: 'ok',
    streaming: true,
  })
  const live = messages.value[messages.value.length - 1] as Bubble
  const startedAt = performance.now()

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      resetIdle()
      buffer += decoder.decode(value, { stream: true })

      const chunks = buffer.split('\n\n')
      buffer = chunks.pop() ?? ''
      for (const chunk of chunks) {
        const line = chunk.trim()
        if (!line.startsWith('data:')) continue
        let event: Record<string, unknown>
        try {
          event = JSON.parse(line.slice(5).trim())
        } catch {
          continue
        }

        if (event.type === 'tool_call') {
          const callId = typeof event.callId === 'string' ? event.callId : null
          const args =
            event.args && typeof event.args === 'object'
              ? (event.args as Record<string, unknown>)
              : null
          const argsText = describeArgs(args)
          live.steps.push({
            tool: String(event.tool ?? ''),
            label: String(event.label ?? ''),
            callId,
            args,
            summary: argsText ? `调用中… · ${argsText}` : '调用中…',
          })
        } else if (event.type === 'tool_result') {
          const businessOk = typeof event.business_ok === 'boolean' ? event.business_ok : null
          const reason = typeof event.reason === 'string' ? event.reason : null
          const callId = typeof event.callId === 'string' ? event.callId : null
          const ms = typeof event.ms === 'number' ? event.ms : null
          const pending = callId
            ? live.steps.find((step) => step.callId === callId && step.ok === undefined)
            : [...live.steps].reverse().find((step) => step.ok === undefined)
          if (pending) {
            pending.ok = Boolean(event.ok)
            pending.businessOk = businessOk
            pending.reason = reason
            pending.ms = ms
            pending.summary = String(event.summary ?? '')
          } else {
            live.steps.push({
              tool: String(event.tool ?? ''),
              label: String(event.label ?? ''),
              ok: Boolean(event.ok),
              businessOk,
              reason,
              callId,
              ms,
              summary: String(event.summary ?? ''),
            })
          }
        } else if (event.type === 'token' || event.type === 'delta') {
          const piece = String(event.text ?? '')
          if (piece) {
            live.content += piece
            bubble.status = 'ok'
          }
        } else if (event.type === 'notice') {
          live.notice = String(event.text ?? '')
        } else if (event.type === 'error') {
          const code = String(event.code ?? '')
          live.streaming = false
          live.status = 'failed'
          if (code === 'TOOL_CIRCUIT_OPEN') {
            live.notice = '工具连续多次失败，已自动触发熔断保护'
            if (!live.content) {
              live.content = String(
                event.message ||
                  '刚才调用工具连续失败 3 次，已自动停止本次执行，请稍后再试或换一种问法。',
              )
            }
          } else if (!live.content) {
            live.content = String(event.message ?? '这次执行遇到异常，请重试。')
          }
          bubble.status = 'ok'
        } else if (event.type === 'final') {
          live.content = String(event.text ?? '')
          live.streaming = false
          live.degraded = Boolean(event.degraded)
          live.truncated = Boolean(event.truncated)
          if (Array.isArray(event.actions)) {
            live.actions = event.actions as AssistantAction[]
          }
          live.seconds = Math.round((performance.now() - startedAt) / 100) / 10
          bubble.status = 'ok'
        }
      }
      await scrollToBottom()
    }
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError' && wasStopped()) {
      live.streaming = false
      live.notice = '已停止生成'
      live.seconds = Math.round((performance.now() - startedAt) / 100) / 10
      bubble.status = 'ok'
      if (!live.content) {
        live.content = '已停止本次生成。'
      }
      return
    }
    throw err
  } finally {
    release()
  }

  live.streaming = false
  if (!live.content) {
    live.content = wasStopped() ? '已停止本次生成。' : '这次没拿到回复，点重试再问一次。'
    live.status = wasStopped() ? 'ok' : 'failed'
  }
}

async function deliver(bubble: Bubble) {
  bubble.status = 'sending'
  sending.value = true
  await scrollToBottom(true)

  try {
    if (bubble.file) {
      await deliverWithImage(bubble)
    } else {
      await deliverStream(bubble)
    }
    bubble.status = 'ok'
  } catch (err) {
    if (!alive) return
    bubble.status = 'failed'
    if (err instanceof ApiError) {
      const persisted = err.detail?.user_message_id
      if (typeof persisted === 'number') bubble.serverId = persisted
    }
    const detail = err instanceof Error ? err.message : '没发出去'
    messages.value.push({
      key: nextKey(),
      role: 'assistant',
      content: `刚才没接上（${detail}）。点上面的「重试」我再答一次——你的话已经存下了，不会丢。`,
      actions: [],
      steps: [],
      status: 'failed',
    })
  } finally {
    sending.value = false
    await scrollToBottom()
  }
}

async function send() {
  if (!canSend.value) return

  const bubble: Bubble = {
    key: nextKey(),
    role: 'user',
    content: input.value.trim(),
    actions: [],
    steps: [],
    status: 'sending',
    imageUrl: pendingPreview.value || undefined,
    attachmentName:
      pendingFile.value && isSpreadsheetFile(pendingFile.value)
        ? pendingFile.value.name
        : undefined,
    file: pendingFile.value,
  }
  pendingPreview.value = ''
  pendingFile.value = null
  input.value = ''

  messages.value.push(bubble)
  await deliver(messages.value[messages.value.length - 1] as Bubble)
}

async function retry(bubble: Bubble) {
  if (sending.value) return
  const last = messages.value[messages.value.length - 1]
  if (last?.status === 'failed' && last.role === 'assistant') messages.value.pop()
  const tail = messages.value[messages.value.length - 1]
  if (tail && tail.role === 'assistant' && !tail.content) messages.value.pop()
  await deliver(bubble)
}

function useSuggestion(text: string) {
  input.value = text
}

async function clearHistory() {
  if (clearing.value) return
  clearing.value = true
  try {
    await api.delete('/conversation/messages')
    messages.value = []
    toast.success('对话已清空')
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '清空失败'
  } finally {
    clearing.value = false
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    void send()
  }
}

const actionView = (action: AssistantAction) => describeAction(action)

const UNDO_PATHS: Record<string, string> = {
  create_todo: '/todos',
  create_event: '/events',
}

const undoingKey = ref<string | null>(null)
const undoState = ref<Record<string, string>>({})
const actionKey = (action: AssistantAction) => `${action.type}:${action.ref_id ?? 0}`

function canUndo(action: AssistantAction): boolean {
  return (
    action.ok &&
    action.ref_id !== null &&
    Object.prototype.hasOwnProperty.call(UNDO_PATHS, action.type) &&
    !undoState.value[actionKey(action)]
  )
}

async function undoAction(action: AssistantAction) {
  const key = actionKey(action)
  undoingKey.value = key
  try {
    await api.delete(`${UNDO_PATHS[action.type]}/${action.ref_id}`)
    undoState.value = { ...undoState.value, [key]: '已撤销' }
    toast.success('已撤销')
  } catch (err) {
    undoState.value = {
      ...undoState.value,
      [key]: err instanceof Error ? err.message : '撤销失败',
    }
  } finally {
    undoingKey.value = null
  }
}

function actionIconName(
  action: AssistantAction,
): 'todo' | 'person' | 'calendar' | 'ledger' | 'products' | 'warn' | 'check' {
  if (!action.ok) return 'warn'
  if (action.type === 'product_import') return 'products'
  if (action.type.includes('todo')) return 'todo'
  if (action.type.includes('event')) return 'calendar'
  if (action.type.includes('ledger')) return 'ledger'
  if (action.type.includes('person')) return 'person'
  return 'check'
}

interface ProductPreviewItem {
  name: string
  category?: string
  price_label?: string | null
  avoid_taboos?: string[]
  conflict?: boolean
}

function productImportPreview(action: AssistantAction): ProductPreviewItem[] {
  if (action.type !== 'product_import' || !action.meta) return []
  const items = action.meta.preview_items
  return Array.isArray(items) ? (items as ProductPreviewItem[]) : []
}

onMounted(() => {
  void loadHistory()
  void loadPersons()
})
</script>

<template>
  <div
    class="relative flex min-h-0 flex-1 flex-col"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDropFile"
  >
    <!-- 拖入文件蒙层（克制纸底虚线框，符合档案美学） -->
    <div
      v-if="isDragging"
      class="pointer-events-none absolute inset-3 z-30 flex items-center justify-center rounded-[12px] border border-dashed border-ink-2 bg-bg/92"
    >
      <div class="text-center">
        <p class="font-serif text-[18px] font-bold text-ink">松手上传文件</p>
        <p class="mt-1 text-[13px] text-ink-3">支持 .xlsx / .csv 产品表格或单张聊天截图</p>
      </div>
    </div>
    <!-- 滚动对话区 -->
    <div
      ref="listEl"
      class="no-scrollbar min-h-0 flex-1 overflow-y-auto px-5 pt-2 pb-4 @[900px]/app:px-14 @[900px]/app:pt-9"
    >
      <div class="mx-auto max-w-[720px]">
        <!-- 手机顶栏 -->
        <div
          class="sticky top-0 z-10 flex items-center justify-between bg-bg pt-1 pb-2 @[900px]/app:hidden"
        >
          <span class="font-serif text-[20px] font-bold text-ink">Keeper</span>
          <div class="flex items-center gap-1">
            <KIconButton label="全局检索" @click="openGlobalSearch">
              <KIcon name="search" :size="18" />
            </KIconButton>
            <KIconButton
              v-if="messages.length"
              label="清空对话"
              :disabled="clearing"
              @click="clearHistory"
            >
              <KIcon name="new" :size="19" />
            </KIconButton>
            <RouterLink
              :to="{ name: 'settings' }"
              aria-label="设置"
              title="设置"
              class="relative inline-flex h-[38px] w-[38px] shrink-0 items-center justify-center rounded-[10px] text-ink-2 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-1.5 before:content-[''] @[900px]/app:before:hidden"
            >
              <KIcon name="gear" :size="18" />
            </RouterLink>
          </div>
        </div>

        <!-- 桌面精简顶条 -->
        <div
          class="mb-4 hidden items-center justify-between text-[12.5px] text-ink-3 @[900px]/app:flex"
        >
          <span v-if="loading" class="inline-flex items-center gap-1.5">
            <KSpinner size="sm" />
            <span>正在读历史…</span>
          </span>
          <span v-else-if="messages.length" class="num">对话 · {{ messages.length }} 条消息</span>
          <span v-else>对话</span>
          <KButton
            v-if="messages.length"
            variant="text"
            size="sm"
            :disabled="clearing"
            @click="clearHistory"
          >
            {{ clearing ? '清空中…' : '清空对话' }}
          </KButton>
        </div>

        <div
          v-if="!isOnline"
          role="status"
          class="mb-4 rounded-[10px] bg-ochre-soft px-3.5 py-2.5 text-[13px] text-ochre"
        >
          当前处于离线状态，未发送的对话草稿已暂存本机，联网后可继续发送。
        </div>

        <div
          v-if="errorText"
          role="alert"
          class="mb-4 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
        >
          {{ errorText }}
        </div>

        <!-- 空态 -->
        <div v-if="!loading && !messages.length" class="py-14 @[900px]/app:py-20">
          <div class="mb-2 flex items-center gap-2 text-[12.5px] font-medium text-ink-3">
            <span
              class="grid h-5 w-5 place-items-center rounded-[5px] border border-line-2 font-serif text-[11px] font-bold text-ink"
            >
              K
            </span>
            <span>Keeper</span>
          </div>
          <h1 class="font-serif text-[28px] font-bold leading-snug text-ink @[900px]/app:text-[32px]">
            今天想查谁，或者记点什么？
          </h1>
          <p class="mt-2 max-w-[540px] text-[14.5px] leading-relaxed text-ink-2">
            说一句话就能查档案、建待办、记往来、按画像推自有产品；也可以直接发截图或拖入产品 Excel/CSV 表格。
          </p>
        </div>

        <!-- 消息流 -->
        <div class="space-y-6 pb-4">
          <template v-for="bubble in messages" :key="bubble.key">
            <!-- 用户消息：右侧气泡 -->
            <div v-if="bubble.role === 'user'" class="flex flex-col items-end">
              <div
                class="max-w-[82%] rounded-[18px_18px_5px_18px] bg-[var(--color-bubble-u)] px-[15px] py-2.5 text-[15px] leading-[1.6] text-ink"
              >
                <p v-if="bubble.content" class="whitespace-pre-wrap break-words">
                  {{ bubble.content }}
                </p>
                <div
                  v-if="bubble.attachmentName"
                  class="mt-1.5 inline-flex items-center gap-1.5 rounded-[8px] border border-line bg-surface px-2.5 py-1 text-[13px] text-ink-2"
                >
                  <KIcon name="products" :size="14" />
                  <span>{{ bubble.attachmentName }}</span>
                </div>
                <img
                  v-if="bubble.imageUrl"
                  :src="bubble.imageUrl"
                  alt="附图"
                  class="mt-2 max-h-52 rounded-[10px]"
                />
              </div>
              <div class="mt-1 flex items-center gap-2 text-[12px] text-ink-3">
                <span v-if="bubble.status === 'sending'">发送中…</span>
                <button
                  v-else-if="bubble.status === 'failed'"
                  type="button"
                  class="font-medium text-seal hover:underline"
                  @click="retry(bubble)"
                >
                  重试
                </button>
              </div>
            </div>

            <!-- 助理消息：无气泡，K 字标 + 步骤条 + Markdown 正文 + 动作卡片 -->
            <div v-else class="k-fade-in">
              <div class="mb-2 flex items-center gap-2 text-[12.5px] font-medium text-ink-3">
                <span
                  class="grid h-5 w-5 place-items-center rounded-[5px] border border-line-2 font-serif text-[11px] font-bold text-ink"
                >
                  K
                </span>
                <span>Keeper</span>
              </div>

              <p v-if="bubble.notice" class="mb-2 text-[12.5px] text-ink-3">
                {{ bubble.notice }}
              </p>
              <p v-if="bubble.degraded" class="mb-2 text-[12.5px] text-ochre">
                注：这一轮编排通道没接上，已用内置对话回答。
              </p>

              <!-- 实时步骤条 -->
              <div v-if="bubble.steps.length" class="mb-2.5">
                <button
                  v-if="!stepsOpen(bubble)"
                  type="button"
                  :aria-expanded="false"
                  data-testid="assistant-steps-toggle"
                  class="inline-flex h-7 items-center gap-1.5 rounded-full border border-line px-3 pl-2.5 text-[12.5px] text-ink-3 transition-colors hover:border-line-2 hover:text-ink-2"
                  @click="toggleSteps(bubble)"
                >
                  <KIcon name="chev" :size="13" />
                  <span class="num">{{ stepsSummary(bubble.steps, bubble.seconds) }}</span>
                </button>

                <div
                  v-else
                  class="rounded-[12px] border border-line px-3.5 py-2.5 text-[13px]"
                >
                  <div class="mb-1.5 flex items-center justify-between text-[12px] text-ink-3">
                    <span class="num">
                      {{
                        bubble.streaming
                          ? '正在做…'
                          : stepsSummary(bubble.steps, bubble.seconds)
                      }}
                    </span>
                    <button
                      v-if="!bubble.streaming"
                      type="button"
                      :aria-expanded="true"
                      class="text-ink-2 hover:text-ink"
                      @click="toggleSteps(bubble)"
                    >
                      收起
                    </button>
                  </div>
                  <ul class="space-y-1" data-testid="assistant-steps">
                    <li
                      v-for="(step, index) in bubble.steps"
                      :key="step.callId || index"
                      class="grid grid-cols-[18px_1fr_auto] items-center gap-2.5 py-0.5"
                    >
                      <span class="grid place-items-center text-ink-3">
                        <KSpinner v-if="stepOutcome(step) === 'pending'" size="sm" />
                        <KIcon
                          v-else-if="stepOutcome(step) === 'failed'"
                          name="warn"
                          :size="14"
                          class="text-ochre"
                        />
                        <KIcon v-else name="check" :size="15" :stroke-width="2" />
                      </span>
                      <span class="min-w-0 break-words text-ink-2">
                        <b class="font-medium text-ink">{{ stepTitle(step) }}</b>
                        <span v-if="step.reason" class="text-ochre"> · {{ step.reason }}</span>
                        <span v-else-if="step.summary"> · {{ step.summary }}</span>
                      </span>
                    </li>
                  </ul>
                </div>
              </div>

              <!-- Markdown 正文（唯一 v-html 出口） -->
              <div
                v-if="bubble.content"
                class="chat-markdown"
                data-testid="assistant-content"
                @click="onBodyClick"
                v-html="assistantHtml(bubble)"
              />
              <p v-else-if="bubble.streaming" class="text-[14.5px] text-ink-3">
                正在想…<span class="k-caret" />
              </p>

              <p v-if="bubble.truncated" class="mt-2 text-[12.5px] text-ochre">
                这条回答到字数上限了，可能没说完——可以让我「接着说」。
              </p>

              <!-- 动作卡片 -->
              <div v-if="bubble.actions.length" class="mt-2.5 space-y-2.5">
                <div
                  v-for="(action, index) in bubble.actions"
                  :key="index"
                  class="k-fade-in flex items-start gap-3 rounded-[12px] border px-3.5 py-3"
                  :class="[
                    action.ok
                      ? 'border-line-2 bg-surface'
                      : 'border-dashed border-line-2 bg-transparent',
                    undoState[actionKey(action)] === '已撤销' ? 'opacity-55' : '',
                  ]"
                >
                  <span
                    class="grid h-[30px] w-[30px] shrink-0 place-items-center rounded-[8px]"
                    :class="
                      action.ok
                        ? 'bg-[var(--color-tag-bg)] text-ink'
                        : 'bg-ochre-soft text-ochre'
                    "
                  >
                    <KIcon :name="actionIconName(action)" :size="16" />
                  </span>
                  <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-2 text-[11.5px] font-semibold tracking-[0.04em] text-ink-3">
                      <span
                        v-if="action.type === 'product_import' && action.ok"
                        class="text-seal"
                      >
                        待审核 · 未上架
                      </span>
                      <span v-else>
                        {{
                          undoState[actionKey(action)] === '已撤销'
                            ? '已撤销'
                            : action.ok
                              ? '已执行'
                              : '没做成'
                        }}
                      </span>
                    </div>
                    <div
                      class="mt-0.5 text-[15px] font-semibold text-ink"
                      :class="undoState[actionKey(action)] === '已撤销' ? 'line-through' : ''"
                    >
                      {{ action.summary }}
                    </div>
                    <ul
                      v-if="productImportPreview(action).length"
                      class="mt-2 space-y-1 border-t border-line pt-2 text-[13px] text-ink-2"
                      data-testid="product-import-preview"
                    >
                      <li
                        v-for="(item, idx) in productImportPreview(action)"
                        :key="idx"
                        class="flex flex-wrap items-center gap-x-2 gap-y-0.5"
                      >
                        <span class="font-medium text-ink">{{ item.name }}</span>
                        <span v-if="item.price_label" class="num text-[12px] text-ink-3">
                          {{ item.price_label }}
                        </span>
                        <span
                          v-if="item.avoid_taboos?.length"
                          class="text-[12px] text-seal"
                        >
                          忌：{{ item.avoid_taboos.join('、') }}
                        </span>
                        <span v-if="item.conflict" class="text-[12px] text-ochre">重名</span>
                      </li>
                    </ul>
                    <div v-if="!action.ok" class="mt-0.5 text-[12.5px] text-ink-3">
                      {{ failureText(action) }}
                    </div>
                    <div class="mt-2 -ml-2 flex flex-wrap items-center gap-1">
                      <RouterLink
                        v-if="actionView(action).link && undoState[actionKey(action)] !== '已撤销'"
                        :to="actionView(action).link!.to"
                        class="inline-flex h-8 items-center gap-0.5 rounded-[8px] px-2.5 text-[13px] font-medium text-ink-2 transition-colors hover:bg-line hover:text-ink"
                      >
                        <span>{{ actionView(action).link!.label }}</span>
                        <KIcon name="chev" :size="13" />
                      </RouterLink>
                      <KButton
                        v-if="canUndo(action)"
                        variant="text"
                        size="sm"
                        :disabled="undoingKey !== null"
                        @click="undoAction(action)"
                      >
                        撤销
                      </KButton>
                      <span
                        v-if="undoState[actionKey(action)]"
                        class="px-2 text-[12.5px] text-ink-3"
                      >
                        {{ undoState[actionKey(action)] }}
                      </span>
                    </div>
                  </div>
                </div>
              </div>
              <!-- 自动更新微缩撤销条（本轮有自动写入批次时展示） -->
              <div
                v-for="batch in extractionLogIdsOf(bubble)"
                :key="batch.logId"
                class="mt-2.5"
              >
                <AutoUpdateBanner
                  :log-id="batch.logId"
                  :count="batch.count"
                  compact
                  @report="(p) => { badCaseTarget = { sourceChannel: 'extract', rawInput: p.rawInput, rawOutput: p.rawOutput, toolTrace: undefined }; badCaseOpen = true }"
                />
              </div>

              <!-- 气泡底部克制操作栏：复制 + 👎 脱敏上报 -->
              <div
                v-if="!bubble.streaming && bubble.content"
                class="mt-2 flex items-center gap-1"
              >
                <button
                  type="button"
                  class="inline-flex h-8 items-center gap-1 rounded-[8px] px-2 text-[12px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                  @click="copyBubbleReply(bubble)"
                >
                  <KIcon name="copy" :size="13" />
                  <span>复制</span>
                </button>
                <button
                  type="button"
                  class="inline-flex h-8 items-center gap-1 rounded-[8px] px-2 text-[12px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                  title="反馈这条回答有误"
                  aria-label="反馈这条回答有误"
                  data-testid="assistant-bad-case-btn"
                  @click="openAssistantBadCase(bubble)"
                >
                  <KIcon name="thumbsDown" :size="13" />
                  <span>有误</span>
                </button>
              </div>
            </div>
          </template>

          <div
            v-if="sending && !messages[messages.length - 1]?.streaming"
            class="k-fade-in"
          >
            <div class="mb-2 flex items-center gap-2 text-[12.5px] font-medium text-ink-3">
              <span
                class="grid h-5 w-5 place-items-center rounded-[5px] border border-line-2 font-serif text-[11px] font-bold text-ink"
              >
                K
              </span>
              <span>Keeper</span>
            </div>
            <p class="text-[14.5px] text-ink-3">正在想…<span class="k-caret" /></p>
          </div>
        </div>
      </div>
    </div>

    <!-- 底部输入栏（贴底；手机在 tab 栏上方） -->
    <div
      class="shrink-0 bg-gradient-to-t from-bg via-bg/95 to-transparent px-3.5 pt-2 pb-[calc(76px+env(safe-area-inset-bottom))] @[900px]/app:px-14 @[900px]/app:pb-5"
    >
      <div class="mx-auto max-w-[720px]">
        <!-- 建议问题胶囊 -->
        <div class="no-scrollbar flex gap-2 overflow-x-auto px-0.5 pb-2.5">
          <KChip
            v-for="item in SUGGESTIONS"
            :key="item"
            @click="useSuggestion(item)"
          >
            {{ item }}
          </KChip>
        </div>

        <!-- 待发附件预览（图片或产品表） -->
        <div v-if="pendingFile" class="mb-2 flex items-center gap-2.5 px-2">
          <img
            v-if="pendingPreview"
            :src="pendingPreview"
            alt="待发图片"
            class="h-14 w-14 rounded-[10px] border border-line object-cover"
          />
          <div
            v-else
            class="inline-flex items-center gap-2 rounded-[10px] border border-line-2 bg-surface px-3 py-2 text-[13px] text-ink"
          >
            <KIcon name="products" :size="16" />
            <span class="max-w-[220px] truncate font-medium">{{ pendingFile.name }}</span>
            <span class="num text-[12px] text-ink-3">{{ formatFileSize(pendingFile.size) }}</span>
          </div>
          <KButton variant="text" size="sm" @click="clearFile">移除</KButton>
        </div>

        <!-- 输入胶囊框 -->
        <div
          class="flex items-end gap-1 rounded-[24px] bg-surface p-1.5 shadow-[0_0_0_1px_var(--color-line-2),var(--shadow-keeper)]"
        >
          <KIconButton label="上传截图或产品表" @click="fileInput?.click()">
            <KIcon name="image" :size="21" />
          </KIconButton>
          <input
            ref="fileInput"
            type="file"
            accept="image/png,image/jpeg,image/webp,.xlsx,.csv"
            class="hidden"
            @change="pickFile"
          />

          <textarea
            v-model="input"
            rows="1"
            data-testid="assistant-input"
            aria-label="对话输入"
            placeholder="问点什么，或发一张截图 / 产品表…"
            class="max-h-[120px] min-h-[38px] flex-1 resize-none border-0 bg-transparent px-1.5 py-2 text-[15.5px] leading-[1.5] text-ink outline-none placeholder:text-ink-3"
            @keydown="onKeydown"
          />

          <button
            v-if="sending"
            type="button"
            aria-label="停止生成"
            title="停止生成"
            data-testid="assistant-stop"
            class="relative inline-flex h-[38px] shrink-0 items-center gap-1.5 rounded-full border border-seal/40 bg-seal-soft px-3 text-[13px] font-medium text-seal transition-colors hover:bg-seal hover:text-bg before:absolute before:-inset-1 before:content-[''] sm:before:hidden"
            @click="stopGenerating"
          >
            <span class="h-2.5 w-2.5 rounded-[2px] bg-current" />
            <span>停止生成</span>
          </button>

          <button
            v-else
            type="button"
            aria-label="发送"
            data-testid="assistant-send"
            :disabled="!canSend"
            class="relative grid h-[38px] w-[38px] shrink-0 place-items-center rounded-full bg-ink text-bg transition-opacity before:absolute before:-inset-1 before:content-[''] sm:before:hidden disabled:opacity-25"
            @click="send"
          >
            <KIcon name="up" :size="19" :stroke-width="2" />
          </button>
        </div>

        <p class="pt-2 text-center text-[11.5px] text-ink-3">
          支持拖入 .xlsx / .csv 产品表（待审核上架）或单张截图；整批截图请用「投喂」
        </p>
      </div>
    </div>

    <BadCaseReportModal
      v-model:open="badCaseOpen"
      :source-channel="badCaseTarget.sourceChannel"
      :raw-input="badCaseTarget.rawInput"
      :raw-output="badCaseTarget.rawOutput"
      :tool-trace="badCaseTarget.toolTrace"
    />
  </div>
</template>
