import { afterEach, describe, expect, it } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'

import RecurrencePicker from '@/components/RecurrencePicker.vue'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

async function flush() {
  await Promise.resolve()
  await nextTick()
  await Promise.resolve()
  await nextTick()
}

function mountPicker(initial: {
  rrule?: string | null
  lunar?: boolean
  recurEndOn?: string | null
  referenceDate?: string | null
  allowLunar?: boolean
  allowNone?: boolean
  encodeUntilInRrule?: boolean
  bindRecurEndOn?: boolean
} = {}) {
  const rrule = ref<string | null>(initial.rrule ?? null)
  const lunar = ref<boolean>(initial.lunar ?? false)
  const recurEndOn = ref<string | null>(initial.recurEndOn ?? null)
  const referenceDate = ref<string | null>(initial.referenceDate ?? '2026-12-25')
  const bindRecurEndOn = initial.bindRecurEndOn ?? true

  const Wrapper = defineComponent({
    setup() {
      return () =>
        h(RecurrencePicker, {
          rrule: rrule.value,
          lunar: lunar.value,
          ...(bindRecurEndOn ? { recurEndOn: recurEndOn.value } : {}),
          referenceDate: referenceDate.value,
          allowLunar: initial.allowLunar ?? true,
          allowNone: initial.allowNone ?? true,
          encodeUntilInRrule: initial.encodeUntilInRrule ?? false,
          'onUpdate:rrule': (v: string | null) => {
            rrule.value = v
          },
          'onUpdate:lunar': (v: boolean) => {
            lunar.value = v
          },
          'onUpdate:recurEndOn': (v: string | null) => {
            if (bindRecurEndOn) recurEndOn.value = v
          },
        })
    },
  })

  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(Wrapper)
  activeApp.mount(host)

  return { root: host, rrule, lunar, recurEndOn, referenceDate }
}

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
})

describe('RecurrencePicker.vue', () => {
  it('switches between presets and emits canonical RRULE strings', async () => {
    const { root, rrule } = mountPicker()
    await flush()

    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe('不重复')
    expect(root.querySelector('[data-testid="recurrence-end-section"]')).toBeNull()

    ;(root.querySelector('[data-testid="recurrence-preset-daily"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=DAILY')
    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe('每天')

    ;(root.querySelector('[data-testid="recurrence-preset-weekdays"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR')
    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe('工作日')
  })

  it('supports weekly multi-select weekday pills and prevents deselecting the last weekday', async () => {
    const { root, rrule } = mountPicker({ referenceDate: '2026-12-25' }) // Friday
    await flush()

    ;(root.querySelector('[data-testid="recurrence-preset-weekly"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=WEEKLY;BYDAY=FR')

    // Trying to deselect the only selected weekday should keep FR
    ;(root.querySelector('[data-testid="recurrence-weekday-FR"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=WEEKLY;BYDAY=FR')

    // Adding Monday and Wednesday sorts MO,WE,FR
    ;(root.querySelector('[data-testid="recurrence-weekday-MO"]') as HTMLButtonElement).click()
    ;(root.querySelector('[data-testid="recurrence-weekday-WE"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=WEEKLY;BYDAY=MO,WE,FR')
    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe('每周一、三、五')
  })

  it('supports monthly day input and yearly solar/lunar toggle', async () => {
    const { root, rrule, lunar } = mountPicker({ referenceDate: '2026-12-25' })
    await flush()

    ;(root.querySelector('[data-testid="recurrence-preset-monthly"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=MONTHLY;BYMONTHDAY=25')

    const dayInput = root.querySelector('[data-testid="recurrence-month-day"]') as HTMLInputElement
    dayInput.value = '8'
    dayInput.dispatchEvent(new Event('input'))
    await flush()
    expect(rrule.value).toBe('FREQ=MONTHLY;BYMONTHDAY=8')

    // Yearly + Lunar toggle
    ;(root.querySelector('[data-testid="recurrence-preset-yearly"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=YEARLY')
    expect(lunar.value).toBe(false)

    const toggleBtns = Array.from(
      root.querySelectorAll('[data-testid="recurrence-lunar-toggle"] button'),
    ) as HTMLButtonElement[]
    const lunarBtn = toggleBtns.find((b) => b.textContent?.includes('农历'))
    expect(lunarBtn).toBeDefined()
    lunarBtn!.click()
    await flush()

    expect(rrule.value).toBe('FREQ=YEARLY')
    expect(lunar.value).toBe(true)
    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe('每年农历')
  })

  it('supports end conditions: count (COUNT=N) and until (recur_end_on)', async () => {
    const { root, rrule, recurEndOn } = mountPicker({ rrule: 'FREQ=DAILY' })
    await flush()

    const endModeButtons = Array.from(
      root.querySelectorAll('[data-testid="recurrence-end-mode"] button'),
    ) as HTMLButtonElement[]

    // Switch to count
    endModeButtons.find((b) => b.textContent?.includes('重复次数'))!.click()
    await flush()
    expect(rrule.value).toBe('FREQ=DAILY;COUNT=10')
    expect(recurEndOn.value).toBeNull()

    const countInput = root.querySelector('[data-testid="recurrence-end-count"]') as HTMLInputElement
    countInput.value = '5'
    countInput.dispatchEvent(new Event('input'))
    await flush()
    expect(rrule.value).toBe('FREQ=DAILY;COUNT=5')

    // Switch to until
    endModeButtons.find((b) => b.textContent?.includes('截止日期'))!.click()
    await flush()
    const dateInput = root.querySelector('[data-testid="recurrence-end-date"]') as HTMLInputElement
    dateInput.value = '2027-06-30'
    dateInput.dispatchEvent(new Event('input'))
    await flush()
    expect(rrule.value).toBe('FREQ=DAILY')
    expect(recurEndOn.value).toBe('2027-06-30')
    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe(
      '每天 · 截至 2027-06-30',
    )
  })

  it('encodes UNTIL in rrule and hides none preset for templates/events (P1#1)', async () => {
    const { root, rrule } = mountPicker({
      rrule: 'FREQ=DAILY',
      allowLunar: false,
      allowNone: false,
      encodeUntilInRrule: true,
      bindRecurEndOn: false,
    })
    await flush()

    expect(root.querySelector('[data-testid="recurrence-preset-none"]')).toBeNull()

    const endModeButtons = Array.from(
      root.querySelectorAll('[data-testid="recurrence-end-mode"] button'),
    ) as HTMLButtonElement[]
    endModeButtons.find((b) => b.textContent?.includes('截止日期'))!.click()
    await flush()

    const dateInput = root.querySelector('[data-testid="recurrence-end-date"]') as HTMLInputElement
    dateInput.value = '2027-09-10'
    dateInput.dispatchEvent(new Event('input'))
    await flush()

    expect(rrule.value).toBe('FREQ=DAILY;UNTIL=20270910')
    expect(root.querySelector('[data-testid="recurrence-summary"]')?.textContent?.trim()).toBe(
      '每天 · 截至 2027-09-10',
    )
  })

  it('refreshes monthDay and weekdays when referenceDate changes while preset is none (P2#2)', async () => {
    const { root, rrule, referenceDate } = mountPicker({ referenceDate: '2026-06-01' }) // Mon
    await flush()

    referenceDate.value = '2026-06-17' // Wed, 17th
    await flush()

    ;(root.querySelector('[data-testid="recurrence-preset-monthly"]') as HTMLButtonElement).click()
    await flush()
    expect(rrule.value).toBe('FREQ=MONTHLY;BYMONTHDAY=17')
  })
})
