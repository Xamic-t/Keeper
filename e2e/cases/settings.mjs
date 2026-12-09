// 设置：三个区块都在，改密码的校验能拦住手误。
// 不真的改密码 —— e2e 账号的密码是固定的，改了下次就跑不了；
// 真正的改密码逻辑由后端的用例覆盖。

import { expect } from '../lib/harness.mjs'

export const meta = { name: 'settings', smoke: false, describe: '设置页区块齐全、改密码校验生效' }

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/settings`, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1500)

  // 分组后（docs/50 G1）：默认停在「账号与安全」，其余分组要点开才在
  const body = await page.locator('body').innerText()
  expect(body, '设置页应能打开').toContain('设置')
  expect(body, '默认分组应有改密码区块').toContain('改密码')
  expect(body, '左导航应有 6 组').toContain('提醒与推送')
  expect(body, '左导航应有助理分组').toContain('助理')
  await shot('page')

  // 数据与隐私：保留原图开关在
  await page.getByTestId('settings-tab-data').click()
  await page.waitForTimeout(400)
  expect(
    await page.getByText('保留聊天原图').count(),
    '数据组应有保留原图开关',
  ).toBeGreaterThan(0)

  // 助理组：prompt 版本只读展示
  await page.getByTestId('settings-tab-assistant').click()
  await page.waitForTimeout(400)
  expect(await page.getByText('抽取 prompt').count(), '助理组应展示 prompt 版本').toBeGreaterThan(0)

  // 回到账号组做密码校验
  await page.getByTestId('settings-tab-account').click()
  await page.waitForTimeout(400)

  // 两次新密码不一致 → 就地报错，不能静默什么都不做
  // 定位口径（ARCHITECTURE §8.1）：NInput 内部 DOM 由组件库生成，
  // 三个密码框统一走 view 里挂在真实 <input> 上的 data-testid，
  // 按钮走可访问名（role + name），提示走 getByText。
  const oldPwd = page.getByTestId('settings-password-old')
  const nextPwd = page.getByTestId('settings-password-next')
  const againPwd = page.getByTestId('settings-password-again')
  const savePwd = page.getByRole('button', { name: '保存新密码' })

  await oldPwd.fill('wrong-one')
  await nextPwd.fill('abcdefgh')
  await againPwd.fill('abcdefgi')
  await savePwd.click()
  await page.waitForTimeout(600)
  expect(
    await page.getByText('两次输入的新密码不一致').count(),
    '应提示两次不一致',
  ).toBeGreaterThan(0)

  // 太短也要拦
  await nextPwd.fill('短')
  await againPwd.fill('短')
  await savePwd.click()
  await page.waitForTimeout(600)
  expect(await page.getByText('新密码至少 8 位').count(), '应提示太短').toBeGreaterThan(0)
}
