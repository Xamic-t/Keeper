<script setup lang="ts">
import {
  DialogContent,
  DialogDescription,
  DialogOverlay,
  DialogPortal,
  DialogRoot,
  DialogTitle,
} from 'reka-ui'

import { confirmState, settleConfirm } from './confirm'
import KButton from './KButton.vue'

const state = confirmState()

function onOpenChange(next: boolean) {
  if (!next) settleConfirm(false)
}
</script>

<template>
  <DialogRoot :open="state.open" @update:open="onOpenChange">
    <DialogPortal>
      <DialogOverlay class="fixed inset-0 z-[95] bg-[var(--scrim-keeper)]" />
      <DialogContent
        class="k-fade-in fixed top-1/2 left-1/2 z-[96] w-[min(92vw,400px)] -translate-x-1/2 -translate-y-1/2 rounded-[16px] border border-line bg-surface p-6 text-ink shadow-[var(--shadow-keeper)] outline-none"
      >
        <DialogTitle class="font-serif text-[19px] font-bold leading-snug text-ink">
          {{ state.title }}
        </DialogTitle>
        <DialogDescription class="mt-2 whitespace-pre-line text-[14px] leading-relaxed text-ink-2">
          {{ state.content }}
        </DialogDescription>
        <div class="mt-6 flex justify-end gap-2.5">
          <KButton variant="line" size="sm" @click="settleConfirm(false)">
            {{ state.cancelText }}
          </KButton>
          <KButton
            :variant="state.danger ? 'seal' : 'primary'"
            size="sm"
            @click="settleConfirm(true)"
          >
            {{ state.confirmText }}
          </KButton>
        </div>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>
