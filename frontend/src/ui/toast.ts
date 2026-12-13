import { reactive } from 'vue'

export type ToastTone = 'info' | 'success' | 'warning' | 'error'

export interface ToastItem {
  id: number
  text: string
  tone: ToastTone
}

const state = reactive<{ items: ToastItem[] }>({
  items: [],
})

let nextId = 1

function push(text: string, tone: ToastTone = 'info', durationMs = 2600): void {
  const id = nextId++
  state.items.push({ id, text, tone })
  if (state.items.length > 3) {
    state.items.shift()
  }
  window.setTimeout(() => {
    const idx = state.items.findIndex((t) => t.id === id)
    if (idx !== -1) state.items.splice(idx, 1)
  }, durationMs)
}

export function useToast() {
  return {
    items: state.items,
    info: (text: string, durationMs?: number) => push(text, 'info', durationMs),
    success: (text: string, durationMs?: number) => push(text, 'success', durationMs),
    warning: (text: string, durationMs?: number) => push(text, 'warning', durationMs ?? 3400),
    error: (text: string, durationMs?: number) => push(text, 'error', durationMs ?? 4000),
  }
}
