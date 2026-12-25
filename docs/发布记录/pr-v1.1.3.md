# PR Acceptance Record — Keeper `v1.1.3`

- **Branch**: `feat/v1.1.3-apple-motion` → `main` (`--no-ff`)
- **Date**: 2026-12-26
- **Theme**: 全站 Apple 级微交互与动效体系（9 项零重依赖动效）

## 1. Independent Strict Code Review (`reviewer-v113`) & Debug Zeroing (`debugger-v113`, `e83695f`)
- **P0 (2/2 resolved + regression tests)**:
  1. `motion.css` / `KSheet.vue`：`[data-state='open']` 入场与 `k-check-pop` 由 `both` 改为 `backwards`，解除 CSS Animation 级联层对移动端拖拽关闭内联 `transform`/`opacity` 与勾选按压态的覆盖。
  2. `router/index.ts`：`setupViewTransitions` 增加单调递增 `activeToken`、`prevVt.skipTransition()`、`vt.finished.catch(...)`、`hidden` 跳过与 2s 安全超时，根治快速连续切路由假死与未处理 Rejection。
- **P1 (3/3 resolved + regression tests)**:
  1. `KButton.vue` / `KChip.vue` / `motion.css`：移除 Tailwind v4 重复 `active:scale-[0.97]`（消除 `scale × transform` 双重缩放至 `0.9409`）并在 `prefers-reduced-motion` 增加 `scale: none !important`。
  2. `CalendarView.vue`：在 `safeTriangle.isInSafeZone` 生效时延迟切换兄弟悬浮气泡，绑定 `eventDragStart: closePreview` 并校验 `triggerEl.isConnected`。
  3. `AppShell.vue` / `KSegmented.vue` / `KTabs.vue`：补齐 `disposed` 标志、卸载取消 `rAF` 及隐藏重显重置 `animated=false`。
- **P2 (1/1 resolved)**: `TodayView.vue` 补齐 `@after-leave`/`@leave-cancelled` 内联样式清理，并将 `showDone` `<TransitionGroup>` 包裹独立 `<div>`。

## 2. Automated Gates & Real Browser QA
- **Frontend**: `vue-tsc --noEmit` (0 errors) · `vitest` (**25/25 files / 159 passed**) · `vite build` (PWA green).
- **Real Browser QA** (`http://127.0.0.1:5173`, `keeper-e2e`, Desktop + Mobile `390x844`): **5/5 PASS**, `console.error = 0`, post-login HTTP `>= 400 = 0`, E2E purged.
