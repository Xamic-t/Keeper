<script setup lang="ts">
/**
 * 待办页（`docs/50` E1）：保留路由，降级为引导页。
 * 真正的 CRUD 已并入今日页（`/today`）。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { api } from '@/api/client'
import type { TodoOut } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import { KButton, KSpinner } from '@/ui'

const router = useRouter()
const openCount = ref<number | null>(null)
const loading = ref(true)

const summary = computed(() => {
  if (loading.value) return '正在数…'
  if (openCount.value === null) return '待办已并入今日'
  if (openCount.value === 0) return '现在没有未完成的待办'
  return `还有 ${openCount.value} 条没做完，都在「今日」里`
})

async function load() {
  try {
    const items = await api.get<TodoOut[]>('/todos', { status: 'open' })
    openCount.value = items.length
  } catch {
    openCount.value = null
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="mx-auto max-w-[720px]">
    <PageHeader title="待办" subtitle="已并入「今日」" />

    <section class="border-t border-b border-line py-10 text-center">
      <p class="font-serif text-[18px] font-bold text-ink">待办的增删改都已挪到「今日」。</p>
      <p class="mt-2 flex items-center justify-center gap-2 text-[14px] text-ink-2">
        <KSpinner v-if="loading" size="sm" />
        <span class="num">{{ summary }}</span>
      </p>
      <div class="mt-6 flex justify-center gap-2.5">
        <KButton
          variant="primary"
          data-testid="todos-go-today"
          @click="router.push({ name: 'today' })"
        >
          去今日
        </KButton>
        <KButton variant="line" @click="router.push({ name: 'calendar' })">
          看日历
        </KButton>
      </div>
    </section>

    <p class="mt-4 text-[12.5px] text-ink-3">
      从日历拖过来的待办、提醒转成的待办，都会出现在今日页的清单里；这里只是旧链接的落脚点。
    </p>
  </div>
</template>
