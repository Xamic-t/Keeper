import { describe, expect, it } from 'vitest'

import {
  auditActionLabel,
  badCaseStatusMeta,
  formatCurrencyCny,
  formatDelta,
  formatMs,
  formatNumber,
  formatPercent,
  formatRelative,
  formatTtlCountdown,
  hasVetoFailure,
  isEmptyAccount,
  quadrantMeta,
  roleLabel,
  shortHash,
  signoffMeta,
  statusLabel,
  suiteLabel,
  summarizeConfigSnapshot,
} from '@/lib/adminFormat'

describe('formatNumber', () => {
  it('按中文习惯加千分位', () => {
    expect(formatNumber(1234)).toBe('1,234')
  })

  it('空值当 0，不要显示 undefined', () => {
    expect(formatNumber(null)).toBe('0')
    expect(formatNumber(undefined)).toBe('0')
  })
})

describe('formatRelative', () => {
  const now = new Date('2026-11-03T12:00:00+08:00')

  it('没有登录过就说"还没用过"，不要空着', () => {
    expect(formatRelative(null, now)).toBe('还没用过')
  })

  it('一分钟内算刚刚', () => {
    expect(formatRelative('2026-11-03T11:59:30+08:00', now)).toBe('刚刚')
  })

  it('分钟 / 小时 / 天 三档', () => {
    expect(formatRelative('2026-11-03T11:48:00+08:00', now)).toBe('12 分钟前')
    expect(formatRelative('2026-11-03T09:00:00+08:00', now)).toBe('3 小时前')
    expect(formatRelative('2026-11-01T12:00:00+08:00', now)).toBe('2 天前')
  })

  it('超过 30 天直接给日期，别写"5 周前"', () => {
    expect(formatRelative('2026-10-01T12:00:00+08:00', now)).toBe('2026-10-01')
  })

  it('时间在未来（时区/时钟偏差）也不显示负数', () => {
    expect(formatRelative('2026-11-03T13:00:00+08:00', now)).toBe('刚刚')
  })

  it('字符串坏了不崩，给一句能看懂的话', () => {
    expect(formatRelative('not-a-date', now)).toBe('时间坏了')
  })
})

describe('roleLabel / statusLabel', () => {
  it('库里英文，界面说人话', () => {
    expect(roleLabel('owner')).toBe('管理员')
    expect(roleLabel('member')).toBe('成员')
    expect(statusLabel(true)).toBe('正常')
    expect(statusLabel(false)).toBe('已停用')
  })
})

describe('isEmptyAccount', () => {
  it('全 0 视为"还没用过"——后台要能一眼看出空账号', () => {
    expect(isEmptyAccount({ persons: 0, facts: 0, chat_messages: 0 })).toBe(true)
    expect(isEmptyAccount({ persons: 0, facts: 1 })).toBe(false)
  })
})

describe('v1.1.0 adminHub formatters', () => {
  it('formatCurrencyCny 区分普通金额与极小非零金额', () => {
    expect(formatCurrencyCny(0)).toBe('¥0.00')
    expect(formatCurrencyCny(0.259)).toBe('¥0.26')
    expect(formatCurrencyCny(0.0023)).toBe('¥0.0023')
    expect(formatCurrencyCny(null)).toBe('—')
  })

  it('formatPercent 与 formatDelta 输出清晰符号', () => {
    expect(formatPercent(0.9286)).toBe('92.9%')
    expect(formatPercent(null)).toBe('—')
    expect(formatDelta(0.15, { isPercentRatio: true })).toBe('+15.0%')
    expect(formatDelta(-0.04, { isPercentRatio: true })).toBe('-4.0%')
    expect(formatDelta(0, { isPercentRatio: true })).toBe('0.0%')
    expect(formatDelta(-120, { suffix: 'ms' })).toBe('-120ms')
  })

  it('formatMs 自动切换 ms 与 s', () => {
    expect(formatMs(420)).toBe('420ms')
    expect(formatMs(1250)).toBe('1.25s')
    expect(formatMs(null)).toBe('—')
  })

  it('formatTtlCountdown 支持天/小时/过期状态', () => {
    const now = new Date('2026-12-24T12:00:00Z')
    expect(formatTtlCountdown('2026-12-23T12:00:00Z', now)).toEqual({
      label: '已过期',
      expired: true,
      urgent: true,
    })
    expect(formatTtlCountdown('2026-12-24T14:30:00Z', now)).toEqual({
      label: '剩 02:30',
      expired: false,
      urgent: true,
    })
    expect(formatTtlCountdown('2026-12-26T15:00:00Z', now)).toEqual({
      label: '剩 2 天 3 小时',
      expired: false,
      urgent: true,
    })
    expect(formatTtlCountdown('2027-01-20T12:00:00Z', now)).toEqual({
      label: '剩 27 天',
      expired: false,
      urgent: false,
    })
  })

  it('状态标签、套件名、短哈希与 config 摘要提取', () => {
    expect(shortHash('abcdef1234567890')).toBe('abcdef12')
    expect(suiteLabel('rag')).toBe('RAG 检索')
    expect(signoffMeta('approved').label).toBe('已通过')
    expect(badCaseStatusMeta('ignored').label).toBe('已忽略')
    expect(quadrantMeta('regression').tone).toBe('seal')
    expect(auditActionLabel('support_inspect')).toBe('只读排障查阅')
    expect(
      summarizeConfigSnapshot({
        prompt_version: 'v8',
        llm_model: 'deepseek-chat',
        embedding_mode: 'live',
        embedding_model: 'BAAI/bge-m3',
        rerank_enabled: false,
        persona_tags_enabled: true,
        k: 3,
      }),
    ).toEqual([
      'Prompt v8',
      'deepseek-chat',
      'Emb:live(BAAI/bge-m3)',
      'Rerank:关',
      '标签加权:开',
      'k=3',
    ])
  })

  it('hasVetoFailure 正确识别禁忌违规与门禁失败', () => {
    expect(hasVetoFailure({ gate_passed: false })).toBe(true)
    expect(hasVetoFailure({ taboo_violation_rate: 0.05 })).toBe(true)
    expect(hasVetoFailure({ veto_count: 1 })).toBe(true)
    expect(hasVetoFailure({ gate_passed: true, taboo_violation_rate: 0, veto_count: 0 })).toBe(false)
  })
})
