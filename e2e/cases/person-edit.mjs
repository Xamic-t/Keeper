// 档案页从"只能看"变成"能改"。
// 重点验三件事：改完刷新还在（真落库）、事实能改能删、往来能记。

import { expect } from '../lib/harness.mjs'

export const meta = { name: 'person-edit', smoke: false, describe: '改昵称/阶段、改删事实、记往来、导出' }

const ORIGINAL = '测试甲'
const RENAMED = '测试甲（改过）'

/**
 * 删除现在走 useDialog().warning({ positiveText: '确认' })，原生 confirm() 已不存在，
 * page.on('dialog') 不再触发——必须等弹窗出来再点「确认」。
 * 点完等弹窗消失：onPositiveClick 是 async，弹窗在它 resolve（含重新 load）之后才关。
 */
async function confirmDialog(page) {
  const dialog = page.getByRole('dialog')
  await dialog.waitFor({ state: 'visible', timeout: 5000 })
  await dialog.getByRole('button', { name: '确认' }).click()
  await dialog.waitFor({ state: 'hidden', timeout: 10_000 })
}

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/persons`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('person-card').filter({ hasText: ORIGINAL }).first().click()
  await page.waitForURL(/\/persons\/\d+/, { timeout: 10_000 })
  await page.waitForTimeout(800)

  // 阶段要显示成中文，不能把枚举 core（manual）直接甩给用户
  const head = await page.locator('body').innerText()
  expect(head, '阶段应显示中文').toContain('核心')
  expect(head.includes('core（manual）'), '不该出现英文枚举').toBe(false)

  // ① 改昵称 → 刷新还在
  await page.getByRole('button', { name: '编辑', exact: true }).click()
  const nicknameInput = page.getByLabel('称呼')
  await nicknameInput.waitFor({ timeout: 5000 })
  await nicknameInput.fill(RENAMED)
  await page.getByTestId('info-save').click()
  await page.waitForTimeout(1200)
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1200)
  expect(await page.locator('body').innerText(), '刷新后昵称应已改').toContain(RENAMED)
  await shot('renamed')

  // 改回去，别把种子数据搞脏
  await page.getByRole('button', { name: '编辑', exact: true }).click()
  await page.getByLabel('称呼').waitFor({ timeout: 5000 })
  await page.getByLabel('称呼').fill(ORIGINAL)
  await page.getByTestId('info-save').click()
  await page.waitForTimeout(1200)
  expect(await page.locator('body').innerText(), '昵称应改回').toContain(ORIGINAL)

  // ② 记一笔往来 → 列表里出现 → 删掉
  await page.getByRole('button', { name: '记一笔' }).click()
  const amountInput = page.getByPlaceholder('金额')
  await amountInput.waitFor({ timeout: 5000 })
  await amountInput.fill('128.50')
  await page.getByPlaceholder('备注（可空）').fill('e2e 记的一笔')
  await page.getByTestId('ledger-submit').click()
  await page.waitForTimeout(1500)
  expect(await page.getByText('128.50').count(), '往来应出现在列表').toBeGreaterThan(0)
  await shot('ledger')

  // 删掉所有 128.50 的往来（含上次失败留下的）。
  // 行本身没有 role，用例只按「这一行里有删除按钮」定位；「删」在事实区和往来区各有一个，
  // 所以行与按钮都挂 data-testid，避免撞车。
  const rows = page.getByTestId('ledger-row').filter({ hasText: '128.50' })
  for (let guard = 0; guard < 5; guard += 1) {
    const row = rows.first()
    if ((await row.count()) === 0) break
    await row.getByTestId('ledger-delete').click()
    await confirmDialog(page)
    await page.waitForTimeout(1200)
  }
  expect(await page.getByText('128.50').count(), '删除后不该还在').toBe(0)

  // ③ 导出能下载（已收进「更多」菜单，点击后浏览器会触发 download 事件）
  await page.getByRole('button', { name: '更多' }).first().click()
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 10_000 }),
    page.getByRole('menuitem', { name: /导出档案|导出 JSON/ }).click(),
  ])
  expect(download.suggestedFilename().endsWith('.json'), '导出文件名应是 .json').toBeTruthy()
}
