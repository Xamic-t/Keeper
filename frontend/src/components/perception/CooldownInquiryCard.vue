<script setup lang="ts">
import { ref } from 'vue'
import { RouterLink } from 'vue-router'

import type { GentleT3CareOut, PerceptionDecisionOut } from '@/api/types'
import { v110Api } from '@/api/v110'
import { KButton, KIcon, useToast } from '@/ui'

const props = defineProps<{
  item: PerceptionDecisionOut
}>()

const emit = defineEmits<{
  movedToSilent: [personId: number, recheckOn: string | null]
  resolved: [personId: number]
  toTodo: [payload: { personId: number; nickname: string; title: string }]
}>()

const toast = useToast()
const busy = ref(false)
const convertedT3 = ref<GentleT3CareOut | null>(null)

async function answerBusy() {
  if (busy.value) return
  busy.value = true
  try {
    const res = await v110Api.respondPerception(props.item.person_id, 'busy')
    toast.success('已转入静默观察，14 天后重评')
    emit('movedToSilent', props.item.person_id, res.recheck_on ?? null)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败，请稍后重试')
  } finally {
    busy.value = false
  }
}

async function answerNotBusy() {
  if (busy.value) return
  busy.value = true
  try {
    const res = await v110Api.respondPerception(props.item.person_id, 'not_busy')
    convertedT3.value = res.t3_care ?? {
      headline: `去关心一句${props.item.nickname}`,
      suggestion: '也许只是最近忙，不用谈业务，轻声问候就好。',
      script: `${props.item.nickname}，最近忙不忙？没什么大事，就是想起你顺便问候一声。`,
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败，请稍后重试')
  } finally {
    busy.value = false
  }
}

async function copyT3Script() {
  const text = convertedT3.value?.script
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    toast.success('话术已复制')
  } catch {
    toast.info('复制失败，请手动选中复制')
  }
}

async function ignoreT3() {
  busy.value = true
  try {
    await v110Api.respondPerception(props.item.person_id, 'ignore')
    emit('resolved', props.item.person_id)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <article
    class="relative overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] py-3.5 pr-4 pl-5 shadow-[var(--shadow-card)]"
    data-testid="cooldown-inquiry-card"
  >
    <span class="absolute inset-y-0 left-0 w-[3px] bg-[var(--semantic-warning)]" />

    <div class="flex flex-wrap items-center gap-2">
      <RouterLink
        :to="{ name: 'person', params: { id: item.person_id } }"
        class="text-[14px] font-semibold text-[var(--text-primary)] hover:text-[var(--accent)]"
      >
        {{ item.nickname }}
      </RouterLink>
      <span
        class="rounded-full bg-[var(--semantic-warning-soft)] px-2 py-0.5 text-[11px] font-semibold leading-tight text-[var(--semantic-warning)]"
      >
        {{ convertedT3 ? 'T3 轻问' : '降温确认' }}
      </span>
    </div>

    <!-- 转换后：温和 T3 关心卡 -->
    <template v-if="convertedT3">
      <h3 class="type-headline mt-1.5 text-[var(--text-primary)]">
        {{ convertedT3.headline || `去关心一句${item.nickname}` }}
      </h3>
      <p v-if="convertedT3.suggestion" class="type-subhead mt-1 text-[var(--text-secondary)]">
        {{ convertedT3.suggestion }}
      </p>
      <div
        v-if="convertedT3.script"
        class="mt-3 rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3.5 py-2.5"
      >
        <p class="border-l-2 border-[var(--border-strong)] pl-3 text-[14px] leading-relaxed text-[var(--text-primary)]">
          {{ convertedT3.script }}
        </p>
        <div class="mt-2 flex justify-end">
          <button
            type="button"
            class="inline-flex min-h-[32px] items-center gap-1 rounded-[8px] px-2.5 text-[12.5px] font-medium text-[var(--accent)] hover:bg-[var(--accent-soft)]"
            @click="copyT3Script"
          >
            <KIcon name="copy" :size="13" />
            <span>复制话术</span>
          </button>
        </div>
      </div>
      <div class="mt-3 flex items-center gap-2">
        <KButton
          variant="line"
          size="sm"
          @click="
            emit('toTodo', {
              personId: item.person_id,
              nickname: item.nickname,
              title: `轻声问候${item.nickname}`,
            })
          "
        >
          转待办
        </KButton>
        <KButton variant="text" size="sm" :disabled="busy" @click="emit('resolved', item.person_id)">
          已处理
        </KButton>
        <KButton
          variant="text"
          size="sm"
          class="ml-auto text-[var(--text-tertiary)]"
          :disabled="busy"
          @click="ignoreT3"
        >
          忽略
        </KButton>
      </div>
    </template>

    <!-- 初始：二选一主动确认 -->
    <template v-else>
      <h3 class="type-headline mt-1.5 text-[var(--text-primary)]">
        {{ item.inquiry_prompt || `${item.nickname}最近是不是在忙什么事？` }}
      </h3>
      <p class="type-subhead mt-1 text-[var(--text-secondary)]">
        {{
          item.reasons?.[0] ||
          '近 30 天多项互动指标同时下降，档案里暂时没有找到近期忙事记录。'
        }}
      </p>

      <div class="mt-3.5 grid grid-cols-2 gap-2.5">
        <button
          type="button"
          class="min-h-[44px] rounded-[var(--radius-md)] bg-[var(--bg-grouped)] px-3 text-[14px] font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--border-hairline)] disabled:opacity-50"
          :disabled="busy"
          data-testid="inquiry-busy-btn"
          @click="answerBusy"
        >
          是，在忙
        </button>
        <button
          type="button"
          class="min-h-[44px] rounded-[var(--radius-md)] bg-[var(--accent-soft)] px-3 text-[14px] font-semibold text-[var(--accent)] transition-opacity hover:opacity-85 disabled:opacity-50"
          :disabled="busy"
          data-testid="inquiry-not-busy-btn"
          @click="answerNotBusy"
        >
          不是，没在忙
        </button>
      </div>
    </template>
  </article>
</template>
