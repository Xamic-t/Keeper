<script setup lang="ts">
import { computed, ref } from 'vue'

import type { FactOut, InferredPreferenceOut } from '@/api/types'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import PreferenceRationaleCard from '@/components/person/PreferenceRationaleCard.vue'
import { KButton } from '@/ui'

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

const reportOpen = ref(false)
const reportTarget = ref<{ rawInput: string; rawOutput: string }>({ rawInput: '', rawOutput: '' })

const recommendationHeading = computed(() => {
  if (props.inferredPrefs.some((p) => p.kind === 'product') || props.hasProductCatalog) {
    return '可推荐产品'
  }
  return '礼赠灵感'
})

function onReport(pref: InferredPreferenceOut) {
  reportTarget.value = {
    rawInput: `推荐：${pref.label}（依据事实 #${pref.evidence_fact_ids.join(', #')}）`,
    rawOutput: pref.reason,
  }
  reportOpen.value = true
}
</script>

<template>
  <section class="order-3 mt-6" data-testid="person-recommendations">
    <!-- 泛客池：默认折叠为一行轻量按钮 -->
    <template v-if="isPool && !poolMatchTriggered && inferredPrefs.length === 0">
      <div
        class="flex items-center justify-between gap-3 rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 py-3 shadow-[var(--shadow-card)]"
      >
        <span class="text-[13px] text-[var(--text-tertiary)]">泛客池默认不自动推品</span>
        <KButton
          variant="line"
          size="sm"
          :loading="matchingPrefs"
          data-testid="pool-temp-match"
          @click="emit('refresh', true)"
        >
          临时匹配产品
        </KButton>
      </div>
    </template>

    <template v-else>
      <div class="mb-2.5 flex items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="type-caption text-[var(--text-tertiary)]">{{ recommendationHeading }}</span>
          <span class="text-[12px] text-[var(--text-quaternary)]">双依据推荐 · 仅供参考</span>
        </div>
        <KButton
          variant="text"
          size="sm"
          class="!text-[var(--accent)]"
          :loading="matchingPrefs"
          data-testid="refresh-recommendations"
          @click="emit('refresh', isPool)"
        >
          重新匹配
        </KButton>
      </div>

      <TransitionGroup
        v-if="inferredPrefs.length"
        name="k-list"
        tag="div"
        class="space-y-2.5"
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
        class="rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 py-3.5 text-[13px] text-[var(--text-tertiary)] shadow-[var(--shadow-card)]"
      >
        多记录几条 TA 的偏好后，将自动为你匹配合适产品。
      </div>
      <div
        v-else
        class="rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 py-3.5 text-[13px] text-[var(--text-tertiary)] shadow-[var(--shadow-card)]"
      >
        当前暂无高匹配且无禁忌冲突的在售商品，可点右上角「重新匹配」刷新。
      </div>
    </template>

    <BadCaseReportModal
      v-model:open="reportOpen"
      source-channel="recommend"
      :raw-input="reportTarget.rawInput"
      :raw-output="reportTarget.rawOutput"
    />
  </section>
</template>
