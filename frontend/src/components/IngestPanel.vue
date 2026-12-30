<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, resolveApiUrl } from '@/api/client'
import type { ChatExportOut, PersonListItem, RawInputOut, TodayIngestSummary } from '@/api/types'
import { v111Api } from '@/api/v111'
import AutoUpdateBanner from '@/components/AutoUpdateBanner.vue'
import IngestSummaryCard from '@/components/chat/IngestSummaryCard.vue'
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import { resolveAuthImageUrl } from '@/lib/authMedia'
import { isNativePlatform } from '@/lib/native'
import { useOfflineDraft } from '@/lib/offlineDraft'
import { classifySharedPayload, consumePendingSharePayload } from '@/lib/shareTarget'
import { validateUploadFiles } from '@/lib/uploadLimits'
import {
  FORMAT_LABELS,
  MAX_CHAT_EXPORT_CHARS,
  MAX_CHAT_EXPORT_MB,
  parseChatExportPreview,
  validateChatExportFile,
} from '@/lib/wechatChatPreview'
import {
  KBadge,
  KButton,
  KChip,
  KIcon,
  KSelect,
  KSpinner,
  KTabs,
  KTextarea,
  SectionHeader,
  useConfirm,
  useToast,
  type TabItem,
} from '@/ui'

const emit = defineEmits<{
  navigateConfirm: []
}>()

const route = useRoute()
const router = useRouter()
const toast = useToast()
const confirm = useConfirm()

type IngestTab = 'quick' | 'wechat'
const activeTab = ref<IngestTab>(route.query.tab === 'wechat' ? 'wechat' : 'quick')
const INGEST_TABS: TabItem[] = [
  { key: 'quick', label: '截图 / 语音 / 记一句', testId: 'ingest-tab-quick' },
  { key: 'wechat', label: '微信记录导入', testId: 'ingest-tab-wechat' },
]

// ── 微信聊天记录导入（v1.1.1：超长粘贴 ≤100,000 字 / 文件 ≤5MB） ──
const wechatText = ref('')
const wechatFile = ref<File | null>(null)
const wechatFileContent = ref('')
const wechatDragging = ref(false)
const wechatFileInput = ref<HTMLInputElement | null>(null)
const importingWechat = ref(false)
const selectedSelfNames = ref<Set<string>>(new Set())
const userTouchedSelfNames = ref(false)
const lastWechatResult = ref<ChatExportOut | null>(null)
const dismissedImportLogIds = ref<Set<number>>(new Set())

const wechatSourceText = computed(() => (wechatFile.value ? wechatFileContent.value : wechatText.value))

const wechatPreview = computed(() =>
  parseChatExportPreview(wechatSourceText.value, 'auto', wechatFile.value?.name),
)

const canSubmitWechat = computed(() => {
  if (importingWechat.value) return false
  if (wechatPreview.value.overCharLimit) return false
  if (wechatFile.value) return true
  return wechatText.value.trim().length > 0
})

const activeImportExtractionIds = computed(() =>
  (lastWechatResult.value?.extraction_ids ?? []).filter(
    (id) => !dismissedImportLogIds.value.has(id),
  ),
)

const importPersonCount = computed(() => {
  const speakers = lastWechatResult.value?.speakers ?? []
  return speakers.length > 1 ? speakers.length - 1 : undefined
})

function bannerCountFor(logId: number): number {
  const res = lastWechatResult.value
  if (!res || res.auto_written <= 0) return 0
  const allIds = res.extraction_ids ?? []
  const total = allIds.length
  if (total === 0) return 0
  const origIndex = allIds.indexOf(logId)
  if (origIndex < 0) return 0
  const base = Math.floor(res.auto_written / total)
  const remainder = res.auto_written % total
  return base + (origIndex < remainder ? 1 : 0)
}

