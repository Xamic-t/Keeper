// 确认队列：盖章确认单条事实 + 合并待确认新人到已有联系人。

import { expect } from '../lib/harness.mjs'

export const meta = {
  name: 'confirm',
  smoke: true,
  describe: '确认队列：盖章记下事实、修改层级并合并待确认新人',
}

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/confirm`, { waitUntil: 'domcontentloaded' })
  await page.getByText('平时喜欢喝手冲浅烘咖啡').waitFor({ state: 'visible', timeout: 15_000 })
  await shot('queue-loaded')

  // 1) 单条点击「记下」，触发印章动画并从队列移除
  const firstFactCard = page
    .locator('section')
    .filter({ hasText: '测试甲' })
    .first()
    .locator('div.border-b')
    .filter({ hasText: '平时喜欢喝手冲浅烘咖啡' })
    .first()
  await firstFactCard.getByRole('button', { name: '记下' }).click()
  await page.getByText('平时喜欢喝手冲浅烘咖啡').waitFor({ state: 'hidden', timeout: 10_000 })

  // 2) 待确认新人「测试甲小号」→ 合并到已有联系人「测试甲」
  const mergeToggle = page.getByTestId('merge-pending-person-toggle').first()
  await mergeToggle.waitFor({ state: 'visible', timeout: 10_000 })
  await mergeToggle.click()
  const mergePanel = page.getByTestId('merge-pending-person-panel')
  await mergePanel.waitFor({ state: 'visible', timeout: 5_000 })
  await mergePanel.getByRole('combobox').click()
  await page.getByRole('option', { name: '测试甲', exact: true }).click()
  await page.getByTestId('merge-pending-person-submit').click()

  // 合并后「测试甲小号」新联系人卡片消失，迁移的事实挂到「测试甲」名下
  await page.getByText('新联系人：测试甲小号').waitFor({ state: 'hidden', timeout: 10_000 })
  await page.getByText('喜欢茉莉花香薰').waitFor({ state: 'visible', timeout: 10_000 })
  const body = await page.locator('body').innerText()
  expect(body, '合并后迁移过来的事实仍应保留待确认').toContain('喜欢茉莉花香薰')
  await shot('after-merge')
}
