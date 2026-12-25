/**
 * 客户端微信聊天记录即时预览解析器（纯函数、无网络调用）。
 *
 * 目标：在用户粘贴长聊天记录或拖入 .txt/.json/.csv/.html 文件时，
 * 毫秒级给出「格式 / 识别条数 / 发言人列表」，方便用户点选谁是「我」（self_names）。
 * 最终分段抽取仍由后端 `POST /api/ingest/chat-export` 权威解析。
 */
import type { ChatExportSourceFormat } from '@/api/types'

export const MAX_CHAT_EXPORT_CHARS = 100_000
export const MAX_CHAT_EXPORT_MB = 5
export const MAX_CHAT_EXPORT_BYTES = MAX_CHAT_EXPORT_MB * 1024 * 1024
export const CHAT_EXPORT_EXTENSIONS = ['.txt', '.json', '.csv', '.html'] as const

const DEFAULT_SELF_NAMES = new Set(['我', 'me', 'Me', 'ME', '本人', '自己'])

export interface ChatSpeakerStat {
  name: string
  count: number
  guessedSelf: boolean
}

export interface ChatPreviewMessage {
  speaker: string
  time?: string
  content: string
}

export interface ChatExportPreview {
  detectedFormat: Exclude<ChatExportSourceFormat, 'auto'>
  messageCount: number
  charCount: number
  speakers: ChatSpeakerStat[]
  sampleMessages: ChatPreviewMessage[]
  overCharLimit: boolean
}

export function validateChatExportFile(file: { name: string; size: number }): string | null {
  const lower = file.name.toLowerCase()
  const okExt = CHAT_EXPORT_EXTENSIONS.some((ext) => lower.endsWith(ext))
  if (!okExt) {
    return '目前支持 .txt / .json / .csv / .html 聊天导出文件'
  }
  if (file.size === 0) {
    return `「${file.name}」是空文件`
  }
  if (file.size > MAX_CHAT_EXPORT_BYTES) {
    const mb = (file.size / 1024 / 1024).toFixed(1)
    return `「${file.name}」有 ${mb}MB，单个文件不能超过 ${MAX_CHAT_EXPORT_MB}MB`
  }
  return null
}

export function detectChatExportFormat(
  filename?: string | null,
  content?: string,
): Exclude<ChatExportSourceFormat, 'auto'> {
  const lower = (filename ?? '').toLowerCase()
  if (lower.endsWith('.json')) return 'json'
  if (lower.endsWith('.csv')) return 'csv'
  if (lower.endsWith('.html') || lower.endsWith('.htm')) return 'html'
  if (lower.endsWith('.txt')) {
    return looksLikeWeChatText(content ?? '') ? 'wechat_text' : 'txt'
  }

  const trimmed = (content ?? '').trimStart()
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    try {
      JSON.parse(trimmed)
      return 'json'
    } catch {
      // 不是合法 JSON，继续按文本判断
    }
  }
  if (/^<!doctype\s+html|^<html\b|<div\b|<p\b|<table\b/i.test(trimmed)) {
    return 'html'
  }
  if (looksLikeCsv(trimmed)) return 'csv'
  if (looksLikeWeChatText(trimmed)) return 'wechat_text'
  return 'txt'
}

// 微信多选复制常见头行：
// 1) "陈姐 2026-12-20 14:30:05" / "陈姐 2026/12/20 14:30" / "陈姐 14:30"
const WECHAT_HEADER_RE =
  /^([^\n\r:：]{1,40}?)\s+((?:\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?\s+)?\d{1,2}:\d{2}(?::\d{2})?)\s*$/

// 2) "[2026-12-20 14:30:05] 陈姐: 内容" 或 "2026-12-20 14:30:05 陈姐: 内容"
const TIMESTAMP_PREFIX_RE =
  /^\[?(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?|\d{1,2}:\d{2}(?::\d{2})?)\]?\s+([^:：\n\r]{1,40}?)\s*[:：]\s*(.*)$/

// 3) "陈姐：内容" / "陈姐: 内容"（避免把 http:// 或时间 14:30 误判成发言人）
const COLON_LINE_RE = /^([^\s:：][^:：\n\r]{0,28}?)\s*[:：]\s+(.+)$/

// 日期分隔线："————— 2026-12-20 —————" 或 "2026年12月20日"
const DATE_DIVIDER_RE =
  /^(?:[-—=]{2,}\s*\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?\s*[-—=]{2,}|\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?)$/

