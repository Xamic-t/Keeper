<script setup lang="ts">
import { ref, watch } from 'vue'
import { RouterLink } from 'vue-router'

import type { SilentWatchItemOut } from '@/api/types'
import { v110Api } from '@/api/v110'
import { KButton, KIcon, KSheet, useToast } from '@/ui'

const props = defineProps<{
  count: number
}>()

const emit = defineEmits<{
  unwatched: [personId: number]
}>()

const toast = useToast()
const open = ref(false)
const loading = ref(false)
const items = ref<SilentWatchItemOut[]>([])
const busyId = ref<number | null>(null)

const REASON_LABELS: Record<string, string> = {
  user_confirmed_busy: '已确认在忙',
  objective_busy: '客观忙事中',
  busy_hold: '近期有忙事',
  high_turn_conflict: '暂缓冷却中',
}

async function loadList() {
  loading.value = true
  try {
    items.value = await v110Api.getSilentWatch()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '加载静默观察名单失败')
  } finally {
    loading.value = false
  }
}

watch(open, (isOpen) => {
  if (isOpen) void loadList()
})

async function removeFromWatch(item: SilentWatchItemOut) {
  busyId.value = item.person_id
  try {
    await v110Api.respondPerception(item.person_id, 'done')
    items.value = items.value.filter((x) => x.person_id !== item.person_id)
    toast.success(`已移出静默观察：${item.nickname}`)
    emit('unwatched', item.person_id)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '移出失败')
  } finally {
    busyId.value = null
  }
}
</script>

<template>
  <div data-testid="silent-watch-drawer">
    <button
      type="button"
      class="flex min-h-[44px] w-full items-center justify-between rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 text-[13.5px] text-[var(--text-secondary)] shadow-[var(--shadow-card)] transition-colors hover:text-[var(--text-primary)]"
      data-testid="silent-watch-trigger"
      @click="open = true"
    >
      <span>
        静默观察中 · <span class="num font-medium text-[var(--text-primary)]">{{ count }}</span> 人
      </span>
      <KIcon name="chev" :size="15" class="text-[var(--text-tertiary)]" />
    </button>

    <KSheet
      v-model:open="open"
      title="静默观察队列"
      description="这些联系人近期可能正忙，系统暂不打扰，到期会自动重评（固定生日与账期提醒不受影响）。"
    >
      <div v-if="loading" class="py-10 text-center text-[13.5px] text-[var(--text-tertiary)]">
        加载中…
      </div>

      <div v-else-if="items.length === 0" class="py-10 text-center text-[13.5px] text-[var(--text-tertiary)]">
        当前没有处于静默观察中的联系人。
      </div>

      <div v-else class="divide-y divide-[var(--border-hairline)]">
        <div
          v-for="item in items"
          :key="item.person_id"
          class="flex items-center justify-between gap-3 py-3.5"
        >
          <div class="min-w-0">
            <RouterLink
              :to="{ name: 'person', params: { id: item.person_id } }"
              class="text-[15px] font-semibold text-[var(--text-primary)] hover:text-[var(--accent)]"
              @click="open = false"
            >
              {{ item.nickname }}
            </RouterLink>
            <div class="mt-0.5 flex flex-wrap items-center gap-x-2.5 text-[12.5px] text-[var(--text-tertiary)]">
              <span>{{ REASON_LABELS[item.reason_code || ''] || '暂缓打扰' }}</span>
              <span v-if="item.recheck_on" class="num">
                预计 {{ item.recheck_on }} 重评
              </span>
            </div>
          </div>

          <KButton
            variant="line"
            size="sm"
            :loading="busyId === item.person_id"
            @click="removeFromWatch(item)"
          >
            移出观察
          </KButton>
        </div>
      </div>
    </KSheet>
  </div>
</template>
