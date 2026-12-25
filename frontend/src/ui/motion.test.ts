import { afterEach, describe, expect, it, vi } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'

import { KButton, KCheck, KChip, KSegmented, KSheet, KSkeleton, KTabs } from '@/ui'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

function mount(component: ReturnType<typeof defineComponent>) {
  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(component)
  activeApp.mount(host)
  return host
}

async function readLocalText(relativePath: string): Promise<string> {
  const fsMod = (await import(/* @vite-ignore */ ['node', 'fs'].join(':'))) as {
    readFileSync: (fileUrl: URL, encoding: string) => string
  }
  return fsMod.readFileSync(new URL(relativePath, import.meta.url), 'utf8')
}

function unmountCurrent() {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
}

afterEach(() => {
  unmountCurrent()
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('v1.1.3 Apple 级动效与微交互系统', () => {
  it('tokens.css 定义了 3 套弹簧曲线（cubic-bezier 降级 + @supports linear() 升级）且全量尊重 reduced-motion', async () => {
    const tokensCss = await readLocalText('../styles/tokens.css')
    const motionCss = await readLocalText('../styles/motion.css')

    expect(tokensCss).toContain("@import './motion.css';")
    expect(tokensCss).toContain('--ease-spring-snappy: cubic-bezier(')
    expect(tokensCss).toContain('--ease-spring-gentle: cubic-bezier(')
    expect(tokensCss).toContain('--ease-spring-bounce: cubic-bezier(')
    expect(tokensCss).toContain('@supports (animation-timing-function: linear(0, 1))')
    expect(tokensCss).toContain('--ease-spring-snappy: linear(')
    expect(tokensCss).toContain('--ease-spring-gentle: linear(')
    expect(tokensCss).toContain('--ease-spring-bounce: linear(')

    // 严格尊重 prefers-reduced-motion: reduce
    expect(motionCss).toContain('@media (prefers-reduced-motion: reduce)')
    expect(motionCss).toContain('::view-transition-old(root)')
    expect(motionCss).toContain('::view-transition-new(root)')
    expect(motionCss).toContain('k-shimmer-sweep')
    expect(motionCss).toContain('k-check-stroke')
    expect(motionCss).toContain('k-flip-list-move')
  })

  it('KCheck 渲染带 pathLength=1 的 SVG 弹簧描边路径与 k-check-root', async () => {
    const checked = ref(true)
    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h(KCheck, {
              modelValue: checked.value,
              ariaLabel: '完成待办',
              'onUpdate:modelValue': (v: boolean) => {
                checked.value = v
              },
            })
        },
      }),
    )

    await nextTick()
    const checkbox = root.querySelector<HTMLElement>('[role="checkbox"]')
    expect(checkbox).toBeTruthy()
    expect(checkbox?.classList.contains('k-check-root')).toBe(true)

    const path = root.querySelector<SVGPathElement>('path.k-check-path')
    expect(path).toBeTruthy()
    expect(path?.getAttribute('pathLength')).toBe('1')
  })

  it('KSegmented 与 KTabs 渲染滑动指示器并在切换后精确更新选中态与几何位置', async () => {
    const mode = ref('month')
    const tab = ref('a')

    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h('div', [
              h(KSegmented, {
                modelValue: mode.value,
                options: [
                  { label: '月', value: 'month' },
                  { label: '周', value: 'week' },
                  { label: '日程', value: 'agenda' },
                ],
                'onUpdate:modelValue': (v: string) => {
                  mode.value = v
                },
              }),
              h(KTabs, {
                modelValue: tab.value,
                items: [
                  { key: 'a', label: '画像' },
                  { key: 'b', label: '往来', count: 3 },
                ],
                'onUpdate:modelValue': (v: string) => {
                  tab.value = v
                },
              }),
            ])
        },
      }),
    )

    await nextTick()
    const segPill = root.querySelector<HTMLElement>('[data-testid="k-segmented-pill"]')
    const tabInd = root.querySelector<HTMLElement>('[data-testid="k-tabs-indicator"]')
    expect(segPill).toBeTruthy()
    expect(segPill?.classList.contains('k-sliding-pill')).toBe(true)
    expect(tabInd).toBeTruthy()
    expect(tabInd?.classList.contains('k-sliding-pill')).toBe(true)

    // 给按钮注入可测量布局几何，验证切换后 Sliding Pill 坐标精确跟随
    const segButtons = Array.from(root.querySelectorAll<HTMLElement>('button[data-state]'))
    segButtons.forEach((btn, idx) => {
      Object.defineProperty(btn, 'offsetLeft', { configurable: true, value: idx * 52 + 3 })
      Object.defineProperty(btn, 'offsetWidth', { configurable: true, value: 48 })
    })

    const tabButtons = Array.from(root.querySelectorAll<HTMLElement>('[role="tab"]'))
    tabButtons.forEach((btn, idx) => {
      Object.defineProperty(btn, 'offsetLeft', { configurable: true, value: idx * 80 })
      Object.defineProperty(btn, 'offsetWidth', { configurable: true, value: 64 })
      Object.defineProperty(btn, 'offsetTop', { configurable: true, value: 0 })
      Object.defineProperty(btn, 'offsetHeight', { configurable: true, value: 40 })
    })

    // 切换选项更新 data-state 与滑块位置
    mode.value = 'week'
    tab.value = 'b'
    await nextTick()
    await nextTick()

    const activeSeg = root.querySelector<HTMLElement>('[data-state="on"]')
    expect(activeSeg?.textContent?.trim()).toBe('周')
    expect(segPill?.style.width).toBe('48px')
    expect(segPill?.style.transform).toBe('translate3d(55px, 0, 0)')

    const activeTab = root.querySelector<HTMLElement>('[role="tab"][data-state="active"]')
    expect(activeTab?.textContent).toContain('往来')
    expect(tabInd?.style.width).toBe('64px')
    expect(tabInd?.style.transform).toBe('translate3d(80px, 0, 0)')
  })

  it('KButton 与 KChip 具备 Tactile Press 类，KSkeleton 启用 shimmer 微光，KSheet 启用弹性类名', async () => {
    const open = ref(true)
    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h('div', [
              h(KButton, { variant: 'primary', 'data-testid': 'tactile-btn' }, () => '确定'),
              h(KChip, { active: true, 'data-testid': 'tactile-chip' }, () => '全部'),
              h(KSkeleton, { variant: 'today' }),
              h(KSheet, { open: open.value, title: '弹性抽屉', 'data-testid': 'elastic-sheet' }, () =>
                h('p', '内容'),
              ),
            ])
        },
      }),
    )

    await nextTick()
    await nextTick()

    const btn = root.querySelector<HTMLElement>('[data-testid="tactile-btn"]')
    expect(btn?.classList.contains('k-tactile')).toBe(true)
    expect(btn?.className).not.toContain('active:scale-')

    const chip = root.querySelector<HTMLElement>('[data-testid="tactile-chip"]')
    expect(chip?.classList.contains('k-tactile')).toBe(true)
    expect(chip?.className).not.toContain('active:scale-')

    const skeleton = root.querySelector<HTMLElement>('[data-testid="k-skeleton"]')
    expect(skeleton?.classList.contains('k-skeleton-shimmer')).toBe(true)

    const sheet = document.querySelector<HTMLElement>('[data-testid="elastic-sheet"]')
    expect(sheet?.classList.contains('k-sheet-elastic')).toBe(true)
  })

  it('P0 回归：motion.css 中 KSheet 入场与 KCheck 弹跳使用 backwards（不锁死内联拖拽样式），退场保持 forwards，reduced-motion 重置 scale', async () => {
    const motionCss = await readLocalText('../styles/motion.css')

    // 入场与勾选弹跳必须使用 backwards，避免动画层压过 KSheet 内联 drag transform/opacity 和 KCheck :active
    expect(motionCss).toMatch(/k-check-pop[^;]*backwards;/)
    expect(motionCss).toMatch(/k-sheet-overlay-enter[^;]*backwards;/)
    expect(motionCss).toMatch(/k-sheet-up-enter[^;]*backwards;/)
    expect(motionCss).toMatch(/k-sheet-right-enter[^;]*backwards;/)
    expect(motionCss).toMatch(/k-sheet-center-enter[^;]*backwards;/)

    expect(motionCss).not.toMatch(/k-check-pop[^;]*\bboth\b/)
    expect(motionCss).not.toMatch(/k-sheet-(?:overlay|up|right|center)-enter[^;]*\bboth\b/)

    // 退场保持 forwards 防止卸载前闪烁
    expect(motionCss).toMatch(/k-sheet-overlay-exit[^;]*forwards;/)
    expect(motionCss).toMatch(/k-sheet-up-exit[^;]*forwards;/)
    expect(motionCss).toMatch(/k-sheet-right-exit[^;]*forwards;/)
    expect(motionCss).toMatch(/k-sheet-center-exit[^;]*forwards;/)

    // reduced-motion 同时重置 transform 与独立 CSS scale
    const reducedBlock = motionCss.slice(motionCss.indexOf('@media (prefers-reduced-motion: reduce)'))
    expect(reducedBlock).toContain('transform: none !important;')
    expect(reducedBlock).toContain('scale: none !important;')
  })

  it('P0 回归：KSheet 手机端下拉手柄实时更新内容位移与遮罩透明度，超阈值关闭、未超阈值回弹', async () => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 })
    const open = ref(true)
    mount(
      defineComponent({
        setup() {
          return () =>
            h(
              KSheet,
              {
                open: open.value,
                title: '下拉测试',
                'data-testid': 'drag-sheet',
                'onUpdate:open': (v: boolean) => {
                  open.value = v
                },
              },
              () => h('p', '内容'),
            )
        },
      }),
    )

    await nextTick()
    await nextTick()

    const handle = document.querySelector<HTMLElement>('[data-testid="sheet-drag-handle"]')!
    const content = document.querySelector<HTMLElement>('[data-testid="drag-sheet"]')!
    const overlay = document.querySelector<HTMLElement>('.k-sheet-overlay')!
    expect(handle).toBeTruthy()
    expect(content).toBeTruthy()
    expect(overlay).toBeTruthy()

    const makeTouchEvent = (type: string, clientY: number) => {
      const evt = new Event(type, { bubbles: true, cancelable: true })
      Object.defineProperty(evt, 'touches', { value: [{ clientY }] })
      return evt
    }

    // 轻拉 50px（低于 88px 阈值）：应更新内联 transform 和遮罩 opacity，松手后复位且不关闭
    handle.dispatchEvent(makeTouchEvent('touchstart', 100))
    handle.dispatchEvent(makeTouchEvent('touchmove', 150))
    await nextTick()

    expect(content.style.transform).toBe('translate3d(0, 50px, 0)')
    expect(Number(overlay.style.opacity)).toBeCloseTo(1 - 50 / 320, 2)

    handle.dispatchEvent(new Event('touchend', { bubbles: true }))
    await nextTick()
    expect(open.value).toBe(true)
    expect(content.style.transform).toBe('')

    // 下拉 120px（超过 88px 阈值）：松手触发关闭
    handle.dispatchEvent(makeTouchEvent('touchstart', 100))
    handle.dispatchEvent(makeTouchEvent('touchmove', 220))
    await nextTick()
    expect(content.style.transform).toBe('translate3d(0, 120px, 0)')

    handle.dispatchEvent(new Event('touchend', { bubbles: true }))
    await nextTick()
    expect(open.value).toBe(false)
  })

  it('P1 回归：KSegmented 与 KTabs 在挂载前卸载不泄漏 ResizeObserver/rAF，隐藏再显示时重置 animated 避免从 0 滑动', async () => {
    const observed: Array<{ disconnect: ReturnType<typeof vi.fn>; cb: ResizeObserverCallback }> = []
    class FakeResizeObserver {
      disconnect = vi.fn()
      observe = vi.fn()
      unobserve = vi.fn()
      constructor(cb: ResizeObserverCallback) {
        observed.push({ disconnect: this.disconnect, cb })
      }
    }
    vi.stubGlobal('ResizeObserver', FakeResizeObserver)

    let nextRafId = 1
    const rafQueue = new Map<number, FrameRequestCallback>()
    const cancelRafSpy = vi.fn((id: number) => {
      rafQueue.delete(id)
    })
    vi.stubGlobal(
      'requestAnimationFrame',
      vi.fn((cb: FrameRequestCallback) => {
        const id = nextRafId++
        rafQueue.set(id, cb)
        return id
      }),
    )
    vi.stubGlobal('cancelAnimationFrame', cancelRafSpy)

    // 1. 在 nextTick flush 前立即卸载：不应创建 ResizeObserver
    mount(
      defineComponent({
        setup() {
          return () =>
            h('div', [
              h(KSegmented, {
                modelValue: 'a',
                options: [
                  { label: 'A', value: 'a' },
                  { label: 'B', value: 'b' },
                ],
              }),
              h(KTabs, {
                modelValue: 'x',
                items: [
                  { key: 'x', label: 'X' },
                  { key: 'y', label: 'Y' },
                ],
              }),
            ])
        },
      }),
    )
    unmountCurrent()
    await nextTick()
    expect(observed).toHaveLength(0)

    // 2. 正常挂载 -> 显示 -> 隐藏(offsetWidth=0) -> 再显示：隐藏时重置 animated，卸载取消 pending rAF
    const mode = ref('a')
    const tab = ref('x')
    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h('div', [
              h(KSegmented, {
                modelValue: mode.value,
                options: [
                  { label: 'A', value: 'a' },
                  { label: 'B', value: 'b' },
                ],
              }),
              h(KTabs, {
                modelValue: tab.value,
                items: [
                  { key: 'x', label: 'X' },
                  { key: 'y', label: 'Y' },
                ],
              }),
            ])
        },
      }),
    )
    await nextTick()
    expect(observed).toHaveLength(2)

    const segBtn = root.querySelector<HTMLElement>('button[data-state="on"]')!
    const tabBtn = root.querySelector<HTMLElement>('[role="tab"][data-state="active"]')!
    const segPill = root.querySelector<HTMLElement>('[data-testid="k-segmented-pill"]')!
    const tabInd = root.querySelector<HTMLElement>('[data-testid="k-tabs-indicator"]')!

    let segWidth = 60
    let tabWidth = 72
    Object.defineProperty(segBtn, 'offsetLeft', { configurable: true, get: () => 4 })
    Object.defineProperty(segBtn, 'offsetWidth', { configurable: true, get: () => segWidth })
    Object.defineProperty(tabBtn, 'offsetLeft', { configurable: true, get: () => 8 })
    Object.defineProperty(tabBtn, 'offsetWidth', { configurable: true, get: () => tabWidth })
    Object.defineProperty(tabBtn, 'offsetTop', { configurable: true, get: () => 0 })
    Object.defineProperty(tabBtn, 'offsetHeight', { configurable: true, get: () => 36 })

    // 首次可见测量 -> 安排 rAF 开启 animated
    observed.forEach((o) => o.cb([], {} as ResizeObserver))
    await nextTick()
    expect(segPill.classList.contains('k-sliding-pill-animated')).toBe(false)
    expect(tabInd.classList.contains('k-sliding-pill-animated')).toBe(false)

    // 执行 rAF -> 开启 animated
    for (const [id, cb] of Array.from(rafQueue.entries())) {
      rafQueue.delete(id)
      cb(16)
    }
    await nextTick()
    expect(segPill.classList.contains('k-sliding-pill-animated')).toBe(true)
    expect(tabInd.classList.contains('k-sliding-pill-animated')).toBe(true)

    // 容器隐藏 (offsetWidth=0) -> 必须重置 animated=false
    segWidth = 0
    tabWidth = 0
    observed.forEach((o) => o.cb([], {} as ResizeObserver))
    await nextTick()
    expect(segPill.classList.contains('k-sliding-pill-animated')).toBe(false)
    expect(tabInd.classList.contains('k-sliding-pill-animated')).toBe(false)

    // 再次显示 -> 首帧先无动画吸附到新位置，待 rAF 才开启；此时卸载应 cancelAnimationFrame
    segWidth = 60
    tabWidth = 72
    observed.forEach((o) => o.cb([], {} as ResizeObserver))
    await nextTick()
    expect(segPill.classList.contains('k-sliding-pill-animated')).toBe(false)
    expect(tabInd.classList.contains('k-sliding-pill-animated')).toBe(false)
    expect(rafQueue.size).toBe(2)

    unmountCurrent()
    expect(cancelRafSpy).toHaveBeenCalledTimes(2)
    expect(observed[0]!.disconnect).toHaveBeenCalledTimes(1)
    expect(observed[1]!.disconnect).toHaveBeenCalledTimes(1)
  })

  it('P2 回归：TodayView FLIP 列表绑定 after-leave/leave-cancelled 清理，k-collapse 不直接包裹 TransitionGroup', async () => {
    const todayVue = await readLocalText('../views/TodayView.vue')
    expect(todayVue).toContain('@after-leave="onCleanListLeave"')
    expect(todayVue).toContain('@leave-cancelled="onCleanListLeave"')
    expect(todayVue).toMatch(/<Transition name="k-collapse">\s*<div v-if="showDone"/)
  })
})
