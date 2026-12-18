<script setup lang="ts">
import { computed } from 'vue'

import type { FactOut, InferredPreferenceOut } from '@/api/types'
import { KBadge, KButton } from '@/ui'

const props = defineProps<{
  inferredPrefs: InferredPreferenceOut[]
  isPool: boolean
  poolMatchTriggered: boolean
  matchingPrefs: boolean
  hasProductCatalog: boolean
  preferenceFactCount: number
  factById: Map<number, FactOut>
}>()

const emit = defineEmits<{
  refresh: [temporary: boolean]
  dismiss: [pref: InferredPreferenceOut]
  locateFact: [factId: number]
  openProduct: [label: string]
}>()

const recommendationHeading = computed(() => {
  if (props.inferredPrefs.some((p) => p.kind === 'product') || props.hasProductCatalog) {
    return '可推荐产品'
  }
  return '礼赠灵感'
})
</script>

<template>
  <section
    class="order-3 mt-6 border-t border-line pt-4"
    data-testid="person-recommendations"
  >
    <!-- 泛客池：默认折叠为一行轻量按钮，点一下才临时算一次 -->
    <template v-if="isPool && !poolMatchTriggered && inferredPrefs.length === 0">
      <div class="flex items-center justify-between gap-3">
        <span class="text-[12.5px] text-ink-3">泛客池默认不自动推品</span>
        <KButton
          variant="line"
          size="sm"
          :loading="matchingPrefs"
          data-testid="pool-temp-match"
          @click="emit('refresh', true)"
        >
          按 TA 的记录临时匹配产品
        </KButton>
      </div>
    </template>

    <template v-else>
      <div class="mb-2.5 flex items-center justify-between gap-2">
        <div class="flex items-center gap-2 text-[12.5px] font-semibold tracking-[0.04em] text-ink-3">
          <span>{{ recommendationHeading }}</span>
          <span class="font-normal tracking-normal">软建议 · 仅供参考</span>
        </div>
        <KButton
          variant="text"
          size="sm"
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
        class="divide-y divide-line border-t border-b border-line"
      >
        <article
          v-for="pref in inferredPrefs"
          :key="pref.id"
          class="py-3"
          data-testid="recommendation-item"
        >
          <div class="flex flex-wrap items-baseline justify-between gap-2">
            <div class="flex flex-wrap items-baseline gap-2">
              <span class="text-[15px] font-medium text-ink">{{ pref.label }}</span>
              <span v-if="pref.price_label" class="num text-[13px] text-ink-2">
                {{ pref.price_label }}
              </span>
              <KBadge v-if="pref.is_seasonal" tone="seal">季节限定</KBadge>
              <KBadge v-else-if="pref.kind === 'gift'" tone="mute">礼赠灵感</KBadge>
            </div>
            <div class="flex shrink-0 items-center gap-1">
              <KButton
                v-if="pref.kind === 'product'"
                variant="text"
                size="sm"
                @click="emit('openProduct', pref.label)"
              >
                查看产品
              </KButton>
              <KButton
                variant="text"
                size="sm"
                data-testid="dismiss-recommendation"
                @click="emit('dismiss', pref)"
              >
                不感兴趣
              </KButton>
            </div>
          </div>
          <p class="mt-1 text-[13.5px] leading-[1.6] text-ink-2">{{ pref.reason }}</p>
          <div
            v-if="pref.evidence_fact_ids.length"
            class="mt-1.5 flex flex-wrap items-center gap-1.5 text-[12px] text-ink-3"
          >
            <span>依据</span>
            <button
              v-for="fid in pref.evidence_fact_ids"
              :key="fid"
              type="button"
              class="rounded-[4px] border border-line px-1.5 py-0.5 text-ink-2 transition-colors hover:border-ink-3 hover:text-ink"
              @click="emit('locateFact', fid)"
            >
              {{ factById.get(fid)?.content?.slice(0, 18) || `事实 #${fid}` }}
            </button>
          </div>
        </article>
      </TransitionGroup>

      <p v-else-if="preferenceFactCount < 3" class="text-[13px] text-ink-3">
        多记录几条 TA 的偏好后，将自动为你匹配合适产品。
      </p>
      <p v-else class="text-[13px] text-ink-3">
        当前暂无高匹配且无禁忌冲突的在售商品，可点右上角「重新匹配」刷新。
      </p>
    </template>
  </section>
</template>
