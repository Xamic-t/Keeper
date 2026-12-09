// 待办 CRUD（docs/50 B3/E1）：全部在**今日页**做；`/todos` 只保留路由当引导页。
//
// 迁移动机：用户说"今日已有待办，待办页可以删了，全部并入今日"。
// 所以本用例同时钉住两件事：
//   ① 新建 → 出现在今日清单 → 点开编辑 → 删除 → 消失（完整 CRUD）
//   ② 旧链接 `/todos` 不 404，而且明确指向今日
//
// 选择器遵循 ARCHITECTURE §8.1：只用 getByRole / getByText / data-testid，
// 不用手写 class。

import { expect } from '../lib/harness.mjs'

export const meta = { name: 'todos', smoke: true, describe: '今日页建/改/删待办 + 待办页引导' }

export async function run({ page, config, shot }) {
  await page.goto(`${config.baseURL}/today`, { waitUntil: 'domcontentloaded' })

  // 种子数据在不在（这几条是日历用例的依赖，坏了要能看出是哪边坏的）
  await page.getByText('回访测试甲').first().waitFor({ state: 'visible', timeout: 15_000 })

  const title = `e2e 临时待办 ${Date.now()}`
  await page.getByTestId('today-new-todo').click()
  const titleInput = page.getByTestId('todo-title')
  await titleInput.waitFor({ state: 'visible', timeout: 10_000 })
  await titleInput.fill(title)
  await page.getByTestId('todo-save').click()
  await page.getByText(title).first().waitFor({ state: 'visible', timeout: 10_000 })
  await shot('created')

  // 点开改一下：把标题改掉，确认保存生效
  await page.getByText(title).first().click()
  await page.getByTestId('todo-title').waitFor({ state: 'visible', timeout: 10_000 })
  const renamed = `${title} 已改`
  await page.getByTestId('todo-title').fill(renamed)
  await page.getByTestId('todo-save').click()
  await page.getByText(renamed).first().waitFor({ state: 'visible', timeout: 10_000 })

  // 删除自己刚建的那条（Popconfirm 要点「确定删除」才算数）
  await page.getByText(renamed).first().click()
  await page.getByTestId('todo-title').waitFor({ state: 'visible', timeout: 10_000 })
  await page.getByRole('button', { name: '删除' }).click()
  await page.getByRole('button', { name: '确定删除' }).click()
  await page.waitForTimeout(1200)
  expect(await page.getByText(renamed).count(), '删除后不该还在清单里').toBe(0)

  // 旧链接不 404，并且把用户带去今日
  await page.goto(`${config.baseURL}/todos`, { waitUntil: 'domcontentloaded' })
  await page.getByTestId('todos-go-today').waitFor({ state: 'visible', timeout: 10_000 })
  expect(new URL(page.url()).pathname, '待办页路由必须保留').toBe('/todos')
  await page.getByTestId('todos-go-today').click()
  await page.waitForTimeout(800)
  expect(new URL(page.url()).pathname, '点「去今日」要真的到今日').toBe('/today')
  await shot('guide')
}
