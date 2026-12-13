<script setup lang="ts">
withDefaults(
  defineProps<{
    text?: string
  }>(),
  {
    text: '已记',
  },
)
</script>

<template>
  <span
    aria-hidden="true"
    class="k-stamp-anim pointer-events-none grid h-16 w-16 place-items-center rounded-[8px] border-[2.5px] border-seal bg-bg/75 text-center font-serif text-[17px] font-extrabold leading-[1.05] tracking-[0.1em] text-seal shadow-[inset_0_0_0_3px_var(--color-bg),inset_0_0_0_4px_var(--color-seal)] select-none"
  >
    {{ text }}
  </span>
</template>
