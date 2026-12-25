import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  classifySharedPayload,
  consumePendingSharePayload,
  SHARE_META_KEY,
  SHARE_TARGET_CACHE,
} from '@/lib/shareTarget'

describe('PWA Share Target Level 2 分发与缓存消费', () => {
  afterEach(() => {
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
})
