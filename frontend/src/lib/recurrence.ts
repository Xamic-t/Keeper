/**
 * Pure RRULE parsing, building, and Chinese humanization helpers
 * for Apple Alarm / Calendar style recurrence UI (Keeper v1.1.2).
 */

export type RecurrencePreset = 'none' | 'daily' | 'weekdays' | 'weekly' | 'monthly' | 'yearly'
export type RecurrenceEndMode = 'never' | 'until' | 'count'
export type WeekdayCode = 'MO' | 'TU' | 'WE' | 'TH' | 'FR' | 'SA' | 'SU'

export interface WeekdayOption {
  code: WeekdayCode
  short: string
  label: string
}

export const WEEKDAY_OPTIONS: readonly WeekdayOption[] = [
  { code: 'MO', short: '一', label: '周一' },
  { code: 'TU', short: '二', label: '周二' },
  { code: 'WE', short: '三', label: '周三' },
  { code: 'TH', short: '四', label: '周四' },
  { code: 'FR', short: '五', label: '周五' },
  { code: 'SA', short: '六', label: '周六' },
  { code: 'SU', short: '日', label: '周日' },
] as const

const WEEKDAY_ORDER: readonly WeekdayCode[] = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU']
const WORKDAYS: readonly WeekdayCode[] = ['MO', 'TU', 'WE', 'TH', 'FR']
const WEEKDAY_SHORT_MAP: Record<WeekdayCode, string> = {
  MO: '一',
  TU: '二',
  WE: '三',
  TH: '四',
  FR: '五',
  SA: '六',
  SU: '日',
}

export interface RecurrenceState {
  preset: RecurrencePreset
  weekdays: WeekdayCode[]
  monthDay: number
  monthDays?: number[]
  interval?: number
  lunar: boolean
  endMode: RecurrenceEndMode
  endOn: string | null
  count: number | null
}

export interface BuildRruleOptions {
  /** 为 true 时把 endMode='until' 编码为 RRULE 内的 UNTIL=YYYYMMDD（供无 recur_end_on 列的 Event 与 Template 使用）。 */
  encodeUntilInRrule?: boolean
}

export interface RecurrencePayload {
  rrule: string | null
  lunar: boolean
  recur_end_on: string | null
}

export interface ParseRruleOptions {
  lunar?: boolean | null
  recur_end_on?: string | null
  fallbackDate?: string | null
}

function clampMonthDay(day: number): number {
  if (!Number.isFinite(day)) return 1
  return Math.max(1, Math.min(31, Math.trunc(day)))
}

function dayFromIso(iso: string | null | undefined): number {
  if (iso && /^\d{4}-\d{2}-\d{2}$/.test(iso)) {
    const parsed = Number(iso.slice(8, 10))
    if (parsed >= 1 && parsed <= 31) return parsed
  }
  return new Date().getDate()
}

function weekdayFromIso(iso: string | null | undefined): WeekdayCode {
  let d = new Date()
  if (iso && /^\d{4}-\d{2}-\d{2}$/.test(iso)) {
    const [y, m, day] = iso.split('-').map(Number)
    d = new Date(y, m - 1, day)
  }
  // JS getDay(): 0=SU, 1=MO ... 6=SA
  const map: WeekdayCode[] = ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA']
  return map[d.getDay()] ?? 'MO'
}

export function sortWeekdays(days: readonly string[]): WeekdayCode[] {
  const unique = new Set<WeekdayCode>()
  for (const raw of days) {
    const upper = raw.trim().toUpperCase() as WeekdayCode
    if (WEEKDAY_ORDER.includes(upper)) unique.add(upper)
  }
  return WEEKDAY_ORDER.filter((code) => unique.has(code))
}

function isExactWorkdays(days: readonly WeekdayCode[]): boolean {
  return days.length === WORKDAYS.length && WORKDAYS.every((d, i) => days[i] === d)
}

function parseUntilToIso(raw: string): string | null {
  const clean = raw.trim().toUpperCase()
  const match = clean.match(/^(\d{4})(\d{2})(\d{2})/)
  if (!match) return null
  return `${match[1]}-${match[2]}-${match[3]}`
}

/**
 * Parse an RFC 5545 RRULE string + optional lunar / recur_end_on into UI state.
 */
