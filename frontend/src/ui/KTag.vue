<script setup lang="ts">
withDefaults(
  defineProps<{
    pinned?: boolean
    outline?: boolean
  }>(),
  {
    pinned: false,
    outline: false,
  },
)
</script>

<template>
  <span
    class="inline-flex h-[26px] items-center gap-1 rounded-[6px] px-2.5 text-[12.5px]"
    :class="[
      outline ? 'border border-line-2 bg-transparent' : 'bg-[var(--color-tag-bg)]',
      pinned ? 'font-medium text-ink' : 'text-ink-2',
    ]"
  >
    <slot />
  </span>
</template>
