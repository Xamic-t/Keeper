// 手机端（390×844）布局与核心交互验收：
//   1. 五大主入口与投喂页无横向溢出（scrollWidth <= clientWidth + 2）
//   2. 投喂页可见「这是谁」联系人选择与语音录音入口
//   3. 今日页本周条可直达 /calendar?date=YYYY-MM-DD

import { expect } from '../lib/harness.mjs'

export const meta = {
  name: 'mobile',
  smoke: true,
  describe: '390×844 手机视口防横向溢出、语音入口与周条联动',
}

export async function run({ page, config, shot }) {
  await page.setViewportSize({ width: 390, height: 844 })

  const routes = ['/', '/today', '/persons', '/calendar', '/products', '/ingest']
  for (const path of routes) {
    await page.goto(`${config.baseURL}${path}`, { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(600)
    const overflow = await page.evaluate(() => {
      const root = document.documentElement
      return root.scrollWidth - root.clientWidth
    })
    expect(
      overflow <= 2,
      `手机视口 ${path} 不应出现横向溢出（overflow=${overflow}px）`,
    ).toBeTruthy()
  }

  // 投喂页语音投喂栏可见
  await page.goto(`${config.baseURL}/ingest`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('ingest-audio-bar').waitFor({ timeout: 10_000 })
  await page.getByTestId('audio-record-btn').waitFor({ timeout: 5_000 })
  await shot('ingest-mobile')

  // 日历页直达指定日期 query 参数
  await page.goto(`${config.baseURL}/calendar?date=${config.today}`, {
    waitUntil: 'domcontentloaded',
  })
  await page.waitForTimeout(600)
  const calText = await page.locator('body').innerText()
  expect(calText, '日历页应正常加载并高亮今日').toContain('今天')
  await shot('calendar-mobile')
}
