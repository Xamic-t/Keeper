<script setup lang="ts">
/**
 * 原图灯箱（`docs/50` F3）。
 *
 * 用户原话：「看原始截图没有返回按钮，回不到刚才位置」。
 * 原来原图是 `<a target="_blank">` 直链：跳走了就回不来，滚动位置也丢了。
 * 灯箱做成覆盖层：关闭 / 上一张 / 下一张，关闭后页面滚动位置不动。
 */
import { computed, onUnmounted, watch } from 'vue'
import { NButton } from 'naive-ui'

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

// 打开时锁住 body 滚动，关闭时恢复——否则背景会跟着滚，"回不到刚才位置"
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
      class="fixed inset-0 z-50 flex flex-col bg-black/85"
      data-testid="lightbox"
      @click.self="close"
    >
      <div class="flex items-center justify-between px-4 py-3 text-sm text-white">
        <span class="truncate">{{ current.title }}</span>
        <span class="shrink-0 text-xs text-white/70">
          {{ index + 1 }} / {{ images.length }}
        </span>
      </div>

      <div class="relative flex min-h-0 flex-1 items-center justify-center px-2">
        <NButton
          v-if="canPrev"
          quaternary
          class="absolute left-2 text-2xl text-white"
          aria-label="上一张"
          @click="prev"
        >
          ‹
        </NButton>
        <img
          :src="current.url"
          :alt="current.title"
          class="max-h-full max-w-full object-contain"
          data-testid="lightbox-image"
        />
        <NButton
          v-if="canNext"
          quaternary
          class="absolute right-2 text-2xl text-white"
          aria-label="下一张"
          @click="next"
        >
          ›
        </NButton>
      </div>

      <div class="flex justify-center gap-3 px-4 py-4">
        <NButton secondary size="small" data-testid="lightbox-close" @click="close">
          关闭（Esc）
        </NButton>
      </div>
    </div>
  </Teleport>
</template>