watch(
  () => wechatPreview.value.speakers,
  (speakers) => {
    if (!speakers.length) {
      if (!userTouchedSelfNames.value) selectedSelfNames.value = new Set()
      return
    }
    if (!userTouchedSelfNames.value) {
      const guessed = speakers.filter((s) => s.guessedSelf).map((s) => s.name)
      selectedSelfNames.value = new Set(guessed)
    } else {
      const available = new Set(speakers.map((s) => s.name))
      const kept = [...selectedSelfNames.value].filter((name) => available.has(name))
      if (kept.length !== selectedSelfNames.value.size) {
        selectedSelfNames.value = new Set(kept)
      }
    }
  },
  { immediate: true },
)

function toggleSelfSpeaker(name: string) {
  userTouchedSelfNames.value = true
  const next = new Set(selectedSelfNames.value)
  if (next.has(name)) next.delete(name)
  else next.add(name)
  selectedSelfNames.value = next
}

function pickWechatFile() {
  wechatFileInput.value?.click()
}

async function handleWechatFileSelect(file: File) {
  const invalid = validateChatExportFile(file)
  if (invalid) {
    toast.warning(invalid)
    return
  }
  wechatFile.value = file
  userTouchedSelfNames.value = false
  try {
    wechatFileContent.value = await file.text()
  } catch {
    wechatFileContent.value = ''
  }
}

function onWechatFileInput(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void handleWechatFileSelect(file)
}

function onWechatDrop(event: DragEvent) {
  wechatDragging.value = false
  const file = event.dataTransfer?.files?.[0]
  if (file) void handleWechatFileSelect(file)
}

function clearWechatFile() {
  wechatFile.value = null
  wechatFileContent.value = ''
  userTouchedSelfNames.value = false
}