function isValidSpeaker(raw: string): boolean {
  const s = raw.trim()
  if (!s || s.length > 36) return false
  if (/^(https?|ftp|mailto)$/i.test(s)) return false
  if (/^\d{1,4}(?:[-/.]\d{1,2}){0,2}$/.test(s)) return false
  if (/^[-—=*#]+$/.test(s)) return false
  return true
}

function looksLikeWeChatText(content: string): boolean {
  const lines = content.split(/\r?\n/, 60)
  let hits = 0
  for (const line of lines) {
    const t = line.trim()
    if (!t) continue
    if (WECHAT_HEADER_RE.test(t) || TIMESTAMP_PREFIX_RE.test(t)) {
      hits += 1
      if (hits >= 1) return true
    }
  }
  return false
}

function looksLikeCsv(content: string): boolean {
  const firstLine = content.split(/\r?\n/, 1)[0]?.trim() ?? ''
  if (!firstLine.includes(',')) return false
  const cols = firstLine
    .split(',')
    .map((c) => c.trim().replace(/^"|"$/g, '').toLowerCase())
  const hasSpeaker = cols.some((c) =>
    ['speaker', 'sender', 'nickname', 'talker', 'from', 'name', '发件人', '昵称', '发送人'].includes(c),
  )
  const hasContent = cols.some((c) =>
    ['content', 'text', 'message', 'msg', 'body', '内容', '消息'].includes(c),
  )
  return hasSpeaker && hasContent
}

function parseWeChatOrTxt(content: string): ChatPreviewMessage[] {
  const lines = content.split(/\r?\n/)
  const messages: ChatPreviewMessage[] = []
  let current: ChatPreviewMessage | null = null

  const flush = () => {
    if (!current) return
    const text = current.content.trim()
    if (text) {
      messages.push({ ...current, content: text })
    }
    current = null
  }

  for (const rawLine of lines) {
    const line = rawLine.trim()
    if (!line) continue
    if (DATE_DIVIDER_RE.test(line)) {
      flush()
      continue
    }

    const headerMatch = line.match(WECHAT_HEADER_RE)
    if (headerMatch && isValidSpeaker(headerMatch[1]!)) {
      flush()
      current = {
        speaker: headerMatch[1]!.trim(),
        time: headerMatch[2]!.trim(),
        content: '',
      }
      continue
    }

    const tsMatch = line.match(TIMESTAMP_PREFIX_RE)
    if (tsMatch && isValidSpeaker(tsMatch[2]!)) {
      flush()
      current = {
        speaker: tsMatch[2]!.trim(),
        time: tsMatch[1]!.trim(),
        content: tsMatch[3]?.trim() ?? '',
      }
      continue
    }

    if (current) {
      current.content = current.content ? `${current.content}\n${line}` : line
      continue
    }

    const colonMatch = line.match(COLON_LINE_RE)
    if (colonMatch && isValidSpeaker(colonMatch[1]!)) {
      messages.push({
        speaker: colonMatch[1]!.trim(),
        content: colonMatch[2]!.trim(),
      })
    }
  }
  flush()

  // 如果存在带时间头的消息，已经解析完成；若完全没解析出带发言人的消息，再尝试全量冒号格式
  if (messages.length > 0) return messages

  const fallback: ChatPreviewMessage[] = []
  for (const rawLine of lines) {
    const line = rawLine.trim()
    if (!line) continue
    const colonMatch = line.match(COLON_LINE_RE)
    if (colonMatch && isValidSpeaker(colonMatch[1]!)) {
      fallback.push({ speaker: colonMatch[1]!.trim(), content: colonMatch[2]!.trim() })
    }
  }
  return fallback
}

function parseJsonExport(content: string): ChatPreviewMessage[] {
  try {
    const parsed = JSON.parse(content) as unknown
    const rows: unknown[] = Array.isArray(parsed)
      ? parsed
      : parsed && typeof parsed === 'object'
        ? ((parsed as Record<string, unknown>).messages as unknown[]) ??
          ((parsed as Record<string, unknown>).data as unknown[]) ??
          ((parsed as Record<string, unknown>).records as unknown[]) ??
          []
        : []
    if (!Array.isArray(rows)) return []

    const out: ChatPreviewMessage[] = []
    for (const item of rows) {
      if (!item || typeof item !== 'object') continue
      const rec = item as Record<string, unknown>
      const speakerRaw =
        rec.speaker ??
        rec.sender ??
        rec.nickname ??
        rec.talker ??
        rec.from ??
        rec.name ??
        rec.senderName ??
        (rec.isSend === 1 || rec.is_self === true ? '我' : '')
      const textRaw = rec.content ?? rec.text ?? rec.message ?? rec.msg ?? rec.body ?? ''
      const timeRaw = rec.time ?? rec.timestamp ?? rec.created_at ?? rec.create_time ?? rec.said_at
      const speaker = String(speakerRaw ?? '').trim()
      const text = String(textRaw ?? '').trim()
      if (!text) continue
      out.push({
        speaker: speaker || '未知发言人',
        time: timeRaw !== undefined && timeRaw !== null ? String(timeRaw) : undefined,
        content: text,
      })
    }
    return out
  } catch {
    return []
  }
}

function splitCsvLine(line: string): string[] {
  const result: string[] = []
  let current = ''
  let inQuotes = false
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]!
    if (ch === '"') {
      if (inQuotes && line[i + 1] === '"') {
        current += '"'
        i += 1
      } else {
        inQuotes = !inQuotes
      }
    } else if (ch === ',' && !inQuotes) {
      result.push(current.trim())
      current = ''
    } else {
      current += ch
    }
  }
  result.push(current.trim())
  return result
}

