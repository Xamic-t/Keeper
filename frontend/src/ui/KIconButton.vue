<script setup lang="ts">
defineOptions({ inheritAttrs: false })

withDefaults(
  defineProps<{
    label: string
    size?: 'md' | 'sm'
    type?: 'button' | 'submit' | 'reset'
    disabled?: boolean
  }>(),
  {
    size: 'md',
    type: 'button',
    disabled: false,
  },
)
</script>

<template>
  <button
    v-bind="$attrs"
    :type="type"
    :aria-label="label"
    :disabled="disabled"
    class="relative grid shrink-0 place-items-center rounded-[10px] text-ink-2 transition-colors hover:bg-line hover:text-ink disabled:opacity-40 before:absolute before:-inset-1.5 before:content-[''] sm:before:hidden"
    :class="size === 'sm' ? 'h-8 w-8' : 'h-[38px] w-[38px]'"
  >
    <slot />
  </button>
</template>
