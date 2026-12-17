// 投喂面板：打开投喂页 → 选人 + 一句话投喂 → 列表出现新投喂记录，且语音区可见。

import { expect } from '../lib/harness.mjs'

export const meta = {
  name: 'ingest',
  smoke: true,
  describe: '投喂一句话与列表回显（含语音录音入口）',
}

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/ingest`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('ingest-audio-bar').waitFor({ state: 'visible', timeout: 15_000 })

  const sampleText = `E2E 投喂验证：测试甲说周末准备去杭州出差 ${Date.now()}`
  const textarea = page.locator('textarea').first()
  await textarea.fill(sampleText)
  await page.getByRole('button', { name: '记下', exact: true }).click()

  // 投喂成功后文本框清空，且「刚投喂的」列表出现该条记录
  await page.getByText('刚投喂的').waitFor({ state: 'visible', timeout: 15_000 })
  await expect(await textarea.inputValue(), '提交后输入框应清空').toBe('')

  const body = await page.locator('body').innerText()
  expect(body, '最近投喂列表应展示刚投喂的文字').toContain('E2E 投喂验证')
  await shot('after-text-ingest')
}
