// 日历上自己建的事件：能建、能删。
// 以前只能看，建错了没有任何办法撤掉。
//
// v4.0 自建组件层 + reka-ui（ARCHITECTURE §8.1）：
//  · FullCalendar 内部 DOM（.fc-daygrid / .fc-event / td[data-date]）是红线，原样保留
//  · 按钮 / 输入不再用手写 class 定位，改 getByRole + data-testid
//  · 确认弹窗走 KConfirmHost（暴露 role="dialog"），先等 dialog 出来再点「确认」按钮

import { expect } from '../lib/harness.mjs'

export const meta = { name: 'calendar-event', smoke: false, describe: '新建事件并删除' }

const TITLE = `e2e 事件 ${Date.now() % 100000}`

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/calendar`, { waitUntil: 'domcontentloaded' })
  await page.waitForSelector('.fc-daygrid', { timeout: 15_000 })
  await page.waitForTimeout(1200)

  // ① 新建。日期默认是今天，直接保存
  await page.getByRole('button', { name: '新建' }).click()
  const createModal = page.getByTestId('calendar-create-modal')
  const titleInput = createModal.getByTestId('calendar-event-title-input')
  await titleInput.waitFor({ state: 'visible', timeout: 5000 })
  await titleInput.fill(TITLE)
  await createModal.getByRole('button', { name: '保存' }).click()
  await page.waitForTimeout(2000)

  const pill = page.locator('.fc-event', { hasText: TITLE }).first()
  expect(await pill.count(), '新建的事件应出现在网格上').toBeGreaterThan(0)
  await shot('created')

  // ② 点它 → 删除
  await pill.click()
  const eventModal = page.getByTestId('calendar-event-modal')
  const deleteButton = eventModal.getByRole('button', { name: '删除' })
  await deleteButton.waitFor({ state: 'visible', timeout: 5000 })
  await shot('sheet')
  await deleteButton.click()

  // 确认弹窗：先等包含「确认」按钮的 dialog 出现，再点「确认」
  const confirmDialog = page.getByRole('dialog').filter({ has: page.getByRole('button', { name: '确认' }) })
  await confirmDialog.waitFor({ state: 'visible', timeout: 5000 })
  await confirmDialog.getByRole('button', { name: '确认' }).click()
  await page.waitForTimeout(2000)

  expect(await page.locator('.fc-event', { hasText: TITLE }).count(), '删除后不该还在').toBe(0)
}
