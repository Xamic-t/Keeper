import { afterEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { defineComponent, h } from 'vue'

import {
  resolveTransitionDirection,
  setupViewTransitions,
  shouldUseViewTransition,
} from './index'

const StubView = defineComponent({
  setup() {
    return () => h('div', 'stub')
  },
})

function mockMatchMedia(reduced: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn().mockImplementation((query: string) => ({
      matches: query.includes('prefers-reduced-motion') ? reduced : false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  )
}

function makeTestRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/today', name: 'today', component: StubView },
      { path: '/persons', name: 'persons', component: StubView },
      { path: '/persons/:id', name: 'person', component: StubView },
      { path: '/calendar', name: 'calendar', component: StubView },
    ],
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
  delete document.documentElement.dataset.vtDirection
})

describe('View Transitions API 路由转场', () => {
  it('resolveTransitionDirection 区分 tab / forward / back 方向', () => {
    expect(
      resolveTransitionDirection(
        { name: 'person', path: '/persons/1' },
        { name: 'persons', path: '/persons' },
      ),
    ).toBe('forward')

    expect(
      resolveTransitionDirection(
        { name: 'persons', path: '/persons' },
        { name: 'person', path: '/persons/1' },
      ),
    ).toBe('back')

    expect(
      resolveTransitionDirection(
        { name: 'calendar', path: '/calendar' },
        { name: 'today', path: '/today' },
      ),
    ).toBe('tab')
  })

  it('不支持 startViewTransition 或开启 prefers-reduced-motion 时优雅降级', () => {
    mockMatchMedia(false)
    const unsupportedDoc = {} as Document
    expect(
      shouldUseViewTransition(
        { path: '/calendar', matched: [{} as never] },
        { path: '/today', matched: [{} as never] },
        unsupportedDoc,
      ),
    ).toBe(false)

    const supportedDoc = {
      startViewTransition: vi.fn(),
    } as unknown as Document
    expect(
      shouldUseViewTransition(
        { path: '/calendar', matched: [{} as never] },
        { path: '/today', matched: [{} as never] },
        supportedDoc,
      ),
    ).toBe(true)

    // reduced-motion 开启时禁止调用 View Transition
    mockMatchMedia(true)
    expect(
      shouldUseViewTransition(
        { path: '/calendar', matched: [{} as never] },
        { path: '/today', matched: [{} as never] },
        supportedDoc,
      ),
    ).toBe(false)

    // 首次加载或同路径不触发
    mockMatchMedia(false)
    expect(
      shouldUseViewTransition(
        { path: '/today', matched: [{} as never] },
        { path: '/', matched: [] },
        supportedDoc,
      ),
    ).toBe(false)
    expect(
      shouldUseViewTransition(
        { path: '/today', matched: [{} as never] },
        { path: '/today', matched: [{} as never] },
        supportedDoc,
      ),
    ).toBe(false)
  })

  it('setupViewTransitions 驱动 startViewTransition 并在完成后清理方向属性', async () => {
    mockMatchMedia(false)
    let resolveFinished!: () => void
    const startViewTransition = vi.fn((cb: () => Promise<void> | void) => {
      const finished = new Promise<void>((res) => {
        resolveFinished = res
      })
      void cb()
      return {
        ready: Promise.resolve(),
        finished,
      }
    })

    const fakeDoc = {
      documentElement: document.documentElement,
      startViewTransition,
    } as unknown as Document

    const testRouter = makeTestRouter()
    setupViewTransitions(testRouter, fakeDoc)

    // 首次导航不触发 View Transition
    await testRouter.push('/persons')
    await testRouter.isReady()
    expect(startViewTransition).not.toHaveBeenCalled()

    // 从列表进入详情页触发 forward 转场
    await testRouter.push('/persons/42')
    expect(startViewTransition).toHaveBeenCalledTimes(1)
    expect(document.documentElement.dataset.vtDirection).toBe('forward')

    resolveFinished()
    await Promise.resolve()
    await Promise.resolve()
    expect(document.documentElement.dataset.vtDirection).toBeUndefined()
  })

  it('startViewTransition 抛错时路由导航仍正常完成不阻塞', async () => {
    mockMatchMedia(false)
    const fakeDoc = {
      documentElement: document.documentElement,
      startViewTransition: vi.fn(() => {
        throw new Error('hidden document')
      }),
    } as unknown as Document

    const testRouter = makeTestRouter()
    setupViewTransitions(testRouter, fakeDoc)

    await testRouter.push('/today')
    await testRouter.isReady()
    await testRouter.push('/calendar')

    expect(testRouter.currentRoute.value.name).toBe('calendar')
    expect(document.documentElement.dataset.vtDirection).toBeUndefined()
  })

  it('P0 回归：visibilityState === hidden 时跳过 View Transition', () => {
    mockMatchMedia(false)
    const hiddenDoc = {
      visibilityState: 'hidden',
      startViewTransition: vi.fn(),
    } as unknown as Document

    expect(
      shouldUseViewTransition(
        { path: '/calendar', matched: [{} as never] },
        { path: '/today', matched: [{} as never] },
        hiddenDoc,
      ),
    ).toBe(false)
  })

  it('P0 回归：快速连续导航时旧回调延迟触发不覆盖新导航、取消旧转场、且旧 finished 不误删同向 vtDirection', async () => {
    mockMatchMedia(false)

    interface DeferredVt {
      invokeCb: () => Promise<void>
      resolveFinished: () => void
      rejectFinished: (err: unknown) => void
      skipTransition: ReturnType<typeof vi.fn>
      cbCompleted: boolean
    }
    const created: DeferredVt[] = []

    const startViewTransition = vi.fn((cb: () => Promise<void> | void) => {
      let resolveFinished!: () => void
      let rejectFinished!: (err: unknown) => void
      const finished = new Promise<void>((res, rej) => {
        resolveFinished = res
        rejectFinished = rej
      })
      const skipTransition = vi.fn()
      const record: DeferredVt = {
        invokeCb: async () => {
          await cb()
          record.cbCompleted = true
        },
        resolveFinished,
        rejectFinished,
        skipTransition,
        cbCompleted: false,
      }
      created.push(record)
      return {
        ready: Promise.resolve(),
        finished,
        skipTransition,
      }
    })

    const fakeDoc = {
      visibilityState: 'visible',
      documentElement: document.documentElement,
      startViewTransition,
    } as unknown as Document

    const testRouter = makeTestRouter()
    setupViewTransitions(testRouter, fakeDoc)

    await testRouter.push('/today')
    await testRouter.isReady()

    const flushMicrotasks = () => new Promise<void>((resolve) => setTimeout(resolve, 0))

    // 发起 nav1 (/today -> /persons，direction = tab)，但暂不触发 cb1
    const nav1Promise = testRouter.push('/persons')
    await flushMicrotasks()
    expect(created).toHaveLength(1)
    expect(document.documentElement.dataset.vtDirection).toBe('tab')

    // 紧接着发起 nav2 (/today -> /calendar，同向 direction = tab)
    const nav2Promise = testRouter.push('/calendar')
    await flushMicrotasks()
    expect(created).toHaveLength(2)
    // nav2 必须取消 nav1 的旧转场
    expect(created[0]!.skipTransition).toHaveBeenCalled()

    // nav1 的 cb1 延迟晚到：必须立即结束自身 done1，不得覆盖 nav2 的回调或挂死
    await created[0]!.invokeCb()
    expect(created[0]!.cbCompleted).toBe(true)

    // nav1 结束（被取消），随后触发 nav2 的 cb2，nav2 正常完成
    await nav1Promise.catch(() => undefined)
    const cb2Run = created[1]!.invokeCb()
    await nav2Promise
    await cb2Run
    expect(testRouter.currentRoute.value.name).toBe('calendar')
    expect(created[1]!.cbCompleted).toBe(true)
    expect(document.documentElement.dataset.vtDirection).toBe('tab')

    // 旧转场 vt1.finished reject（例如 AbortError）：不得抛出未捕获异常，也不得清掉 nav2 的 vtDirection
    created[0]!.rejectFinished(new Error('Transition skipped'))
    await flushMicrotasks()
    expect(document.documentElement.dataset.vtDirection).toBe('tab')

    // 只有当当前活动转场 vt2.finished 结束时，才清理 vtDirection
    created[1]!.resolveFinished()
    await flushMicrotasks()
    expect(document.documentElement.dataset.vtDirection).toBeUndefined()
  })

  it('P0 回归：startViewTransition 回调永不触发时安全超时自动释放且不阻塞导航', async () => {
    vi.useFakeTimers()
    try {
      mockMatchMedia(false)
      const skipTransition = vi.fn()
      const startViewTransition = vi.fn(() => ({
        ready: new Promise(() => undefined),
        finished: new Promise(() => undefined),
        skipTransition,
      }))
      const fakeDoc = {
        visibilityState: 'visible',
        documentElement: document.documentElement,
        startViewTransition,
      } as unknown as Document

      const testRouter = makeTestRouter()
      setupViewTransitions(testRouter, fakeDoc, { safetyTimeoutMs: 500 })

      await testRouter.push('/today')
      await testRouter.isReady()

      const navPromise = testRouter.push('/persons')
      await vi.advanceTimersByTimeAsync(500)
      await navPromise

      expect(skipTransition).toHaveBeenCalledTimes(1)
      expect(testRouter.currentRoute.value.name).toBe('persons')
      expect(document.documentElement.dataset.vtDirection).toBeUndefined()
    } finally {
      vi.useRealTimers()
    }
  })
})
