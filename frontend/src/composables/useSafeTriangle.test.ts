import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { effectScope, ref } from 'vue'

import {
  getSafeTriangleVertices,
  inferPopoverSide,
  isMovingTowardTarget,
  isPointInRect,
  isPointInTriangle,
  useSafeTriangle,
  type RectLike,
} from './useSafeTriangle'

describe('useSafeTriangle 纯几何算法', () => {
  it('isPointInTriangle 正确判断内部、边上、外部与退化三角形', () => {
    const a = { x: 0, y: 0 }
    const b = { x: 100, y: 0 }
    const c = { x: 0, y: 100 }

    expect(isPointInTriangle({ x: 20, y: 20 }, a, b, c)).toBe(true)
    expect(isPointInTriangle({ x: 50, y: 0 }, a, b, c)).toBe(true) // 边上
    expect(isPointInTriangle({ x: 60, y: 60 }, a, b, c)).toBe(false)
    expect(isPointInTriangle({ x: -1, y: 10 }, a, b, c)).toBe(false)

    // 退化共线三角形返回 false
    expect(
      isPointInTriangle(
        { x: 5, y: 0 },
        { x: 0, y: 0 },
        { x: 10, y: 0 },
        { x: 20, y: 0 },
      ),
    ).toBe(false)
  })

  it('isPointInRect 正确支持 padding', () => {
    const rect: RectLike = { left: 100, top: 50, right: 200, bottom: 150 }
    expect(isPointInRect({ x: 150, y: 100 }, rect)).toBe(true)
    expect(isPointInRect({ x: 96, y: 100 }, rect, 0)).toBe(false)
    expect(isPointInRect({ x: 96, y: 100 }, rect, 6)).toBe(true)
  })

  it('inferPopoverSide 正确推断四向位置', () => {
    const rect: RectLike = { left: 200, top: 100, right: 400, bottom: 260 }
    expect(inferPopoverSide({ x: 150, y: 180 }, rect)).toBe('right')
    expect(inferPopoverSide({ x: 450, y: 180 }, rect)).toBe('left')
    expect(inferPopoverSide({ x: 300, y: 60 }, rect)).toBe('bottom')
    expect(inferPopoverSide({ x: 300, y: 310 }, rect)).toBe('top')
  })

  it('getSafeTriangleVertices 生成右侧浮层安全三角顶点并扩展 padding', () => {
    const anchor = { x: 100, y: 150 }
    const rect: RectLike = { left: 200, top: 100, right: 360, bottom: 260 }
    const [a, b, c] = getSafeTriangleVertices(anchor, rect, 'right', 8)
    expect(a).toEqual(anchor)
    expect(b).toEqual({ x: 200, y: 92 })
    expect(c).toEqual({ x: 200, y: 268 })
  })

  it('isMovingTowardTarget 允许斜向移动进入浮层，拒绝反向偏离', () => {
    const anchor = { x: 100, y: 150 }
    const rect: RectLike = { left: 200, top: 80, right: 360, bottom: 280 }

    // 斜向右下通往浮层 -> 安全
    expect(isMovingTowardTarget({ x: 150, y: 180 }, anchor, rect, { side: 'right', padding: 6 })).toBe(true)
    // 斜向右上通往浮层 -> 安全
    expect(isMovingTowardTarget({ x: 160, y: 115 }, anchor, rect, { side: 'right', padding: 6 })).toBe(true)
    // 已经进入浮层内部 -> 安全
    expect(isMovingTowardTarget({ x: 240, y: 160 }, anchor, rect, { side: 'right', padding: 6 })).toBe(true)
    // 向左远离浮层 -> 关闭
    expect(isMovingTowardTarget({ x: 80, y: 150 }, anchor, rect, { side: 'right', padding: 6 })).toBe(false)
    // 垂直远远偏出三角走廊 -> 关闭
    expect(isMovingTowardTarget({ x: 120, y: 320 }, anchor, rect, { side: 'right', padding: 6 })).toBe(false)
  })
})

describe('useSafeTriangle Vue composable', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  function makeElementWithRect(rect: RectLike): HTMLElement {
    const el = document.createElement('div')
    el.getBoundingClientRect = () =>
      ({
        ...rect,
        width: rect.right - rect.left,
        height: rect.bottom - rect.top,
        x: rect.left,
        y: rect.top,
        toJSON: () => ({}),
      }) as DOMRect
    return el
  }

  it('在安全三角内移动时保持打开，进入浮层后解除关闭计时', () => {
    const onClose = vi.fn()
    const targetEl = makeElementWithRect({ left: 200, top: 100, right: 380, bottom: 260 })
    const targetRef = ref<HTMLElement | null>(targetEl)

    const scope = effectScope()
    const api = scope.run(() =>
      useSafeTriangle({
        targetRef,
        side: 'right',
        graceMs: 300,
        onClose,
      }),
    )!

    api.startTracking({ x: 100, y: 160 })
    expect(api.isInSafeZone.value).toBe(true)

    // 斜向移动中（150ms 后仍在三角内）
    vi.advanceTimersByTime(150)
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 150, clientY: 190 }))
    expect(onClose).not.toHaveBeenCalled()
    expect(api.isInSafeZone.value).toBe(true)

    // 再过 150ms 进入浮层内部 -> 停止追踪，不会关闭
    vi.advanceTimersByTime(150)
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 220, clientY: 180 }))
    expect(api.isInSafeZone.value).toBe(false)

    vi.advanceTimersByTime(1000)
    expect(onClose).not.toHaveBeenCalled()

    scope.stop()
  })

  it('移出安全三角区时立即关闭，停留超时也会自动关闭', () => {
    const onClose = vi.fn()
    const targetEl = makeElementWithRect({ left: 200, top: 100, right: 380, bottom: 260 })
    const targetRef = ref<HTMLElement | null>(targetEl)

    const scope = effectScope()
    const api = scope.run(() =>
      useSafeTriangle({
        targetRef,
        side: 'right',
        graceMs: 250,
        onClose,
      }),
    )!

    // 场景 1：偏离三角区立即关闭
    api.startTracking({ x: 100, y: 160 })
    window.dispatchEvent(new MouseEvent('mousemove', { clientX: 70, clientY: 160 }))
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(api.isInSafeZone.value).toBe(false)

    // 场景 2：在三角内悬停不动超过 graceMs 自动关闭
    api.startTracking({ x: 100, y: 160 })
    vi.advanceTimersByTime(250)
    expect(onClose).toHaveBeenCalledTimes(2)

    scope.stop()
  })
})
