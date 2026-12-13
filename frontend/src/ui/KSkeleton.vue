<script setup lang="ts">
withDefaults(
  defineProps<{
    lines?: number
  }>(),
  {
    lines: 3,
  },
)
</script>

<template>
  <div class="space-y-3 py-4" aria-hidden="true">
    <div
      v-for="i in lines"
      :key="i"
      class="h-4 animate-pulse rounded bg-bg-2"
      :class="i === lines ? 'w-2/3' : 'w-full'"
    />
  </div>
</template>