export function parseRrule(
  rrule: string | null | undefined,
  options: ParseRruleOptions = {},
): RecurrenceState {
  const fallbackMonthDay = dayFromIso(options.fallbackDate)
  const fallbackWeekday = weekdayFromIso(options.fallbackDate)

  const base: RecurrenceState = {
    preset: 'none',
    weekdays: [fallbackWeekday],
    monthDay: fallbackMonthDay,
    interval: 1,
    lunar: Boolean(options.lunar),
    endMode: 'never',
    endOn: options.recur_end_on ?? null,
    count: null,
  }

  const trimmed = (rrule ?? '').trim().replace(/^RRULE:/i, '')
  if (!trimmed) {
    return { ...base, lunar: false, endMode: 'never', endOn: null, count: null }
  }

  const parts = new Map<string, string>()
  for (const segment of trimmed.split(';')) {
    const eq = segment.indexOf('=')
    if (eq <= 0) continue
    const key = segment.slice(0, eq).trim().toUpperCase()
    const val = segment.slice(eq + 1).trim().toUpperCase()
    if (key && val) parts.set(key, val)
  }

  const freq = parts.get('FREQ')
  if (!freq) {
    return { ...base, lunar: false, endMode: 'never', endOn: null, count: null }
  }

  const intervalRaw = Number(parts.get('INTERVAL') ?? '')
  const interval = Number.isInteger(intervalRaw) && intervalRaw >= 1 ? intervalRaw : 1

  let preset: RecurrencePreset = 'none'
  let weekdays: WeekdayCode[] = [fallbackWeekday]
  let monthDay = fallbackMonthDay
  let monthDays: number[] | undefined

  if (freq === 'DAILY') {
    preset = 'daily'
  } else if (freq === 'WEEKLY') {
    const byday = parts.get('BYDAY')
    const parsedDays = byday ? sortWeekdays(byday.split(',')) : []
    if (interval === 1 && parsedDays.length > 0 && isExactWorkdays(parsedDays)) {
      preset = 'weekdays'
      weekdays = [...WORKDAYS]
    } else {
      preset = 'weekly'
      weekdays = parsedDays.length > 0 ? parsedDays : [fallbackWeekday]
    }
  } else if (freq === 'MONTHLY') {
    preset = 'monthly'
    const rawMdays = (parts.get('BYMONTHDAY') ?? '')
      .split(',')
      .map((s) => Number(s.trim()))
      .filter((n) => Number.isInteger(n) && n >= 1 && n <= 31)
    const uniqueMdays = Array.from(new Set(rawMdays)).sort((a, b) => a - b)
    if (uniqueMdays.length > 0) {
      monthDay = uniqueMdays[0]
      if (uniqueMdays.length > 1) {
        monthDays = uniqueMdays
      }
    } else {
      monthDay = fallbackMonthDay
    }
  } else if (freq === 'YEARLY') {
    preset = 'yearly'
  } else {
    return { ...base, lunar: false, endMode: 'never', endOn: null, count: null }
  }

  const countRaw = Number(parts.get('COUNT') ?? '')
  const parsedCount = Number.isInteger(countRaw) && countRaw >= 1 ? countRaw : null
  const untilIso = parts.has('UNTIL') ? parseUntilToIso(parts.get('UNTIL')!) : null
  const endOn = options.recur_end_on || untilIso || null

  let endMode: RecurrenceEndMode = 'never'
  if (parsedCount !== null) {
    endMode = 'count'
  } else if (endOn) {
    endMode = 'until'
  }

  return {
    preset,
    weekdays,
    monthDay,
    ...(monthDays ? { monthDays } : {}),
    interval,
    lunar: preset === 'yearly' ? Boolean(options.lunar) : false,
    endMode,
    endOn: endMode === 'until' ? endOn : null,
    count: endMode === 'count' ? parsedCount : null,
  }
}

/**
 * Build canonical backend RRULE payload (`rrule`, `lunar`, `recur_end_on`) from UI state.
 */
