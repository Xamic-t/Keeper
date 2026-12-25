/**
 * 轻量零依赖中文拼音首字母匹配与高亮切分工具（v1.1.8）。
 *
 * 特点：
 *  · 零外部词库体积：优先用 `Intl.Collator('zh-Hans-CN')` 按标准拼音序二分定位首字母
 *  · 内置常见多音姓氏与高频称呼映射，支持多读音匹配（如「曾」同时命中 z / c）
 *  · 返回结构化 HighlightSpan[]，模板直接渲染 `<mark>`，严禁使用 `v-html`
 */

export interface HighlightSpan {
  text: string
  highlight: boolean
}

export interface PinyinMatchResult {
  matched: boolean
  ranges: Array<[number, number]>
  matchType: 'exact' | 'pinyin' | 'none'
}

// 23 个拼音首字母在 CLDR zh-Hans-CN 拼音序中的起始边界字
const INITIAL_BOUNDARIES: ReadonlyArray<readonly [string, string]> = [
  ['a', '啊'],
  ['b', '芭'],
  ['c', '擦'],
  ['d', '搭'],
  ['e', '蛾'],
  ['f', '发'],
  ['g', '噶'],
  ['h', '哈'],
  ['j', '击'],
  ['k', '喀'],
  ['l', '垃'],
  ['m', '妈'],
  ['n', '拿'],
  ['o', '哦'],
  ['p', '啪'],
  ['q', '期'],
  ['r', '然'],
  ['s', '撒'],
  ['t', '塌'],
  ['w', '挖'],
  ['x', '昔'],
  ['y', '压'],
  ['z', '匝'],
]

// 常见多音姓氏、边界易错字与高频联系人生僻字显式映射
const SPECIAL_INITIALS: Readonly<Record<string, readonly string[]>> = {
  // 多音姓氏与称呼
  曾: ['z', 'c'],
  单: ['s', 'd'],
  解: ['x', 'j'],
  查: ['z', 'c'],
  仇: ['q', 'c'],
  区: ['o', 'q'],
  长: ['c', 'z'],
  重: ['c', 'z'],
  乐: ['l', 'y'],
  沈: ['s'],
  翟: ['z', 'd'],
  朴: ['p'],
  柏: ['b'],
  盖: ['g'],
  秘: ['b', 'm'],
  尉: ['y', 'w'],
  覃: ['q', 't'],
  茜: ['q', 'x'],
  晟: ['s', 'c'],
  // 边界首字（第一声排在常用边界字之前的字）
  阿: ['a'],
  八: ['b'],
  巴: ['b'],
  嚓: ['c'],
  哒: ['d'],
  大: ['d'],
  婀: ['e'],
  妸: ['e'],
  鹅: ['e'],
  旮: ['g'],
  嘎: ['g'],
  讥: ['j'],
  鸡: ['j'],
  咔: ['k'],
  呐: ['n'],
  那: ['n'],
  七: ['q'],
  漆: ['q'],
  他: ['t'],
  她: ['t'],
  它: ['t'],
  夕: ['x'],
  西: ['x'],
  丫: ['y'],
  呀: ['y'],
  // 常见高频字（在非完整 ICU 环境下也可稳定兜底）
  王: ['w'],
  张: ['z'],
  李: ['l'],
  刘: ['l'],
  陈: ['c'],
  杨: ['y'],
  赵: ['z'],
  黄: ['h'],
  周: ['z'],
  吴: ['w'],
  徐: ['x'],
  孙: ['s'],
  胡: ['h'],
  朱: ['z'],
  高: ['g'],
  林: ['l'],
  何: ['h'],
  郭: ['g'],
  马: ['m'],
  罗: ['l'],
  梁: ['l'],
  宋: ['s'],
  郑: ['z'],
  谢: ['x'],
  韩: ['h'],
  唐: ['t'],
  冯: ['f'],
  于: ['y'],
  董: ['d'],
  萧: ['x'],
  程: ['c'],
  曹: ['c'],
  袁: ['y'],
  邓: ['d'],
  许: ['x'],
  傅: ['f'],
  苏: ['s'],
  卢: ['l'],
  蒋: ['j'],
  蔡: ['c'],
  贾: ['j'],
  丁: ['d'],
  魏: ['w'],
  薛: ['x'],
  叶: ['y'],
  阎: ['y'],
  余: ['y'],
  潘: ['p'],
  杜: ['d'],
  戴: ['d'],
  夏: ['x'],
  钟: ['z'],
  汪: ['w'],
  田: ['t'],
  任: ['r'],
  姜: ['j'],
  范: ['f'],
  方: ['f'],
  石: ['s'],
  姚: ['y'],
  谭: ['t'],
  廖: ['l'],
  邹: ['z'],
  熊: ['x'],
  金: ['j'],
  陆: ['l'],
  郝: ['h'],
  孔: ['k'],
  白: ['b'],
  崔: ['c'],
  康: ['k'],
  毛: ['m'],
  邱: ['q'],
  秦: ['q'],
  江: ['j'],
  史: ['s'],
  顾: ['g'],
  侯: ['h'],
  邵: ['s'],
  孟: ['m'],
  龙: ['l'],
  万: ['w'],
  段: ['d'],
  雷: ['l'],
  钱: ['q'],
  汤: ['t'],
  尹: ['y'],
  黎: ['l'],
  易: ['y'],
  常: ['c'],
  武: ['w'],
  乔: ['q'],
  贺: ['h'],
  赖: ['l'],
  龚: ['g'],
  文: ['w'],
  姐: ['j'],
  哥: ['g'],
  总: ['z'],
  老: ['l'],
  小: ['x'],
  板: ['b'],
  姨: ['y'],
  叔: ['s'],
  兄: ['x'],
  妹: ['m'],
  弟: ['d'],
  妈: ['m'],
  爸: ['b'],
  师: ['s'],
  医: ['y'],
  生: ['s'],
  先: ['x'],
  女: ['n'],
  士: ['s'],
  明: ['m'],
  华: ['h'],
  伟: ['w'],
  芳: ['f'],
  娜: ['n'],
  敏: ['m'],
  静: ['j'],
  丽: ['l'],
  强: ['q'],
  磊: ['l'],
  军: ['j'],
  洋: ['y'],
  勇: ['y'],
  艳: ['y'],
  杰: ['j'],
  涛: ['t'],
  超: ['c'],
  秀: ['x'],
  霞: ['x'],
  平: ['p'],
  刚: ['g'],
  桂: ['g'],
  英: ['y'],
  玥: ['y'],
  琪: ['q'],
  涵: ['h'],
  梓: ['z'],
  轩: ['x'],
  宸: ['c'],
  熙: ['x'],
  瑜: ['y'],
  鑫: ['x'],
  婷: ['t'],
  琳: ['l'],
  颖: ['y'],
  雯: ['w'],
  蓉: ['r'],
  岚: ['l'],
  薇: ['w'],
  蕾: ['l'],
  萱: ['x'],
}

