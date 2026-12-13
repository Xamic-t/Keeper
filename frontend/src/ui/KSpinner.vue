<script setup lang="ts">
withDefaults(
  defineProps<{
    size?: 'sm' | 'md' | 'lg'
    label?: string
  }>(),
  {
    size: 'md',
    label: '加载中',
  },
)

const sizeClass: Record<'sm' | 'md' | 'lg', string> = {
  sm: 'h-3 w-3 border-[1.5px]',
  md: 'h-4 w-4 border-[1.5px]',
  lg: 'h-6 w-6 border-2',
}
</script>

<template>
  <span
    role="status"
    :aria-label="label"
    class="inline-block shrink-0 animate-spin rounded-full border-line-2 border-t-ink"
    :class="sizeClass[size]"
  />
</template>
