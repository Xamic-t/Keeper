<script setup lang="ts">
/**
 * 待办页（`docs/50` E1）：**保留路由，降级为引导页**。
 *
 * 为什么不删：日历页的待办、提醒转待办、手机收藏的旧链接都指到这里，删了就是 404。
 * 真正的 CRUD 已经并入今日页（`/today` 的「＋ 新建」与点开编辑）。
 *
 * 这一页只做一件事：告诉用户"去哪儿建、去哪儿勾"，并给一个显眼按钮。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NCard, NSpin } from 'naive-ui'

import { api } from '@/api/client'
import type { TodoOut } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'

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
  <div class="mx-auto max-w-2xl">
    <PageHeader title="待办" subtitle="已并入「今日」" />

    <NCard class="px-5 py-6 text-center">
      <p class="text-sm text-ink">待办的增删改都已挪到「今日」。</p>
      <p class="mt-1 flex items-center justify-center gap-1 text-sm text-ink-soft">
        <NSpin v-if="loading" size="small" />
        {{ summary }}
      </p>
      <div class="mt-4 flex justify-center gap-2">
        <NButton
          type="primary"
          data-testid="todos-go-today"
          @click="router.push({ name: 'today' })"
        >
          去今日
        </NButton>
        <NButton quaternary @click="router.push({ name: 'calendar' })">看日历</NButton>
      </div>
    </NCard>

    <p class="mt-4 px-1 text-xs text-ink-soft">
      从日历拖过来的待办、提醒转成的待办，都会出现在今日页的清单里；这里只是旧链接的落脚点。
    </p>
  </div>
</template>