function onWechatBatchDismissed(logId: number) {
  dismissedImportLogIds.value = new Set(dismissedImportLogIds.value).add(logId)
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

async function submitWechatImport() {
  if (!canSubmitWechat.value) return
  importingWechat.value = true
  try {
    const selfNames = [...selectedSelfNames.value]
    const pickedFile = wechatFile.value
    const res = pickedFile
      ? await v111Api.importChatExportFile({
          file: pickedFile,
          person_id: selectedPersonId.value ?? undefined,
          self_names: selfNames,
          source_format: wechatPreview.value.detectedFormat,
        })
      : await v111Api.importChatExportText({
          content: wechatText.value,
          person_id: selectedPersonId.value ?? undefined,
          self_names: selfNames,
          source_format: 'auto',
        })

    lastWechatResult.value = res
    dismissedImportLogIds.value = new Set()

    // 本地前插刚导入的记录，避免 await load() 引起页面跳动
    const nowIso = new Date().toISOString()
    const createdRows: RawInputOut[] = (res.raw_input_ids ?? []).map((id, idx) => ({
      id,
      kind: 'text',
      status: res.status || 'done',
      person_id: selectedPersonId.value,
      original_filename: pickedFile
        ? res.chunk_count > 1
          ? `${pickedFile.name}（第 ${idx + 1}/${res.chunk_count} 段）`
          : pickedFile.name
        : res.chunk_count > 1
          ? `微信记录导入（第 ${idx + 1}/${res.chunk_count} 段）`
          : '微信记录导入',
      raw_text: `已导入 ${res.message_count} 条对话${res.speakers.length ? ` · ${res.speakers.join(' / ')}` : ''}`,
      error_msg: null,
      extraction_log_id: res.extraction_ids?.[idx] ?? res.extraction_ids?.[0] ?? null,
      auto_applied_count: idx === 0 ? res.auto_written : 0,
      created_at: nowIso,
      processed_at: res.status === 'done' ? nowIso : null,
    }))
    if (createdRows.length) {
      const existingIds = new Set(createdRows.map((r) => r.id))
      items.value = [...createdRows, ...items.value.filter((item) => !existingIds.has(item.id))].slice(0, 20)
    }

    wechatText.value = ''
    wechatFile.value = null
    wechatFileContent.value = ''
    selectedSelfNames.value = new Set()
    userTouchedSelfNames.value = false

    toast.success(
      res.auto_written > 0
        ? `已导入 ${res.message_count} 条对话，自动更新 ${res.auto_written} 条`
        : `已导入 ${res.message_count} 条对话（切分 ${res.chunk_count} 段）`,
    )
    if (res.status === 'pending' || res.status === 'processing') {
      startPolling()
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '微信记录导入失败')
  } finally {
    importingWechat.value = false
  }
}

const items = ref<RawInputOut[]>([])
const persons = ref<PersonListItem[]>([])
const selectedPersonId = ref<number | null>(null)
const todaySummary = ref<TodayIngestSummary | null>(null)
const busyActionId = ref<number | null>(null)
const text = ref('')
const uploading = ref(false)
const sendingText = ref(false)
const sendingAudio = ref(false)
const { isOnline } = useOfflineDraft('keeper:draft:ingest', text)
const statusNotice = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const audioInput = ref<HTMLInputElement | null>(null)

// ── 语音录制（≤180s / ≤10MB）─────────────────────────────
const MAX_AUDIO_SECONDS = 180
const MAX_AUDIO_BYTES = 10 * 1024 * 1024
const recording = ref(false)
const recordSeconds = ref(0)
let mediaRecorder: MediaRecorder | null = null
let mediaStream: MediaStream | null = null
let recordChunks: BlobPart[] = []
let recordTimer: number | null = null
let discardRecording = false

const personOptions = computed(() => [
  { label: '自动识别归属', value: 0 },
  ...persons.value.map((p) => ({ label: p.nickname, value: p.id })),
])

const recordClock = computed(() => {
  const m = Math.floor(recordSeconds.value / 60)
  const s = recordSeconds.value % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
})

function syncPersonFromRoute() {
  const raw = route.query.person_id
  const val = Number(Array.isArray(raw) ? raw[0] : raw)
  if (Number.isFinite(val) && val > 0) {
    selectedPersonId.value = val
  }
  if (route.query.tab === 'wechat') {
    activeTab.value = 'wechat'
  }
  // Web Share Target GET 降级直达预填（不覆盖已有未发草稿）
  const sharedParts = [route.query.title, route.query.text, route.query.url]
    .map((v) => (Array.isArray(v) ? v[0] : v))
    .filter((v): v is string => typeof v === 'string' && v.trim().length > 0)
  if (sharedParts.length) {
    const combined = sharedParts.join('\n')
    const preview = parseChatExportPreview(combined, 'auto')
    if (combined.length > 400 || preview.messageCount >= 2) {
      if (!wechatText.value.trim()) {
        wechatText.value = combined.slice(0, MAX_CHAT_EXPORT_CHARS)
        activeTab.value = 'wechat'
      }
    } else if (!text.value.trim()) {
      text.value = combined.slice(0, 2000)
    }
  }
}

async function handleIncomingShareTarget() {
  if (route.query.shared === 'error') {
    toast.warning('未能读取系统分享的内容，请重试或手动粘贴')
    void router.replace({ name: 'ingest', query: selectedPersonId.value ? { person_id: String(selectedPersonId.value) } : {} })
    return
  }
  const payload = await consumePendingSharePayload()
  if (!payload) return

  const classified = classifySharedPayload(payload)
  if (classified.images.length) {
    activeTab.value = 'quick'
    enqueue(classified.images)
    toast.success(`已接收系统分享的 ${classified.images.length} 张图片`)
  }
  if (classified.audios.length) {
    activeTab.value = 'quick'
    void uploadAudioFile(classified.audios[0]!)
  }
  if (classified.chatExportFile) {
    activeTab.value = 'wechat'
    await handleWechatFileSelect(classified.chatExportFile)
    toast.success(`已载入分享文件「${classified.chatExportFile.name}」，确认「我」后即可导入`)
  } else if (classified.wechatText) {
    activeTab.value = 'wechat'
    wechatText.value = classified.wechatText.slice(0, MAX_CHAT_EXPORT_CHARS)
    toast.success('已接收系统分享的长聊天记录，确认「我」后即可导入')
  } else if (classified.quickText && !text.value.trim()) {
    text.value = classified.quickText
    toast.info('已填入系统分享的文字')
  }

  if (route.query.shared) {
    const nextQuery: Record<string, string> = {}
    if (selectedPersonId.value) nextQuery.person_id = String(selectedPersonId.value)
    if (activeTab.value === 'wechat') nextQuery.tab = 'wechat'
    void router.replace({ name: 'ingest', query: nextQuery })
  }
}

async function loadPersons() {
  try {
    const payload = await api.raw<{ data: PersonListItem[] }>('/persons?size=100')
    persons.value = payload.data
  } catch {
    // 加载失败不影响正常自动识别投喂
  }
}

function cleanupRecorder() {
  if (recordTimer !== null) {
    window.clearInterval(recordTimer)
    recordTimer = null
  }
  if (mediaStream) {
    mediaStream.getTracks().forEach((track) => track.stop())
    mediaStream = null
  }
  mediaRecorder = null
  recording.value = false
}

async function uploadAudioFile(file: File, durationS?: number) {
  if (file.size > MAX_AUDIO_BYTES) {
    toast.warning('音频不能超过 10MB')
    return
  }
  sendingAudio.value = true
  try {
    const body = new FormData()
    body.append('file', file)
    if (selectedPersonId.value) {
      body.append('person_id', String(selectedPersonId.value))
    }
    if (durationS && durationS > 0) {
      body.append('duration_s', String(Math.min(MAX_AUDIO_SECONDS, Math.round(durationS))))
    }
    const res = await api.post<{
      items: { raw_input_id: number | null; duplicate?: boolean }[]
      queued: number
    }>('/ingest/audio', body, { timeoutMs: 120_000 })
    if (res.items?.[0]?.duplicate) {
      toast.info('这段语音已经投喂过，自动跳过')
    } else {
      toast.success('语音已提交，正在转写并提取…')
    }
    await load()
    startPolling()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '语音上传失败')
  } finally {
    sendingAudio.value = false
  }
}