export function buildRrule(
  state: RecurrenceState,
  options: BuildRruleOptions = {},
): RecurrencePayload {
  if (state.preset === 'none') {
    return { rrule: null, lunar: false, recur_end_on: null }
  }

  const iv =
    state.interval !== undefined && Number.isInteger(state.interval) && state.interval > 1
      ? state.interval
      : 1

  const tokens: string[] = []
  switch (state.preset) {
    case 'daily':
      tokens.push('FREQ=DAILY')
      if (iv > 1) tokens.push(`INTERVAL=${iv}`)
      break
    case 'weekdays':
      tokens.push('FREQ=WEEKLY')
      if (iv > 1) tokens.push(`INTERVAL=${iv}`)
      tokens.push('BYDAY=MO,TU,WE,TH,FR')
      break
    case 'weekly': {
      tokens.push('FREQ=WEEKLY')
      if (iv > 1) tokens.push(`INTERVAL=${iv}`)
      const sorted = sortWeekdays(state.weekdays)
      if (sorted.length > 0) {
        tokens.push(`BYDAY=${sorted.join(',')}`)
      }
      break
    }
    case 'monthly': {
      tokens.push('FREQ=MONTHLY')
      if (iv > 1) tokens.push(`INTERVAL=${iv}`)
      const multi =
        state.monthDays && state.monthDays.length > 1
          ? Array.from(new Set(state.monthDays.map(clampMonthDay))).sort((a, b) => a - b)
          : [clampMonthDay(state.monthDay)]
      tokens.push(`BYMONTHDAY=${multi.join(',')}`)
      break
    }
    case 'yearly':
      tokens.push('FREQ=YEARLY')
      if (iv > 1) tokens.push(`INTERVAL=${iv}`)
      break
  }

  let recurEndOn: string | null = null
  if (state.endMode === 'count') {
    const n = state.count !== null && Number.isFinite(state.count) ? Math.max(1, Math.trunc(state.count)) : 1
    tokens.push(`COUNT=${n}`)
  } else if (state.endMode === 'until' && state.endOn && /^\d{4}-\d{2}-\d{2}$/.test(state.endOn)) {
    if (options.encodeUntilInRrule) {
      tokens.push(`UNTIL=${state.endOn.replace(/-/g, '')}`)
    } else {
      recurEndOn = state.endOn
    }
  }

  return {
    rrule: tokens.join(';'),
    lunar: state.preset === 'yearly' ? Boolean(state.lunar) : false,
    recur_end_on: recurEndOn,
  }
}

/**
 * Format an RRULE (+ optional lunar / recur_end_on) into concise Chinese copy.
 */
export function formatRruleZh(
  rrule: string | null | undefined,
  options: { lunar?: boolean | null; recur_end_on?: string | null } = {},
): string {
  const parsed = parseRrule(rrule, options)
  if (parsed.preset === 'none') return '不重复'

  const iv = parsed.interval ?? 1
  let head = ''
  switch (parsed.preset) {
    case 'daily':
      head = iv === 1 ? '每天' : `每 ${iv} 天`
      break
    case 'weekdays':
      head = iv === 1 ? '工作日' : `每 ${iv} 周工作日`
      break
    case 'weekly': {
      const sorted = sortWeekdays(parsed.weekdays)
      if (iv === 1 && sorted.length === 7) {
        head = '每天'
      } else if (sorted.length > 0) {
        const prefix = iv === 1 ? '每周' : `每 ${iv} 周`
        head = `${prefix}${sorted.map((d) => WEEKDAY_SHORT_MAP[d]).join('、')}`
      } else {
        head = iv === 1 ? '每周' : `每 ${iv} 周`
      }
      break
    }
    case 'monthly': {
      const prefix = iv === 1 ? '每月' : `每 ${iv} 个月`
      const days = parsed.monthDays && parsed.monthDays.length > 0 ? parsed.monthDays : [parsed.monthDay]
      head = `${prefix} ${days.map((d) => `${d} 日`).join('、')}`
      break
    }
    case 'yearly': {
      const prefix = iv === 1 ? '每年' : `每 ${iv} 年`
      head = parsed.lunar ? `${prefix}农历` : prefix
      break
    }
  }

  if (parsed.endMode === 'count' && parsed.count) {
    return `${head} · 共 ${parsed.count} 次`
  }
  if (parsed.endMode === 'until' && parsed.endOn) {
    return `${head} · 截至 ${parsed.endOn}`
  }
  return head
}
