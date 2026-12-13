<script setup lang="ts">
withDefaults(
  defineProps<{
    text?: string
    size?: 'sm' | 'md' | 'lg'
  }>(),
  {
    text: '忌',
    size: 'md',
  },
)

const sizeCls: Record<'sm' | 'md' | 'lg', string> = {
  sm: 'h-[26px] w-[26px] text-[14px] rounded-[4px] border-[1.5px]',
  md: 'h-[42px] w-[42px] text-[19px] rounded-[6px] border-[1.5px]',
  lg: 'h-[54px] w-[54px] text-[22px] rounded-[8px] border-2',
}
</script>

<template>
  <span
    class="grid shrink-0 -rotate-4 place-items-center border-seal font-serif font-bold leading-none text-seal select-none"
    :class="sizeCls[size]"
  >
    {{ text }}
  </span>
</template>
