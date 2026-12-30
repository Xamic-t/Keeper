<script setup lang="ts">
/**
 * 助理对话（首页 / · 向上管理 Akra）。
 * - 严格保留原有 SSE 链路（ReadableStream / AbortController / callId 配对）与
 *   lib/markdown.ts 单一 v-html 出口（html:false），全面接入 resolveApiUrl + Bearer 鉴权。
 * - 空态轻展示「今日最该联系的 2–3 人」（看档案 / 问话术）。
 * - 底部统一 4 合 1 输入栏：长聊天自动识别入档 / 按住说话（GPU 波形 + 上滑取消 + 触觉反馈）/ 多图与聊天文件上传 / 系统分享直达预填。
 * - 对话内嵌弹性展开「已记入档案」摘要卡（禁忌/生日/金额印章红高亮 + 单条/整批 1 秒撤销）。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import {
  ApiError,
  api,
  csrfToken,
  getAuthHeaders,
  handleUnauthorized,
  resolveApiUrl,
} from '@/api/client'
import type {
  AssistantAction,
  AssistantMessage,
  AssistantTurn,
  PerceptionDecisionOut,
  PersonListItem,
  WrittenItemOut,
} from '@/api/types'
import { v110Api } from '@/api/v110'
import { v111Api } from '@/api/v111'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import IngestSummaryCard from '@/components/chat/IngestSummaryCard.vue'
import { BRAND_NAME_EN, BRAND_NAME_ZH } from '@/config/brand'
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
import { resolveAuthImageUrl } from '@/lib/authMedia'
import {
  consumePendingNativeShare,
  isNativePlatform,
  triggerHaptic,
  type NativeSharePayload,
} from '@/lib/native'
import { useOfflineDraft } from '@/lib/offlineDraft'
import { classifySharedPayload, consumePendingSharePayload } from '@/lib/shareTarget'
import { validateUploadFiles } from '@/lib/uploadLimits'
import {
  CHAT_EXPORT_EXTENSIONS,
  MAX_CHAT_EXPORT_CHARS,
  parseChatExportPreview,
  validateChatExportFile,
} from '@/lib/wechatChatPreview'
import { KButton, KChip, KIcon, KIconButton, KSpinner, useToast } from '@/ui'

type Step = TimelineStep

const STREAM_IDLE_TIMEOUT_MS = 120_000
const MAX_AUDIO_SECONDS = 180
const MAX_AUDIO_BYTES = 10 * 1024 * 1024
const LONG_CHAT_CHAR_THRESHOLD = 180
const SLIDE_CANCEL_THRESHOLD_PX = 56
const HOLD_TAP_THRESHOLD_MS = 280
const WAVE_BAR_COUNT = 12

interface PendingAttachment {
  key: string
  file: File
  kind: 'image' | 'spreadsheet' | 'chat_export'
  previewUrl: string
}

interface SummaryBatch {
  logId: number | null
  count: number
  personCount?: number
  items?: WrittenItemOut[]
}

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
  imageUrls?: string[]
  attachmentName?: string
  file?: File | null
  serverId?: number
  summaryBatches?: SummaryBatch[]
}

const messages = ref<Bubble[]>([])
const input = ref('')
const { isOnline } = useOfflineDraft('keeper:draft:chat', input)
const route = useRoute()
const router = useRouter()
const toast = useToast()

const persons = ref<PersonRef[]>([])
const topContacts = ref<PerceptionDecisionOut[]>([])

async function loadPersons() {
  try {
    const items = await api.get<PersonListItem[]>('/persons', { page: 1, size: 100 })
    persons.value = items.map((item) => ({ name: item.nickname, id: item.id }))
  } catch {
    persons.value = []
  }
}

async function loadTopContacts() {
  try {
    const data = await v110Api.getTodayPerception(undefined, 3)
    topContacts.value = (data.items ?? []).slice(0, 3)
  } catch {
    // 空态推荐失败静默降级，不干扰对话主区
    topContacts.value = []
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

function parseWrittenItems(raw: unknown): WrittenItemOut[] {
  if (!Array.isArray(raw) || !raw.length) return []
  return raw.filter(
    (x): x is WrittenItemOut =>
      Boolean(x && typeof x === 'object' && 'summary' in x && 'entity_type' in x && 'id' in x),
  )
}

function extractWrittenItemsFromMeta(
  meta: Record<string, unknown> | null | undefined,
): WrittenItemOut[] {
  if (!meta) return []
  const candidate = meta.written_items ?? meta.auto_applied_items
  return parseWrittenItems(candidate)
}

function writtenItemKey(item: WrittenItemOut): string {
  return `${item.entity_type}-${item.id}`
}

function summaryBatchesOf(bubble: Bubble): SummaryBatch[] {
  const out: SummaryBatch[] = []
  const seenLogIds = new Set<number>()
  const seenItemKeys = new Set<string>()

  const dedupeItems = (items: WrittenItemOut[] | undefined): WrittenItemOut[] | undefined => {
    if (!items?.length) return undefined
    const unique: WrittenItemOut[] = []
    for (const item of items) {
      const k = writtenItemKey(item)
      if (seenItemKeys.has(k)) continue
      seenItemKeys.add(k)
      unique.push(item)
    }
    return unique.length ? unique : undefined
  }

  if (bubble.summaryBatches?.length) {
    for (const b of bubble.summaryBatches) {
      const uniqueItems = dedupeItems(b.items)
      if (b.logId) seenLogIds.add(b.logId)
      if (uniqueItems?.length) {
        out.push({ ...b, count: uniqueItems.length, items: uniqueItems })
      } else if (b.logId && b.count > 0) {
        out.push(b)
      }
    }
  }

  const fromActionsByLog = new Map<number, { count: number; items: WrittenItemOut[] }>()
  const looseItems: WrittenItemOut[] = []

  for (const act of bubble.actions) {
    if (!act.ok) continue
    const meta = act.meta as Record<string, unknown> | null | undefined
    const rawLogId = Number(meta?.extraction_log_id ?? 0)
    const hasLogId = Number.isFinite(rawLogId) && rawLogId > 0
    const written = dedupeItems(extractWrittenItemsFromMeta(meta)) ?? []

    if (hasLogId) {
      if (seenLogIds.has(rawLogId)) {
        // 如果 bubble.summaryBatches 已含该 logId，把 action meta 补出的新条目合并到已有批次中
        if (written.length) {
          const existing = out.find((b) => b.logId === rawLogId)
          if (existing) {
            existing.items = [...(existing.items ?? []), ...written]
            existing.count = existing.items.length
          }
        }
        continue
      }
      const prev = fromActionsByLog.get(rawLogId) ?? { count: 0, items: [] }
      prev.items.push(...written)
      prev.count = Math.max(prev.count + (written.length || 1), prev.items.length)
      fromActionsByLog.set(rawLogId, prev)
    } else if (written.length) {
      looseItems.push(...written)
    }
  }

  for (const [logId, info] of fromActionsByLog.entries()) {
    out.push({
      logId,
      count: info.items.length || info.count,
      items: info.items.length ? info.items : undefined,
    })
  }

  if (looseItems.length) {
    out.push({
      logId: null,
      count: looseItems.length,
      items: looseItems,
    })
  }

  return out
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
    triggerHaptic('light')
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
          triggerHaptic('light')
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
const activePollTimers = new Set<number>()

function abortActiveStream() {
  activeController?.abort()
  activeController = null
}

function stopGenerating() {
  if (!activeController) return
  userStoppedControllers.add(activeController)
  abortActiveStream()
}

// ── 4 合 1 附件管理（多图 / 表格 / 聊天导出文件） ───────────────
const pendingAttachments = ref<PendingAttachment[]>([])
const isDragging = ref(false)
const sending = ref(false)

function isSpreadsheetFile(file: File | null | undefined): boolean {
  if (!file) return false
  const name = file.name.toLowerCase()
  return name.endsWith('.xlsx') || name.endsWith('.csv')
}

function isImageFile(file: File): boolean {
  const name = file.name.toLowerCase()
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

function isChatExportOnlyFile(file: File): boolean {
  const name = file.name.toLowerCase()
  if (name.endsWith('.txt') || name.endsWith('.json') || name.endsWith('.html')) return true
  return (
    file.type === 'text/plain' ||
    file.type === 'application/json' ||
    file.type === 'text/html'
  )
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function attachFiles(fileList: File[]) {
  if (!fileList.length) return
  const imagesToAdd: File[] = []
  const others: File[] = []

  for (const file of fileList) {
    if (isImageFile(file)) {
      imagesToAdd.push(file)
    } else if (isSpreadsheetFile(file) || isChatExportOnlyFile(file)) {
      others.push(file)
    } else {
      toast.warning(`暂不支持「${file.name}」，支持截图或 .txt/.json/.csv/.html/.xlsx`)
    }
  }

  if (imagesToAdd.length) {
    const existingImages = pendingAttachments.value.filter((a) => a.kind === 'image')
    const combinedCount = existingImages.length + imagesToAdd.length
    if (combinedCount > 10) {
      toast.warning('单次最多选择 10 张截图')
      return
    }
    const invalid = validateUploadFiles(imagesToAdd)
    if (invalid) {
      toast.warning(invalid)
      return
    }
    // 选图片时清掉非图片附件，避免混发歧义
    clearNonImageAttachments()
    for (const file of imagesToAdd) {
      pendingAttachments.value.push({
        key: `${file.name}-${file.size}-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        file,
        kind: 'image',
        previewUrl: URL.createObjectURL(file),
      })
    }
  }

  if (others.length) {
    const picked = others[0]!
    const isSheet = isSpreadsheetFile(picked)
    if (!isSheet) {
      const invalid = validateChatExportFile(picked)
      if (invalid) {
        toast.warning(invalid)
        return
      }
    }
    clearAllAttachments()
    pendingAttachments.value.push({
      key: `${picked.name}-${picked.size}-${Date.now()}`,
      file: picked,
      kind: isSheet ? 'spreadsheet' : 'chat_export',
      previewUrl: '',
    })
  }
}

function removeAttachment(key: string) {
  const idx = pendingAttachments.value.findIndex((item) => item.key === key)
  if (idx < 0) return
  const [removed] = pendingAttachments.value.splice(idx, 1)
  if (removed?.previewUrl) URL.revokeObjectURL(removed.previewUrl)
}

function clearNonImageAttachments() {
  pendingAttachments.value = pendingAttachments.value.filter((item) => item.kind === 'image')
}

function clearAllAttachments() {
  for (const item of pendingAttachments.value) {
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl)
  }
  pendingAttachments.value = []
}

// ── 长聊天自动识别（粘贴微信聊天直入档，可一键切回普通提问） ────
const longChatOverrideToAsk = ref(false)

const longChatAnalysis = computed(() => {
  const trimmed = input.value.trim()
  if (!trimmed || pendingAttachments.value.length > 0) {
    return { detected: false, messageCount: 0, speakerCount: 0 }
  }
  const preview = parseChatExportPreview(trimmed, 'auto')
  const looksLikeChat =
    preview.messageCount >= 2 ||
    (trimmed.length >= LONG_CHAT_CHAR_THRESHOLD && trimmed.includes('\n'))
  return {
    detected: looksLikeChat,
    messageCount: preview.messageCount,
    speakerCount: preview.speakers.length,
  }
})

const isLongChatIngestMode = computed(
  () => longChatAnalysis.value.detected && !longChatOverrideToAsk.value,
)

watch(
  () => longChatAnalysis.value.detected,
  (detected) => {
    if (!detected) longChatOverrideToAsk.value = false
  },
)

// ── 按住说话（GPU 波形 + 上滑取消 + 触觉反馈 + 桌面轻点降级） ───
const recording = ref(false)
const recordingTapMode = ref(false)
const recordCancelArmed = ref(false)
const recordSeconds = ref(0)
const sendingAudio = ref(false)
const waveBars = ref<number[]>(Array.from({ length: WAVE_BAR_COUNT }, () => 0.3))
const usingLiveAnalyser = ref(false)

let mediaRecorder: MediaRecorder | null = null
let mediaStream: MediaStream | null = null
let audioCtx: AudioContext | null = null
let waveRafId: number | null = null
let recordChunks: BlobPart[] = []
let recordTimer: number | null = null
let discardRecording = false
let pointerStartY = 0
let pointerDownAt = 0
let activePointerId: number | null = null
let micPointerHeld = false
let micStarting = false
let micAbortedBeforeReady = false
let micPendingTapMode = false

const recordClock = computed(() => {
  const m = Math.floor(recordSeconds.value / 60)
  const s = recordSeconds.value % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
})

function cleanupVoiceRecorder() {
  if (waveRafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(waveRafId)
    waveRafId = null
  }
  if (recordTimer !== null) {
    window.clearInterval(recordTimer)
    recordTimer = null
  }
  if (audioCtx) {
    void audioCtx.close().catch(() => undefined)
    audioCtx = null
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop())
    mediaStream = null
  }
  mediaRecorder = null
  recording.value = false
  recordingTapMode.value = false
  recordCancelArmed.value = false
  usingLiveAnalyser.value = false
  activePointerId = null
  micPointerHeld = false
  micStarting = false
  micAbortedBeforeReady = false
  micPendingTapMode = false
}

function startWaveformLoop(stream: MediaStream) {
  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
  if (!AudioCtx) {
    usingLiveAnalyser.value = false
    return
  }
  try {
    audioCtx = new AudioCtx()
    const source = audioCtx.createMediaStreamSource(stream)
    const analyser = audioCtx.createAnalyser()
    analyser.fftSize = 64
    source.connect(analyser)
    const freqData = new Uint8Array(analyser.frequencyBinCount)
    usingLiveAnalyser.value = true

    const tick = () => {
      if (!recording.value) return
      analyser.getByteFrequencyData(freqData)
      const next: number[] = []
      const stride = Math.max(1, Math.floor(freqData.length / WAVE_BAR_COUNT))
      for (let i = 0; i < WAVE_BAR_COUNT; i += 1) {
        const val = freqData[i * stride] ?? 0
        next.push(Math.max(0.22, Math.min(1, val / 190)))
      }
      waveBars.value = next
      waveRafId = requestAnimationFrame(tick)
    }
    waveRafId = requestAnimationFrame(tick)
  } catch {
    usingLiveAnalyser.value = false
  }
}

async function startVoiceCapture() {
  if (recording.value || sendingAudio.value || sending.value) return
  if (
    typeof navigator === 'undefined' ||
    !navigator.mediaDevices?.getUserMedia ||
    typeof MediaRecorder === 'undefined'
  ) {
    cleanupVoiceRecorder()
    toast.warning('当前环境不支持麦克风录音，可直接输入文字或上传音频')
    return
  }
  micStarting = true
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    micStarting = false
    // P1-6：等待麦克风权限期间若用户已松手取消、系统弹窗打断或组件卸载，立即释放音轨不留僵尸录音
    if (!alive || micAbortedBeforeReady || (!micPointerHeld && !micPendingTapMode)) {
      stream.getTracks().forEach((track) => track.stop())
      const wasCancelled = micAbortedBeforeReady && recordCancelArmed.value
      cleanupVoiceRecorder()
      if (wasCancelled) toast.info('已取消本次语音')
      return
    }
    mediaStream = stream
    const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : MediaRecorder.isTypeSupported('audio/webm')
        ? 'audio/webm'
        : ''
    mediaRecorder = mimeType
      ? new MediaRecorder(mediaStream, { mimeType })
      : new MediaRecorder(mediaStream)
    recordChunks = []
    discardRecording = false
    recordSeconds.value = 0

    mediaRecorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) recordChunks.push(ev.data)
    }
    mediaRecorder.onstop = () => {
      const elapsed = recordSeconds.value
      const type = mediaRecorder?.mimeType || 'audio/webm'
      const chunks = [...recordChunks]
      recordChunks = []
      const wasDiscarded = discardRecording
      cleanupVoiceRecorder()
      if (wasDiscarded || !chunks.length) {
        if (wasDiscarded) toast.info('已取消本次语音')
        return
      }
      const ext = type.includes('ogg') ? 'ogg' : type.includes('mp4') ? 'm4a' : 'webm'
      const blob = new Blob(chunks, { type })
      const file = new File([blob], `voice-${Date.now()}.${ext}`, { type })
      void submitVoiceFileToChat(file, Math.max(1, elapsed))
    }

    mediaRecorder.start(250)
    recording.value = true
    if (micPendingTapMode) {
      recordingTapMode.value = true
      micPendingTapMode = false
    }
    triggerHaptic('medium')
    startWaveformLoop(mediaStream)

    recordTimer = window.setInterval(() => {
      recordSeconds.value += 1
      if (recordSeconds.value >= MAX_AUDIO_SECONDS) {
        finishVoiceCapture()
      }
    }, 1000)
  } catch {
    cleanupVoiceRecorder()
    toast.error('未获取到麦克风权限，请在系统设置中允许访问麦克风')
  }
}

function finishVoiceCapture() {
  if (!recording.value) return
  discardRecording = false
  triggerHaptic('success')
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop()
  } else {
    cleanupVoiceRecorder()
  }
}

function cancelVoiceCapture() {
  if (!recording.value) {
    micAbortedBeforeReady = true
    return
  }
  discardRecording = true
  triggerHaptic('warning')
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop()
  } else {
    cleanupVoiceRecorder()
  }
}

function onMicPointerDown(event: PointerEvent) {
  if (sending.value || sendingAudio.value || micStarting) return
  if (recording.value && recordingTapMode.value) {
    finishVoiceCapture()
    return
  }
  event.preventDefault()
  activePointerId = event.pointerId
  pointerStartY = event.clientY
  pointerDownAt = Date.now()
  micPointerHeld = true
  micAbortedBeforeReady = false
  micPendingTapMode = false
  recordCancelArmed.value = false
  recordingTapMode.value = false
  try {
    ;(event.currentTarget as HTMLElement | null)?.setPointerCapture(event.pointerId)
  } catch {
    // ignore pointer capture failure in tests/browsers
  }
  void startVoiceCapture()
}

function onMicPointerMove(event: PointerEvent) {
  if ((!recording.value && !micStarting) || recordingTapMode.value) return
  if (activePointerId !== null && event.pointerId !== activePointerId) return
  const deltaY = pointerStartY - event.clientY
  const armed = deltaY >= SLIDE_CANCEL_THRESHOLD_PX
  if (armed !== recordCancelArmed.value) {
    recordCancelArmed.value = armed
    triggerHaptic(armed ? 'warning' : 'selection')
  }
}

function onMicPointerUp(event: PointerEvent) {
  if (activePointerId !== null && event.pointerId !== activePointerId) return
  micPointerHeld = false
  const heldMs = Date.now() - pointerDownAt

  // getUserMedia 尚未就绪时松手：轻点切入点击录音模式（展示取消/发送按钮），长按或上滑直接中止
  if (micStarting && !recording.value) {
    if (recordCancelArmed.value || heldMs >= HOLD_TAP_THRESHOLD_MS) {
      micAbortedBeforeReady = true
    } else {
      micPendingTapMode = true
    }
    return
  }

  if (!recording.value) return
  if (recordCancelArmed.value) {
    cancelVoiceCapture()
    return
  }
  // 轻点（< 280ms）切入点击录音模式，兼容桌面鼠标单手点击
  if (heldMs < HOLD_TAP_THRESHOLD_MS) {
    recordingTapMode.value = true
    return
  }
  finishVoiceCapture()
}

function onMicPointerCancel() {
  micPointerHeld = false
  if (micStarting && !recording.value) {
    micAbortedBeforeReady = true
    return
  }
  if (recording.value && !recordingTapMode.value) {
    cancelVoiceCapture()
  }
}

function pollRawInputsIntoBubble(rawInputIds: number[], targetBubble: Bubble) {
  if (!rawInputIds.length) return
  const idSet = new Set(rawInputIds)
  let rounds = 0
  const maxRounds = 18

  const tick = async () => {
    if (!alive) return
    rounds += 1
    try {
      const list = await v110Api.listRawInputs(25)
      const matched = list.filter((item) => idSet.has(item.id))
      const allSettled =
        matched.length > 0 &&
        matched.every((item) => item.status !== 'pending' && item.status !== 'processing')
      if (allSettled) {
        const batches: SummaryBatch[] = []
        const seen = new Set<number>()
        let failedCount = 0
        for (const item of matched) {
          if (item.status === 'failed') failedCount += 1
          if (item.extraction_log_id && !seen.has(item.extraction_log_id)) {
            seen.add(item.extraction_log_id)
            batches.push({
              logId: item.extraction_log_id,
              count: item.written_items?.length || item.auto_applied_count || 1,
              items: item.written_items,
            })
          }
        }
        targetBubble.summaryBatches = batches
        if (batches.length) {
          targetBubble.content = `已清洗去重并记入档案，有误可随时单条或整批撤销。`
        } else if (failedCount === matched.length) {
          targetBubble.content = matched[0]?.error_msg || '这段材料未能成功识别，请重试或改用文字描述。'
          targetBubble.status = 'failed'
        } else {
          targetBubble.content = '已阅读完毕，这段材料里没有需要新增的高价值档案信息。'
        }
        await scrollToBottom()
        return
      }
    } catch {
      return
    }
    if (rounds < maxRounds && alive) {
      const tid = window.setTimeout(() => {
        activePollTimers.delete(tid)
        void tick()
      }, 1800)
      activePollTimers.add(tid)
    }
  }

  const tid = window.setTimeout(() => {
    activePollTimers.delete(tid)
    void tick()
  }, 1500)
  activePollTimers.add(tid)
}

async function submitVoiceFileToChat(file: File, durationS?: number) {
  if (file.size > MAX_AUDIO_BYTES) {
    toast.warning('音频不能超过 10MB')
    return
  }
  sendingAudio.value = true
  const durLabel = durationS ? ` ${String(Math.floor(durationS / 60)).padStart(2, '0')}:${String(durationS % 60).padStart(2, '0')}` : ''
  const userBubble: Bubble = {
    key: nextKey(),
    role: 'user',
    content: `[语音${durLabel}]`,
    actions: [],
    steps: [],
    status: 'sending',
  }
  messages.value.push(userBubble)
  await scrollToBottom(true)

  try {
    const body = new FormData()
    body.append('file', file)
    if (durationS && durationS > 0) {
      body.append('duration_s', String(Math.min(MAX_AUDIO_SECONDS, Math.round(durationS))))
    }
    const res = await api.post<{
      items: { raw_input_id: number | null; duplicate?: boolean }[]
      queued: number
    }>('/ingest/audio', body, { timeoutMs: 120_000 })

    userBubble.status = 'ok'
    const rawIds = (res.items ?? [])
      .map((x) => x.raw_input_id)
      .filter((id): id is number => typeof id === 'number' && id > 0)

    const replyBubble: Bubble = {
      key: nextKey(),
      role: 'assistant',
      content: res.items?.[0]?.duplicate
        ? '这段语音之前已经记录过，已为你自动跳过。'
        : '语音已收到，正在转写并清洗写入档案…',
      actions: [],
      steps: [],
      status: 'ok',
    }
    messages.value.push(replyBubble)
    await scrollToBottom(true)
    if (rawIds.length && !res.items?.[0]?.duplicate) {
      pollRawInputsIntoBubble(rawIds, messages.value[messages.value.length - 1] as Bubble)
    }
  } catch (err) {
    userBubble.status = 'failed'
    toast.error(err instanceof Error ? err.message : '语音上传失败')
  } finally {
    sendingAudio.value = false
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
      `${first}最近有哪些喜好或忌讳？`,
      `帮我准备联系${first}的开场话术`,
      '这周有哪些重要日子要准备？',
    ]
  }
  return [
    '今天该联系谁？',
    '帮我建一条明天跟进客户的待办',
    '见面前怎么快速准备沟通要点？',
    '这周有哪些重要日子要准备？',
  ]
})

const canSend = computed(
  () =>
    !sending.value &&
    !sendingAudio.value &&
    (input.value.trim().length > 0 || pendingAttachments.value.length > 0),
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
  const rawImagePath = item.image_raw_input_id
    ? `/raw-inputs/${item.image_raw_input_id}/file`
    : undefined
  return {
    key: item.id ? `srv-${item.id}` : nextKey(),
    role: item.role,
    content: item.content,
    imageUrl: rawImagePath && !isNativePlatform() ? resolveApiUrl(rawImagePath) : undefined,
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

async function hydrateNativeBubbleImages(history: AssistantMessage[]) {
  if (!isNativePlatform()) return
  for (const item of history) {
    if (!item.image_raw_input_id) continue
    const bubbleKey = item.id ? `srv-${item.id}` : ''
    if (!bubbleKey) continue
    const rawPath = `/raw-inputs/${item.image_raw_input_id}/file`
    void resolveAuthImageUrl(rawPath).then((url) => {
      if (!alive || !url) return
      const target = messages.value.find((m) => m.key === bubbleKey)
      if (target) target.imageUrl = url
    })
  }
}

async function loadHistory() {
  loading.value = true
  errorText.value = ''
  try {
    const history = await api.get<AssistantMessage[]>('/conversation/messages', { limit: 50 })
    messages.value = history.map(toBubble)
    void hydrateNativeBubbleImages(history)
  } catch (err) {
    errorText.value = err instanceof Error ? err.message : '历史没加载出来'
  } finally {
    loading.value = false
    await scrollToBottom(true)
  }
}

function pickFile(event: Event) {
  const target = event.target as HTMLInputElement
  const files = Array.from(target.files ?? [])
  target.value = ''
  if (!files.length) return
  attachFiles(files)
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
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (files.length) attachFiles(files)
}

async function deliverWithSingleAttachment(bubble: Bubble) {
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

  const turnWritten = parseWrittenItems(turn.written_items)
  const turnLogId =
    typeof turn.extraction_log_id === 'number' && turn.extraction_log_id > 0
      ? turn.extraction_log_id
      : null
  const turnBatches: SummaryBatch[] =
    turnWritten.length || turnLogId
      ? [{ logId: turnLogId, count: turnWritten.length || 1, items: turnWritten.length ? turnWritten : undefined }]
      : []

  messages.value.push({
    key: turn.assistant_message_id ? `srv-${turn.assistant_message_id}` : nextKey(),
    role: 'assistant',
    content: turn.reply,
    actions: turn.actions ?? [],
    steps: [],
    status: 'ok',
    summaryBatches: turnBatches.length ? turnBatches : undefined,
  })
}

async function deliverLongChatIngest(content: string, userBubble: Bubble) {
  const res = await v111Api.importChatExportText({
    content: content.slice(0, MAX_CHAT_EXPORT_CHARS),
    source_format: 'auto',
  })
  userBubble.status = 'ok'

  const batches: SummaryBatch[] = []
  if (res.written_items?.length) {
    batches.push({
      logId: res.extraction_ids?.[0] ?? null,
      count: res.written_items.length,
      personCount: res.speakers.length > 1 ? res.speakers.length - 1 : undefined,
      items: res.written_items,
    })
  } else if (res.extraction_ids?.length) {
    const total = res.extraction_ids.length
    res.extraction_ids.forEach((logId, idx) => {
      const base = Math.floor((res.auto_written || 0) / total)
      const rem = (res.auto_written || 0) % total
      const count = base + (idx < rem ? 1 : 0)
      if (count > 0) {
        batches.push({
          logId,
          count,
          personCount: res.speakers.length > 1 ? res.speakers.length - 1 : undefined,
        })
      }
    })
  }

  const replyBubble: Bubble = {
    key: nextKey(),
    role: 'assistant',
    content:
      batches.length > 0
        ? `已解析 ${res.message_count} 条聊天记录，提炼的事实与日程已清洗写入档案：`
        : res.status === 'pending' || res.status === 'processing'
          ? `已接收 ${res.message_count} 条聊天记录（切分 ${res.chunk_count} 段），正在后台清洗入档…`
          : `已阅读 ${res.message_count} 条聊天记录，未发现需要新增的高价值档案事实。`,
    actions: [],
    steps: [],
    status: 'ok',
    summaryBatches: batches,
  }
  messages.value.push(replyBubble)
  if (!batches.length && (res.status === 'pending' || res.status === 'processing') && res.raw_input_ids?.length) {
    pollRawInputsIntoBubble(res.raw_input_ids, messages.value[messages.value.length - 1] as Bubble)
  }
}

async function deliverChatExportFile(file: File, userBubble: Bubble) {
  const res = await v111Api.importChatExportFile({
    file,
    source_format: 'auto',
  })
  userBubble.status = 'ok'
  const batches: SummaryBatch[] = []
  const personCount = res.speakers.length > 1 ? res.speakers.length - 1 : undefined
  if (res.written_items?.length) {
    batches.push({
      logId: res.extraction_ids?.[0] ?? null,
      count: res.written_items.length,
      personCount,
      items: res.written_items,
    })
  } else if (res.extraction_ids?.length) {
    const total = res.extraction_ids.length
    res.extraction_ids.forEach((logId, idx) => {
      const base = Math.floor((res.auto_written || 0) / total)
      const rem = (res.auto_written || 0) % total
      const count = base + (idx < rem ? 1 : 0)
      if (count > 0) {
        batches.push({
          logId,
          count,
          personCount,
        })
      }
    })
  }
  const replyBubble: Bubble = {
    key: nextKey(),
    role: 'assistant',
    content:
      batches.length > 0
        ? `已解析文件「${file.name}」（共 ${res.message_count} 条对话），内容已自动写入档案：`
        : res.status === 'pending' || res.status === 'processing'
          ? `已接收文件「${file.name}」（共 ${res.message_count} 条对话，切分 ${res.chunk_count} 段），正在后台清洗入档…`
          : `已阅读文件「${file.name}」（共 ${res.message_count} 条对话），未发现需要新增的高价值档案事实。`,
    actions: [],
    steps: [],
    status: 'ok',
    summaryBatches: batches,
  }
  messages.value.push(replyBubble)
  if (
    !batches.length &&
    (res.status === 'pending' || res.status === 'processing') &&
    res.raw_input_ids?.length
  ) {
    pollRawInputsIntoBubble(res.raw_input_ids, messages.value[messages.value.length - 1] as Bubble)
  }
}

async function deliverBatchImages(files: File[], userBubble: Bubble) {
  const body = new FormData()
  for (const file of files) {
    body.append('files', file)
  }
  const result = await api.post<{
    items: { raw_input_id: number | null; duplicate?: boolean; error?: string | null }[]
    queued: number
  }>('/ingest/image', body, { timeoutMs: 120_000 })
  userBubble.status = 'ok'

  const rawIds = (result.items ?? [])
    .map((x) => x.raw_input_id)
    .filter((id): id is number => typeof id === 'number' && id > 0)
  const dupCount = (result.items ?? []).filter((x) => x.duplicate).length

  const replyBubble: Bubble = {
    key: nextKey(),
    role: 'assistant',
    content: rawIds.length
      ? `已接收 ${files.length} 张截图${dupCount ? `（${dupCount} 张重复已跳过）` : ''}，正在识别并清洗写入档案…`
      : '这些截图之前都已经上传过，已为你自动跳过。',
    actions: [],
    steps: [],
    status: 'ok',
  }
  messages.value.push(replyBubble)
  if (rawIds.length) {
    pollRawInputsIntoBubble(rawIds, messages.value[messages.value.length - 1] as Bubble)
  }
}

async function deliverStream(bubble: Bubble) {
  if (demoEnabled()) {
    await deliverWithSingleAttachment(bubble)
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
    response = await fetch(resolveApiUrl('/conversation/turn/stream'), {
      method: 'POST',
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...getAuthHeaders(),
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
          const finalWritten = parseWrittenItems(event.written_items)
          const finalLogId =
            typeof event.extraction_log_id === 'number' && event.extraction_log_id > 0
              ? event.extraction_log_id
              : null
          if (finalWritten.length || finalLogId) {
            live.summaryBatches = [
              {
                logId: finalLogId,
                count: finalWritten.length || 1,
                items: finalWritten.length ? finalWritten : undefined,
              },
            ]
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
      await deliverWithSingleAttachment(bubble)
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
  triggerHaptic('light')

  const text = input.value.trim()
  const attachments = [...pendingAttachments.value]
  const useChatIngest = isLongChatIngestMode.value

  // 清空输入栏状态（图片 preview 保留给气泡展示）
  input.value = ''
  pendingAttachments.value = []
  longChatOverrideToAsk.value = false

  // 路径 1：聊天导出文件（.txt / .json / .html）
  if (attachments.length === 1 && attachments[0]!.kind === 'chat_export') {
    const file = attachments[0]!.file
    const bubble: Bubble = {
      key: nextKey(),
      role: 'user',
      content: text || `导入聊天记录：${file.name}`,
      attachmentName: file.name,
      actions: [],
      steps: [],
      status: 'sending',
    }
    messages.value.push(bubble)
    sending.value = true
    await scrollToBottom(true)
    try {
      await deliverChatExportFile(file, messages.value[messages.value.length - 1] as Bubble)
    } catch (err) {
      ;(messages.value[messages.value.length - 1] as Bubble).status = 'failed'
      toast.error(err instanceof Error ? err.message : '导入失败')
    } finally {
      sending.value = false
      await scrollToBottom()
    }
    return
  }

  // 路径 2：多张截图批量入档
  if (attachments.length > 1 && attachments.every((a) => a.kind === 'image')) {
    const bubble: Bubble = {
      key: nextKey(),
      role: 'user',
      content: text,
      imageUrls: attachments.map((a) => a.previewUrl),
      actions: [],
      steps: [],
      status: 'sending',
    }
    messages.value.push(bubble)
    sending.value = true
    await scrollToBottom(true)
    try {
      await deliverBatchImages(
        attachments.map((a) => a.file),
        messages.value[messages.value.length - 1] as Bubble,
      )
    } catch (err) {
      ;(messages.value[messages.value.length - 1] as Bubble).status = 'failed'
      toast.error(err instanceof Error ? err.message : '批量上传失败')
    } finally {
      sending.value = false
      await scrollToBottom()
    }
    return
  }

  // 路径 3：粘贴的长聊天记录自动入档
  if (attachments.length === 0 && useChatIngest) {
    const bubble: Bubble = {
      key: nextKey(),
      role: 'user',
      content: text,
      actions: [],
      steps: [],
      status: 'sending',
    }
    messages.value.push(bubble)
    sending.value = true
    await scrollToBottom(true)
    try {
      await deliverLongChatIngest(text, messages.value[messages.value.length - 1] as Bubble)
    } catch (err) {
      ;(messages.value[messages.value.length - 1] as Bubble).status = 'failed'
      toast.error(err instanceof Error ? err.message : '聊天记录抽取失败')
    } finally {
      sending.value = false
      await scrollToBottom()
    }
    return
  }

  // 路径 4：普通对话 / 单张截图 / 表格
  const single = attachments[0]
  const bubble: Bubble = {
    key: nextKey(),
    role: 'user',
    content: text,
    actions: [],
    steps: [],
    status: 'sending',
    imageUrl: single?.kind === 'image' ? single.previewUrl : undefined,
    attachmentName: single?.kind === 'spreadsheet' ? single.file.name : undefined,
    file: single?.file ?? null,
  }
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

function askScriptForContact(contact: PerceptionDecisionOut) {
  triggerHaptic('light')
  input.value = `帮我准备联系 ${contact.nickname} 的开场话术`
  void send()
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

// ── 系统分享接收（PWA Share Target + Capacitor 原生分享 + GET 参数） ─
function applyNativeSharePayload(payload: NativeSharePayload) {
  const combined = [payload.title, payload.text, payload.url]
    .map((s) => (s ?? '').trim())
    .filter(Boolean)
    .join('\n')
  if (!combined) return
  input.value = combined.slice(0, MAX_CHAT_EXPORT_CHARS)
  toast.success('已接收系统分享的内容，可直接发送')
}

async function handleIncomingShare() {
  if (route.query.shared === 'error') {
    toast.warning('未能读取系统分享的内容，请重试或手动粘贴')
    void router.replace({ name: 'assistant' })
    return
  }

  // 1. Capacitor 原生分享暂存
  const nativePayload = consumePendingNativeShare()
  if (nativePayload) {
    applyNativeSharePayload(nativePayload)
  }

  // 2. PWA Share Target CacheStorage
  const pwaPayload = await consumePendingSharePayload()
  if (pwaPayload) {
    const classified = classifySharedPayload(pwaPayload)
    if (classified.images.length) {
      attachFiles(classified.images)
      toast.success(`已接收系统分享的 ${classified.images.length} 张图片`)
    }
    if (classified.audios.length) {
      void submitVoiceFileToChat(classified.audios[0]!)
    }
    if (classified.chatExportFile) {
      attachFiles([classified.chatExportFile])
      toast.success(`已载入分享文件「${classified.chatExportFile.name}」`)
    } else if (classified.wechatText) {
      input.value = classified.wechatText.slice(0, MAX_CHAT_EXPORT_CHARS)
      toast.success('已接收系统分享的聊天记录，点发送即可自动入档')
    } else if (classified.quickText && !input.value.trim()) {
      input.value = classified.quickText
      toast.info('已填入系统分享的文字')
    }
  }

  // 3. GET 分享参数降级预填
  const sharedParts = [route.query.title, route.query.text, route.query.url]
    .map((v) => (Array.isArray(v) ? v[0] : v))
    .filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
  if (sharedParts.length && !input.value.trim()) {
    input.value = sharedParts.join('\n').slice(0, MAX_CHAT_EXPORT_CHARS)
  }

  if (route.query.shared || sharedParts.length) {
    void router.replace({ name: 'assistant' })
  }
}

function onNativeShareEvent(event: Event) {
  const detail = (event as CustomEvent<NativeSharePayload>).detail
  if (detail) applyNativeSharePayload(detail)
}

const actionView = (action: AssistantAction) => describeAction(action)

const UNDO_PATHS: Record<string, string> = {
  create_todo: '/todos',
  create_event: '/events',
  add_fact: '/facts',
  create_ledger: '/ledger',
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
    if (action.type === 'add_fact' && action.ref_id !== null) {
      await v110Api.revokeFact(action.ref_id)
    } else if (action.type === 'create_ledger' && action.ref_id !== null) {
      await v110Api.revokeLedger(action.ref_id)
    } else {
      await api.delete(`${UNDO_PATHS[action.type]}/${action.ref_id}`)
    }
    undoState.value = { ...undoState.value, [key]: '已撤销' }
    triggerHaptic('light')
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

watch(
  () => route.query.shared,
  (val) => {
    if (val) void handleIncomingShare()
  },
)

onMounted(() => {
  void loadHistory()
  void loadPersons()
  void loadTopContacts()
  void handleIncomingShare()
  window.addEventListener('akra:native-share', onNativeShareEvent)
})

onUnmounted(() => {
  alive = false
  abortActiveStream()
  cleanupVoiceRecorder()
  clearAllAttachments()
  for (const tid of activePollTimers) {
    window.clearTimeout(tid)
  }
  activePollTimers.clear()
  window.removeEventListener('akra:native-share', onNativeShareEvent)
})
</script>

<template>
  <div
    class="relative flex min-h-0 flex-1 flex-col"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDropFile"
  >
    <!-- 拖入文件蒙层 -->
    <div
      v-if="isDragging"
      class="pointer-events-none absolute inset-3 z-30 flex items-center justify-center rounded-[14px] border border-dashed border-ink-2 bg-bg/92"
    >
      <div class="text-center">
        <p class="font-serif text-[18px] font-bold text-ink">松手上传材料</p>
        <p class="mt-1 text-[13px] text-ink-3">支持多张聊天截图、微信导出文件（.txt/.json/.html）或产品表格（.xlsx/.csv）</p>
      </div>
    </div>

    <!-- 滚动对话区 -->
    <div
      ref="listEl"
      class="no-scrollbar min-h-0 flex-1 overflow-y-auto px-5 pt-2 pb-4 @[900px]/app:px-14 @[900px]/app:pt-9"
    >
      <div class="mx-auto max-w-[720px]">
        <!-- 手机精简顶栏（顶部安全区适配，不再重复放设置齿轮） -->
        <div
          class="akra-safe-top sticky top-0 z-10 flex items-center justify-between bg-bg pt-1 pb-2 @[900px]/app:hidden"
        >
          <div class="flex items-baseline gap-1.5">
            <span class="font-serif text-[20px] font-bold text-ink">{{ BRAND_NAME_ZH }}</span>
            <span class="text-[11.5px] font-medium text-ink-3">{{ BRAND_NAME_EN }}</span>
          </div>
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

        <!-- 空态：品牌欢迎 + 轻量「今日最该联系的 2–3 人」卡 -->
        <div v-if="!loading && !messages.length" class="py-10 @[900px]/app:py-16">
          <div class="mb-2 flex items-center gap-2 text-[12.5px] font-medium text-ink-3">
            <span
              class="grid h-5 w-5 place-items-center rounded-[5px] border border-line-2 font-serif text-[11px] font-bold text-ink"
            >
              A
            </span>
            <span>{{ BRAND_NAME_ZH }} · {{ BRAND_NAME_EN }}</span>
          </div>
          <h1 class="font-serif text-[26px] font-bold leading-snug text-ink @[900px]/app:text-[31px]">
            今天想查谁，或者记点什么？
          </h1>
          <p class="mt-2 max-w-[540px] text-[14.5px] leading-relaxed text-ink-2">
            按住说话、粘贴聊天记录、传截图或发一句话——系统自动清洗去重成档，见面前 30 秒看懂忌讳与近况。
          </p>

          <!-- 轻量「今日最该联系」卡片（仅在有推荐项时展示，零压迫感） -->
          <section
            v-if="topContacts.length"
            data-testid="home-top-contacts-card"
            class="mt-6 overflow-hidden rounded-[var(--radius-lg)] border border-[var(--border-hairline)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
          >
            <div class="flex items-center justify-between border-b border-[var(--border-subtle)] px-4 py-2.5">
              <span class="type-caption text-[var(--text-tertiary)]">今日最该联系</span>
              <RouterLink
                :to="{ name: 'calendar', query: { view: 'today' } }"
                class="inline-flex items-center gap-0.5 text-[12px] font-medium text-[var(--accent)] hover:underline"
              >
                <span>今日清单</span>
                <KIcon name="chev" :size="12" />
              </RouterLink>
            </div>
            <div class="divide-y divide-[var(--border-subtle)]">
              <div
                v-for="contact in topContacts"
                :key="contact.person_id"
                class="flex items-center justify-between gap-3 px-4 py-3"
              >
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-2">
                    <span
                      class="h-2 w-2 shrink-0 rounded-full"
                      :class="
                        contact.tier === 'T1'
                          ? 'bg-[var(--semantic-urgent)]'
                          : 'bg-[var(--accent)]'
                      "
                    />
                    <span class="truncate text-[14.5px] font-semibold text-[var(--text-primary)]">
                      {{ contact.nickname }}
                    </span>
                  </div>
                  <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-secondary)]">
                    {{ contact.headline || contact.reasons?.[0] || contact.suggestion || '近期适合轻问候一下' }}
                  </p>
                </div>
                <div class="flex shrink-0 items-center gap-1.5">
                  <RouterLink
                    :to="{ name: 'person', params: { id: contact.person_id } }"
                    class="rounded-[8px] border border-[var(--border-hairline)] px-2.5 py-1.5 text-[12.5px] font-medium text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                  >
                    看档案
                  </RouterLink>
                  <button
                    type="button"
                    class="rounded-[8px] bg-[var(--accent-soft)] px-2.5 py-1.5 text-[12.5px] font-semibold text-[var(--accent)] transition-opacity hover:opacity-85"
                    @click="askScriptForContact(contact)"
                  >
                    问话术
                  </button>
                </div>
              </div>
            </div>
          </section>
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
                <div v-if="bubble.imageUrls?.length" class="mt-2 grid grid-cols-3 gap-1.5">
                  <img
                    v-for="(src, idx) in bubble.imageUrls"
                    :key="idx"
                    :src="src"
                    alt="批量截图"
                    class="h-20 w-20 rounded-[8px] object-cover"
                  />
                </div>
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

            <!-- 助理消息：无气泡，A 字标 + 步骤条 + Markdown 正文 + 动作卡片 + 弹性摘要卡 -->
            <div v-else class="k-fade-in">
              <div class="mb-2 flex items-center gap-2 text-[12.5px] font-medium text-ink-3">
                <span
                  class="grid h-5 w-5 place-items-center rounded-[5px] border border-line-2 font-serif text-[11px] font-bold text-ink"
                >
                  A
                </span>
                <span>{{ BRAND_NAME_ZH }}</span>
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

              <!-- 弹性展开「已记入档案」摘要卡（全量清洗直写 + 高风险印章红 + 1 秒撤销） -->
              <div
                v-for="(batch, bIdx) in summaryBatchesOf(bubble)"
                :key="batch.logId ?? `b-${bIdx}`"
                class="mt-2.5"
              >
                <IngestSummaryCard
                  :log-id="batch.logId"
                  :items="batch.items"
                  :count="batch.count"
                  :person-count="batch.personCount"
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
                A
              </span>
              <span>{{ BRAND_NAME_ZH }}</span>
            </div>
            <p class="text-[14.5px] text-ink-3">正在想…<span class="k-caret" /></p>
          </div>
        </div>
      </div>
    </div>

    <!-- 底部 4 合 1 输入栏（贴底；手机端随 --kb-inset 抬升） -->
    <div
      class="akra-chat-composer-wrap shrink-0 bg-gradient-to-t from-bg via-bg/95 to-transparent px-3.5 pt-2 @[900px]/app:px-14"
    >
      <div class="mx-auto max-w-[720px]">
        <!-- 建议问题胶囊（非录音态） -->
        <div
          v-if="!recording && !pendingAttachments.length && !longChatAnalysis.detected"
          class="no-scrollbar flex gap-2 overflow-x-auto px-0.5 pb-2.5"
        >
          <KChip
            v-for="item in SUGGESTIONS"
            :key="item"
            @click="useSuggestion(item)"
          >
            {{ item }}
          </KChip>
        </div>

        <!-- 长聊天自动识别切换芯片 -->
        <div
          v-if="longChatAnalysis.detected"
          data-testid="long-chat-mode-chip"
          class="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-[12px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 py-2 text-[12.5px] shadow-[var(--shadow-card)]"
        >
          <div class="flex items-center gap-2 text-[var(--text-primary)]">
            <span
              class="h-2 w-2 shrink-0 rounded-full"
              :class="isLongChatIngestMode ? 'bg-[var(--accent)]' : 'bg-[var(--text-tertiary)]'"
            />
            <span v-if="isLongChatIngestMode">
              识别到长聊天记录<template v-if="longChatAnalysis.messageCount > 0">（约 {{ longChatAnalysis.messageCount }} 条）</template>· 将自动抽取入档
            </span>
            <span v-else class="text-[var(--text-secondary)]">
              已切回普通提问模式
            </span>
          </div>
          <button
            type="button"
            class="rounded-[7px] px-2 py-1 text-[12px] font-medium text-[var(--accent)] hover:bg-[var(--accent-soft)]"
            @click="longChatOverrideToAsk = !longChatOverrideToAsk"
          >
            {{ isLongChatIngestMode ? '改为普通提问' : '切回自动入档' }}
          </button>
        </div>

        <!-- 待发附件预览（多图缩略条 / 聊天导出文件 / 产品表） -->
        <div v-if="pendingAttachments.length" class="mb-2 flex flex-wrap items-center gap-2 px-1">
          <template v-for="att in pendingAttachments" :key="att.key">
            <div v-if="att.kind === 'image'" class="relative">
              <img
                :src="att.previewUrl"
                :alt="att.file.name"
                class="h-14 w-14 rounded-[10px] border border-line object-cover"
              />
              <button
                type="button"
                aria-label="移除图片"
                class="absolute -top-1.5 -right-1.5 grid h-5 w-5 place-items-center rounded-full bg-ink text-bg shadow"
                @click="removeAttachment(att.key)"
              >
                <KIcon name="x" :size="11" :stroke-width="2.4" />
              </button>
            </div>
            <div
              v-else
              class="inline-flex items-center gap-2 rounded-[10px] border border-line-2 bg-surface px-3 py-2 text-[13px] text-ink"
            >
              <KIcon :name="att.kind === 'spreadsheet' ? 'products' : 'chat'" :size="15" />
              <span class="max-w-[200px] truncate font-medium">{{ att.file.name }}</span>
              <span class="num text-[12px] text-ink-3">{{ formatFileSize(att.file.size) }}</span>
              <button
                type="button"
                aria-label="移除文件"
                class="text-ink-3 hover:text-seal"
                @click="removeAttachment(att.key)"
              >
                <KIcon name="x" :size="13" />
              </button>
            </div>
          </template>
          <span
            v-if="pendingAttachments.length > 1"
            class="num text-[12px] text-ink-3"
          >
            共 {{ pendingAttachments.length }} 张 · 发送后批量入档
          </span>
        </div>

        <!-- 录音中实时 GPU 波形浮条（上滑取消 / 点击完成） -->
        <div
          v-if="recording"
          data-testid="voice-recording-bar"
          class="mb-2 flex items-center justify-between gap-3 rounded-[16px] border px-4 py-2.5 shadow-[var(--shadow-card)] transition-colors"
          :class="
            recordCancelArmed
              ? 'border-[var(--semantic-urgent)]/40 bg-[var(--semantic-urgent-soft)] text-[var(--semantic-urgent)]'
              : 'border-[var(--border-hairline)] bg-[var(--bg-surface)] text-[var(--text-primary)]'
          "
        >
          <div class="flex items-center gap-2.5">
            <span
              class="h-2 w-2 rounded-full"
              :class="recordCancelArmed ? 'bg-[var(--semantic-urgent)]' : 'bg-[var(--semantic-urgent)] animate-pulse'"
            />
            <span class="num text-[13.5px] font-semibold">{{ recordClock }}</span>
            <div class="flex h-6 items-end gap-[3px]" aria-hidden="true">
              <span
                v-for="(bar, idx) in waveBars"
                :key="idx"
                class="akra-wave-bar h-full w-[3px] rounded-full"
                :class="[
                  recordCancelArmed ? 'bg-[var(--semantic-urgent)]' : 'bg-[var(--accent)]',
                  !usingLiveAnalyser ? 'akra-wave-bar-fallback' : '',
                ]"
                :style="
                  usingLiveAnalyser
                    ? { transform: `scaleY(${bar.toFixed(2)})` }
                    : { animationDelay: `${(idx * 65) % 450}ms` }
                "
              />
            </div>
          </div>

          <div v-if="recordingTapMode" class="flex items-center gap-1.5">
            <KButton variant="text" size="sm" @click="cancelVoiceCapture">取消</KButton>
            <KButton variant="primary" size="sm" @click="finishVoiceCapture">发送语音</KButton>
          </div>
          <span v-else class="text-[12px] font-medium">
            {{ recordCancelArmed ? '松手取消' : '松手发送 · 上滑取消' }}
          </span>
        </div>

        <!-- 4 合 1 输入胶囊框（+ 上传 / 文本框 / 按住说话麦克风 / 发送） -->
        <div
          class="flex items-end gap-1 rounded-[24px] bg-surface p-1.5 shadow-[0_0_0_1px_var(--color-line-2),var(--shadow-keeper)]"
        >
          <KIconButton
            label="上传截图、聊天记录或表格"
            data-testid="chat-attach-btn"
            @click="fileInput?.click()"
          >
            <KIcon name="plus" :size="20" :stroke-width="2" />
          </KIconButton>
          <input
            ref="fileInput"
            type="file"
            multiple
            :accept="`image/png,image/jpeg,image/webp,.xlsx,.csv,${CHAT_EXPORT_EXTENSIONS.join(',')}`"
            class="hidden"
            @change="pickFile"
          />

          <textarea
            v-model="input"
            rows="1"
            data-testid="assistant-input"
            aria-label="对话输入"
            placeholder="问点什么、粘贴聊天记录，或按住右侧说话…"
            class="max-h-[120px] min-h-[38px] flex-1 resize-none border-0 bg-transparent px-1.5 py-2 text-[15.5px] leading-[1.5] text-ink outline-none placeholder:text-ink-3"
            @keydown="onKeydown"
          />

          <!-- 按住说话（支持触摸长按上滑取消 + 桌面轻点录音） -->
          <button
            v-if="!sending"
            type="button"
            aria-label="按住说话"
            title="按住说话（上滑取消），桌面可轻点开关"
            data-testid="chat-voice-btn"
            :disabled="sendingAudio"
            class="akra-mic-btn relative grid h-[38px] w-[38px] shrink-0 touch-none select-none place-items-center rounded-full transition-colors"
            :class="
              recording
                ? recordCancelArmed
                  ? 'bg-[var(--semantic-urgent)] text-white'
                  : 'bg-[var(--accent)] text-white'
                : 'text-ink-2 hover:bg-line hover:text-ink'
            "
            @pointerdown="onMicPointerDown"
            @pointermove="onMicPointerMove"
            @pointerup="onMicPointerUp"
            @pointercancel="onMicPointerCancel"
          >
            <KSpinner v-if="sendingAudio" size="sm" />
            <KIcon v-else name="mic" :size="19" />
          </button>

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
          支持一句话、按住口述、粘贴微信聊天或传多张截图——清洗入档后可 1 秒撤销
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