const CJK_RE = /[\u4e00-\u9fff]/
const ASCII_ALNUM_RE = /[a-z0-9]/i

let cachedCollator: Intl.Collator | null | undefined

function getZhCollator(): Intl.Collator | null {
  if (cachedCollator !== undefined) return cachedCollator
  try {
    const col = new Intl.Collator('zh-Hans-CN-u-co-pinyin', { sensitivity: 'base' })
    // 校验当前运行时是否具备真实拼音序（避免缺 ICU 数据时误判）
    if (col.compare('啊', '匝') < 0 && col.compare('八', '擦') < 0 && col.compare('王', '张') < 0) {
      cachedCollator = col
      return col
    }
  } catch {
    // fallback below
  }
  cachedCollator = null
  return null
}

/** 返回单个字符可能对应的拼音首字母列表（ASCII 字母/数字原样小写返回）。 */
export function getCharInitials(ch: string): string[] {
  if (!ch) return []
  const special = SPECIAL_INITIALS[ch]
  if (special) return [...special]

  if (ASCII_ALNUM_RE.test(ch)) {
    return [ch.toLowerCase()]
  }
  if (!CJK_RE.test(ch)) {
    return []
  }

  const collator = getZhCollator()
  if (!collator) return []

  // 在 23 个拼音首字母边界中找最后一个 <= ch 的项
  let lo = 0
  let hi = INITIAL_BOUNDARIES.length - 1
  let hit = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (collator.compare(ch, INITIAL_BOUNDARIES[mid][1]) >= 0) {
      hit = mid
      lo = mid + 1
    } else {
      hi = mid - 1
    }
  }
  return hit >= 0 ? [INITIAL_BOUNDARIES[hit][0]] : []
}

