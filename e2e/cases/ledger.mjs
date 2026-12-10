// 独立往来页（docs/53 批次 4）：跨人往来列表、收付汇总、记一笔、点人进档案、删除清场。
//
// 选择器遵循 ARCHITECTURE §8.1：只用 getByRole / getByText / data-testid。

import { expect } from '../lib/harness.mjs'

async function confirmDialog(page) {
  const dialog = page.getByRole('dialog')
  await dialog.waitFor({ state: 'visible', timeout: 5000 })
  await dialog.getByRole('button', { name: '确认' }).click()
  await dialog.waitFor({ state: 'hidden', timeout: 10_000 })
}

export const meta = {
  name: 'ledger',
  smoke: true,
  describe: '独立往来页：汇总 + 跨人记一笔 + 跳档案 + 删除',
}

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/ledger`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('ledger-summary').waitFor({ state: 'visible', timeout: 15_000 })

  // 展开记一笔表单，给种子联系人「测试甲」记一笔 256.80 订单
  await page.getByRole('button', { name: '+ 记一笔' }).click()
  const personSelect = page.getByTestId('ledger-form-person')
  await personSelect.waitFor({ state: 'visible', timeout: 10_000 })
  await personSelect.click()
  await page.getByText('测试甲', { exact: true }).first().click()

  const note = `e2e 往来 ${Date.now()}`
  await page.getByTestId('ledger-form-amount').fill('256.80')
  await page.getByTestId('ledger-form-note').fill(note)
  await page.getByTestId('ledger-form-submit').click()

  const row = page.getByTestId('ledger-row').filter({ hasText: note }).first()
  await row.waitFor({ state: 'visible', timeout: 10_000 })
  expect(await row.textContent()).toContain('256.80')
  await shot('created')

  // 点人名链接验证能跳进档案页
  await row.getByTestId('ledger-person-link').click()
  await page.waitForURL(/\/persons\/\d+/, { timeout: 10_000 })

  // 回到往来页删掉刚才的测试记录，保持数据干净
  await page.goto(`${config.baseURL}/ledger`, { waitUntil: 'domcontentloaded' })
  const rowAgain = page.getByTestId('ledger-row').filter({ hasText: note }).first()
  await rowAgain.waitFor({ state: 'visible', timeout: 10_000 })
  await rowAgain.getByTestId('ledger-delete').click()
  await confirmDialog(page)
  await page.waitForTimeout(800)
  expect(await page.getByTestId('ledger-row').filter({ hasText: note }).count()).toBe(0)
  await shot('deleted')
}
