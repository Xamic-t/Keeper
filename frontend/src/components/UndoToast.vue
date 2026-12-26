<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { v117Api, type RestoredItemOut, type TrashEntityType } from '@/api/v117'

const props = withDefaults(
  defineProps<{
    open: boolean
    message: string
    entityType?: TrashEntityType
    entityId?: number
    durationMs?: number
    undoLabel?: string
    autoCallRestore?: boolean
  }>(),
  {
    durationMs: 5000,
    undoLabel: '撤销',
    autoCallRestore: false,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  undo: []
  restored: [item: RestoredItemOut]
  expired: []
  error: [err: unknown]
}>()

const remainingMs = ref(props.durationMs)
const restoring = ref(false)
let expireTimer: ReturnType<typeof setTimeout> | null = null
let tickTimer: ReturnType<typeof setInterval> | null = null
let startedAt = 0
let requestToken = 0

const countdownCopy = computed(() =>
  props.autoCallRestore
    ? `${remainingSeconds.value} 秒后收起 · 可在回收站恢复`
    : `${remainingSeconds.value} 秒后移入 30 天回收站`,
)

const remainingSeconds = computed(() => Math.max(1, Math.ceil(remainingMs.value / 1000)))
const progressPercent = computed(() => {
  if (props.durationMs <= 0) return 0
  return Math.max(0, Math.min(100, Math.round((remainingMs.value / props.durationMs) * 100)))
})

function clearTimers() {
  if (expireTimer !== null) {
    clearTimeout(expireTimer)
    expireTimer = null
  }
  if (tickTimer !== null) {
    clearInterval(tickTimer)
    tickTimer = null
  }
}

function startCountdown() {
  clearTimers()
  remainingMs.value = props.durationMs
  startedAt = Date.now()
  tickTimer = setInterval(() => {
    const elapsed = Date.now() - startedAt
    remainingMs.value = Math.max(0, props.durationMs - elapsed)
  }, 100)
  expireTimer = setTimeout(() => {
    ++requestToken
    clearTimers()
    remainingMs.value = 0
    emit('expired')
    emit('update:open', false)
  }, props.durationMs)
}

async function handleUndo() {
  if (restoring.value) return
  clearTimers()
  if (props.autoCallRestore && props.entityType && props.entityId !== undefined) {
    const token = ++requestToken
    restoring.value = true
    try {
      const restored = await v117Api.restoreTrash(props.entityType, props.entityId)
      if (token !== requestToken) return
      emit('restored', restored)
      emit('undo')
      emit('update:open', false)
    } catch (err) {
      if (token !== requestToken) return
      emit('error', err)
      if (props.open) {
        startCountdown()
      }
    } finally {
      if (token === requestToken) {
        restoring.value = false
      }
    }
    return
  }
  ++requestToken
  emit('undo')
  emit('update:open', false)
}

function handleDismiss() {
  ++requestToken
  clearTimers()
  restoring.value = false
  emit('update:open', false)
}

watch(
  () => [props.open, props.message, props.entityType, props.entityId] as const,
  ([isOpen]) => {
    ++requestToken
    restoring.value = false
    if (isOpen) {
      startCountdown()
    } else {
      clearTimers()
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  ++requestToken
  clearTimers()
})
</script>

<template>
  <div
    v-if="open"
    role="status"
    aria-live="polite"
    data-testid="undo-toast"
    class="pointer-events-auto fixed inset-x-0 bottom-[104px] z-[92] flex justify-center px-4 min-[900px]:bottom-8"
  >
    <div
      class="relative w-full max-w-[420px] overflow-hidden rounded-[2px] border border-line-2 bg-ink text-bg shadow-[var(--shadow-keeper)]"
    >
      <div class="flex items-center justify-between gap-3 px-4 py-3 text-[13.5px]">
        <div class="min-w-0 flex-1">
          <span class="block truncate font-medium">{{ message }}</span>
          <span class="num tabular-nums text-[11.5px] opacity-70" data-testid="undo-toast-countdown">
            {{ countdownCopy }}
          </span>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <button
            type="button"
            class="rounded-[2px] bg-bg px-3 py-1 text-[13px] font-semibold text-ink transition-opacity hover:opacity-90 disabled:opacity-50"
            :disabled="restoring"
            data-testid="undo-toast-btn"
            @click="handleUndo"
          >
            {{ restoring ? '恢复中…' : undoLabel }}
          </button>
          <button
            type="button"
            aria-label="关闭提示"
            class="px-1 text-[12px] opacity-65 hover:opacity-100"
            data-testid="undo-toast-close"
            @click="handleDismiss"
          >
            ×
          </button>
        </div>
      </div>
      <div class="h-[2px] w-full bg-bg/15">
        <div
          class="h-full bg-bg/70 transition-[width] duration-100 ease-linear"
          :style="{ width: `${progressPercent}%` }"
        />
      </div>
    </div>
  </div>
</template>
