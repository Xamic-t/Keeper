/**
 * 鉴权图片地址解析器（Web 与 Capacitor 原生壳通用）。
 *
 * - Web 端：同源 Cookie 鉴权，直接返回 `resolveApiUrl(apiPath)`（零额外请求）。
 * - 原生壳（iOS / Android）：`<img>` 标签无法自带 `Authorization: Bearer`，
 *   通过带 Bearer 头的 `fetch` 拉取 Blob 并转为本地 `blob:` URL，附带 LRU 缓存与登出清理，
 *   防止跨账号残留或内存泄漏。
 */
import { getAuthHeaders, handleUnauthorized, resolveApiUrl } from '@/api/client'
import { isNativePlatform } from '@/lib/native'

const MAX_CACHE_ENTRIES = 80
const objectUrlCache = new Map<string, string>()
const inflightRequests = new Map<string, Promise<string>>()

function isLocalOrInlineUrl(raw: string): boolean {
  return raw.startsWith('blob:') || raw.startsWith('data:')
}

function toTargetUrl(apiPathOrUrl: string): string {
  if (/^https?:\/\//i.test(apiPathOrUrl)) return apiPathOrUrl
  return resolveApiUrl(apiPathOrUrl)
}

function evictOverflow() {
  while (objectUrlCache.size > MAX_CACHE_ENTRIES) {
    const oldestKey = objectUrlCache.keys().next().value
    if (oldestKey === undefined) break
    const oldestUrl = objectUrlCache.get(oldestKey)
    objectUrlCache.delete(oldestKey)
    if (oldestUrl) {
      try {
        URL.revokeObjectURL(oldestUrl)
      } catch {
        // ignore revoke failures
      }
    }
  }
}

/**
 * 解析可用于 `<img :src>` 的安全图片地址。
 * Web 端同步解析为标准 API URL；原生端携带 Bearer Token 拉取并缓存为 object URL。
 */
export async function resolveAuthImageUrl(apiPathOrUrl: string): Promise<string> {
  if (!apiPathOrUrl) return ''
  if (isLocalOrInlineUrl(apiPathOrUrl)) return apiPathOrUrl

  const targetUrl = toTargetUrl(apiPathOrUrl)
  if (!isNativePlatform()) {
    return targetUrl
  }

  const cached = objectUrlCache.get(targetUrl)
  if (cached) {
    // LRU 续热
    objectUrlCache.delete(targetUrl)
    objectUrlCache.set(targetUrl, cached)
    return cached
  }

  const pending = inflightRequests.get(targetUrl)
  if (pending) return pending

  const req = fetch(targetUrl, {
    method: 'GET',
    credentials: 'include',
    headers: getAuthHeaders(),
  })
    .then(async (res) => {
      if (res.status === 401) {
        handleUnauthorized()
        return ''
      }
      if (!res.ok) return ''
      const blob = await res.blob()
      const objUrl = URL.createObjectURL(blob)
      objectUrlCache.set(targetUrl, objUrl)
      evictOverflow()
      return objUrl
    })
    .catch(() => '')
    .finally(() => {
      inflightRequests.delete(targetUrl)
    })

  inflightRequests.set(targetUrl, req)
  return req
}

/** 登出或 401 时清空并释放所有缓存的私密图片 object URL。 */
export function clearAuthImageCache(): void {
  for (const objUrl of objectUrlCache.values()) {
    try {
      URL.revokeObjectURL(objUrl)
    } catch {
      // ignore revoke errors
    }
  }
  objectUrlCache.clear()
  inflightRequests.clear()
}
