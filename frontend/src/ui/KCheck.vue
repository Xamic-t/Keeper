<script setup lang="ts">
import { CheckboxIndicator, CheckboxRoot } from 'reka-ui'

import KIcon from './KIcon.vue'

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
    class="relative mt-0.5 grid h-[22px] w-[22px] shrink-0 place-items-center rounded-full border-[1.5px] transition-all duration-200 after:absolute after:-inset-[11px] after:content-[''] disabled:opacity-40"
    :class="
      modelValue
        ? 'border-ink bg-ink text-bg'
        : 'border-line-2 bg-transparent hover:border-ink-2'
    "
    @update:model-value="onUpdate"
  >
    <CheckboxIndicator class="flex items-center justify-center">
      <KIcon name="check" :size="13" :stroke-width="2.4" />
    </CheckboxIndicator>
  </CheckboxRoot>
</template>
