<script setup lang="ts">
import { computed } from 'vue'

import KSpinner from './KSpinner.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    variant?: 'primary' | 'seal' | 'line' | 'text'
    size?: 'md' | 'sm'
    type?: 'button' | 'submit' | 'reset'
    loading?: boolean
    disabled?: boolean
    block?: boolean
  }>(),
  {
    variant: 'line',
    size: 'md',
    type: 'button',
    loading: false,
    disabled: false,
    block: false,
  },
)

const isDisabled = computed(() => props.disabled || props.loading)

const classes = computed(() => {
  const base =
    'relative inline-flex items-center justify-center gap-1.5 whitespace-nowrap border font-medium transition-[background-color,transform,opacity] duration-150 active:scale-[0.97] disabled:opacity-45 disabled:active:scale-100'
  const sizeCls =
    props.size === 'sm'
      ? "h-8 rounded-[8px] px-3 text-[13px] before:absolute before:-inset-y-2 before:-inset-x-1 before:content-[''] sm:before:hidden"
      : 'h-[42px] rounded-[10px] px-4 text-[14.5px]'
  const variantCls: Record<NonNullable<typeof props.variant>, string> = {
    primary: 'border-transparent bg-[var(--accent)] text-[var(--text-on-accent)] hover:bg-[var(--accent-hover)]',
    seal: 'border-transparent bg-seal text-white hover:opacity-90',
    line: 'border-line-2 bg-surface text-ink hover:bg-bg-2',
    text: 'border-transparent bg-transparent text-ink-2 hover:bg-line hover:text-ink',
  }
  return [base, sizeCls, variantCls[props.variant], props.block ? 'w-full' : '']
})
</script>

<template>
  <button
    v-bind="$attrs"
    :type="type"
    :disabled="isDisabled"
    :aria-busy="loading || undefined"
    :class="classes"
  >
    <KSpinner
      v-if="loading"
      size="sm"
      :class="variant === 'primary' ? 'border-bg/30 border-t-bg' : variant === 'seal' ? 'border-white/30 border-t-white' : ''"
    />
    <slot />
  </button>
</template>
