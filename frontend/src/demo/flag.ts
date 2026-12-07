/**
 * 离线演示模式的开关。
 *
 * 单独拆出来是因为 `api/client.ts`（最底层）需要在**每次请求前同步**判断是否处于演示模式，
 * 而演示数据本身（`./fixtures`，约 6.9 KB）只在真的进入演示模式时才用得上。
 * 拆开之后 `client.ts` 只静态引入这个几十行的小文件，数据本体走 `import()` 按需加载，
 * 不再被拖进首屏 chunk（ARCHITECTURE §7.6.2 落地约束 5）。
 */

export const DEMO_KEY = 'keeper.demo'

export function demoEnabled(): boolean {
  if (import.meta.env.VITE_DEMO_MODE === 'true') return true
  if (typeof window === 'undefined') return false
  if (new URLSearchParams(window.location.search).get('demo') === '1') {
    sessionStorage.setItem(DEMO_KEY, '1')
  }
  return sessionStorage.getItem(DEMO_KEY) === '1'
}

export function enableDemo(): void {
  sessionStorage.setItem(DEMO_KEY, '1')
}

export function disableDemo(): void {
  sessionStorage.removeItem(DEMO_KEY)
}
