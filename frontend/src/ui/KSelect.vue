<script setup lang="ts">
import {
  SelectContent,
  SelectItem,
  SelectItemIndicator,
  SelectItemText,
  SelectPortal,
  SelectRoot,
  SelectTrigger,
  SelectValue,
  SelectViewport,
} from 'reka-ui'
import { computed, useId } from 'vue'

import KIcon from './KIcon.vue'

export interface SelectOption {
  label: string
  value: string | number | null
  disabled?: boolean
}

defineOptions({ inheritAttrs: false })

const EMPTY_SENTINEL = '__K_EMPTY__'
const NULL_SENTINEL = '__K_NULL__'

function encodeVal(v: string | number | null | undefined): string | undefined {
  if (v === undefined) return undefined
  if (v === null) return NULL_SENTINEL
  if (v === '') return EMPTY_SENTINEL
  if (typeof v === 'number') return `n:${v}`
  return `s:${v}`
}

function decodeVal(raw: string): string | number | null {
  if (raw === NULL_SENTINEL) return null
  if (raw === EMPTY_SENTINEL) return ''
  if (raw.startsWith('n:')) return Number(raw.slice(2))
  if (raw.startsWith('s:')) return raw.slice(2)
  return raw
}

const props = withDefaults(
  defineProps<{
    modelValue?: string | number | null
    options: SelectOption[]
    label?: string
    placeholder?: string
    variant?: 'input' | 'chip'
    active?: boolean
    disabled?: boolean
    optionTestId?: string
    id?: string
  }>(),
  {
    modelValue: undefined,
    placeholder: '请选择',
    variant: 'input',
    active: false,
    disabled: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string | number | null]
}>()

const autoId = useId()
const triggerId = props.id ?? autoId

const encodedOptions = computed(() =>
  props.options.map((o) => ({
    ...o,
    encoded: encodeVal(o.value) ?? EMPTY_SENTINEL,
  })),
)

const encodedModel = computed(() => {
  const enc = encodeVal(props.modelValue)
  if (enc === undefined) return undefined
  // 只有存在于 options 中才传给 SelectRoot，否则显示 placeholder
  return encodedOptions.value.some((o) => o.encoded === enc) ? enc : undefined
})

const selectedLabel = computed(() => {
  const found = encodedOptions.value.find((o) => o.encoded === encodedModel.value)
  return found?.label ?? ''
})

function onUpdate(val: unknown) {
  if (typeof val === 'string') {
    emit('update:modelValue', decodeVal(val))
  }
}
</script>

<template>
  <div :class="variant === 'chip' ? 'inline-block' : 'block'">
    <label
      v-if="label"
      :for="triggerId"
      class="mb-1.5 block text-[12.5px] font-medium text-ink-3"
    >
      {{ label }}
    </label>
    <SelectRoot
      :model-value="encodedModel"
      :disabled="disabled"
      @update:model-value="onUpdate"
    >
      <SelectTrigger
        :id="triggerId"
        v-bind="$attrs"
        :class="
          variant === 'chip'
            ? [
                'inline-flex h-8 shrink-0 items-center gap-1 whitespace-nowrap rounded-full border px-3 text-[13px] outline-none transition-colors disabled:opacity-45',
                active
                  ? 'border-ink bg-ink font-medium text-bg'
                  : 'border-line-2 bg-transparent text-ink-2 hover:bg-line hover:text-ink',
              ]
            : 'flex h-11 w-full items-center justify-between gap-2 rounded-[10px] border border-line-2 bg-surface px-3.5 text-left text-[15px] text-ink outline-none transition-[border-color,box-shadow] focus:border-ink focus:shadow-[0_0_0_3px_var(--color-line)] disabled:opacity-50'
        "
      >
        <SelectValue :placeholder="placeholder">
          <span v-if="selectedLabel" class="truncate">{{ selectedLabel }}</span>
          <span v-else class="truncate text-ink-3">{{ placeholder }}</span>
        </SelectValue>
        <KIcon name="down" :size="variant === 'chip' ? 13 : 15" class="opacity-70" />
      </SelectTrigger>

      <SelectPortal>
        <SelectContent
          position="popper"
          :side-offset="6"
          class="k-fade-in z-[80] max-h-72 min-w-[var(--reka-select-trigger-width)] overflow-hidden rounded-[12px] border border-line bg-surface p-1 shadow-[var(--shadow-keeper)]"
        >
          <SelectViewport class="max-h-64 overflow-y-auto p-0.5">
            <SelectItem
              v-for="opt in encodedOptions"
              :key="opt.encoded"
              :value="opt.encoded"
              :disabled="opt.disabled"
              :data-testid="optionTestId"
              class="relative flex cursor-pointer items-center justify-between gap-3 rounded-[7px] px-2.5 py-2 text-[14px] text-ink outline-none select-none data-[disabled]:pointer-events-none data-[disabled]:opacity-40 data-[highlighted]:bg-line data-[state=checked]:font-semibold"
            >
              <SelectItemText>{{ opt.label }}</SelectItemText>
              <SelectItemIndicator class="text-ink">
                <KIcon name="check" :size="15" :stroke-width="2" />
              </SelectItemIndicator>
            </SelectItem>
          </SelectViewport>
        </SelectContent>
      </SelectPortal>
    </SelectRoot>
  </div>
</template>
