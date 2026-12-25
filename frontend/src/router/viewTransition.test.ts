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
})
