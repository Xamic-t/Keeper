<script setup lang="ts">
/**
 * 原图灯箱（`docs/50` F3）。
 * 覆盖层：关闭 / 上一张 / 下一张，关闭后页面滚动位置不动。
 */
import { computed, onUnmounted, ref, watch } from 'vue'

import { resolveAuthImageUrl } from '@/lib/authMedia'
import { isNativePlatform } from '@/lib/native'
import KButton from '@/ui/KButton.vue'
import KIcon from '@/ui/KIcon.vue'

export interface LightboxImage {
  id: number
  url: string
  title: string
}

const props = defineProps<{
  show: boolean
  images: LightboxImage[]
  index: number
}>()

const emit = defineEmits<{
  (event: 'update:show', value: boolean): void
  (event: 'update:index', value: number): void
}>()

const current = computed<LightboxImage | null>(() => props.images[props.index] ?? null)
const canPrev = computed(() => props.index > 0)
const canNext = computed(() => props.index < props.images.length - 1)

const resolvedUrl = ref('')
let resolveToken = 0

watch(
  () => [props.show, current.value?.url ?? ''] as const,
  ([open, url]) => {
    const token = ++resolveToken
    if (!open || !url) {
      resolvedUrl.value = ''
      return
    }
    if (!isNativePlatform()) {
      resolvedUrl.value = url
      return
    }
    resolvedUrl.value = ''
    void resolveAuthImageUrl(url).then((next) => {
      if (token === resolveToken) resolvedUrl.value = next
    })
  },
  { immediate: true },
)

const scale = ref(1)
let swipeStartX: number | null = null
let pinchStartDist: number | null = null
let pinchStartScale = 1
let lastTapAt = 0

function resetZoom() {
  scale.value = 1
}

function toggleZoom() {
  scale.value = scale.value > 1.1 ? 1 : 2.2
}

function touchDistance(a: Touch, b: Touch): number {
  return Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY)
}

function onTouchStart(event: TouchEvent) {
  if (event.touches.length === 2) {
    pinchStartDist = touchDistance(event.touches[0], event.touches[1])
    pinchStartScale = scale.value
    swipeStartX = null
    return
  }
  if (event.touches.length === 1) {
    const now = Date.now()
    if (now - lastTapAt < 280) {
      toggleZoom()
      lastTapAt = 0
      swipeStartX = null
      return
    }
    lastTapAt = now
    swipeStartX = scale.value <= 1.05 ? event.touches[0].clientX : null
  }
}

function onTouchMove(event: TouchEvent) {
  if (event.touches.length === 2 && pinchStartDist && pinchStartDist > 0) {
    const dist = touchDistance(event.touches[0], event.touches[1])
    scale.value = Math.min(Math.max(pinchStartScale * (dist / pinchStartDist), 1), 3)
  }
}

function onTouchEnd(event: TouchEvent) {
  if (event.touches.length < 2) {
    pinchStartDist = null
  }
  if (swipeStartX !== null && event.changedTouches.length === 1 && scale.value <= 1.05) {
    const dx = event.changedTouches[0].clientX - swipeStartX
    if (dx <= -48 && canNext.value) next()
    else if (dx >= 48 && canPrev.value) prev()
  }
  swipeStartX = null
}

function close() {
  emit('update:show', false)
}

function prev() {
  if (canPrev.value) emit('update:index', props.index - 1)
}

function next() {
  if (canNext.value) emit('update:index', props.index + 1)
}

function onKeydown(event: KeyboardEvent) {
  if (!props.show) return
  if (event.key === 'Escape') close()
  if (event.key === 'ArrowLeft') prev()
  if (event.key === 'ArrowRight') next()
}

watch(
  () => props.show,
  (open) => {
    document.body.style.overflow = open ? 'hidden' : ''
    if (!open) resetZoom()
  },
)

watch(() => props.index, resetZoom)

window.addEventListener('keydown', onKeydown)
onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="show && current"
      role="dialog"
      aria-modal="true"
      aria-label="原图预览"
      class="fixed inset-0 z-[85] flex flex-col bg-black/88"
      data-testid="lightbox"
      @click.self="close"
    >
      <div class="flex items-center justify-between px-4 py-3 text-sm text-white">
        <span class="truncate">{{ current.title }}</span>
        <span class="num shrink-0 text-xs text-white/70">
          {{ index + 1 }} / {{ images.length }}
        </span>
      </div>

      <div
        class="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden px-2"
        @touchstart.passive="onTouchStart"
        @touchmove.passive="onTouchMove"
        @touchend="onTouchEnd"
      >
        <button
          v-if="canPrev"
          type="button"
          class="absolute left-3 z-10 grid h-11 w-11 place-items-center rounded-full bg-white/10 text-white transition hover:bg-white/20"
          aria-label="上一张"
          @click="prev"
        >
          <KIcon name="back" :size="22" />
        </button>
        <img
          v-if="resolvedUrl"
          :src="resolvedUrl"
          :alt="current.title"
          :style="{ transform: `scale(${scale.toFixed(2)})` }"
          class="max-h-full max-w-full cursor-zoom-in object-contain transition-transform duration-150 select-none"
          data-testid="lightbox-image"
          @dblclick="toggleZoom"
        />
        <button
          v-if="canNext"
          type="button"
          class="absolute right-3 z-10 grid h-11 w-11 place-items-center rounded-full bg-white/10 text-white transition hover:bg-white/20"
          aria-label="下一张"
          @click="next"
        >
          <KIcon name="chev" :size="22" />
        </button>
      </div>

      <div class="flex justify-center gap-3 px-4 py-4">
        <KButton
          variant="line"
          size="sm"
          class="!border-white/30 !text-white hover:!bg-white/10"
          data-testid="lightbox-zoom"
          @click="toggleZoom"
        >
          {{ scale > 1.1 ? '还原 1×' : '放大查看' }}
        </KButton>
        <KButton
          variant="line"
          size="sm"
          class="!border-white/30 !text-white hover:!bg-white/10"
          data-testid="lightbox-close"
          @click="close"
        >
          关闭（Esc）
        </KButton>
      </div>
    </div>
  </Teleport>
</template>
