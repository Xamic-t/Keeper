<script setup lang="ts">
import KButton from '@/ui/KButton.vue'

withDefaults(
  defineProps<{
    title: string
    overline?: string
    subtitle?: string
    actionLabel?: string
    actionVariant?: 'primary' | 'line' | 'seal' | 'text'
    actionTestId?: string
  }>(),
  {
    overline: '',
    subtitle: '',
    actionLabel: '',
    actionVariant: 'primary',
    actionTestId: undefined,
  },
)

const emit = defineEmits<{ (event: 'action'): void }>()
</script>

<template>
  <header class="pt-3 pb-5 @[900px]/app:pt-10 @[900px]/app:pb-6">
    <div class="flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
      <div class="min-w-0 flex-1 basis-[180px]">
        <div v-if="overline" class="type-caption num text-[var(--text-tertiary)]">
          {{ overline }}
        </div>
        <h1 class="type-large-title mt-0.5 text-[var(--text-primary)]">
          {{ title }}
        </h1>
        <p v-if="subtitle" class="type-subhead mt-1 text-[var(--text-secondary)]">
          {{ subtitle }}
        </p>
      </div>
      <div v-if="actionLabel || $slots.action" class="max-w-full shrink-0">
        <slot name="action">
          <KButton
            v-if="actionLabel"
            :variant="actionVariant"
            :data-testid="actionTestId"
            @click="emit('action')"
          >
            {{ actionLabel }}
          </KButton>
        </slot>
      </div>
    </div>
  </header>
</template>
