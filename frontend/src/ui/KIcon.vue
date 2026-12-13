<script setup lang="ts">
import { computed } from 'vue'

import { ICONS, type IconName } from './icons'

const props = withDefaults(
  defineProps<{
    name: IconName
    size?: number
    strokeWidth?: number
  }>(),
  {
    size: 20,
    strokeWidth: 1.6,
  },
)

const primitives = computed(() => ICONS[props.name] ?? ICONS.chat)
</script>

<template>
  <svg
    class="block shrink-0"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    :stroke-width="strokeWidth"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
  >
    <component :is="item.tag" v-for="(item, idx) in primitives" :key="idx" v-bind="item.attrs" />
  </svg>
</template>
