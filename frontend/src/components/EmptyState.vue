<script setup lang="ts">
import KEmpty from '@/ui/KEmpty.vue'

withDefaults(
  defineProps<{
    title: string
    hint?: string
  }>(),
  { hint: '' },
)
</script>

<template>
  <KEmpty :title="title" :description="hint">
    <slot />
  </KEmpty>
</template>
