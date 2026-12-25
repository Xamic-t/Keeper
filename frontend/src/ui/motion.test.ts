import { afterEach, describe, expect, it } from 'vitest'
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

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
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
    expect(btn?.className).toContain('active:scale-[0.97]')

    const chip = root.querySelector<HTMLElement>('[data-testid="tactile-chip"]')
    expect(chip?.classList.contains('k-tactile')).toBe(true)
    expect(chip?.className).toContain('active:scale-[0.97]')

    const skeleton = root.querySelector<HTMLElement>('[data-testid="k-skeleton"]')
    expect(skeleton?.classList.contains('k-skeleton-shimmer')).toBe(true)

    const sheet = document.querySelector<HTMLElement>('[data-testid="elastic-sheet"]')
    expect(sheet?.classList.contains('k-sheet-elastic')).toBe(true)
  })
})
