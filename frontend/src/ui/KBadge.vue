<script setup lang="ts">
withDefaults(
  defineProps<{
    tone?: 'seal' | 'ochre' | 'moss' | 'mute'
  }>(),
  {
    tone: 'mute',
  },
)

const toneCls: Record<'seal' | 'ochre' | 'moss' | 'mute', string> = {
  seal: 'bg-seal-soft text-seal',
  ochre: 'bg-ochre-soft text-ochre',
  moss: 'bg-moss/15 text-moss',
  mute: 'bg-[var(--color-tag-bg)] text-ink-2',
}
</script>

<template>
  <span
    class="inline-flex h-[22px] items-center whitespace-nowrap rounded-[5px] px-2 text-[12px] font-semibold"
    :class="toneCls[tone]"
  >
    <slot />
  </span>
</template>
