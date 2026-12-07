import type { InputHTMLAttributes, TextareaHTMLAttributes } from 'vue'

/**
 * Naive UI 输入类组件（`NInput` / `NInput type="textarea"`）的 `input-props` 类型。
 *
 * 为什么不直接写字面量：`input-props` 的类型是 `InputHTMLAttributes | TextareaHTMLAttributes`，
 * 里面没有 `data-*` 这类任意属性，直接写 `:input-props="{ 'data-testid': 'x' }"` 会被
 * `vue-tsc` 判成 TS2353。这里做一次显式窄化，让调用点保持干净。
 */
type NaiveInputProps = InputHTMLAttributes & TextareaHTMLAttributes

/**
 * 给 Naive UI 输入组件的**真实 `<input>` / `<textarea>`** 挂 `data-testid`。
 *
 * 为什么必须走 `input-props`：naive-ui 2.45.3 的 `NInput` 没有 `inheritAttrs: false`，
 * 裸写在组件标签上的 `id` / `data-testid` 会落到外层 `div.n-input` 上，
 * Playwright 的 `fill()` 会因为目标不是可编辑元素而失败（2026-12-07 实测）。
 *
 * @param id 写进 `data-testid` 的值
 * @param extra 需要一起透传给真实输入框的其它属性（如 `autocomplete`）
 */
export function inputTestId(id: string, extra: NaiveInputProps = {}): NaiveInputProps {
  return { ...extra, 'data-testid': id } as NaiveInputProps
}