async function startRecording() {
  if (recording.value || sendingAudio.value) return
  if (
    typeof navigator === 'undefined' ||
    !navigator.mediaDevices?.getUserMedia ||
    typeof MediaRecorder === 'undefined'
  ) {
    toast.warning('当前浏览器不支持直接录音，请点右侧选择音频文件')
    return
  }
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true })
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
      cleanupRecorder()
      if (discardRecording || !chunks.length) return
      const ext = type.includes('ogg') ? 'ogg' : type.includes('mp4') ? 'm4a' : 'webm'
      const blob = new Blob(chunks, { type })
      const file = new File([blob], `voice-${Date.now()}.${ext}`, { type })
      void uploadAudioFile(file, Math.max(1, elapsed))
    }

    mediaRecorder.start(250)
    recording.value = true
    recordTimer = window.setInterval(() => {
      recordSeconds.value += 1
      if (recordSeconds.value >= MAX_AUDIO_SECONDS) {
        stopRecording()
      }
    }, 1000)
  } catch {
    cleanupRecorder()
    toast.error('未获取到麦克风权限，可改用上传音频文件')
  }
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop()
  }
}

function cancelRecording() {
  discardRecording = true
  if (mediaRecorder && mediaRecorder.state !== 'inactive') {
    mediaRecorder.stop()
  } else {
    cleanupRecorder()
  }
}

function pickAudio() {
  audioInput.value?.click()
}

function onAudioInput(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file) void uploadAudioFile(file)
}

