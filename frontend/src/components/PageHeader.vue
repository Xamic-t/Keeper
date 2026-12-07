<script setup lang="ts">
import { NButton } from 'naive-ui'

withDefaults(
  defineProps<{
    title: string
    subtitle?: string
    actionLabel?: string
  }>(),
  { subtitle: '', actionLabel: '' },
)

const emit = defineEmits<{ (event: 'action'): void }>()
</script>

<template>
  <header class="mb-5 flex flex-wrap items-end justify-between gap-3">
    <div>
      <h1 class="text-xl font-semibold tracking-tight">{{ title }}</h1>
      <p v-if="subtitle" class="mt-0.5 text-sm text-ink-soft">{{ subtitle }}</p>
    </div>
    <NButton v-if="actionLabel" type="primary" @click="emit('action')">
      {{ actionLabel }}
    </NButton>
  </header>
</template>