function parseCsvExport(content: string): ChatPreviewMessage[] {
  const lines = content.split(/\r?\n/).filter((l) => l.trim().length > 0)
  if (lines.length < 2) return []
  const headers = splitCsvLine(lines[0]!).map((h) => h.replace(/^\uFEFF/, '').toLowerCase())

  const findCol = (candidates: string[]) => headers.findIndex((h) => candidates.includes(h))
  const speakerIdx = findCol([
    'speaker',
    'sender',
    'nickname',
    'talker',
    'from',
    'name',
    '发件人',
    '昵称',
    '发送人',
  ])
  const contentIdx = findCol(['content', 'text', 'message', 'msg', 'body', '内容', '消息'])
  const timeIdx = findCol(['time', 'timestamp', 'date', 'created_at', 'said_at', '时间', '日期'])

  if (contentIdx < 0) return []
  const out: ChatPreviewMessage[] = []
  for (let i = 1; i < lines.length; i += 1) {
    const cols = splitCsvLine(lines[i]!)
    const text = (cols[contentIdx] ?? '').trim()
    if (!text) continue
    const speaker = speakerIdx >= 0 ? (cols[speakerIdx] ?? '').trim() : ''
    const time = timeIdx >= 0 ? (cols[timeIdx] ?? '').trim() : undefined
    out.push({ speaker: speaker || '未知发言人', time: time || undefined, content: text })
  }
  return out
}

function stripHtmlToLines(html: string): string {
  return html
    .replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<style[\s\S]*?<\/style>/gi, '')
    .replace(/<(?:br|\/p|\/div|\/li|\/tr|\/h[1-6])\s*\/?>/gi, '\n')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
}

export function parseChatExportPreview(
  content: string,
  formatHint: ChatExportSourceFormat = 'auto',
  filename?: string | null,
): ChatExportPreview {
  const charCount = content.length
  const overCharLimit = charCount > MAX_CHAT_EXPORT_CHARS
  const detectedFormat =
    formatHint === 'auto' ? detectChatExportFormat(filename, content) : formatHint

  if (!content.trim()) {
    return {
      detectedFormat,
      messageCount: 0,
      charCount,
      speakers: [],
      sampleMessages: [],
      overCharLimit,
    }
  }

  let messages: ChatPreviewMessage[] = []
  if (detectedFormat === 'json') {
    messages = parseJsonExport(content)
  } else if (detectedFormat === 'csv') {
    messages = parseCsvExport(content)
  } else if (detectedFormat === 'html') {
    messages = parseWeChatOrTxt(stripHtmlToLines(content))
  } else {
    messages = parseWeChatOrTxt(content)
  }

  const speakerCounts = new Map<string, number>()
  for (const msg of messages) {
    if (!msg.speaker || msg.speaker === '未知发言人') continue
    speakerCounts.set(msg.speaker, (speakerCounts.get(msg.speaker) ?? 0) + 1)
  }

  const speakers: ChatSpeakerStat[] = [...speakerCounts.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 20)
    .map(([name, count]) => ({
      name,
      count,
      guessedSelf: DEFAULT_SELF_NAMES.has(name),
    }))

  return {
    detectedFormat,
    messageCount: messages.length,
    charCount,
    speakers,
    sampleMessages: messages.slice(0, 3),
    overCharLimit,
  }
}

export const FORMAT_LABELS: Record<Exclude<ChatExportSourceFormat, 'auto'>, string> = {
  wechat_text: '微信复制记录',
  txt: 'TXT 文本',
  json: 'JSON 导出',
  csv: 'CSV 表格',
  html: 'HTML 网页导出',
}
