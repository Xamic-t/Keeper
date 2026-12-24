<script setup lang="ts">
/**
 * HITL 人工签核控件：发版门禁摘要 + 通过/驳回 + 备注 + 签核人/时间留痕。
 * 当存在禁忌违规（vetoFailed）时强制禁用「批准通过」按钮。
 */
import { ref, watch } from 'vue'

import type { EvalRunItem } from '@/api/adminTypes'
import { formatDateTime, signoffMeta } from '@/lib/adminFormat'
import { KBadge } from '@/ui'

const props = defineProps<{
  run: EvalRunItem
  vetoFailed?: boolean
  regressionCount?: number
  submitting?: boolean
}>()

const emit = defineEmits<{
  signoff: [payload: { decision: 'approved' | 'rejected'; note: string }]
}>()

const note = ref(props.run.signoff_note ?? '')

watch(
  () => props.run.id,
  () => {
    note.value = props.run.signoff_note ?? ''
  },
)

function submit(decision: 'approved' | 'rejected') {
  if (props.submitting) return
  if (decision === 'approved' && props.vetoFailed) return
  emit('signoff', { decision, note: note.value.trim() })
}
</script>

<template>
  <div class="signoff-bar" data-testid="hitl-signoff-bar">
    <div class="signoff-top">
      <div class="signoff-summary">
        <span class="signoff-title">HITL 人工签核 · Run #{{ run.id }}</span>
        <KBadge :tone="signoffMeta(run.signoff_status).tone">
          {{ signoffMeta(run.signoff_status).label }}
        </KBadge>
        <span v-if="vetoFailed" class="gate-chip is-bad">禁忌/Veto 未通过 · 禁止批准</span>
        <span v-else class="gate-chip is-ok">硬门禁通过</span>
        <span v-if="typeof regressionCount === 'number' && regressionCount > 0" class="gate-chip is-warn num">
          退化 {{ regressionCount }} 条
        </span>
      </div>
      <div v-if="run.signed_off_at" class="signoff-meta num">
        签核人 #{{ run.signed_off_by ?? '—' }} · {{ formatDateTime(run.signed_off_at) }}
      </div>
    </div>

    <div class="signoff-controls">
      <input
        v-model="note"
        type="text"
        maxlength="1000"
        placeholder="填写签核备注（例如：对比 v7 提升明显，零禁忌违规，同意发版）"
        class="signoff-input"
      />
      <div class="signoff-btns">
        <button
          type="button"
          class="btn-reject"
          :disabled="submitting"
          data-testid="hitl-reject-btn"
          @click="submit('rejected')"
        >
          驳回
        </button>
        <button
          type="button"
          class="btn-approve"
          :disabled="submitting || vetoFailed"
          data-testid="hitl-approve-btn"
          @click="submit('approved')"
        >
          {{ submitting ? '提交中…' : '批准通过' }}
        </button>
      </div>
    </div>

    <p v-if="run.signoff_note && run.signed_off_at" class="signoff-prev-note">
      上次留痕备注：{{ run.signoff_note }}
    </p>
  </div>
</template>

<style scoped>
.signoff-bar {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 16px);
  padding: 16px;
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.signoff-top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.signoff-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.signoff-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.gate-chip {
  font-size: 12px;
  font-weight: 500;
  padding: 2px 8px;
  border-radius: var(--radius-pill, 9999px);
}

.gate-chip.is-ok {
  background: var(--semantic-success-soft, rgba(52, 199, 89, 0.12));
  color: var(--semantic-success, #248a3d);
}

.gate-chip.is-bad {
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  color: var(--semantic-urgent, #b3322a);
}

.gate-chip.is-warn {
  background: var(--semantic-warning-soft, rgba(255, 149, 0, 0.12));
  color: var(--semantic-warning, #b25e09);
}

.signoff-meta {
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.signoff-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

.signoff-input {
  flex: 1 1 280px;
  min-height: 44px;
  padding: 0 12px;
  border-radius: var(--radius-sm, 10px);
  border: 0.5px solid var(--border-strong, rgba(60, 60, 67, 0.22));
  background: var(--bg-grouped, #efeff4);
  color: var(--text-primary, #1d1d1f);
  font-size: 13.5px;
  outline: none;
}

.signoff-input:focus {
  border-color: var(--accent, #007aff);
  background: var(--bg-surface, #ffffff);
}

.signoff-btns {
  display: flex;
  gap: 8px;
}

.btn-reject,
.btn-approve {
  min-height: 44px;
  padding: 0 16px;
  border-radius: var(--radius-sm, 10px);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 150ms ease, background 150ms ease;
}

.btn-reject {
  border: 0.5px solid var(--semantic-urgent, #b3322a);
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  color: var(--semantic-urgent, #b3322a);
}

.btn-approve {
  border: none;
  background: var(--accent, #007aff);
  color: var(--text-on-accent, #ffffff);
}

.btn-approve:hover:not(:disabled) {
  background: var(--accent-hover, #0066d6);
}

.btn-reject:disabled,
.btn-approve:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.signoff-prev-note {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}
</style>
