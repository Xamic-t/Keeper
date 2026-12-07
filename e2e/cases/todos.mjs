// 待办：新建 → 出现在列表 → 删除 → 消失。
// 用带时间戳的标题，并且自己删干净，不给下次跑留垃圾。
//
// Naive UI 迁移后（docs/44 第六节 / ARCHITECTURE §8.1）：
//  · 不再用手写 class 与 Tailwind 布局类定位，改 getByRole / getByText / data-testid
//  · `form input` 的锚点换成 NInput 内层 input 上的 data-testid（input-props 透传）
//  · 行容器 `div.flex.items-center` 换成业务元素上的 data-testid="todo-row"

import { expect } from '../lib/harness.mjs'

export const meta = { name: 'todos', smoke: true, describe: '新建、勾选、删除待办' }

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/todos`, { waitUntil: 'domcontentloaded' })
  const titleInput = page.getByTestId('todo-title-input')
  await titleInput.waitFor({ state: 'visible', timeout: 15_000 })

  // 种子数据在不在（这三条是日历用例的依赖，坏了要能看出来是哪边坏的）
  // 必须等列表真的渲染完：输入框一出现就断言，会撞在"加载中…"上
  await page.getByText('回访测试甲').first().waitFor({ state: 'visible', timeout: 15_000 })
  await shot('list')

  const title = `e2e 临时待办 ${Date.now()}`
  await titleInput.fill(title)
  await page.getByRole('button', { name: '添加' }).click()
  await page.getByText(title).first().waitFor({ state: 'visible', timeout: 10_000 })
  await shot('created')

  // 删除自己刚建的那条
  const row = page.getByTestId('todo-row').filter({ hasText: title }).first()
  await row.getByRole('button', { name: '删除' }).click()
  await page.waitForTimeout(1200)
  expect(await page.getByText(title).count(), '删除后不该还在列表里').toBe(0)
}
