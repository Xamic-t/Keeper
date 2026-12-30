import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, ApiError, getAuthHeaders, onUnauthorized, resolveApiUrl } from './client'
import { disableDemo, enableDemo } from '@/demo/flag'
import { clearBearerToken, getBearerToken, setBearerToken } from '@/lib/native'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('api client', () => {
  afterEach(async () => {
    vi.unstubAllGlobals()
    onUnauthorized(() => undefined)
    disableDemo()
    await clearBearerToken()
    window.history.pushState({}, '', '/')
  })

  it('解包 {data} envelope', async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ data: { ok: true } }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(api.get<{ ok: boolean }>('/health')).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/health',
      expect.objectContaining({ credentials: 'include', signal: expect.any(AbortSignal) }),
    )
  })

  it('把后端 error 包成 ApiError', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ error: { code: 'BAD', message: '坏了' } }, 400))
    vi.stubGlobal('fetch', fetchMock)

    const error = await api.get('/bad').catch((err: unknown) => err)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ status: 400, code: 'BAD', message: '坏了' })
  })

  it('401 且不在登录页时触发统一跳登录回调', async () => {
    window.history.pushState({}, '', '/todos')
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ error: { code: 'UNAUTHENTICATED', message: '登录过期' } }, 401))
    vi.stubGlobal('fetch', fetchMock)
    const unauthorized = vi.fn()
    onUnauthorized(unauthorized)

    await expect(api.get('/todos')).rejects.toBeInstanceOf(ApiError)

    expect(unauthorized).toHaveBeenCalledTimes(1)
  })

  it('401 已在登录页时不触发跳转，避免互踢', async () => {
    window.history.pushState({}, '', '/login')
    const fetchMock = vi
      .fn()
      .mockResolvedValue(jsonResponse({ error: { code: 'UNAUTHENTICATED', message: '登录过期' } }, 401))
    vi.stubGlobal('fetch', fetchMock)
    const unauthorized = vi.fn()
    onUnauthorized(unauthorized)

    await expect(api.get('/auth/me')).rejects.toBeInstanceOf(ApiError)

    expect(unauthorized).not.toHaveBeenCalled()
  })

  it('写操作自动带 X-CSRF-Token', async () => {
    document.cookie = 'csrf=test-csrf; path=/'
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ data: { ok: true } }))
    vi.stubGlobal('fetch', fetchMock)

    await api.patch('/todos/1', { status: 'done' })

    expect(fetchMock).toHaveBeenCalledWith(
      '/api/todos/1',
      expect.objectContaining({
        method: 'PATCH',
        headers: expect.objectContaining({ 'X-CSRF-Token': 'test-csrf' }),
      }),
    )
    document.cookie = 'csrf=; Max-Age=0; path=/'
  })

  it('204 返回 undefined，不当 JSON 解析', async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    vi.stubGlobal('fetch', fetchMock)

    await expect(api.delete('/todos/1')).resolves.toBeUndefined()
  })

  it('离线演示命中 fixture 时不发网络请求', async () => {
    enableDemo()
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)

    const today = await api.get<{ tasks: unknown[] }>('/today')

    expect(today.tasks.length).toBeGreaterThan(0)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('AbortError 转成可读的 REQUEST_TIMEOUT', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockImplementation(
      (_url: RequestInfo | URL, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () => {
            reject(new DOMException('The operation was aborted.', 'AbortError'))
          })
        }),
    )
    vi.stubGlobal('fetch', fetchMock)

    const request = api.get('/slow')
    // 立刻挂一个 catch，避免 Promise 在 fake timers 推进时先变成 unhandled rejection
    const caught = request.catch((err: unknown) => err)
    await vi.advanceTimersByTimeAsync(30_000)

    const error = await caught
    expect(error).toMatchObject({
      name: 'ApiError',
      status: 408,
      code: 'REQUEST_TIMEOUT',
      message: '请求超时，请重试',
    })
    vi.useRealTimers()
  })

  it('resolveApiUrl 在 Web 保持同源 /api，配置 VITE_API_BASE 时拼接远端绝对地址', () => {
    expect(resolveApiUrl('/health', '')).toBe('/api/health')
    expect(resolveApiUrl('/api/conversation/turn/stream', '')).toBe(
      '/api/conversation/turn/stream',
    )
    expect(resolveApiUrl('/health', 'https://akra.example.com/')).toBe(
      'https://akra.example.com/api/health',
    )
    expect(resolveApiUrl('/api/conversation/turn/stream', 'https://akra.example.com')).toBe(
      'https://akra.example.com/api/conversation/turn/stream',
    )
  })

  it('设置 Bearer Token 后自动注入 Authorization 请求头，401 时自动清空 Token', async () => {
    await setBearerToken('mob-token-xyz')
    expect(getAuthHeaders()).toMatchObject({ Authorization: 'Bearer mob-token-xyz' })

    const okFetch = vi.fn().mockResolvedValue(jsonResponse({ data: { ok: true } }))
    vi.stubGlobal('fetch', okFetch)
    await api.get('/auth/me')
    expect(okFetch).toHaveBeenCalledWith(
      '/api/auth/me',
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: 'Bearer mob-token-xyz' }),
      }),
    )

    window.history.pushState({}, '', '/persons')
    const failFetch = vi
      .fn()
      .mockResolvedValue(
        jsonResponse({ error: { code: 'UNAUTHENTICATED', message: '令牌失效' } }, 401),
      )
    vi.stubGlobal('fetch', failFetch)
    const unauthorized = vi.fn()
    onUnauthorized(unauthorized)

    await expect(api.get('/persons')).rejects.toBeInstanceOf(ApiError)
    expect(getBearerToken()).toBeNull()
    expect(unauthorized).toHaveBeenCalledTimes(1)
  })
})
