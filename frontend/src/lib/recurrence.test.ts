import { describe, expect, it } from 'vitest'

import { buildRrule, formatRruleZh, parseRrule, sortWeekdays } from '@/lib/recurrence'

describe('recurrence helpers (parseRrule / buildRrule / formatRruleZh)', () => {
  it('parses empty or null rrule as none', () => {
    const parsed = parseRrule(null, { fallbackDate: '2026-12-25' })
    expect(parsed.preset).toBe('none')
    expect(parsed.monthDay).toBe(25)
    expect(parsed.weekdays).toEqual(['FR'])
    expect(parsed.lunar).toBe(false)
    expect(parsed.endMode).toBe('never')
    expect(formatRruleZh(null)).toBe('不重复')
  })

  it('handles daily, weekdays, weekly multi-day sorting, monthly, and yearly solar/lunar', () => {
    expect(buildRrule({ ...parseRrule(null), preset: 'daily' })).toEqual({
      rrule: 'FREQ=DAILY',
      lunar: false,
      recur_end_on: null,
    })
    expect(formatRruleZh('FREQ=DAILY')).toBe('每天')

    expect(buildRrule({ ...parseRrule(null), preset: 'weekdays' })).toEqual({
      rrule: 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR',
      lunar: false,
      recur_end_on: null,
    })
    expect(parseRrule('FREQ=WEEKLY;BYDAY=FR,MO,WE,TU,TH').preset).toBe('weekdays')
    expect(formatRruleZh('FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR')).toBe('工作日')

    // Weekly multi-select pills sorted MO..SU
    const weekly = buildRrule({
      preset: 'weekly',
      weekdays: ['FR', 'MO', 'WE'],
      monthDay: 1,
      lunar: false,
      endMode: 'never',
      endOn: null,
      count: null,
    })
    expect(weekly.rrule).toBe('FREQ=WEEKLY;BYDAY=MO,WE,FR')
    expect(formatRruleZh(weekly.rrule)).toBe('每周一、三、五')

    // Monthly clamped day
    const monthly = buildRrule({
      preset: 'monthly',
      weekdays: ['MO'],
      monthDay: 15,
      lunar: false,
      endMode: 'never',
      endOn: null,
      count: null,
    })
    expect(monthly.rrule).toBe('FREQ=MONTHLY;BYMONTHDAY=15')
    expect(parseRrule('FREQ=MONTHLY;BYMONTHDAY=15').monthDay).toBe(15)
    expect(formatRruleZh('FREQ=MONTHLY;BYMONTHDAY=15')).toBe('每月 15 日')

    // Yearly solar vs lunar
    const yearlySolar = buildRrule({
      preset: 'yearly',
      weekdays: ['MO'],
      monthDay: 1,
      lunar: false,
      endMode: 'never',
      endOn: null,
      count: null,
    })
    expect(yearlySolar).toEqual({ rrule: 'FREQ=YEARLY', lunar: false, recur_end_on: null })
    expect(formatRruleZh('FREQ=YEARLY', { lunar: false })).toBe('每年')

    const yearlyLunar = buildRrule({
      preset: 'yearly',
      weekdays: ['MO'],
      monthDay: 1,
      lunar: true,
      endMode: 'never',
      endOn: null,
      count: null,
    })
    expect(yearlyLunar).toEqual({ rrule: 'FREQ=YEARLY', lunar: true, recur_end_on: null })
    expect(formatRruleZh('FREQ=YEARLY', { lunar: true })).toBe('每年农历')
  })

  it('supports end conditions: until (recur_end_on) and count (COUNT=N)', () => {
    const withCount = buildRrule({
      preset: 'daily',
      weekdays: ['MO'],
      monthDay: 1,
      lunar: false,
      endMode: 'count',
      endOn: null,
      count: 7,
    })
    expect(withCount).toEqual({
      rrule: 'FREQ=DAILY;COUNT=7',
      lunar: false,
      recur_end_on: null,
    })
    const parsedCount = parseRrule(withCount.rrule)
    expect(parsedCount.endMode).toBe('count')
    expect(parsedCount.count).toBe(7)
    expect(formatRruleZh(withCount.rrule)).toBe('每天 · 共 7 次')

    const withUntil = buildRrule({
      preset: 'weekly',
      weekdays: ['TU', 'TH'],
      monthDay: 1,
      lunar: false,
      endMode: 'until',
      endOn: '2027-03-01',
      count: null,
    })
    expect(withUntil).toEqual({
      rrule: 'FREQ=WEEKLY;BYDAY=TU,TH',
      lunar: false,
      recur_end_on: '2027-03-01',
    })
    const parsedUntil = parseRrule(withUntil.rrule, { recur_end_on: withUntil.recur_end_on })
    expect(parsedUntil.endMode).toBe('until')
    expect(parsedUntil.endOn).toBe('2027-03-01')
    expect(formatRruleZh(withUntil.rrule, { recur_end_on: '2027-03-01' })).toBe(
      '每周二、四 · 截至 2027-03-01',
    )
  })

  it('handles RRULE: prefix, UNTIL parsing, clamping, and weekday deduplication', () => {
    const parsed = parseRrule('RRULE:FREQ=MONTHLY;BYMONTHDAY=28;UNTIL=20270501T000000Z')
    expect(parsed.preset).toBe('monthly')
    expect(parsed.monthDay).toBe(28)
    expect(parsed.endMode).toBe('until')
    expect(parsed.endOn).toBe('2027-05-01')

    expect(sortWeekdays(['su', 'MO', 'invalid', 'mo', 'WE'])).toEqual(['MO', 'WE', 'SU'])

    const clamped = buildRrule({
      preset: 'monthly',
      weekdays: [],
      monthDay: 99,
      lunar: true, // lunar should be forced false for non-yearly
      endMode: 'never',
      endOn: null,
      count: null,
    })
    expect(clamped).toEqual({
      rrule: 'FREQ=MONTHLY;BYMONTHDAY=31',
      lunar: false,
      recur_end_on: null,
    })
  })

  it('encodes UNTIL inside rrule when encodeUntilInRrule is true (P1#1)', () => {
    const encoded = buildRrule(
      {
        preset: 'weekly',
        weekdays: ['MO', 'FR'],
        monthDay: 1,
        lunar: false,
        endMode: 'until',
        endOn: '2027-08-15',
        count: null,
      },
      { encodeUntilInRrule: true },
    )
    expect(encoded).toEqual({
      rrule: 'FREQ=WEEKLY;BYDAY=MO,FR;UNTIL=20270815',
      lunar: false,
      recur_end_on: null,
    })
    const reparsed = parseRrule(encoded.rrule)
    expect(reparsed.endMode).toBe('until')
    expect(reparsed.endOn).toBe('2027-08-15')
    expect(formatRruleZh(encoded.rrule)).toBe('每周一、五 · 截至 2027-08-15')
  })

  it('preserves INTERVAL > 1 and multi-BYMONTHDAY without NaN (P2#1)', () => {
    const pDaily = parseRrule('FREQ=DAILY;INTERVAL=3')
    expect(pDaily.interval).toBe(3)
    expect(buildRrule(pDaily).rrule).toBe('FREQ=DAILY;INTERVAL=3')
    expect(formatRruleZh('FREQ=DAILY;INTERVAL=3')).toBe('每 3 天')

    const pWeekly = parseRrule('FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE')
    expect(pWeekly.interval).toBe(2)
    expect(buildRrule(pWeekly).rrule).toBe('FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE')
    expect(formatRruleZh('FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,WE')).toBe('每 2 周一、三')

    const pMonthly = parseRrule('FREQ=MONTHLY;BYMONTHDAY=1,15')
    expect(pMonthly.monthDay).toBe(1)
    expect(pMonthly.monthDays).toEqual([1, 15])
    expect(buildRrule(pMonthly).rrule).toBe('FREQ=MONTHLY;BYMONTHDAY=1,15')
    expect(formatRruleZh('FREQ=MONTHLY;BYMONTHDAY=1,15')).toBe('每月 1 日、15 日')
  })
})
