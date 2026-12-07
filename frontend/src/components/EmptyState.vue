<script setup lang="ts">
import { NCard, NEmpty } from 'naive-ui'

withDefaults(
  defineProps<{
    title: string
    hint?: string
  }>(),
  { hint: '' },
)
</script>

<template>
  <NCard
    class="flex flex-col items-center gap-2 px-6 py-12 text-center"
    :content-style="{ padding: 0 }"
  >
    <NEmpty :description="title">
      <template #extra>
        <div v-if="hint" class="text-sm text-ink-soft">{{ hint }}</div>
        <slot />
      </template>
    </NEmpty>
  </NCard>
</template>
