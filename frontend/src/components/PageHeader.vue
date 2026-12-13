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
  <header class="pt-2.5 pb-5 @[900px]/app:pt-[52px] @[900px]/app:pb-[30px]">
    <div class="flex items-end justify-between gap-4">
      <div class="min-w-0">
        <div v-if="overline" class="num text-[12px] tracking-[0.08em] text-ink-3">
          {{ overline }}
        </div>
        <h1
          class="mt-1 font-serif text-[32px] font-bold leading-[1.15] tracking-[0.01em] text-ink @[900px]/app:text-[38px]"
        >
          {{ title }}
        </h1>
        <p v-if="subtitle" class="mt-2 text-[14px] text-ink-2">
          {{ subtitle }}
        </p>
      </div>
      <div v-if="actionLabel || $slots.action" class="shrink-0">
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
