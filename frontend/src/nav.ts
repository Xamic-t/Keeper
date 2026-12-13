/**
 * 导航与路由的**单一事实源**（2026-11-03 新增）。
 *
 * 为什么抽出来：连续两次出问题都是同一类——
 *   「助理」加了一级菜单，但设置页里那张旧卡片没删；
 *   「账号管理」进了后台，但业务菜单里那个「账号」还留着。
 * 页面加了、旧入口没清，用户看到的就是"层级乱"。
 *
 * 所以把"哪些页在一级菜单里、哪些页只从别处进"写成数据，
 * 再用 `router/ia.test.ts` 断言**每条路由都必须被明确归类**：
 * 新加页面忘了归类，测试直接红。
 */

export interface NavItem {
  /** vue-router 的 route name */
  name: string
  label: string
  icon: string
}

/** 业务区一级菜单。桌面侧栏与手机底部 tab 共用这一份。 */
export const BUSINESS_NAV: NavItem[] = [
  // 2026-12-13 用户拍板：一级菜单 5 项（对话 / 今日 / 人 / 日历 / 产品）；往来收归「人」详情页「往来」页签。
  { name: 'assistant', label: '对话', icon: 'chat' },
  { name: 'today', label: '今日', icon: 'today' },
  { name: 'persons', label: '人', icon: 'persons' },
  { name: 'calendar', label: '日历', icon: 'calendar' },
  { name: 'products', label: '产品', icon: 'products' },
]

/**
 * 不在一级菜单、但**有明确入口**的页面。
 * 加一条必须写清"从哪进"，否则下一个人（或三个月后的我）会以为是孤儿。
 */
export const SECONDARY_ROUTES: Record<string, string> = {
  settings: '左下角账号区「设置」',
  person: '「人」列表点进详情（内含「往来」页签）',
  ledger: '深链接兼容页（往来主入口已收归「人」详情页「往来」页签）',
  admin: '左下角账号区「管理后台」（仅 owner）',
  // 投喂不再占 tab：手机右下悬浮按钮，桌面侧栏顶部主按钮（快捷键 N）
  ingest: '手机右下「投喂」悬浮按钮 / 桌面侧栏顶部「投喂」（快捷键 N）',
  // 「确认」是流程态，不是常驻导航：收进今日页的待确认区块
  confirm: '今日页「待确认」区块 / 对话里的待确认卡',
  // 待办主入口已合并到今日页，/todos 保留作深链接引导页（ARCHITECTURE §23.10）
  todos: '深链接兼容页（引导前往「今日」待办）',
}

/**
 * 已知的孤儿路由：**从界面上到不了**，只能手输地址。
 * 放在这里不是"允许它存在"，而是让它显形——`ia.test.ts` 会把它当作"待清理项"报出来。
 * D-31 已删掉唯一的孤儿 `/chat`（与「投喂」「对话」语义重叠，见 docs/36 D-4）。
 */
export const ORPHAN_ROUTES: string[] = []

/** 没有外壳的页面：登录页、管理后台（有自己的侧栏）。 */
export const BARE_LAYOUT_ROUTES: string[] = ['login', 'admin']
