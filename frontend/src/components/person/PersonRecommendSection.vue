<script setup lang="ts">
import { computed, ref } from 'vue'

import type { FactOut, InferredPreferenceOut } from '@/api/types'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import PreferenceRationaleCard from '@/components/person/PreferenceRationaleCard.vue'
import { KButton, KIcon } from '@/ui'

const props = defineProps<{
  inferredPrefs: InferredPreferenceOut[]
  isPool: boolean
  poolMatchTriggered: boolean
  matchingPrefs: boolean
  hasProductCatalog: boolean
  preferenceFactCount: number
  factById: Map<number, FactOut>
  personaTags?: string[]
}>()

const emit = defineEmits<{
  refresh: [temporary: boolean]
  dismiss: [pref: InferredPreferenceOut]
  locateFact: [factId: number]
  openProduct: [label: string]
}>()

const expanded = ref(true)
const reportOpen = ref(false)
const reportTarget = ref<{ rawInput: string; rawOutput: string }>({ rawInput: '', rawOutput: '' })

const statusCaption = computed(() => {
  if (props.inferredPrefs.length > 0) {
    return `${props.inferredPrefs.length} 条双依据建议`
  }
  if (props.isPool && !props.poolMatchTriggered) {
    return '按需生成'
  }
  return '个人事实 + 人群身份双依据'
})

function onReport(pref: InferredPreferenceOut) {
  reportTarget.value = {
    rawInput: `推品 / 送礼建议：${pref.label}（依据事实 #${pref.evidence_fact_ids.join(', #')}）`,
    rawOutput: pref.reason,
  }
  reportOpen.value = true
}
</script>

<template>
  <section
    class="k-spring-card overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
    data-testid="person-recommend-entry"
  >
    <div
      class="flex min-h-[52px] items-center justify-between gap-2 px-4 py-3"
      data-testid="person-recommendations"
    >
      <button
        type="button"
        class="flex min-h-[40px] min-w-0 flex-1 items-center gap-2 text-left"
        :aria-expanded="expanded"
        data-testid="person-recommend-toggle"
        @click="expanded = !expanded"
      >
        <span class="type-headline text-[var(--text-primary)]">推品 / 送礼建议</span>
        <span class="truncate text-[12px] text-[var(--text-tertiary)]">{{ statusCaption }}</span>
        <KIcon
          name="down"
          :size="15"
          class="ml-auto shrink-0 text-[var(--text-tertiary)] transition-transform duration-200"
          :class="expanded ? 'rotate-180' : ''"
        />
      </button>

      <KButton
        variant="text"
        size="sm"
        class="shrink-0 !text-[var(--accent)]"
        :loading="matchingPrefs"
        data-testid="refresh-recommendations"
        @click="emit('refresh', isPool)"
      >
        {{ inferredPrefs.length ? '重新匹配' : '生成建议' }}
      </KButton>
    </div>

    <div v-if="expanded" class="border-t border-[var(--border-hairline)] px-4 py-3.5">
      <!-- 泛客池：默认轻量提示，一键临时匹配 -->
      <template v-if="isPool && !poolMatchTriggered && inferredPrefs.length === 0">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <span class="text-[13px] text-[var(--text-tertiary)]">
            泛客池默认不自动消耗配额推品，需要时可一键生成推品或送礼建议。
          </span>
          <KButton
            variant="line"
            size="sm"
            :loading="matchingPrefs"
            data-testid="pool-temp-match"
            @click="emit('refresh', true)"
          >
            临时匹配建议
          </KButton>
        </div>
      </template>

      <template v-else>
        <TransitionGroup
          v-if="inferredPrefs.length"
          name="k-list"
          tag="div"
          class="space-y-3"
        >
          <PreferenceRationaleCard
            v-for="pref in inferredPrefs"
            :key="pref.id"
            :pref="pref"
            :fact-by-id="factById"
            :persona-tags="personaTags"
            @locate-fact="(fid) => emit('locateFact', fid)"
            @open-product="(label) => emit('openProduct', label)"
            @dismiss="(p) => emit('dismiss', p)"
            @report="onReport"
          />
        </TransitionGroup>

        <div
          v-else-if="preferenceFactCount < 3"
          class="text-[13px] leading-relaxed text-[var(--text-tertiary)]"
        >
          多记录几条 TA 的偏好、饮食习惯或礼赠预算后，系统会自动结合你的产品库与人群身份生成双依据推品 / 送礼建议。
        </div>
        <div
          v-else
          class="text-[13px] leading-relaxed text-[var(--text-tertiary)]"
        >
          当前暂无高匹配且避开禁忌的建议，可点右上角「生成建议」结合最新档案重新匹配。
        </div>
      </template>
    </div>

    <BadCaseReportModal
      v-model:open="reportOpen"
      source-channel="recommend"
      :raw-input="reportTarget.rawInput"
      :raw-output="reportTarget.rawOutput"
    />
  </section>
</template>
