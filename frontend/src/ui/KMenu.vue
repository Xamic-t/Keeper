<script setup lang="ts">
import {
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuPortal,
  DropdownMenuRoot,
  DropdownMenuTrigger,
} from 'reka-ui'

import type { IconName } from './icons'
import KIcon from './KIcon.vue'

export interface MenuItem {
  key: string
  label: string
  icon?: IconName
  danger?: boolean
  disabled?: boolean
}

defineProps<{
  items: MenuItem[]
  align?: 'start' | 'center' | 'end'
}>()

const emit = defineEmits<{
  select: [key: string]
}>()
</script>

<template>
  <DropdownMenuRoot>
    <DropdownMenuTrigger as-child>
      <slot />
    </DropdownMenuTrigger>
    <DropdownMenuPortal>
      <DropdownMenuContent
        :align="align ?? 'end'"
        :side-offset="6"
        class="k-fade-in z-[80] min-w-[168px] rounded-[12px] border border-line bg-surface p-1.5 shadow-[var(--shadow-keeper)]"
      >
        <DropdownMenuItem
          v-for="item in items"
          :key="item.key"
          :disabled="item.disabled"
          class="flex cursor-pointer items-center gap-2.5 rounded-[7px] px-2.5 py-2 text-[14px] outline-none select-none data-[disabled]:pointer-events-none data-[disabled]:opacity-40 data-[highlighted]:bg-line"
          :class="item.danger ? 'text-seal' : 'text-ink'"
          @select="emit('select', item.key)"
        >
          <KIcon v-if="item.icon" :name="item.icon" :size="16" />
          <span>{{ item.label }}</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenuPortal>
  </DropdownMenuRoot>
</template>
