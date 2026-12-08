/**
 * D-24③：演示模式必须**完全隔离**——不发真实请求、不混真实数据、不调模型。
 *
 * 背景（2026-12-07 评审 R4-08）：fixture 只覆盖 `/persons/1`，点开其他人会发
 * **真实** GET（带 cookie）；助理页 SSE 走裸 `fetch` 不经 `client.ts`，演示模式下
 * 也会真的调模型写会话（花钱）；`?demo=1` 只要出现在 URL 就自动置位。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api, ApiError } from './client'
import { demoEnabled, disableDemo, enableDemo } from '@/demo/flag'

describe('演示模式隔离（D-24③）', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    disableDemo()
    window.history.pushState({}, '', '/')
  })

  it('命中预录数据时不发任何网络请求', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    enableDemo()

    await expect(api.get('/today')).resolves.toBeTruthy()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('未预录的路径直接报错，绝不回落到真实请求', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    enableDemo()

    const error = await api.get('/persons/2').catch((err: unknown) => err)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({ code: 'DEMO_MISS' })
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('写操作走预录成功响应，绝不写真实数据', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    enableDemo()

    // fixtures 对所有非 GET 请求都有兜底 { ok: true }，所以写操作也不会落到网络上
    await expect(api.post('/persons/2/ledger', { amount: '1' })).resolves.toBeTruthy()
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('?demo=1 会开启演示模式，刷新后仍有效', () => {
    window.history.pushState({}, '', '/?demo=1')
    expect(demoEnabled()).toBe(true)
    window.history.pushState({}, '', '/')
    expect(demoEnabled()).toBe(true)
  })

  it('关掉演示后恢复真实请求', async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ data: { ok: true } }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )
    vi.stubGlobal('fetch', fetchMock)
    enableDemo()
    disableDemo()

    await expect(api.get('/health')).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })
})
