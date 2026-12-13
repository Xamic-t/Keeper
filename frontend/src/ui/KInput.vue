<script setup lang="ts">
import { useId } from 'vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    modelValue?: string | number | null
    label?: string
    hint?: string
    error?: string
    type?: string
    tabular?: boolean
    id?: string
  }>(),
  {
    modelValue: '',
    type: 'text',
    tabular: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

const autoId = useId()
const inputId = props.id ?? autoId

function onInput(event: Event) {
  const target = event.target as HTMLInputElement
  emit('update:modelValue', target.value)
}
</script>

<template>
  <div class="block">
    <label
      v-if="label"
      :for="inputId"
      class="mb-1.5 block text-[12.5px] font-medium text-ink-3"
    >
      {{ label }}
    </label>
    <input
      :id="inputId"
      v-bind="$attrs"
      :type="type"
      :value="modelValue ?? ''"
      class="h-11 w-full rounded-[10px] border bg-surface px-3.5 text-[15px] text-ink outline-none transition-[border-color,box-shadow] placeholder:text-ink-3 focus:border-ink focus:shadow-[0_0_0_3px_var(--color-line)] disabled:opacity-50"
      :class="[
        error ? 'border-seal' : 'border-line-2',
        tabular ? 'num' : '',
      ]"
      @input="onInput"
    />
    <p v-if="error" class="mt-1 text-[12px] text-seal">{{ error }}</p>
    <p v-else-if="hint" class="mt-1 text-[12px] text-ink-3">{{ hint }}</p>
  </div>
</template>
