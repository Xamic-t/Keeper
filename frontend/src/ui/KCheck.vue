<script setup lang="ts">
import { CheckboxIndicator, CheckboxRoot } from 'reka-ui'

defineOptions({ inheritAttrs: false })

defineProps<{
  modelValue?: boolean
  disabled?: boolean
  ariaLabel?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

function onUpdate(val: boolean | 'indeterminate') {
  emit('update:modelValue', val === true)
}
</script>

<template>
  <CheckboxRoot
    v-bind="$attrs"
    :model-value="modelValue"
    :disabled="disabled"
    :aria-label="ariaLabel"
    class="k-check-root relative mt-0.5 grid h-[22px] w-[22px] shrink-0 place-items-center rounded-full border-[1.5px] after:absolute after:-inset-[13px] after:content-[''] disabled:opacity-40"
    :class="
      modelValue
        ? 'border-ink bg-ink text-bg'
        : 'border-line-2 bg-transparent hover:border-ink-2'
    "
    @update:model-value="onUpdate"
  >
    <CheckboxIndicator class="flex items-center justify-center">
      <svg
        width="13"
        height="13"
        viewBox="0 0 16 16"
        fill="none"
        aria-hidden="true"
        class="block shrink-0"
      >
        <path
          class="k-check-path"
          d="M3.2 8.4L6.5 11.6L12.8 4.8"
          pathLength="1"
          stroke="currentColor"
          stroke-width="2.2"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </CheckboxIndicator>
  </CheckboxRoot>
</template>
