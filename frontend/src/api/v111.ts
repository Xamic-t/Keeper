/**
 * Keeper v1.1.1 前端接口封装：
 *  · POST /api/ingest/chat-export（JSON 粘贴 / Multipart 文件上传）
 *  · GET  /api/persons/{person_id}/export?format=md|json（个人档案下载）
 *  · GET  /api/settings/export-data?format=json|md&redact=false|true（个人全量数据导出下载）
 */
import {
  api,
  ApiError,
  type ApiErrorShape,
  getAuthHeaders,
  handleUnauthorized,
  resolveApiUrl,
} from '@/api/client'
import type {
  ChatExportFileIn,
  ChatExportJsonIn,
  ChatExportOut,
  DownloadResult,
  ExportFormat,
} from '@/api/types'
import { demoEnabled } from '@/demo/flag'

const EXPORT_TIMEOUT_MS = 120_000
const CHAT_IMPORT_TIMEOUT_MS = 180_000

/** 从 Content-Disposition 响应头解析下载文件名，兼容 RFC 5987 filename*=UTF-8'' 与普通 filename。 */
export function parseContentDispositionFilename(
  header: string | null,
  fallback: string,
): string {
  if (!header) return fallback
  const utf8Match = header.match(/filename\*\s*=\s*(?:UTF-8|utf-8)''([^;\r\n]+)/)
  if (utf8Match?.[1]) {
    try {
      const decoded = decodeURIComponent(utf8Match[1].trim().replace(/^["']|["']$/g, ''))
      if (decoded) return decoded
    } catch {
      // 无法解码则回落到普通 filename
    }
  }
  const plainMatch = header.match(/filename\s*=\s*"?([^";\r\n]+)"?/)
  if (plainMatch?.[1]?.trim()) {
    return plainMatch[1].trim()
  }
  return fallback
}

function triggerBrowserDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.rel = 'noopener'
  document.body.appendChild(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function buildQueryString(query: Record<string, string | boolean | number | undefined>): string {
  const params = new URLSearchParams()
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined) continue
    params.append(k, String(v))
  }
  const qs = params.toString()
  return qs ? `?${qs}` : ''
}

/**
 * 以二进制流方式下载后端导出文件（避免 JSON 导出文件被 api.get 当作 {data} envelope 解包）。
 */
async function downloadAttachment(
  path: string,
  query: Record<string, string | boolean | number | undefined>,
  fallbackFilename: string,
  timeoutMs = EXPORT_TIMEOUT_MS,
): Promise<DownloadResult> {
  if (demoEnabled()) {
    throw new ApiError(0, {
      code: 'DEMO_MISS',
      message: '演示模式下不支持导出真实文件',
      detail: { path },
    })
  }

  const controller = new AbortController()
  const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs)

  let response: Response
  try {
    response = await fetch(resolveApiUrl(`${path}${buildQueryString(query)}`), {
      method: 'GET',
      credentials: 'include',
      headers: getAuthHeaders(),
      signal: controller.signal,
    })
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new ApiError(408, { code: 'REQUEST_TIMEOUT', message: '导出超时，请稍后重试' })
    }
    throw err
  } finally {
    window.clearTimeout(timeoutId)
  }

  if (!response.ok) {
    if (response.status === 401) handleUnauthorized()
    const ct = response.headers.get('content-type') ?? ''
    if (ct.includes('application/json')) {
      const payload = await response.json().catch(() => null)
      const error = (payload?.error ?? {
        code: 'HTTP_ERROR',
        message: '导出失败',
      }) as ApiErrorShape
      throw new ApiError(response.status, error)
    }
    throw new ApiError(response.status, { code: 'HTTP_ERROR', message: '导出失败' })
  }

  const blob = await response.blob()
  const filename = parseContentDispositionFilename(
    response.headers.get('content-disposition'),
    fallbackFilename,
  )
  triggerBrowserDownload(blob, filename)
  return {
    filename,
    size: blob.size,
    contentType: response.headers.get('content-type') ?? blob.type,
  }
}

function sanitizeFilenameSegment(raw: string): string {
  return raw.replace(/[\\/:*?"<>|\r\n]+/g, '_').trim() || 'person'
}

export const v111Api = {
  /** 粘贴微信聊天记录（JSON 通道，最长 100,000 字符） */
  importChatExportText(payload: ChatExportJsonIn): Promise<ChatExportOut> {
    const body: Record<string, unknown> = {
      content: payload.content,
      source_format: payload.source_format ?? 'auto',
    }
    if (payload.person_id !== undefined && payload.person_id !== null && payload.person_id !== '') {
      body.person_id = String(payload.person_id)
    }
    if (payload.self_names && payload.self_names.length > 0) {
      body.self_names = payload.self_names
    }
    if (payload.filename) {
      body.filename = payload.filename
    }
    return api.post<ChatExportOut>('/ingest/chat-export', body, {
      timeoutMs: CHAT_IMPORT_TIMEOUT_MS,
    })
  },

  /** 上传微信导出文件（Multipart 通道，.txt/.json/.csv/.html，≤5MB） */
  importChatExportFile(payload: ChatExportFileIn): Promise<ChatExportOut> {
    const form = new FormData()
    form.append('file', payload.file)
    if (payload.person_id !== undefined && payload.person_id !== null && payload.person_id !== '') {
      form.append('person_id', String(payload.person_id))
    }
    if (payload.self_names && payload.self_names.length > 0) {
      form.append('self_names', JSON.stringify(payload.self_names))
    }
    if (payload.source_format) {
      form.append('source_format', payload.source_format)
    }
    return api.post<ChatExportOut>('/ingest/chat-export', form, {
      timeoutMs: CHAT_IMPORT_TIMEOUT_MS,
    })
  },

  /** 导出单个联系人完整私域档案（Markdown 或 JSON） */
  exportPersonDossier(
    personId: number,
    format: ExportFormat = 'md',
    nickname?: string,
  ): Promise<DownloadResult> {
    const safeName = sanitizeFilenameSegment(nickname ?? `person-${personId}`)
    const fallback = `${safeName}-dossier.${format}`
    return downloadAttachment(`/persons/${personId}/export`, { format }, fallback)
  },

  /** 一键导出当前账号个人全量数据（JSON 或 Markdown，支持脱敏开关） */
  exportPersonalData(options: {
    format: ExportFormat
    redact: boolean
  }): Promise<DownloadResult> {
    const stamp = new Date().toISOString().slice(0, 10)
    const suffix = options.redact ? '-redacted' : ''
    const fallback = `akra-backup-${stamp}${suffix}.${options.format}`
    return downloadAttachment(
      '/settings/export-data',
      { format: options.format, redact: options.redact },
      fallback,
    )
  },
}
