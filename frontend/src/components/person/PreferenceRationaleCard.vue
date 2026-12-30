<script setup lang="ts">
import { computed } from 'vue'

import type { FactOut, InferredPreferenceOut } from '@/api/types'
import { KBadge, KButton, KIcon } from '@/ui'

const props = defineProps<{
  pref: InferredPreferenceOut
  factById: Map<number, FactOut>
  personaTags?: string[]
}>()

const emit = defineEmits<{
  locateFact: [factId: number]
  openProduct: [label: string]
  dismiss: [pref: InferredPreferenceOut]
  report: [pref: InferredPreferenceOut]
}>()

const hasPersonaEvidence = computed(
  () => Array.isArray(props.pref.persona_evidence) && props.pref.persona_evidence.length > 0,
)
</script>

<template>
  <article
    class="rounded-[var(--radius-md)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)]/40 p-3.5"
    data-testid="preference-rationale-card"
  >
    <div class="flex flex-wrap items-start justify-between gap-2">
      <div class="min-w-0">
        <div class="flex flex-wrap items-center gap-2">
          <span class="type-headline text-[var(--text-primary)]">{{ pref.label }}</span>
          <span v-if="pref.price_label" class="num text-[13px] text-[var(--text-secondary)]">
            {{ pref.price_label }}
          </span>
          <KBadge v-if="pref.is_seasonal" tone="ochre">时令推荐</KBadge>
          <KBadge v-else-if="pref.kind === 'gift'" tone="mute">送礼建议</KBadge>
          <KBadge v-else tone="mute">产品匹配</KBadge>
        </div>
      </div>

      <div class="flex shrink-0 items-center gap-1">
        <KButton
          v-if="pref.kind === 'product'"
          variant="text"
          size="sm"
          class="!text-[var(--accent)]"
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
          不合适
        </KButton>
        <button
          type="button"
          class="inline-flex h-9 w-9 items-center justify-center rounded-[8px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
          title="反馈此建议有误"
          aria-label="反馈此建议有误"
          @click="emit('report', pref)"
        >
          <KIcon name="thumbsDown" :size="14" />
        </button>
      </div>
    </div>

    <p class="type-subhead mt-2 text-[var(--text-primary)]">{{ pref.reason }}</p>

    <!-- 双依据透明拆解区 -->
    <div
      class="mt-3 space-y-2 rounded-[var(--radius-sm)] bg-[var(--bg-surface)] px-3 py-2.5 text-[12.5px]"
    >
      <div class="flex flex-wrap items-center gap-1.5">
        <span class="shrink-0 font-medium text-[var(--text-tertiary)]">个人事实依据</span>
        <template v-if="pref.evidence_fact_ids.length">
          <button
            v-for="fid in pref.evidence_fact_ids"
            :key="fid"
            type="button"
            class="rounded-full bg-[var(--bg-grouped)] px-2.5 py-0.5 text-[12px] text-[var(--text-primary)] transition-colors hover:text-[var(--accent)]"
            @click="emit('locateFact', fid)"
          >
            {{ factById.get(fid)?.content?.slice(0, 20) || `记忆 #${fid}` }}
          </button>
        </template>
        <span v-else class="text-[var(--text-tertiary)]">暂缺直接偏好事实</span>
      </div>

      <div
        v-if="hasPersonaEvidence"
        class="flex flex-wrap items-center gap-1.5 border-t border-[var(--border-subtle)] pt-2"
      >
        <span class="shrink-0 font-medium text-[var(--text-tertiary)]">人群身份加权依据</span>
        <span
          v-for="(pe, idx) in pref.persona_evidence"
          :key="`${pe.tag}-${idx}`"
          class="inline-flex items-center gap-1 rounded-full bg-[var(--accent-soft)] px-2.5 py-0.5 text-[12px] text-[var(--accent)]"
        >
          <span class="font-medium">{{ pe.tag }}</span>
          <span class="opacity-80">· {{ pe.weight_note }}</span>
        </span>
      </div>
      <div
        v-else-if="personaTags && personaTags.length"
        class="flex flex-wrap items-center gap-1.5 border-t border-[var(--border-subtle)] pt-2"
      >
        <span class="shrink-0 font-medium text-[var(--text-tertiary)]">人群身份加权依据</span>
        <span
          v-for="tag in personaTags.slice(0, 3)"
          :key="tag"
          class="rounded-full bg-[var(--semantic-neutral-fill)] px-2.5 py-0.5 text-[12px] text-[var(--text-secondary)]"
        >
          {{ tag }}
        </span>
      </div>
    </div>
  </article>
</template>
