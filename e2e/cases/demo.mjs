// 离线演示：先把 /api 全断掉，再进 demo。任何真实 API 调用都会让用例失败。

import { expect } from '../lib/harness.mjs'

export const meta = {
  name: 'demo',
  smoke: false,
  describe: '断网进入离线演示，能看今日页和档案',
}

export async function run({ page, config, shot }) {
  await page.route(`${config.baseURL}/api/**`, (route) => route.abort())

  await page.goto(`${config.baseURL}/login?demo=1`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: /先逛逛演示体验|离线演示/ }).click()
  // 演示入口直接进 /today（预录数据最完整的一屏）；首页在 D-26 之后是对话
  await page.waitForURL(
    (url) => url.pathname === '/today' && url.searchParams.get('demo') === '1',
    { timeout: 10_000 },
  )
  await page.waitForTimeout(500)

  // D-26：首页是对话；今日清单在 /today
  await page.goto(`${config.baseURL}/today?demo=1`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(400)
  const today = await page.locator('body').innerText()
  expect(today, '今日页应有演示任务').toContain('王姐生日')
  await shot('today')

  await page.goto(`${config.baseURL}/persons`, { waitUntil: 'domcontentloaded' })
  // NCard 之后卡片不再是 a.card，锚点统一走 data-testid（见 ARCHITECTURE §8.1）
  const cards = page.getByTestId('person-card')
  await cards.first().waitFor({ timeout: 10_000 })
  await cards.filter({ hasText: '王姐' }).first().click()
  await page.waitForURL(/\/persons\/1/, { timeout: 10_000 })
  await page.waitForTimeout(500)

  const detail = await page.locator('body').innerText()
  expect(detail, '档案页应显示预录事实').toContain('白茶')
  await shot('detail')
}
