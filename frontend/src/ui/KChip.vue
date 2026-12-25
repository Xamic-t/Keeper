<script setup lang="ts">
defineOptions({ inheritAttrs: false })

withDefaults(
  defineProps<{
    active?: boolean
    disabled?: boolean
  }>(),
  {
    active: false,
    disabled: false,
  },
)
</script>

<template>
  <button
    v-bind="$attrs"
    type="button"
    :disabled="disabled"
    :aria-pressed="active"
    class="k-tactile inline-flex h-8 shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-3 text-[13px] active:scale-[0.97] disabled:opacity-40 disabled:active:scale-100"
    :class="
      active
        ? 'border-ink bg-ink text-bg font-medium'
        : 'border-line-2 bg-transparent text-ink-2 hover:bg-line hover:text-ink'
    "
  >
    <slot />
  </button>
</template>
