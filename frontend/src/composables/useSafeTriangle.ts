import { onScopeDispose, readonly, ref, type Ref } from 'vue'

export interface Point {
  x: number
  y: number
}

export interface RectLike {
  left: number
  top: number
  right: number
  bottom: number
}

export type PopoverSide = 'right' | 'left' | 'bottom' | 'top'

const EPSILON = 1e-6

function cross(o: Point, a: Point, b: Point): number {
  return (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x)
}

/**
 * 纯几何判定：点 p 是否位于三角形 (a, b, c) 内部或边上。
 * 退化三角形（面积为 0）返回 false。
 */
export function isPointInTriangle(p: Point, a: Point, b: Point, c: Point): boolean {
  const area2 = Math.abs(cross(a, b, c))
  if (area2 < EPSILON) return false

  const d1 = cross(p, a, b)
  const d2 = cross(p, b, c)
  const d3 = cross(p, c, a)

  const hasNeg = d1 < -EPSILON || d2 < -EPSILON || d3 < -EPSILON
  const hasPos = d1 > EPSILON || d2 > EPSILON || d3 > EPSILON

  return !(hasNeg && hasPos)
}

/**
 * 纯几何判定：点 p 是否在矩形（支持外扩 padding）内。
 */
export function isPointInRect(p: Point, rect: RectLike, padding = 0): boolean {
  return (
    p.x >= rect.left - padding &&
    p.x <= rect.right + padding &&
    p.y >= rect.top - padding &&
    p.y <= rect.bottom + padding
  )
}

/**
 * 根据指针离开点与浮层矩形的相对位置，推断浮层所在方向。
 */
export function inferPopoverSide(anchor: Point, targetRect: RectLike): PopoverSide {
  if (anchor.x < targetRect.left) return 'right'
  if (anchor.x > targetRect.right) return 'left'
  if (anchor.y < targetRect.top) return 'bottom'
  if (anchor.y > targetRect.bottom) return 'top'

  // anchor 落于矩形内部或边上时，取最近边方向
  const distLeft = Math.abs(anchor.x - targetRect.left)
  const distRight = Math.abs(anchor.x - targetRect.right)
  const distTop = Math.abs(anchor.y - targetRect.top)
  const distBottom = Math.abs(anchor.y - targetRect.bottom)
  const minDist = Math.min(distLeft, distRight, distTop, distBottom)
  if (minDist === distLeft) return 'right'
  if (minDist === distRight) return 'left'
  if (minDist === distTop) return 'bottom'
  return 'top'
}

/**
 * 计算 Safe Triangle 的三个顶点：[鼠标离开锚点, 目标浮层近边角 A, 目标浮层近边角 B]。
 */
export function getSafeTriangleVertices(
  anchor: Point,
  targetRect: RectLike,
  side?: PopoverSide,
  padding = 6,
): [Point, Point, Point] {
  const resolvedSide = side ?? inferPopoverSide(anchor, targetRect)
  switch (resolvedSide) {
    case 'right':
      return [
        anchor,
        { x: targetRect.left, y: targetRect.top - padding },
        { x: targetRect.left, y: targetRect.bottom + padding },
      ]
    case 'left':
      return [
        anchor,
        { x: targetRect.right, y: targetRect.top - padding },
        { x: targetRect.right, y: targetRect.bottom + padding },
      ]
    case 'bottom':
      return [
        anchor,
        { x: targetRect.left - padding, y: targetRect.top },
        { x: targetRect.right + padding, y: targetRect.top },
      ]
    case 'top':
      return [
        anchor,
        { x: targetRect.left - padding, y: targetRect.bottom },
        { x: targetRect.right + padding, y: targetRect.bottom },
      ]
  }
}

/**
 * 判断指针是否正处于通向目标浮层的安全走廊（目标浮层内或 Safe Triangle 内）。
 */
export function isMovingTowardTarget(
  cursor: Point,
  anchor: Point,
  targetRect: RectLike,
  opts?: { side?: PopoverSide; padding?: number },
): boolean {
  const padding = opts?.padding ?? 6
  if (isPointInRect(cursor, targetRect, Math.min(padding, 2))) return true
  const [a, b, c] = getSafeTriangleVertices(anchor, targetRect, opts?.side, padding)
  return isPointInTriangle(cursor, a, b, c)
}

