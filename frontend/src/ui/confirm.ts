import { reactive } from 'vue'

export interface ConfirmOptions {
  title: string
  content: string
  confirmText?: string
  cancelText?: string
  danger?: boolean
}

interface ConfirmState {
  open: boolean
  title: string
  content: string
  confirmText: string
  cancelText: string
  danger: boolean
  resolve: ((ok: boolean) => void) | null
}

const state = reactive<ConfirmState>({
  open: false,
  title: '',
  content: '',
  confirmText: '确认',
  cancelText: '取消',
  danger: false,
  resolve: null,
})

export function confirmState(): ConfirmState {
  return state
}

export function settleConfirm(result: boolean): void {
  const fn = state.resolve
  state.open = false
  state.resolve = null
  if (fn) fn(result)
}

export function useConfirm() {
  return function confirm(options: ConfirmOptions): Promise<boolean> {
    if (state.resolve) {
      state.resolve(false)
    }
    return new Promise<boolean>((resolve) => {
      state.title = options.title
      state.content = options.content
      state.confirmText = options.confirmText ?? '确认'
      state.cancelText = options.cancelText ?? '取消'
      state.danger = options.danger ?? false
      state.resolve = resolve
      state.open = true
    })
  }
}
