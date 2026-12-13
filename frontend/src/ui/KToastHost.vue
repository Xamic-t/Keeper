<script setup lang="ts">
import KIcon from './KIcon.vue'
import { useToast } from './toast'

const toast = useToast()
</script>

<template>
  <Teleport to="body">
    <div
      aria-live="polite"
      class="pointer-events-none fixed inset-x-0 bottom-[104px] z-[90] flex flex-col items-center gap-2 px-4 min-[900px]:bottom-8"
    >
      <div
        v-for="item in toast.items"
        :key="item.id"
        role="status"
        class="k-fade-in pointer-events-auto flex max-w-[90vw] items-center gap-2 rounded-full px-4 py-2.5 text-[13.5px] font-medium shadow-[var(--shadow-keeper)]"
        :class="
          item.tone === 'error'
            ? 'bg-seal text-white'
            : 'bg-ink text-bg'
        "
      >
        <KIcon
          v-if="item.tone === 'success'"
          name="check"
          :size="15"
          :stroke-width="2.2"
        />
        <KIcon
          v-else-if="item.tone === 'warning' || item.tone === 'error'"
          name="warn"
          :size="15"
        />
        <span>{{ item.text }}</span>
      </div>
    </div>
  </Teleport>
</template>
