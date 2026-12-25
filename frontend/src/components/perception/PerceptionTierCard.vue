<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'

import type { PerceptionDecisionOut } from '@/api/types'
import { KButton, KIcon, useToast } from '@/ui'

const props = defineProps<{
  item: PerceptionDecisionOut
  busy?: boolean
}>()

const emit = defineEmits<{
  done: [item: PerceptionDecisionOut]
  toTodo: [item: PerceptionDecisionOut]
  ignore: [item: PerceptionDecisionOut]
  report: [item: PerceptionDecisionOut]
  script: [item: PerceptionDecisionOut]
}>()

const toast = useToast()
const scriptOpen = ref(false)

const tierMeta = computed(() => {
  if (props.item.tier === 'T1') {
    return {
      barClass: 'bg-[var(--semantic-urgent)]',
      pillClass: 'bg-[var(--semantic-urgent-soft)] text-[var(--semantic-urgent)]',
      label: 'T1 关心',
    }
  }
  if (props.item.tier === 'T3') {
    return {
      barClass: 'bg-[var(--semantic-warning)]',
      pillClass: 'bg-[var(--semantic-warning-soft)] text-[var(--semantic-warning)]',
      label: 'T3 轻问',
    }
  }
  const map: Record<string, string> = {
    T2_POST_CARE: 'T2 问候',
    T2_OPENING: 'T2 台阶',
    T2_ADVICE: 'T2 参谋',
  }
  return {
    barClass: 'bg-[var(--accent)]',
    pillClass: 'bg-[var(--accent-soft)] text-[var(--accent)]',
    label: map[props.item.action] ?? 'T2 建议',
  }
})

const anchorText = computed(() => {
  const hours = props.item.recency_hours
  if (hours > 0 && hours < 24) return `${Math.max(1, Math.round(hours))} 小时前提到`
  if (hours >= 24 && hours < 24 * 30) return `${Math.round(hours / 24)} 天前提到`
  if (props.item.inactive_days && props.item.inactive_days > 0) {
    return `${props.item.inactive_days} 天未互动`
  }
  return ''
})

async function copyScript() {
  if (!props.item.script) return
  try {
    await navigator.clipboard.writeText(props.item.script)
    toast.success('话术已复制')
  } catch {
    toast.info('复制失败，请手动选中复制')
  }
}
</script>

<template>
  <article
    class="relative overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] py-3.5 pr-4 pl-5 shadow-[var(--shadow-card)]"
    :data-testid="`perception-card-${item.tier || 'T2'}`"
  >
    <!-- 左侧 3px 分档语义色条 -->
    <span class="absolute inset-y-0 left-0 w-[3px]" :class="tierMeta.barClass" />

    <!-- 第 1 行：联系人 + 分档胶囊 + 时间锚点 -->
    <div class="flex flex-wrap items-center gap-2">
      <RouterLink
        :to="{ name: 'person', params: { id: item.person_id } }"
        class="text-[14px] font-semibold text-[var(--text-primary)] hover:text-[var(--accent)]"
      >
        {{ item.nickname }}
      </RouterLink>
      <span
        class="rounded-full px-2 py-0.5 text-[11px] font-semibold leading-tight"
        :class="tierMeta.pillClass"
      >
        {{ tierMeta.label }}
      </span>
      <span v-if="anchorText" class="num text-[12px] text-[var(--text-tertiary)]">
        {{ anchorText }}
      </span>
      <button
        type="button"
        class="ml-auto inline-flex h-8 w-8 items-center justify-center rounded-[8px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
        title="反馈此建议有误"
        aria-label="反馈此建议有误"
        @click="emit('report', item)"
      >
        <KIcon name="thumbsDown" :size="13" />
      </button>
    </div>

    <!-- 第 2 行：一句话标题 -->
    <h3 class="type-headline mt-1.5 text-[var(--text-primary)]">
      {{ item.headline || item.suggestion }}
    </h3>

    <!-- 第 3 行：客观依据（最多 2 行） -->
    <p
      v-if="item.reasons?.length"
      class="type-subhead mt-1 line-clamp-2 text-[var(--text-secondary)]"
    >
      {{ item.reasons[0] }}
    </p>

    <!-- 第 4 行：话术折叠与操作 -->
    <div v-if="item.script && scriptOpen" class="mt-3 rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3.5 py-2.5">
      <p class="border-l-2 border-[var(--border-strong)] pl-3 text-[14px] leading-relaxed text-[var(--text-primary)]">
        {{ item.script }}
      </p>
      <div class="mt-2 flex justify-end">
        <button
          type="button"
          class="inline-flex min-h-[32px] items-center gap-1 rounded-[8px] px-2.5 text-[12.5px] font-medium text-[var(--accent)] hover:bg-[var(--accent-soft)]"
          @click="copyScript"
        >
          <KIcon name="copy" :size="13" />
          <span>复制话术</span>
        </button>
      </div>
    </div>

    <div class="mt-3 flex flex-wrap items-center gap-1.5">
      <KButton
        v-if="item.script"
        variant="line"
        size="sm"
        class="!text-[var(--accent)]"
        @click="scriptOpen = !scriptOpen"
      >
        {{ scriptOpen ? '收起话术' : '看话术' }}
      </KButton>
      <KButton
        variant="line"
        size="sm"
        :disabled="busy"
        data-testid="perception-script-btn"
        @click="emit('script', item)"
      >
        双风格话术
      </KButton>
      <KButton
        variant="line"
        size="sm"
        :disabled="busy"
        data-testid="perception-done-btn"
        @click="emit('done', item)"
      >
        已处理
      </KButton>
      <KButton
        variant="text"
        size="sm"
        :disabled="busy"
        @click="emit('toTodo', item)"
      >
        转待办
      </KButton>
      <KButton
        variant="text"
        size="sm"
        class="ml-auto text-[var(--text-tertiary)]"
        :disabled="busy"
        @click="emit('ignore', item)"
      >
        忽略
      </KButton>
    </div>
  </article>
</template>
