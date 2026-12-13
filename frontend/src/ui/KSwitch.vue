<script setup lang="ts">
import { SwitchRoot, SwitchThumb } from 'reka-ui'

defineOptions({ inheritAttrs: false })

defineProps<{
  modelValue?: boolean
  disabled?: boolean
  ariaLabel?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

function onUpdate(val: boolean) {
  emit('update:modelValue', val)
}
</script>

<template>
  <SwitchRoot
    v-bind="$attrs"
    :model-value="modelValue"
    :disabled="disabled"
    :aria-label="ariaLabel"
    class="relative inline-flex h-[26px] w-[44px] shrink-0 items-center rounded-full border border-transparent p-0.5 transition-colors duration-200 disabled:opacity-45"
    :class="modelValue ? 'bg-ink' : 'bg-line-2'"
    @update:model-value="onUpdate"
  >
    <SwitchThumb
      class="block h-5 w-5 rounded-full bg-surface shadow-sm transition-transform duration-200"
      :class="modelValue ? 'translate-x-[18px]' : 'translate-x-0'"
    />
  </SwitchRoot>
</template>
