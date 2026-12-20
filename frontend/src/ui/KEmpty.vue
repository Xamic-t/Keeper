<script setup lang="ts">
defineProps<{
  title?: string
  description?: string
}>()
</script>

<template>
  <div class="py-10 text-center text-ink-3">
    <slot name="icon" />
    <p v-if="title" class="text-[14.5px] font-medium text-ink-2">{{ title }}</p>
    <p v-if="description" class="mt-1 text-[13px] text-ink-3">{{ description }}</p>
    <div v-if="$slots.default || $slots.action" class="mt-3">
      <slot />
      <slot name="action" />
    </div>
  </div>
</template>
