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
  // 批次 4：独立往来页上线后直接落到 /ledger
  create_ledger: { label: '去看往来', to: '/ledger' },
}

const ICONS: Record<string, string> = {
  create_todo: '☑',
  create_event: '▦',
  add_fact: '✓',
  create_ledger: '¥',
  product_import: '⊞',
  chat_ingest: '✓',
}

export function describeAction(action: AssistantAction): ActionDisplay {
  if (!action.ok) {
    return { icon: '·', tone: 'failed', link: null }
  }
  if (action.type === 'product_import') {
    const batchId =
      action.meta && typeof action.meta.batch_id === 'string' ? action.meta.batch_id.trim() : ''
    return {
      icon: ICONS.product_import,
      tone: 'ok',
      link: {
        label: '去产品页审核',
        to: batchId ? `/products?review_batch=${encodeURIComponent(batchId)}` : '/products',
      },
    }
  }
  if (action.type === 'chat_ingest') {
    const pendingCount =
      action.meta && typeof action.meta.pending_count === 'number' ? action.meta.pending_count : 0
    const rawId =
      action.meta && typeof action.meta.raw_input_id === 'number'
        ? action.meta.raw_input_id
        : action.ref_id
    return {
      icon: ICONS.chat_ingest,
      tone: 'ok',
      link:
        pendingCount > 0
          ? { label: '去确认', to: rawId ? `/confirm?raw_input_id=${rawId}` : '/confirm' }
          : { label: '查看投喂记录', to: '/ingest' },
    }
  }
  if (action.type === 'add_fact' && action.meta && typeof action.meta.raw_input_id === 'number') {
    return {
      icon: ICONS.add_fact,
      tone: 'ok',
      link: { label: '去确认', to: `/confirm?raw_input_id=${action.meta.raw_input_id}` },
    }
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

/**
 * 进行中的一步该怎么说（2026-12-09，`docs/50` A1）。
 *
 * 用户的原话是「执行过程要边跑边写：Agent 在找人、在读待办，一步步显示」。
 * 之前时间线只有工具名（「找人」），看不出**在找谁**；这里把入参里
 * 最有信息量的那个值拼进去，一句人话交代"它现在在干嘛"。
 */
const STEP_VERBS: Record<string, string> = {
  keeper_today: '在读今日待办',
  keeper_find_person: '在找人',
  keeper_person: '在读档案',
  keeper_facts: '在读事实',
  keeper_ledger: '在读往来',
  keeper_search: '在检索资料',
  keeper_products: '在查在售产品',
  keeper_recommendations: '在查推品建议',
  keeper_temperature: '在查关系温度',
  product_import_stage: '在解析商品清单',
  chat_ingest: '在抽取聊天材料',
  keeper_create_todo: '在建待办',
  keeper_create_event: '在建事件',
  keeper_add_fact: '在记事实',
  keeper_create_ledger: '在记往来',
}

/** 入参里第一个有值的关键字段（不带标签），用来拼「在找人：小赵」。 */
export function primaryArg(args: Record<string, unknown> | null | undefined): string {
  if (!args || typeof args !== 'object') return ''
  for (const key of ARG_ORDER) {
    const value = args[key]
    if (value === undefined || value === null || value === '') continue
    return String(value)
  }
  return ''
}

/** 一步的标题：「在找人：小赵」；认不出的工具退回后端给的中文标签。 */
export function stepTitle(step: TimelineStep): string {
  const verb = STEP_VERBS[step.tool] || step.label || step.tool || '在做一步'
  const arg = primaryArg(step.args)
  return arg ? `${verb}：${arg}` : verb
}

/**
 * 一轮结束后那行摘要：「查了 3 个工具 · 2.4 秒」。
 *
 * 秒数只有走流式才有（降级 / 历史没有计时），没有就只说工具数，
 * 不编一个 0 秒出来。
 */
export function stepsSummary(steps: TimelineStep[], seconds?: number | null): string {
  const count = steps.length
  if (!count) return ''
  const head = `查了 ${count} 个工具`
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return head
  return `${head} · ${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} 秒`
}

