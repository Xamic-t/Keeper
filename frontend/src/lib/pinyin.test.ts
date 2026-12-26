import { describe, expect, it } from 'vitest'

import {
  buildHighlightSpans,
  getCharInitials,
  matchPinyinInitials,
  toPinyinInitials,
} from './pinyin'

describe('pinyin initial matcher & highlight spans', () => {
  it('maps common Chinese characters and ASCII to pinyin initials', () => {
    expect(toPinyinInitials('王姐')).toBe('wj')
    expect(toPinyinInitials('张老板')).toBe('zlb')
    expect(toPinyinInitials('李总VIP')).toBe('lzvip')
    expect(getCharInitials('他')).toContain('t')
    expect(getCharInitials('七')).toContain('q')
    expect(getCharInitials('大')).toContain('d')
    expect(getCharInitials('夕')).toContain('x')
    expect(getCharInitials('阿')).toContain('a')
  })

  it('supports multi-reading polyphonic surnames', () => {
    expect(matchPinyinInitials('曾哥', 'zg').matched).toBe(true)
    expect(matchPinyinInitials('曾哥', 'cg').matched).toBe(true)
    expect(matchPinyinInitials('单姐', 'sj').matched).toBe(true)
    expect(matchPinyinInitials('单姐', 'dj').matched).toBe(true)
  })

  it('matches exact substring, contiguous initials, and subsequence fallback', () => {
    const exact = matchPinyinInitials('王姐（上海）', '上海')
    expect(exact.matched).toBe(true)
    expect(exact.matchType).toBe('exact')
    expect(exact.ranges).toEqual([[3, 5]])

    const pinyin = matchPinyinInitials('王姐（上海）', 'wj')
    expect(pinyin.matched).toBe(true)
    expect(pinyin.matchType).toBe('pinyin')
    expect(pinyin.ranges).toEqual([[0, 2]])

    const subseq = matchPinyinInitials('王大总', 'wz')
    expect(subseq.matched).toBe(true)
    expect(subseq.matchType).toBe('pinyin')
    expect(subseq.ranges).toEqual([
      [0, 1],
      [2, 3],
    ])

    expect(matchPinyinInitials('王姐', 'xyz').matched).toBe(false)
  })

  it('builds lossless highlight spans for template rendering', () => {
    const spans = buildHighlightSpans('张老板VIP', 'lb')
    expect(spans).toEqual([
      { text: '张', highlight: false },
      { text: '老板', highlight: true },
      { text: 'VIP', highlight: false },
    ])
    expect(spans.map((s) => s.text).join('')).toBe('张老板VIP')

    expect(buildHighlightSpans('王姐', '')).toEqual([{ text: '王姐', highlight: false }])
    expect(buildHighlightSpans('王姐', 'zz')).toEqual([{ text: '王姐', highlight: false }])
  })
})
