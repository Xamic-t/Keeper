/**
 * 助理气泡里"动作 → 展示"的纯逻辑。
 *
 * 抽出来单独放，是因为这段最容易被改出界面 bug：
 * 动作没成功却给了个跳转链接、或者建了事件却把人带去待办页。
 * 放在 .vue 里就只能在浏览器里点着看，抽出来能被 Vitest 直接钉住。
 */

import type { AssistantAction } from '@/api/types'

export interface ActionDisplay {
  /** 气泡左侧的图标 */
  icon: string
  /** 成功/失败的文案配色由调用方决定，这里只给语义 */
  tone: 'ok' | 'failed'
  /** 成功时点去哪儿；失败时为 null */
  link: { label: string; to: string } | null
}

/** 每类动作成功后该把用户带到哪儿。带错地方比不带更糟。 */
const LINKS: Record<string, { label: string; to: string }> = {
  create_todo: { label: '去看待办', to: '/todos' },
  create_event: { label: '去看日历', to: '/calendar' },
  add_fact: { label: '去确认', to: '/confirm' },
}

const ICONS: Record<string, string> = {
  create_todo: '☑',
  create_event: '▦',
  add_fact: '✓',
}

export function describeAction(action: AssistantAction): ActionDisplay {
  if (!action.ok) {
    return { icon: '·', tone: 'failed', link: null }
  }
  return {
    icon: ICONS[action.type] ?? '✓',
    tone: 'ok',
    link: LINKS[action.type] ?? null,
  }
}

/** 动作失败时给用户看的一句话。后端给了 reason 就用后端的。 */
export function failureText(action: AssistantAction): string {
  return action.reason?.trim() || '没做成'
}

/** Harness 执行过程时间线上的一步。 */
export interface TimelineStep {
  tool: string
  label: string
  /** 这次工具 HTTP 调用通没通 */
  ok?: boolean
  /** 写动作业务上成没成；读工具没有这个字段，为 null */
  businessOk?: boolean | null
  /** 业务失败时的人话原因（"没认出「张三」"） */
  reason?: string | null
  summary: string
}

/**
 * 这一步在时间线上该显示成 ✓ / × / ·（2026-11-05）。
 *
 * 写工具会正常返回 HTTP 200 + `{ok: false, reason: "没认出张三"}`：
 * 只看 `ok` 会把失败动作显示成 ✓。所以有 `businessOk` 就以它为准，
 * 读工具没有这个字段才退回 `ok`。
 */
export function stepOutcome(step: TimelineStep): 'ok' | 'failed' | 'pending' {
  const effective = typeof step.businessOk === 'boolean' ? step.businessOk : step.ok
  if (effective === undefined) return 'pending'
  return effective ? 'ok' : 'failed'
}

/** 时间线左侧那个符号，模板里不用再写嵌套三元。 */
export function stepMark(step: TimelineStep): string {
  const outcome = stepOutcome(step)
  return outcome === 'failed' ? '×' : outcome === 'ok' ? '✓' : '·'
}