interface QueueItem {
  key: string
  file: File
  preview: string
  status: 'queued' | 'uploading' | 'done' | 'duplicate' | 'failed'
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
      url: resolveApiUrl(`/raw-inputs/${item.id}/file`),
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

async function uploadBatch(batch: QueueItem[]) {
  for (const item of batch) {
    item.status = 'uploading'
    item.error = ''
  }
  try {
    const body = new FormData()
    for (const item of batch) {
      body.append('files', item.file)
    }
    if (selectedPersonId.value) {
      body.append('person_id', String(selectedPersonId.value))
    }
    const result = await api.post<{
      items: { raw_input_id: number | null; duplicate?: boolean; error?: string | null }[]
      queued: number
    }>('/ingest/image', body, { timeoutMs: 120_000 })
    batch.forEach((item, idx) => {
      const res = result.items?.[idx]
      if (res?.error) {
        item.status = 'failed'
        item.error = res.error
        return
      }
      item.rawInputId = res?.raw_input_id ?? null
      if (res?.duplicate) {
        item.status = 'duplicate'
        toast.info(`「${item.file.name}」已经传过，自动跳过`)
      } else {
        item.status = 'done'
      }
    })
  } catch (err) {
    const msg = err instanceof Error ? err.message : '上传失败'
    for (const item of batch) {
      item.status = 'failed'
      item.error = msg
    }
  }
}

async function runQueue() {
  if (uploading.value) return
  uploading.value = true
  try {
    while (true) {
      const batch = queue.value.filter((item) => item.status === 'queued').slice(0, 10)
      if (!batch.length) break
      await uploadBatch(batch)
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
    await api.post('/ingest/text', {
      text: text.value.trim(),
      person_id: selectedPersonId.value || undefined,
    })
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
  if (item.kind === 'audio') return `语音 ${formatTime(item.created_at)}`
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

const resolvedThumbMap = ref<Record<number, string>>({})

watch(
  items,
  (list) => {
    if (!isNativePlatform()) return
    for (const item of list) {
      if (item.kind !== 'screenshot') continue
      if (resolvedThumbMap.value[item.id]) continue
      const apiPath = `/raw-inputs/${item.id}/file`
      void resolveAuthImageUrl(apiPath).then((url) => {
        if (url) {
          resolvedThumbMap.value = { ...resolvedThumbMap.value, [item.id]: url }
        }
      })
    }
  },
  { immediate: true },
)

function thumbUrl(item: RawInputOut) {
  if (item.kind !== 'screenshot') return ''
  if (isNativePlatform()) return resolvedThumbMap.value[item.id] ?? ''
  return resolveApiUrl(`/raw-inputs/${item.id}/file`)
}

function canDismiss(item: RawInputOut) {
  if (item.status === 'ignored') return false
  if (item.status === 'failed') return true
  return item.status === 'done' && item.person_id === null
}

async function dismiss(item: RawInputOut) {
  const ok = await confirm({
    title: '忽略材料',
    content: '忽略这条材料？系统不会再从它抽取信息。',
    confirmText: '确认',
    danger: true,
  })
  if (!ok) return
  try {
    await api.post(`/raw-inputs/${item.id}/dismiss`)
    toast.success('已忽略')
    items.value = items.value.map((row) =>
      row.id === item.id ? { ...row, status: 'ignored' } : row,
    )
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没忽略掉')
  }
}

watch(
  () => route.query.person_id,
  () => syncPersonFromRoute(),
)

onMounted(async () => {
  syncPersonFromRoute()
  void handleIncomingShareTarget()
  void loadPersons()
  try {
    await load()
  } catch (err) {
    statusNotice.value = err instanceof Error ? err.message : '列表没取到'
    return
  }
  if (items.value.some(isBusy)) startPolling()
})

onUnmounted(() => {
  stopPolling()
  cancelRecording()
})
</script>

<template>
  <div>
    <!-- 可选归属联系人 -->
    <div v-if="persons.length" class="mb-3 flex items-center gap-2.5">
      <span class="shrink-0 text-[12.5px] text-ink-3">这是谁</span>
      <div class="w-48">
        <KSelect
          :model-value="selectedPersonId ?? 0"
          :options="personOptions"
          data-testid="ingest-person-select"
          @update:model-value="(v) => { const n = Number(v); selectedPersonId = n > 0 ? n : null }"
        />
      </div>
      <span v-if="selectedPersonId" class="text-[12px] text-ink-3">本次投喂直接归到此人</span>
    </div>

    <!-- 模式切换：快速投喂 vs 微信记录导入 -->
    <div class="mb-4">
      <KTabs
        :model-value="activeTab"
        :items="INGEST_TABS"
        @update:model-value="(v) => { activeTab = v as IngestTab }"
      />
    </div>

    <div v-if="activeTab === 'quick'">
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
            <template v-else-if="item.status === 'duplicate'">重复图片，已跳过</template>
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
        <span
          v-else-if="item.rawInputId"
          class="shrink-0 text-[12px] text-ink-3"
        >
          已提交抽取
        </span>
      </div>
      <div
        v-if="queue.some((item) => item.status === 'done' || item.status === 'duplicate')"
        class="flex items-center justify-between py-2 text-[12px] text-ink-3"
      >
        <span class="num">
          已处理
          {{ queue.filter((item) => item.status === 'done' || item.status === 'duplicate').length }}
          / {{ queue.length }}
        </span>
        <button type="button" class="hover:text-ink" @click="clearFinished">
          清掉已完成的
        </button>
      </div>
    </div>

    <!-- 分隔线：或者语音 / 记一句 -->
    <div class="my-[18px] flex items-center gap-3 text-[12px] text-ink-3">
      <span class="h-px flex-1 bg-line" />
      <span>语音或记一句</span>
      <span class="h-px flex-1 bg-line" />
    </div>

    <!-- 语音投喂行（单手录音 ≤180s 或选音频文件） -->
    <div
      class="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-[12px] border border-line bg-bg-2/60 px-3.5 py-2.5"
      data-testid="ingest-audio-bar"
    >
      <div class="flex items-center gap-2.5">
        <KIcon name="mic" :size="18" :class="recording ? 'text-seal' : 'text-ink-2'" />
        <template v-if="recording">
          <span class="num text-[13.5px] font-semibold text-seal">
            录音中 {{ recordClock }} / 03:00
          </span>
        </template>
        <template v-else>
          <span class="text-[13px] text-ink-2">口述一段聊天要点（≤3 分钟，自动转写抽取）</span>
        </template>
      </div>
      <div class="flex items-center gap-2">
        <template v-if="recording">
          <KButton variant="text" size="sm" @click="cancelRecording">取消</KButton>
          <KButton variant="seal" size="sm" data-testid="audio-stop-btn" @click="stopRecording">
            完成并提交
          </KButton>
        </template>
        <template v-else>
          <KButton
            variant="line"
            size="sm"
            :loading="sendingAudio"
            :disabled="sendingAudio"
            data-testid="audio-record-btn"
            @click="startRecording"
          >
            <KIcon name="mic" :size="14" />
            <span>开始录音</span>
          </KButton>
          <KButton
            variant="text"
            size="sm"
            :disabled="sendingAudio"
            data-testid="audio-pick-btn"
            @click="pickAudio"
          >
            选音频
          </KButton>
        </template>
      </div>
      <input
        ref="audioInput"
        type="file"
        accept="audio/*,.mp3,.wav,.m4a,.webm,.ogg,.flac"
        class="hidden"
        :disabled="sendingAudio"
        @change="onAudioInput"
      />
    </div>

    <div class="space-y-3">
      <div
        v-if="!isOnline"
        role="status"
        class="rounded-[9px] bg-ochre-soft px-3 py-2 text-[12.5px] text-ochre"
      >
        当前处于离线状态，已为你自动暂存文字草稿，恢复网络后即可提交。
      </div>
      <KTextarea
        v-model="text"
        :rows="3"
        maxlength="2000"
        placeholder="比如：陈姐家猫生病了 / 今天王姐说女儿模考进了前二十"
      />
      <div class="flex items-center justify-between gap-3">
        <span class="text-[12px] text-ink-3">
          经证据校验与去重后直接写入档案，支持 1 秒撤销或行内编辑。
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
    </div>

    <!-- 微信记录导入 Tab（超长粘贴 ≤100,000 字 / 拖入导出文件 ≤5MB） -->
    <div v-else class="space-y-4" data-testid="wechat-import-panel">
      <!-- 拖放或点选导出文件 -->
      <div
        v-if="wechatFile"
        class="flex items-center justify-between gap-3 border-t border-b border-line py-3"
        data-testid="wechat-selected-file"
      >
        <div class="min-w-0">
          <div class="flex items-center gap-2">
            <span class="truncate text-[14.5px] font-medium text-ink">{{ wechatFile.name }}</span>
            <KBadge tone="mute">{{ FORMAT_LABELS[wechatPreview.detectedFormat] }}</KBadge>
          </div>
          <div class="num mt-0.5 text-[12px] text-ink-3">
            {{ formatFileSize(wechatFile.size) }}
          </div>
        </div>
        <KButton variant="text" size="sm" @click="clearWechatFile">换一份</KButton>
      </div>
      <button
        v-else
        type="button"
        data-testid="wechat-file-dropzone"
        class="flex w-full flex-col items-center gap-1.5 rounded-[12px] border-[1.5px] border-dashed px-4 py-5 text-center transition-colors"
        :class="
          wechatDragging
            ? 'border-ink bg-line'
            : 'border-line-2 hover:border-ink hover:bg-line/40'
        "
        :disabled="importingWechat"
        @click="pickWechatFile"
        @dragover.prevent="wechatDragging = true"
        @dragleave.prevent="wechatDragging = false"
        @drop.prevent="onWechatDrop"
      >
        <KIcon name="download" :size="22" :stroke-width="1.5" class="rotate-180 text-ink-2" />
        <span class="text-[14.5px] font-medium text-ink">
          拖入或选择聊天导出文件（.txt / .json / .csv / .html）
        </span>
        <span class="text-[12px] text-ink-3">
          单个文件 ≤{{ MAX_CHAT_EXPORT_MB }}MB，或直接在下方粘贴微信多选复制的长记录
        </span>
      </button>
      <input
        ref="wechatFileInput"
        type="file"
        accept=".txt,.json,.csv,.html,text/plain,application/json,text/csv,text/html"
        class="hidden"
        :disabled="importingWechat"
        data-testid="wechat-file-input"
        @change="onWechatFileInput"
      />

      <!-- 超长文本粘贴区（未选文件时显示） -->
      <div v-if="!wechatFile" class="space-y-1.5">
        <KTextarea
          v-model="wechatText"
          :rows="7"
          :maxlength="MAX_CHAT_EXPORT_CHARS + 500"
          data-testid="wechat-paste-textarea"
          placeholder="在微信聊天窗长按多选 → 复制 → 粘贴到这里（支持最多 100,000 字）&#10;例如：&#10;陈姐 2026-12-20 14:30:05&#10;周末想约喝白茶，我最近胃不好不喝咖啡"
        />
        <div class="flex items-center justify-between text-[12px]">
          <span class="text-ink-3">自动按时间与上下文分段，保留原话依据</span>
          <span
            class="num"
            :class="wechatPreview.overCharLimit ? 'font-medium text-seal' : 'text-ink-3'"
            data-testid="wechat-char-counter"
          >
            {{ wechatPreview.charCount.toLocaleString('zh-CN') }} /
            {{ MAX_CHAT_EXPORT_CHARS.toLocaleString('zh-CN') }} 字
          </span>
        </div>
      </div>

      <!-- 客户端即时解析预览 + 标记「我」 -->
      <div
        v-if="wechatSourceText.trim()"
        class="space-y-3 border-t border-b border-line py-3.5"
        data-testid="wechat-preview-box"
      >
        <div class="flex flex-wrap items-center justify-between gap-2 text-[13px]">
          <div class="flex items-center gap-2">
            <KBadge tone="mute">{{ FORMAT_LABELS[wechatPreview.detectedFormat] }}</KBadge>
            <span class="num text-ink" data-testid="wechat-preview-count">
              <template v-if="wechatPreview.messageCount > 0">
                识别到 <b>{{ wechatPreview.messageCount }}</b> 条对话
              </template>
              <template v-else>
                将按整段聊天记录提交抽取
              </template>
            </span>
          </div>
          <span v-if="wechatPreview.speakers.length" class="num text-[12px] text-ink-3">
            共 {{ wechatPreview.speakers.length }} 位发言人
          </span>
        </div>

        <div v-if="wechatPreview.speakers.length" class="space-y-2">
          <div class="text-[12.5px] text-ink-2">
            点选哪位是「我」（用于区分自己与对方发言）：
          </div>
          <div class="flex flex-wrap gap-2" data-testid="wechat-speaker-chips">
            <KChip
              v-for="sp in wechatPreview.speakers"
              :key="sp.name"
              :active="selectedSelfNames.has(sp.name)"
              :data-testid="`speaker-chip-${sp.name}`"
              @click="toggleSelfSpeaker(sp.name)"
            >
              <span v-if="selectedSelfNames.has(sp.name)" class="text-[11px] opacity-80">我 ·</span>
              <span>{{ sp.name }}</span>
              <span class="num text-[11.5px] opacity-70">{{ sp.count }}</span>
            </KChip>
          </div>
        </div>

        <p v-if="wechatPreview.overCharLimit" class="text-[12.5px] text-seal">
          当前已超过 100,000 字上限，请拆分为多段或多个文件分批导入。
        </p>
      </div>

      <!-- 提交动作栏 -->
      <div class="flex items-center justify-between gap-3">
        <span class="text-[12px] text-ink-3">
          全量自动清洗直写档案（禁忌 / 生日 / 金额印章红高亮），随时可 1 秒撤销。
        </span>
        <KButton
          variant="primary"
          size="sm"
          :loading="importingWechat"
          :disabled="!canSubmitWechat"
          data-testid="chat-export-submit"
          @click="submitWechatImport"
        >
          {{ importingWechat ? '正在导入…' : '导入并抽取' }}
        </KButton>
      </div>

      <!-- 导入完成结果 + 弹性摘要卡 / 撤销条 -->
      <div
        v-if="lastWechatResult"
        class="space-y-2.5 border-t border-line pt-4"
        data-testid="wechat-import-result"
      >
        <div class="flex flex-wrap items-center justify-between gap-2 text-[13px] text-ink-2">
          <span class="num">
            本次已处理 <b>{{ lastWechatResult.message_count }}</b> 条对话 · 切分
            <b>{{ lastWechatResult.chunk_count }}</b> 段
          </span>
        </div>

        <IngestSummaryCard
          v-if="lastWechatResult.written_items?.length"
          :log-id="activeImportExtractionIds[0] ?? null"
          :items="lastWechatResult.written_items"
          :person-count="importPersonCount"
          @revoked="(id) => { if (id) onWechatBatchDismissed(id) }"
        />
        <AutoUpdateBanner
          v-else
          v-for="logId in activeImportExtractionIds"
          :key="logId"
          :log-id="logId"
          :count="bannerCountFor(logId)"
          :person-count="importPersonCount"
          @revoked="onWechatBatchDismissed"
          @dismissed="onWechatBatchDismissed"
        />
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
        今日共处理 {{ todaySummary.scanned }} 段：过滤日常碎话 {{ todaySummary.denoised }} 段，自动清洗入档 {{ todaySummary.pending_created }} 条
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
            <KIcon :name="item.kind === 'audio' ? 'mic' : 'chat'" :size="18" />
          </span>

          <div class="min-w-0 flex-1">
            <div class="truncate text-ink">{{ displayName(item) }}</div>
            <div v-if="item.raw_text" class="mt-0.5 line-clamp-2 text-[12.5px] leading-snug text-ink-2">
              {{ item.raw_text }}
            </div>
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
                v-if="item.person_id"
                :to="{ name: 'person', params: { id: item.person_id } }"
                class="font-medium text-[var(--accent)] hover:underline"
                data-testid="result-link"
                @click="emit('navigateConfirm')"
              >
                看档案
              </RouterLink>
              <span v-else class="text-ink-3" data-testid="result-link">已入档</span>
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
