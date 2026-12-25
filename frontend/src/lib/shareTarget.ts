/**
 * PWA Web Share Target Level 2 接收与分发工具。
 *
 * Service Worker（`public/sw-share-target.js`）拦截 `POST /share-target`
 * 的 `multipart/form-data` 共享载荷后，将元信息与文件临时存入 CacheStorage
 * `keeper-share-target-v1`，并 303 重定向至 `/ingest?shared=1`。
 * 页面读取后立即删除缓存，确保隐私聊天材料绝不滞留在浏览器 CacheStorage 中。
 */
import { CHAT_EXPORT_EXTENSIONS, parseChatExportPreview } from '@/lib/wechatChatPreview'

export const SHARE_TARGET_CACHE = 'keeper-share-target-v1'
export const SHARE_META_KEY = '/__share_meta__'
export const SHARE_TARGET_TTL_MS = 120_000

export interface StoredShareFileMeta {
  cacheKey: string
  name: string
  type: string
  size: number
}

export interface StoredShareMeta {
  title: string
  text: string
  url: string
  files: StoredShareFileMeta[]
  receivedAt: number
}

export interface IncomingSharePayload {
  title: string
  text: string
  url: string
  files: File[]
}

export interface ClassifiedSharePayload {
  images: File[]
  audios: File[]
  chatExportFile: File | null
  wechatText: string | null
  quickText: string | null
}

function isImageFile(file: File): boolean {
  if (file.type.startsWith('image/')) return true
  return /\.(png|jpe?g|webp|gif|heic)$/i.test(file.name)
}

function isAudioFile(file: File): boolean {
  if (file.type.startsWith('audio/')) return true
  return /\.(mp3|wav|m4a|webm|ogg|flac|aac)$/i.test(file.name)
}

function isChatExportFile(file: File): boolean {
  const lower = file.name.toLowerCase()
  if (CHAT_EXPORT_EXTENSIONS.some((ext) => lower.endsWith(ext))) return true
  return (
    file.type === 'text/plain' ||
    file.type === 'application/json' ||
    file.type === 'text/csv' ||
    file.type === 'text/html'
  )
}

/** 根据共享文件与文本特征，路由到对应投喂入口（截图 / 语音 / 微信导入 / 一句话）。 */
export function classifySharedPayload(payload: IncomingSharePayload): ClassifiedSharePayload {
  const images: File[] = []
  const audios: File[] = []
  let chatExportFile: File | null = null

  for (const file of payload.files) {
    if (isImageFile(file)) {
      images.push(file)
    } else if (isAudioFile(file)) {
      audios.push(file)
    } else if (!chatExportFile && isChatExportFile(file)) {
      chatExportFile = file
    }
  }

  const combinedText = [payload.title, payload.text, payload.url]
    .map((s) => s.trim())
    .filter(Boolean)
    .join('\n')

  let wechatText: string | null = null
  let quickText: string | null = null

  if (combinedText) {
    const preview = parseChatExportPreview(combinedText, 'auto')
    if (combinedText.length > 400 || preview.messageCount >= 2) {
      wechatText = combinedText
    } else {
      quickText = combinedText.slice(0, 2000)
    }
  }

  return { images, audios, chatExportFile, wechatText, quickText }
}

/** 主动销毁 Service Worker 暂存的共享载荷（登出 / 401 时必须调用以防跨账号泄漏）。 */
export async function clearPendingSharePayload(): Promise<void> {
  if (typeof caches === 'undefined') return
  try {
    await caches.delete(SHARE_TARGET_CACHE)
  } catch {
    // ignore cleanup error
  }
}

/** 读取并立即销毁 Service Worker 暂存的共享载荷（超过 TTL 自动作废并清除）。 */
export async function consumePendingSharePayload(now = Date.now()): Promise<IncomingSharePayload | null> {
  if (typeof caches === 'undefined') return null
  try {
    const hasCache = await caches.has(SHARE_TARGET_CACHE)
    if (!hasCache) return null
    const cache = await caches.open(SHARE_TARGET_CACHE)
    const metaResp = await cache.match(SHARE_META_KEY)
    if (!metaResp) {
      await caches.delete(SHARE_TARGET_CACHE)
      return null
    }
    const meta = (await metaResp.json()) as StoredShareMeta
    const receivedAt = typeof meta?.receivedAt === 'number' ? meta.receivedAt : Number.NaN
    if (
      !Number.isFinite(receivedAt) ||
      now - receivedAt > SHARE_TARGET_TTL_MS ||
      receivedAt - now > SHARE_TARGET_TTL_MS
    ) {
      await caches.delete(SHARE_TARGET_CACHE)
      return null
    }
    const files: File[] = []
    for (const item of meta.files ?? []) {
      const fileResp = await cache.match(item.cacheKey)
      if (!fileResp) continue
      const blob = await fileResp.blob()
      files.push(
        new File([blob], item.name || 'shared-file', {
          type: item.type || blob.type || 'application/octet-stream',
        }),
      )
    }
    await caches.delete(SHARE_TARGET_CACHE)
    return {
      title: meta.title ?? '',
      text: meta.text ?? '',
      url: meta.url ?? '',
      files,
    }
  } catch {
    try {
      await caches.delete(SHARE_TARGET_CACHE)
    } catch {
      // ignore cleanup error
    }
    return null
  }
}
