/**
 * 信息架构的可执行约束。
 *
 * 这不是"测代码"，是防止 IA 再次退化的护栏：**每条路由都必须被明确归类**——
 * 要么在一级菜单里，要么在 SECONDARY_ROUTES 里写清从哪进，
 * 要么老实待在 ORPHAN_ROUTES 里（会被单独报出来，逼着清理）。
 *
 * 背景：2026-11-03 用户连续两次指出层级问题——助理和账号管理都出现了"页面加了、
 * 旧入口没删"（设置页里两张卡片）。靠人记没用，靠测试红。
 */

import { describe, expect, it } from 'vitest'

import router from '@/router'
import { BARE_LAYOUT_ROUTES, BUSINESS_NAV, ORPHAN_ROUTES, SECONDARY_ROUTES } from '@/nav'

function routeNames(): string[] {
  return router
    .getRoutes()
    .map((record) => String(record.name ?? ''))
    .filter((name) => name && name !== 'pathMatch' && !name.startsWith('pathMatch'))
}

describe('信息架构', () => {
  it('每条路由都被明确归类（一级菜单 / 二级入口 / 孤儿）', () => {
    const classified = new Set([
      ...BUSINESS_NAV.map((item) => item.name),
      ...Object.keys(SECONDARY_ROUTES),
      ...ORPHAN_ROUTES,
      'login',
    ])
    const unclassified = routeNames().filter((name) => !classified.has(name))
    expect(unclassified, `这些页面没有归到任何一层，请先在 nav.ts 归类：${unclassified.join(', ')}`).toEqual([])
  })

  it('一级菜单里的页面必须真的存在（改名了要同步）', () => {
    const names = new Set(routeNames())
    const missing = BUSINESS_NAV.map((item) => item.name).filter((name) => !names.has(name))
    expect(missing, `导航指向了不存在的路由：${missing.join(', ')}`).toEqual([])
  })

  it('一级菜单不许有重复项（同一页挂两次是 IA 事故）', () => {
    const names = BUSINESS_NAV.map((item) => item.name)
    expect(new Set(names).size).toBe(names.length)
  })

  it('一级菜单固定为黄金 4 Tab（对话 / 客户 / 日历 / 我的）', () => {
    expect(BUSINESS_NAV).toHaveLength(4)
    expect(BUSINESS_NAV.map((item) => item.name)).toEqual([
      'assistant',
      'persons',
      'calendar',
      'settings',
    ])
    expect(BUSINESS_NAV.map((item) => item.label)).toEqual(['对话', '客户', '日历', '我的'])
    expect(BUSINESS_NAV.map((item) => item.name)).not.toContain('ledger')
  })

  it('产品与今日均收归二级入口，不再占一级菜单', () => {
    const primaryNames = BUSINESS_NAV.map((item) => item.name)
    expect(primaryNames).not.toContain('products')
    expect(primaryNames).not.toContain('today')
    expect(SECONDARY_ROUTES.products).toBeTruthy()
    expect(SECONDARY_ROUTES.today).toBeTruthy()
  })

  it('/today 兼容重定向至「日历 → 今日清单」并保留查询参数', () => {
    const record = router.getRoutes().find((item) => item.name === 'today')
    expect(record).toBeTruthy()
    expect(typeof record?.redirect).toBe('function')
    const target = (record?.redirect as (to: { query: Record<string, string> }) => unknown)({
      query: { demo: '1' },
    })
    expect(target).toEqual({ name: 'calendar', query: { demo: '1', view: 'today' } })
  })

  it('管理后台不在业务菜单里，且只有 owner 能进', () => {
    expect(BUSINESS_NAV.map((item) => item.name)).not.toContain('admin')
    const record = router.getRoutes().find((item) => item.name === 'admin')
    expect(record?.meta.ownerOnly).toBe(true)
    expect(record?.meta.layout).toBe('admin')
  })

  it('孤儿路由必须为 0（D-31）', () => {
    // 2026-12-08：唯一一个孤儿 /chat 已删（与「投喂」「对话」语义重叠）。
    // 以后想恢复某个页面，先给它一个入口，再从这里删——不准"能访问但点不到"。
    expect(ORPHAN_ROUTES).toEqual([])
  })

  it('一级菜单里的文案不许重复（同一功能两个名字＝用户找不到）', () => {
    const labels = BUSINESS_NAV.map((item) => item.label)
    expect(new Set(labels).size).toBe(labels.length)
  })

  it('裸布局（无业务外壳）的页面是名单里的那几个', () => {
    const bare = router
      .getRoutes()
      .filter((record) => record.meta.layout === 'admin')
      .map((record) => String(record.name))
    expect(bare.sort()).toEqual(['admin'])
    expect(BARE_LAYOUT_ROUTES).toContain('login')
  })
})