export interface UseSafeTriangleOptions {
  /** 悬浮目标浮层（子菜单 / 日历预览 Popover）的 DOM ref */
  targetRef: Ref<HTMLElement | null>
  /** 可选触发元素 ref（用于回移到触发器时免关闭） */
  triggerRef?: Ref<HTMLElement | null>
  /** 显式指定浮层相对触发器的方向，不传则按几何位置自动推断 */
  side?: Ref<PopoverSide | undefined> | PopoverSide
  /** 三角区边缘冗余像素，默认 8px 容忍斜向手抖 */
  padding?: number
  /** 指针停留在安全走廊内但未进入浮层时的最长保活毫秒数，默认 320ms */
  graceMs?: number
  /** 离开安全区或超时后的关闭回调 */
  onClose: () => void
}

/**
 * Apple / macOS 风格 Safe Triangle（安全三角区）悬停保护：
 * 当鼠标从触发项斜向移动到预览浮层/子菜单时，形成三角走廊防止路过相邻元素导致浮层闪烁关闭。
 */
export function useSafeTriangle(options: UseSafeTriangleOptions) {
  const padding = options.padding ?? 8
  const graceMs = options.graceMs ?? 320

  const isInSafeZone = ref(false)
  let anchor: Point | null = null
  let tracking = false
  let graceTimer: ReturnType<typeof setTimeout> | null = null

  function resolveSide(): PopoverSide | undefined {
    const raw = options.side
    if (raw && typeof raw === 'object' && 'value' in raw) return raw.value
    return raw
  }

  function clearGraceTimer() {
    if (graceTimer !== null) {
      clearTimeout(graceTimer)
      graceTimer = null
    }
  }

  function stopTracking() {
    clearGraceTimer()
    if (tracking && typeof window !== 'undefined') {
      window.removeEventListener('mousemove', onMouseMove)
    }
    tracking = false
    anchor = null
    isInSafeZone.value = false
  }

  function closeNow() {
    stopTracking()
    options.onClose()
  }

  function armGraceTimer() {
    clearGraceTimer()
    graceTimer = setTimeout(() => {
      closeNow()
    }, graceMs)
  }

  function onMouseMove(event: MouseEvent) {
    if (!tracking || !anchor) return
    const targetEl = options.targetRef.value
    if (!targetEl) {
      closeNow()
      return
    }

    const cursor: Point = { x: event.clientX, y: event.clientY }
    const targetRect = targetEl.getBoundingClientRect()

    // 已进入目标浮层：停止追踪并保持打开
    if (isPointInRect(cursor, targetRect, 2)) {
      stopTracking()
      return
    }

    // 回到原触发元素内：取消关闭等待
    const triggerEl = options.triggerRef?.value
    if (triggerEl && isPointInRect(cursor, triggerEl.getBoundingClientRect(), 1)) {
      stopTracking()
      return
    }

    if (
      isMovingTowardTarget(cursor, anchor, targetRect, {
        side: resolveSide(),
        padding,
      })
    ) {
      isInSafeZone.value = true
      armGraceTimer()
      return
    }

    closeNow()
  }

  function startTracking(exitPoint: Point) {
    const targetEl = options.targetRef.value
    if (!targetEl) {
      closeNow()
      return
    }

    const targetRect = targetEl.getBoundingClientRect()
    if (isPointInRect(exitPoint, targetRect, 2)) {
      stopTracking()
      return
    }

    anchor = exitPoint
    isInSafeZone.value = true

    if (!tracking && typeof window !== 'undefined') {
      tracking = true
      window.addEventListener('mousemove', onMouseMove, { passive: true })
    }
    armGraceTimer()
  }

  function handleTriggerLeave(event: MouseEvent) {
    const related = event.relatedTarget as Node | null
    if (related && options.targetRef.value?.contains(related)) {
      stopTracking()
      return
    }
    startTracking({ x: event.clientX, y: event.clientY })
  }

  function handleTargetEnter() {
    stopTracking()
  }

  function handleTargetLeave(event: MouseEvent) {
    const related = event.relatedTarget as Node | null
    if (related && options.triggerRef?.value?.contains(related)) {
      stopTracking()
      return
    }
    closeNow()
  }

  onScopeDispose(() => {
    stopTracking()
  })

  return {
    isInSafeZone: readonly(isInSafeZone),
    startTracking,
    stopTracking,
    handleTriggerLeave,
    handleTargetEnter,
    handleTargetLeave,
  }
}
