<script setup lang="ts">
import { ref, watch } from 'vue'
import {
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogOverlay,
  DialogPortal,
  DialogRoot,
  DialogTitle,
} from 'reka-ui'

import KIcon from './KIcon.vue'
import KIconButton from './KIconButton.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    open: boolean
    title: string
    description?: string
    center?: boolean
  }>(),
  {
    center: false,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

const dragY = ref(0)
const dragging = ref(false)
let touchStartY: number | null = null

function onOpenChange(val: boolean) {
  emit('update:open', val)
}

function onHandleTouchStart(event: TouchEvent) {
  if (typeof window !== 'undefined' && window.innerWidth >= 900) return
  if (event.touches.length !== 1) return
  touchStartY = event.touches[0].clientY
  dragging.value = true
}

function onHandleTouchMove(event: TouchEvent) {
  if (touchStartY === null || event.touches.length !== 1) return
  const delta = event.touches[0].clientY - touchStartY
  if (delta > 0) {
    dragY.value = Math.min(delta, 240)
  }
}

function onHandleTouchEnd() {
  if (touchStartY === null) return
  const shouldClose = dragY.value >= 88
  touchStartY = null
  dragging.value = false
  dragY.value = 0
  if (shouldClose) emit('update:open', false)
}

watch(
  () => props.open,
  (isOpen) => {
    if (!isOpen) {
      touchStartY = null
      dragging.value = false
      dragY.value = 0
    }
  },
)
</script>

<template>
  <DialogRoot :open="open" @update:open="onOpenChange">
    <DialogPortal>
      <DialogOverlay
        class="k-sheet-overlay fixed inset-0 z-[60] bg-[var(--scrim-keeper)]"
      />
      <DialogContent
        v-bind="$attrs"
        :aria-describedby="description ? undefined : undefined"
        :style="dragY > 0 ? { transform: `translateY(${dragY}px)` } : undefined"
        class="fixed z-[61] flex flex-col bg-surface text-ink shadow-[var(--shadow-keeper)] outline-none"
        :class="[
          dragging ? 'transition-none' : 'transition-transform duration-200 ease-[var(--ease-keeper)]',
          center
            ? 'k-sheet-center inset-x-0 bottom-0 max-h-[90dvh] rounded-t-[20px] min-[900px]:inset-auto min-[900px]:top-1/2 min-[900px]:left-1/2 min-[900px]:max-h-[86dvh] min-[900px]:w-[560px] min-[900px]:-translate-x-1/2 min-[900px]:-translate-y-1/2 min-[900px]:rounded-[18px] min-[900px]:border min-[900px]:border-line'
            : 'k-sheet-drawer inset-x-0 bottom-0 max-h-[90dvh] rounded-t-[20px] min-[900px]:inset-y-0 min-[900px]:right-0 min-[900px]:left-auto min-[900px]:max-h-none min-[900px]:w-[440px] min-[900px]:rounded-none min-[900px]:border-l min-[900px]:border-line',
        ]"
      >
        <div
          class="touch-none select-none"
          data-testid="sheet-drag-handle"
          @touchstart.passive="onHandleTouchStart"
          @touchmove.passive="onHandleTouchMove"
          @touchend="onHandleTouchEnd"
          @touchcancel="onHandleTouchEnd"
        >
          <div class="mx-auto mt-2 mb-0.5 h-[5px] w-[38px] shrink-0 rounded-full bg-line-2 min-[900px]:hidden" />
          <div class="flex shrink-0 items-center justify-between px-5 pt-2 pb-3 min-[900px]:px-6 min-[900px]:pt-5 min-[900px]:pb-3.5">
          <div>
            <DialogTitle class="font-serif text-[19px] font-bold leading-snug text-ink">
              {{ title }}
            </DialogTitle>
            <DialogDescription v-if="description" class="mt-0.5 text-[12.5px] text-ink-3">
              {{ description }}
            </DialogDescription>
            <DialogDescription v-else class="sr-only">{{ title }}</DialogDescription>
          </div>
          <DialogClose as-child>
            <KIconButton label="关闭">
              <KIcon name="x" :size="18" />
            </KIconButton>
          </DialogClose>
          </div>
        </div>

        <div class="flex-1 overflow-y-auto px-5 pt-1 pb-5 min-[900px]:px-6 min-[900px]:pb-6">
          <slot />
        </div>

        <div
          v-if="$slots.footer"
          class="flex shrink-0 items-center gap-2.5 border-t border-line px-5 pt-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] min-[900px]:px-6 min-[900px]:py-4"
        >
          <slot name="footer" />
        </div>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
