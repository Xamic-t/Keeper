<script setup lang="ts">
/**
 * 原图灯箱（`docs/50` F3）。
 * 覆盖层：关闭 / 上一张 / 下一张，关闭后页面滚动位置不动。
 */
import { computed, onUnmounted, watch } from 'vue'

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
  },
)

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

      <div class="relative flex min-h-0 flex-1 items-center justify-center px-2">
        <button
          v-if="canPrev"
          type="button"
          class="absolute left-3 grid h-11 w-11 place-items-center rounded-full bg-white/10 text-white transition hover:bg-white/20"
          aria-label="上一张"
          @click="prev"
        >
          <KIcon name="back" :size="22" />
        </button>
        <img
          :src="current.url"
          :alt="current.title"
          class="max-h-full max-w-full object-contain"
          data-testid="lightbox-image"
        />
        <button
          v-if="canNext"
          type="button"
          class="absolute right-3 grid h-11 w-11 place-items-center rounded-full bg-white/10 text-white transition hover:bg-white/20"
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
          data-testid="lightbox-close"
          @click="close"
        >
          关闭（Esc）
        </KButton>
      </div>
    </div>
  </Teleport>
</template>
