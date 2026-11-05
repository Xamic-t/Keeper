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
  // 往来挂在人身上，没有独立列表页；落到人列表是最近的有效落点
  // （`ref_id` 是 ledger.id，拼不出 /persons/:id，别拿它硬凑）。
  create_ledger: { label: '去看往来', to: '/persons' },
}

const ICONS: Record<string, string> = {
  create_todo: '☑',
  create_event: '▦',
  add_fact: '✓',
  create_ledger: '¥',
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
  /** 与 tool_result 配对的 id（并发工具不会错配） */
  callId?: string | null
  /** 这一步耗时（毫秒）；降级路径没有，留空 */
  ms?: number | null
  /** 工具入参，用来显示「给谁 / 多少钱 / 哪天」 */
  args?: Record<string, unknown> | null
}

/** 参数里挑哪几个给人看、以及怎么叫它们。顺序即显示顺序。 */
const ARG_LABELS: Record<string, string> = {
  person: '人',
  keyword: '找',
  q: '查',
  title: '标题',
  content: '内容',
  amount: '金额',
  occurred_on: '日期',
  due_on: '截止',
  event_type: '类型',
  direction: '方向',
  kind: '类型',
  category: '类别',
}

const ARG_ORDER = [
  'person',
  'keyword',
  'q',
  'title',
  'content',
  'amount',
  'occurred_on',
  'due_on',
  'event_type',
  'direction',
  'kind',
  'category',
]

/**
 * 把工具入参压成一行人话（docs/40 M9）。
 *
 * 之前 `tool_call.args` 前端直接丢了，时间线上只有「找人」两个字，
 * 用户看不到模型到底拿谁、多少钱去查。这里只挑有意义的几个字段、最多 3 个，
 * 不把整包 JSON 糊到界面上（里面可能有内部字段）。
 */
export function describeArgs(args: Record<string, unknown> | null | undefined): string {
  if (!args || typeof args !== 'object') return ''
  const parts: string[] = []
  for (const key of ARG_ORDER) {
    const value = args[key]
    if (value === undefined || value === null || value === '') continue
    parts.push(`${ARG_LABELS[key] ?? key}:${String(value)}`)
    if (parts.length >= 3) break
  }
  return parts.join(' · ')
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
