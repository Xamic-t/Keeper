import { createPinia, setActivePinia } from 'pinia'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/api/client'
import {
  classifySharedPayload,
  clearPendingSharePayload,
  consumePendingSharePayload,
  SHARE_META_KEY,
  SHARE_TARGET_CACHE,
  SHARE_TARGET_TTL_MS,
} from '@/lib/shareTarget'
import { useAuthStore } from '@/stores/auth'

import swCode from '../../public/sw-share-target.js?raw'

describe('PWA Share Target Level 2 分发与缓存消费', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('将分享的图片、音频与聊天导出文件正确归类', () => {
    const img = new File(['png'], 'shot.png', { type: 'image/png' })
    const audio = new File(['ogg'], 'memo.m4a', { type: 'audio/mp4' })
    const txt = new File(['陈姐 10:00\n周末喝茶'], 'wechat.txt', { type: 'text/plain' })

    const res = classifySharedPayload({
      title: '',
      text: '',
      url: '',
      files: [img, audio, txt],
    })

    expect(res.images).toHaveLength(1)
    expect(res.audios).toHaveLength(1)
    expect(res.chatExportFile?.name).toBe('wechat.txt')
  })

  it('多条微信复制文本自动归入 wechatText，短文本归入 quickText', () => {
    const multiMsg = '陈姐 14:30\n下周出差北京\n我 14:31\n好的注意保暖'
    const resLong = classifySharedPayload({
      title: '',
      text: multiMsg,
      url: '',
      files: [],
    })
    expect(resLong.wechatText).toBe(multiMsg)
    expect(resLong.quickText).toBeNull()

    const resShort = classifySharedPayload({
      title: '提醒',
      text: '王姐喜欢白茶',
      url: '',
      files: [],
    })
    expect(resShort.wechatText).toBeNull()
    expect(resShort.quickText).toBe('提醒\n王姐喜欢白茶')
  })

  it('consumePendingSharePayload 读取载荷后立即删除 CacheStorage，不留隐私残留', async () => {
    const store = new Map<string, Response>()
    store.set(
      SHARE_META_KEY,
      new Response(
        JSON.stringify({
          title: '微信聊天',
          text: '陈姐 10:00\n喝茶',
          url: '',
          files: [{ cacheKey: '/__share_file__/0', name: 'chat.png', type: 'image/png', size: 3 }],
          receivedAt: Date.now(),
        }),
        { headers: { 'Content-Type': 'application/json' } },
      ),
    )
    store.set('/__share_file__/0', new Response('img', { headers: { 'Content-Type': 'image/png' } }))

    const deleteMock = vi.fn().mockResolvedValue(true)
    const fakeCaches = {
      has: vi.fn().mockResolvedValue(true),
      open: vi.fn().mockResolvedValue({
        match: vi.fn((key: string) => Promise.resolve(store.get(key))),
      }),
      delete: deleteMock,
    }
    vi.stubGlobal('caches', fakeCaches)

    const payload = await consumePendingSharePayload()
    expect(payload).not.toBeNull()
    expect(payload?.title).toBe('微信聊天')
    expect(payload?.files).toHaveLength(1)
    expect(payload?.files[0]?.name).toBe('chat.png')
    expect(deleteMock).toHaveBeenCalledWith(SHARE_TARGET_CACHE)
  })

  it('P1-1 回归：超过 120s TTL 或缺失 receivedAt 的暂存载荷必须拒绝并立即删除缓存', async () => {
    const now = 1_700_000_000_000
    const deleteMock = vi.fn().mockResolvedValue(true)
    const store = new Map<string, Response>()
    store.set(
      SHARE_META_KEY,
      new Response(
        JSON.stringify({
          title: '过期私聊',
          text: '机密内容',
          url: '',
          files: [],
          receivedAt: now - SHARE_TARGET_TTL_MS - 1,
        }),
        { headers: { 'Content-Type': 'application/json' } },
      ),
    )

    vi.stubGlobal('caches', {
      has: vi.fn().mockResolvedValue(true),
      open: vi.fn().mockResolvedValue({
        match: vi.fn((key: string) => Promise.resolve(store.get(key))),
      }),
      delete: deleteMock,
    })

    const expired = await consumePendingSharePayload(now)
    expect(expired).toBeNull()
    expect(deleteMock).toHaveBeenCalledWith(SHARE_TARGET_CACHE)

    // 缺失 receivedAt 也必须拒绝并清除
    deleteMock.mockClear()
    store.set(
      SHARE_META_KEY,
      new Response(JSON.stringify({ title: 'bad', text: 'x', url: '', files: [] }), {
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    expect(await consumePendingSharePayload(now)).toBeNull()
    expect(deleteMock).toHaveBeenCalledWith(SHARE_TARGET_CACHE)
  })

  it('P1-1 回归：登出与 401 reset 均立即清除 SHARE_TARGET_CACHE，阻断跨账号泄漏', async () => {
    const deleteMock = vi.fn().mockResolvedValue(true)
    vi.stubGlobal('caches', { delete: deleteMock })

    await clearPendingSharePayload()
    expect(deleteMock).toHaveBeenCalledWith(SHARE_TARGET_CACHE)

    deleteMock.mockClear()
    setActivePinia(createPinia())
    const auth = useAuthStore()
    auth.reset()
    expect(deleteMock).toHaveBeenCalledWith(SHARE_TARGET_CACHE)

    deleteMock.mockClear()
    vi.spyOn(api, 'post').mockResolvedValue(undefined)
    await auth.logout()
    expect(deleteMock).toHaveBeenCalledWith(SHARE_TARGET_CACHE)
  })

  it('P1-1 回归：sw-share-target.js 校验同源与文件数(<=10)/单文件(<=10MB)/总大小(<=20MB)上限', async () => {
    let fetchHandler: ((ev: { request: Request; respondWith: (p: Promise<Response>) => void }) => void) | null =
      null
    const cachePut = vi.fn().mockResolvedValue(undefined)
    const cachesDelete = vi.fn().mockResolvedValue(true)
    const cachesOpen = vi.fn().mockResolvedValue({ put: cachePut })
    const fakeSelf = {
      location: { origin: 'https://keeper.local' },
      addEventListener: (type: string, cb: typeof fetchHandler) => {
        if (type === 'fetch') fetchHandler = cb
      },
    }
    const fakeRedirect = vi.fn((url: string, status: number) => ({ url, status }))
    const runner = new Function('self', 'caches', 'Response', 'File', swCode)
    const MockResponse = Object.assign(
      class {
        body: unknown
        init: unknown
        constructor(body: unknown, init?: unknown) {
          this.body = body
          this.init = init
        }
      },
      { redirect: fakeRedirect },
    )
    runner(
      fakeSelf,
      { delete: cachesDelete, open: cachesOpen },
      MockResponse,
      File,
    )
    expect(fetchHandler).not.toBeNull()

    // 1. 跨源 POST /share-target 不应被拦截
    const crossRespond = vi.fn()
    fetchHandler!({
      request: {
        method: 'POST',
        url: 'https://evil.example/share-target',
      } as unknown as Request,
      respondWith: crossRespond,
    })
    expect(crossRespond).not.toHaveBeenCalled()

    const invokeSw = async (files: File[]): Promise<{ url: string; status: number }> => {
      cachePut.mockClear()
      cachesDelete.mockClear()
      fakeRedirect.mockClear()
      let captured: Promise<unknown> | undefined
      const fakeFormData = {
        get: (k: string) => (k === 'text' ? 'hello' : ''),
        getAll: (k: string) => (k === 'files' ? files : []),
      }
      fetchHandler!({
        request: {
          method: 'POST',
          url: 'https://keeper.local/share-target',
          formData: async () => fakeFormData,
        } as unknown as Request,
        respondWith: (p: Promise<Response>) => {
          captured = p
        },
      })
      expect(captured).toBeDefined()
      return (await captured) as { url: string; status: number }
    }

    const fakeSizedFile = (name: string, size: number) => {
      const f = new File(['x'], name, { type: 'image/png' })
      Object.defineProperty(f, 'size', { value: size })
      return f
    }

    // 2. 超过 10 个文件 -> 拒绝并清缓存
    const tooMany = Array.from({ length: 11 }, (_, i) => fakeSizedFile(`f${i}.png`, 1024))
    const rTooMany = await invokeSw(tooMany)
    expect(rTooMany.url).toBe('/ingest?shared=error')
    expect(cachesDelete).toHaveBeenCalledWith(SHARE_TARGET_CACHE)
    expect(cachePut).not.toHaveBeenCalled()

    // 3. 单文件超过 10MB -> 拒绝并清缓存
    const rTooBigSingle = await invokeSw([fakeSizedFile('huge.png', 10 * 1024 * 1024 + 1)])
    expect(rTooBigSingle.url).toBe('/ingest?shared=error')
    expect(cachePut).not.toHaveBeenCalled()

    // 4. 总大小超过 20MB (3 x 7MB = 21MB) -> 拒绝并清缓存
    const rTooBigTotal = await invokeSw([
      fakeSizedFile('a.png', 7 * 1024 * 1024),
      fakeSizedFile('b.png', 7 * 1024 * 1024),
      fakeSizedFile('c.png', 7 * 1024 * 1024),
    ])
    expect(rTooBigTotal.url).toBe('/ingest?shared=error')
    expect(cachePut).not.toHaveBeenCalled()

    // 5. 合法同源且在限额内 -> 写入缓存并 303 到 /ingest?shared=1
    const rOk = await invokeSw([fakeSizedFile('ok.png', 2048)])
    expect(rOk.url).toBe('/ingest?shared=1')
    expect(rOk.status).toBe(303)
    expect(cachePut).toHaveBeenCalledTimes(2) // 1 file + 1 meta
  })
})
