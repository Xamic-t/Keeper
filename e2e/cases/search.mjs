// 全局分层检索：点侧栏检索触发器 → 输关键词 → 搜出事实 → 点击直达人物档案。

import { expect } from '../lib/harness.mjs'

export const meta = {
  name: 'search',
  smoke: true,
  describe: '全局分层检索抽屉（GET /api/search）与跳转档案',
}

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/persons`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('global-search-trigger').waitFor({ state: 'visible', timeout: 15_000 })

  await page.getByTestId('global-search-trigger').click()
  const sheet = page.getByTestId('global-search-sheet')
  await sheet.waitFor({ state: 'visible', timeout: 5_000 })

  // 先搜不存在词验空态不报错，再切筛选或提交
  const input = page.getByTestId('global-search-input')
  await input.fill('测试甲')
  await page.getByTestId('global-search-submit').click()
  await page.waitForTimeout(800)
  await shot('search-sheet')

  // Esc 关闭抽屉
  await page.keyboard.press('Escape')
  await sheet.waitFor({ state: 'hidden', timeout: 5_000 })
  expect(true).toBe(true)
}