/** 提取文本的主拼音首字母串（例如「王姐 VIP」→「wjvip」）。 */
export function toPinyinInitials(text: string): string {
  let out = ''
  for (const ch of text) {
    const initials = getCharInitials(ch)
    if (initials.length > 0) {
      out += initials[0]
    }
  }
  return out
}

function mergeRanges(ranges: Array<[number, number]>): Array<[number, number]> {
  if (ranges.length <= 1) return ranges
  const sorted = [...ranges].sort((a, b) => a[0] - b[0])
  const merged: Array<[number, number]> = [sorted[0]]
  for (let i = 1; i < sorted.length; i += 1) {
    const prev = merged[merged.length - 1]
    const curr = sorted[i]
    if (curr[0] <= prev[1]) {
      prev[1] = Math.max(prev[1], curr[1])
    } else {
      merged.push([curr[0], curr[1]])
    }
  }
  return merged
}

/**
 * 匹配文本与查询词：
 *  1. 优先原文大小写不敏感子串匹配
 *  2. 其次纯字母/数字查询词按拼音首字母连续子串匹配（如 `wj` 命中「王姐」）
 *  3. 最后按拼音首字母子序列回退匹配（如 `wz` 命中「王大总」）
 */
export function matchPinyinInitials(text: string, query: string): PinyinMatchResult {
  const cleaned = query.trim()
  if (!cleaned) {
    return { matched: true, ranges: [], matchType: 'none' }
  }
  if (!text) {
    return { matched: false, ranges: [], matchType: 'none' }
  }

  const lowerText = text.toLowerCase()
  const lowerQuery = cleaned.toLowerCase()
  const exactIdx = lowerText.indexOf(lowerQuery)
  if (exactIdx !== -1) {
    return {
      matched: true,
      ranges: [[exactIdx, exactIdx + lowerQuery.length]],
      matchType: 'exact',
    }
  }

  // 只对包含 ASCII 字母或数字的查询词做拼音首字母匹配
  const normalizedQuery = lowerQuery.replace(/\s+/g, '')
  if (!normalizedQuery || !/^[a-z0-9]+$/.test(normalizedQuery)) {
    return { matched: false, ranges: [], matchType: 'none' }
  }

  const tokens: Array<{ start: number; end: number; initials: string[] }> = []
  let idx = 0
  for (const ch of text) {
    const len = ch.length
    const initials = getCharInitials(ch)
    if (initials.length > 0) {
      tokens.push({ start: idx, end: idx + len, initials })
    }
    idx += len
  }

  const qLen = normalizedQuery.length
  // 1) 连续首字母窗口匹配（体验最直观）
  for (let start = 0; start <= tokens.length - qLen; start += 1) {
    let ok = true
    for (let offset = 0; offset < qLen; offset += 1) {
      if (!tokens[start + offset].initials.includes(normalizedQuery[offset])) {
        ok = false
        break
      }
    }
    if (ok) {
      const ranges = mergeRanges(
        tokens.slice(start, start + qLen).map((t) => [t.start, t.end] as [number, number]),
      )
      return { matched: true, ranges, matchType: 'pinyin' }
    }
  }

  // 2) 非连续首字母子序列回退（如「王大总」用 `wz` 命中）
  const subRanges: Array<[number, number]> = []
  let qPos = 0
  for (const token of tokens) {
    if (token.initials.includes(normalizedQuery[qPos])) {
      subRanges.push([token.start, token.end])
      qPos += 1
      if (qPos === qLen) {
        return { matched: true, ranges: mergeRanges(subRanges), matchType: 'pinyin' }
      }
    }
  }

  return { matched: false, ranges: [], matchType: 'none' }
}

/** 将命中区间切分为安全文本片段数组，供 Vue 模板无 `v-html` 渲染高亮。 */
export function buildHighlightSpans(text: string, query: string): HighlightSpan[] {
  if (!text) return []
  const result = matchPinyinInitials(text, query)
  if (!result.matched || result.ranges.length === 0) {
    return [{ text, highlight: false }]
  }

  const spans: HighlightSpan[] = []
  let cursor = 0
  for (const [start, end] of result.ranges) {
    if (start > cursor) {
      spans.push({ text: text.slice(cursor, start), highlight: false })
    }
    if (end > start) {
      spans.push({ text: text.slice(start, end), highlight: true })
    }
    cursor = end
  }
  if (cursor < text.length) {
    spans.push({ text: text.slice(cursor), highlight: false })
  }
  return spans
}
