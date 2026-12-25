<script setup lang="ts">
import {
  computed,
  nextTick,
  onMounted,
  onUnmounted,
  ref,
  watch,
} from 'vue'
import { TabsList, TabsRoot, TabsTrigger } from 'reka-ui'

export interface TabItem {
  key: string
  label: string
  count?: number | string
  testId?: string
}

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    modelValue: string
    items: TabItem[]
    sticky?: boolean
    orientation?: 'horizontal' | 'vertical'
    responsiveVertical?: boolean
  }>(),
  {
    sticky: false,
    orientation: 'horizontal',
    responsiveVertical: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

const indicatorElRef = ref<HTMLElement | null>(null)
const isVerticalLayout = ref(props.orientation === 'vertical')
const indX = ref(0)
const indY = ref(0)
const indW = ref(0)
const indH = ref(0)
const indReady = ref(false)
const indAnimated = ref(false)

let resizeObserver: ResizeObserver | null = null
let rafId: number | null = null
let disposed = false

function cancelAnimRaf() {
  if (rafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(rafId)
  }
  rafId = null
}

const indicatorStyle = computed(() => {
  if (!indReady.value || indW.value <= 0) {
    return { opacity: '0', width: '0px', transform: 'translate3d(0, 0, 0)' }
  }
  if (isVerticalLayout.value) {
    return {
      opacity: '1',
      width: `${indW.value}px`,
      height: `${indH.value}px`,
      transform: `translate3d(${indX.value}px, ${indY.value}px, 0)`,
    }
  }
  return {
    opacity: '1',
    width: `${indW.value}px`,
    height: '2px',
    transform: `translate3d(${indX.value}px, 0, 0)`,
  }
})

function measureIndicator() {
  if (disposed) return
  const listEl = indicatorElRef.value?.parentElement
  if (!listEl) return

  if (props.orientation === 'vertical') {
    isVerticalLayout.value = true
  } else if (props.responsiveVertical && typeof window !== 'undefined') {
    isVerticalLayout.value = window.getComputedStyle(listEl).flexDirection === 'column'
  } else {
    isVerticalLayout.value = false
  }

  const activeEl =
    listEl.querySelector<HTMLElement>('[data-state="active"]') ??
    listEl.querySelector<HTMLElement>('[aria-selected="true"]') ??
    listEl.querySelector<HTMLElement>('[data-active="true"]')
  if (!activeEl || activeEl.offsetWidth <= 0) {
    cancelAnimRaf()
    indReady.value = false
    indAnimated.value = false
    return
  }

  indX.value = activeEl.offsetLeft
  indY.value = activeEl.offsetTop
  indW.value = activeEl.offsetWidth
  indH.value = activeEl.offsetHeight

  if (!indReady.value) {
    indReady.value = true
    indAnimated.value = false
    cancelAnimRaf()
    if (typeof requestAnimationFrame === 'function') {
      rafId = requestAnimationFrame(() => {
        rafId = null
        if (!disposed && indReady.value) {
          indAnimated.value = true
        }
      })
    } else {
      indAnimated.value = true
    }
  }
}

function onUpdate(val: unknown) {
  if (typeof val === 'string') {
    emit('update:modelValue', val)
  }
}

watch(
  [() => props.modelValue, () => props.items, () => props.orientation, () => props.responsiveVertical],
  () => {
    measureIndicator()
  },
  { deep: true, flush: 'post' },
)

onMounted(() => {
  void nextTick(() => {
    if (disposed) return
    measureIndicator()
    const listEl = indicatorElRef.value?.parentElement
    if (listEl && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => measureIndicator())
      resizeObserver.observe(listEl)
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
  <TabsRoot
    v-bind="$attrs"
    :model-value="modelValue"
    :orientation="orientation"
    @update:model-value="onUpdate"
  >
    <TabsList
      :class="
        responsiveVertical
          ? 'no-scrollbar relative flex gap-5 overflow-x-auto border-b border-line bg-bg @[900px]/app:flex-col @[900px]/app:gap-0.5 @[900px]/app:overflow-visible @[900px]/app:border-b-0'
          : orientation === 'vertical'
            ? 'relative flex flex-col gap-0.5'
            : [
                'no-scrollbar relative flex gap-6 overflow-x-auto border-b border-line bg-bg',
                sticky ? 'sticky top-0 z-10' : '',
              ]
      "
    >
      <span
        ref="indicatorElRef"
        aria-hidden="true"
        data-testid="k-tabs-indicator"
        class="k-sliding-pill absolute left-0"
        :class="[
          indAnimated ? 'k-sliding-pill-animated' : '',
          isVerticalLayout
            ? 'top-0 z-0 rounded-[8px] bg-surface shadow-[0_0_0_1px_var(--color-line)]'
            : 'bottom-0 z-[2] rounded-full bg-ink',
        ]"
        :style="indicatorStyle"
      />
      <TabsTrigger
        v-for="item in items"
        :key="item.key"
        :value="item.key"
        :data-testid="item.testId"
        :data-active="props.modelValue === item.key ? 'true' : undefined"
        :class="
          responsiveVertical
            ? [
                'k-tactile relative z-[1] -mb-px flex shrink-0 items-baseline gap-1.5 whitespace-nowrap border-b-2 py-3 text-[14.5px] @[900px]/app:mb-0 @[900px]/app:h-10 @[900px]/app:items-center @[900px]/app:justify-between @[900px]/app:rounded-[8px] @[900px]/app:border-b-0 @[900px]/app:px-3 @[900px]/app:py-0 @[900px]/app:text-left @[900px]/app:text-[14px]',
                props.modelValue === item.key
                  ? indReady
                    ? 'border-transparent font-semibold text-ink'
                    : 'border-ink font-semibold text-ink @[900px]/app:bg-surface @[900px]/app:shadow-[0_0_0_1px_var(--color-line)]'
                  : 'border-transparent text-ink-3 hover:text-ink-2 @[900px]/app:text-ink-2 @[900px]/app:hover:bg-line @[900px]/app:hover:text-ink',
              ]
            : orientation === 'vertical'
              ? [
                  'k-tactile relative z-[1] flex h-10 items-center justify-between rounded-[8px] px-3 text-left text-[14px]',
                  props.modelValue === item.key
                    ? indReady
                      ? 'font-semibold text-ink'
                      : 'bg-surface font-semibold text-ink shadow-[0_0_0_1px_var(--color-line)]'
                    : 'text-ink-2 hover:bg-line hover:text-ink',
                ]
              : [
                  'k-tactile relative z-[1] -mb-px flex shrink-0 items-baseline gap-1.5 whitespace-nowrap border-b-2 py-3 text-[14.5px]',
                  props.modelValue === item.key
                    ? indReady
                      ? 'border-transparent font-semibold text-ink'
                      : 'border-ink font-semibold text-ink'
                    : 'border-transparent text-ink-3 hover:text-ink-2',
                ]
        "
      >
        <span>{{ item.label }}</span>
        <small
          v-if="item.count !== undefined && item.count !== ''"
          class="num text-[12px] font-normal text-ink-3"
        >
          {{ item.count }}
        </small>
      </TabsTrigger>
    </TabsList>
    <slot />
  </TabsRoot>
</template>
