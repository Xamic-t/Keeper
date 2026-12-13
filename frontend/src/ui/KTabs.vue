<script setup lang="ts">
import { TabsList, TabsRoot, TabsTrigger } from 'reka-ui'

export interface TabItem {
  key: string
  label: string
  count?: number | string
  testId?: string
}

defineOptions({ inheritAttrs: false })

const props = withDefaults(
  defineProps<{
    modelValue: string
    items: TabItem[]
    sticky?: boolean
    orientation?: 'horizontal' | 'vertical'
    responsiveVertical?: boolean
  }>(),
  {
    sticky: false,
    orientation: 'horizontal',
    responsiveVertical: false,
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

function onUpdate(val: unknown) {
  if (typeof val === 'string') {
    emit('update:modelValue', val)
  }
}
</script>

<template>
  <TabsRoot
    v-bind="$attrs"
    :model-value="modelValue"
    :orientation="orientation"
    @update:model-value="onUpdate"
  >
    <TabsList
      :class="
        responsiveVertical
          ? 'no-scrollbar flex gap-5 overflow-x-auto border-b border-line bg-bg @[900px]/app:flex-col @[900px]/app:gap-0.5 @[900px]/app:overflow-visible @[900px]/app:border-b-0'
          : orientation === 'vertical'
            ? 'flex flex-col gap-0.5'
            : [
                'no-scrollbar flex gap-6 overflow-x-auto border-b border-line bg-bg',
                sticky ? 'sticky top-0 z-10' : '',
              ]
      "
    >
      <TabsTrigger
        v-for="item in items"
        :key="item.key"
        :value="item.key"
        :data-testid="item.testId"
        :class="
          responsiveVertical
            ? [
                '-mb-px flex shrink-0 items-baseline gap-1.5 whitespace-nowrap border-b-2 py-3 text-[14.5px] transition-colors @[900px]/app:mb-0 @[900px]/app:h-10 @[900px]/app:items-center @[900px]/app:justify-between @[900px]/app:rounded-[8px] @[900px]/app:border-b-0 @[900px]/app:px-3 @[900px]/app:py-0 @[900px]/app:text-left @[900px]/app:text-[14px]',
                props.modelValue === item.key
                  ? 'border-ink font-semibold text-ink @[900px]/app:bg-surface @[900px]/app:shadow-[0_0_0_1px_var(--color-line)]'
                  : 'border-transparent text-ink-3 hover:text-ink-2 @[900px]/app:text-ink-2 @[900px]/app:hover:bg-line @[900px]/app:hover:text-ink',
              ]
            : orientation === 'vertical'
              ? [
                  'flex h-10 items-center justify-between rounded-[8px] px-3 text-left text-[14px] transition-colors',
                  props.modelValue === item.key
                    ? 'bg-surface font-semibold text-ink shadow-[0_0_0_1px_var(--color-line)]'
                    : 'text-ink-2 hover:bg-line hover:text-ink',
                ]
              : [
                  '-mb-px flex shrink-0 items-baseline gap-1.5 whitespace-nowrap border-b-2 py-3 text-[14.5px] transition-colors',
                  props.modelValue === item.key
                    ? 'border-ink font-semibold text-ink'
                    : 'border-transparent text-ink-3 hover:text-ink-2',
                ]
        "
      >
        <span>{{ item.label }}</span>
        <small
          v-if="item.count !== undefined && item.count !== ''"
          class="num text-[12px] font-normal text-ink-3"
        >
          {{ item.count }}
        </small>
      </TabsTrigger>
    </TabsList>
    <slot />
  </TabsRoot>
</template>
