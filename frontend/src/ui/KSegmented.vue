<script setup lang="ts">
import {
  computed,
  nextTick,
  onMounted,
  onUnmounted,
  ref,
  watch,
} from 'vue'
import { ToggleGroupItem, ToggleGroupRoot } from 'reka-ui'

export interface SegmentedOption {
  label: string
  value: string
  disabled?: boolean
}

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    modelValue: string
    options: SegmentedOption[]
    fullWidth?: boolean
    disabled?: boolean
  }>(),
  {
    fullWidth: false,
    disabled: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

const pillElRef = ref<HTMLElement | null>(null)
const pillX = ref(0)
const pillWidth = ref(0)
const pillReady = ref(false)
const pillAnimated = ref(false)

let resizeObserver: ResizeObserver | null = null
let rafId: number | null = null
let disposed = false

function cancelAnimRaf() {
  if (rafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(rafId)
  }
  rafId = null
}

const pillStyle = computed(() => {
  if (!pillReady.value || pillWidth.value <= 0) {
    return { opacity: '0', width: '0px', transform: 'translate3d(0, 0, 0)' }
  }
  return {
    opacity: '1',
    width: `${pillWidth.value}px`,
    transform: `translate3d(${pillX.value}px, 0, 0)`,
  }
})

function measurePill() {
  if (disposed) return
  const rootEl = pillElRef.value?.parentElement
  if (!rootEl) return
  const activeEl =
    rootEl.querySelector<HTMLElement>('[data-state="on"]') ??
    rootEl.querySelector<HTMLElement>('[aria-pressed="true"]')
  if (!activeEl || activeEl.offsetWidth <= 0) {
    cancelAnimRaf()
    pillReady.value = false
    pillAnimated.value = false
    return
  }
  pillX.value = activeEl.offsetLeft
  pillWidth.value = activeEl.offsetWidth
  if (!pillReady.value) {
    pillReady.value = true
    pillAnimated.value = false
    cancelAnimRaf()
    if (typeof requestAnimationFrame === 'function') {
      rafId = requestAnimationFrame(() => {
        rafId = null
        if (!disposed && pillReady.value) {
          pillAnimated.value = true
        }
      })
    } else {
      pillAnimated.value = true
    }
  }
}

function onUpdate(val: unknown) {
  if (typeof val === 'string' && val.length > 0) {
    emit('update:modelValue', val)
  }
}

watch(
  [() => props.modelValue, () => props.options, () => props.fullWidth],
  () => {
    measurePill()
  },
  { deep: true, flush: 'post' },
)

onMounted(() => {
  void nextTick(() => {
    if (disposed) return
    measurePill()
    const rootEl = pillElRef.value?.parentElement
    if (rootEl && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => measurePill())
      resizeObserver.observe(rootEl)
    }
  })
})

onUnmounted(() => {
  disposed = true
  cancelAnimRaf()
  resizeObserver?.disconnect()
  resizeObserver = null
})
</script>

<template>
  <ToggleGroupRoot
    v-bind="$attrs"
    type="single"
    :model-value="modelValue"
    :disabled="disabled"
    class="relative inline-flex gap-0.5 rounded-[10px] bg-[var(--color-seg-bg)] p-[3px]"
    :class="fullWidth ? 'flex w-full' : ''"
    @update:model-value="onUpdate"
  >
    <span
      ref="pillElRef"
      aria-hidden="true"
      data-testid="k-segmented-pill"
      class="k-sliding-pill absolute top-[3px] bottom-[3px] left-0 z-0 rounded-[7px] bg-surface shadow-[0_1px_2px_rgb(0_0_0/0.08),0_0_0_1px_var(--color-line)]"
      :class="pillAnimated ? 'k-sliding-pill-animated' : ''"
      :style="pillStyle"
    />
    <ToggleGroupItem
      v-for="opt in options"
      :key="opt.value"
      :value="opt.value"
      :disabled="opt.disabled"
      :data-active="props.modelValue === opt.value ? 'true' : undefined"
      class="k-tactile relative z-[1] h-[30px] whitespace-nowrap rounded-[7px] px-3 text-[13px] before:absolute before:-inset-y-2 before:inset-x-0 before:content-[''] sm:before:hidden disabled:opacity-40"
      :class="[
        fullWidth ? 'flex-1 text-center' : '',
        props.modelValue === opt.value
          ? pillReady
            ? 'font-semibold text-ink'
            : 'bg-surface font-semibold text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08),0_0_0_1px_var(--color-line)]'
          : 'text-ink-2 hover:text-ink',
      ]"
    >
      {{ opt.label }}
    </ToggleGroupItem>
  </ToggleGroupRoot>
</template>
