<script setup lang="ts">
defineProps<{
  title: string
  count?: number | string
}>()
</script>

<template>
  <div class="flex items-baseline justify-between border-b border-line pb-2.5">
    <h2 class="text-[13px] font-semibold tracking-[0.06em] text-ink-2">
      {{ title }}<span v-if="count !== undefined && count !== ''" class="num ml-1.5 font-medium tracking-normal text-ink-3">{{ count }}</span>
    </h2>
    <div v-if="$slots.action" class="flex items-center gap-2">
      <slot name="action" />
    </div>
  </div>
</template>
