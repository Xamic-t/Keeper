<script setup lang="ts">
import { ToggleGroupItem, ToggleGroupRoot } from 'reka-ui'

export interface SegmentedOption {
  label: string
  value: string
  disabled?: boolean
}

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    modelValue: string
    options: SegmentedOption[]
    fullWidth?: boolean
    disabled?: boolean
  }>(),
  {
    fullWidth: false,
    disabled: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

function onUpdate(val: unknown) {
  if (typeof val === 'string' && val.length > 0) {
    emit('update:modelValue', val)
  }
}
</script>

<template>
  <ToggleGroupRoot
    v-bind="$attrs"
    type="single"
    :model-value="modelValue"
    :disabled="disabled"
    class="inline-flex gap-0.5 rounded-[10px] bg-[var(--color-seg-bg)] p-[3px]"
    :class="fullWidth ? 'flex w-full' : ''"
    @update:model-value="onUpdate"
  >
    <ToggleGroupItem
      v-for="opt in options"
      :key="opt.value"
      :value="opt.value"
      :disabled="opt.disabled"
      class="relative h-[30px] whitespace-nowrap rounded-[7px] px-3 text-[13px] transition-all duration-150 before:absolute before:-inset-y-1.5 before:inset-x-0 before:content-[''] sm:before:hidden disabled:opacity-40"
      :class="[
        fullWidth ? 'flex-1 text-center' : '',
        props.modelValue === opt.value
          ? 'bg-surface font-semibold text-ink shadow-[0_1px_2px_rgb(0_0_0/0.08),0_0_0_1px_var(--color-line)]'
          : 'text-ink-2 hover:text-ink',
      ]"
    >
      {{ opt.label }}
    </ToggleGroupItem>
  </ToggleGroupRoot>
</template>
