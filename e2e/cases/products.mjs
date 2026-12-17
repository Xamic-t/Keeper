// 自有产品库：新增在售单品 → 列表展示卖点/禁忌 → 切换搜索筛选 → 删除清理。

import { expect } from '../lib/harness.mjs'

export const meta = {
  name: 'products',
  smoke: true,
  describe: '产品库：新增在售单品、校验禁忌标签并删除',
}

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/products`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('add-product-btn').waitFor({ state: 'visible', timeout: 15_000 })

  const prodName = `E2E 冻干茉莉茶包 ${Date.now()}`
  await page.getByTestId('add-product-btn').click()

  const dialog = page.getByRole('dialog')
  await dialog.waitFor({ state: 'visible', timeout: 5_000 })
  await dialog.getByPlaceholder('如：低糖核桃全麦欧包').fill(prodName)
  await dialog.getByPlaceholder('如：日常烘焙').fill('茶饮礼盒')
  await dialog.getByPlaceholder('68').fill('128')
  await dialog.getByPlaceholder('口感、原料、规格或亮点').fill('0糖冷泡，花香清雅')
  await dialog.getByPlaceholder('控糖早餐，企业下午茶，伴手礼').fill('伴手礼，下午茶')
  await dialog.getByLabel('成分与禁忌标签（避雷关键，逗号分隔）').fill('咖啡因')
  await dialog.getByRole('button', { name: '保存' }).click()

  await page.getByText(prodName).waitFor({ state: 'visible', timeout: 10_000 })
  const body = await page.locator('body').innerText()
  expect(body, '产品卡片应展示禁忌标记').toContain('忌·咖啡因')
  await shot('created')

  // 删掉自建测试商品
  const row = page.locator('div').filter({ hasText: prodName }).filter({ has: page.getByRole('button', { name: '删', exact: true }) }).last()
  await row.getByRole('button', { name: '删', exact: true }).click()
  const confirmDialog = page.getByRole('dialog').filter({ has: page.getByRole('button', { name: '确认' }) })
  await confirmDialog.waitFor({ state: 'visible', timeout: 5_000 })
  await confirmDialog.getByRole('button', { name: '确认' }).click()
  await page.getByText(prodName).waitFor({ state: 'hidden', timeout: 10_000 })
}
