<script setup lang="ts">
/**
 * 脱敏 Bad Case 审阅卡片：原因标签 + 30d TTL 倒计时 + 已脱敏双列输入输出 + 一键升格 / 忽略。
 */
import { computed, ref } from 'vue'

import type { BadCaseReportItem, EvalDatasetItem, EvalSuite } from '@/api/adminTypes'
import {
  badCaseStatusMeta,
  formatDateTime,
  formatTtlCountdown,
  suiteLabel,
} from '@/lib/adminFormat'
import { KBadge } from '@/ui'

const props = defineProps<{
  item: BadCaseReportItem
  datasets: EvalDatasetItem[]
  busy?: boolean
}>()

const emit = defineEmits<{
  promote: [
    payload: {
      reportId: number
      suite: EvalSuite
      dataset_id: number | null
      title: string
    },
  ]
  dismiss: [reportId: number]
}>()

const SUITE_OPTIONS: EvalSuite[] = ['harness', 'rag', 'extract', 'recommend', 'perception']
const showPromote = ref(false)
const targetSuite = ref<EvalSuite>('harness')
const targetDatasetId = ref<string>('')
const customTitle = ref('')

const ttl = computed(() => formatTtlCountdown(props.item.expires_at))
const statusInfo = computed(() => badCaseStatusMeta(props.item.status))
const matchingDatasets = computed(() =>
  props.datasets.filter((d) => d.suite === targetSuite.value),
)

function confirmPromote() {
  const dsId = targetDatasetId.value ? Number.parseInt(targetDatasetId.value, 10) : null
  emit('promote', {
    reportId: props.item.id,
    suite: targetSuite.value,
    dataset_id: Number.isFinite(dsId) ? dsId : null,
    title: customTitle.value.trim(),
  })
  showPromote.value = false
}
</script>

<template>
  <article class="bc-card" :data-testid="`bad-case-card-${item.id}`">
    <header class="bc-head">
      <div class="bc-tags">
        <KBadge :tone="statusInfo.tone">{{ statusInfo.label }}</KBadge>
        <span class="bc-pill">{{ item.feedback_type }}</span>
        <span class="bc-pill is-subtle">{{ item.source_channel }}</span>
        <span v-if="item.prompt_version" class="bc-meta mono">Prompt {{ item.prompt_version }}</span>
        <span v-if="item.model" class="bc-meta mono">{{ item.model }}</span>
        <span class="bc-redacted">已脱敏</span>
      </div>
      <div class="bc-ttl num" :class="{ 'is-urgent': ttl.urgent }">
        TTL {{ ttl.label }}
      </div>
    </header>

    <div class="bc-body">
      <div class="bc-col">
        <div class="bc-col-label">输入（redacted_input）</div>
        <div class="bc-content">{{ item.redacted_input || '—' }}</div>
      </div>
      <div class="bc-col">
        <div class="bc-col-label">模型输出（redacted_output）</div>
        <div class="bc-content">{{ item.redacted_output || '—' }}</div>
      </div>
    </div>

    <p v-if="item.note" class="bc-note">用户补充：{{ item.note }}</p>

    <div v-if="item.tool_trace_summary?.length" class="bc-trace">
      <span class="bc-trace-label">工具轨迹：</span>
      <span
        v-for="(t, i) in item.tool_trace_summary"
        :key="i"
        class="bc-trace-chip mono"
        :class="{ 'is-fail': t.ok === false || t.business_ok === false }"
      >
        {{ t.tool || 'tool' }}
      </span>
    </div>

    <!-- 升格配置行 -->
    <div v-if="showPromote && item.status === 'new'" class="bc-promote-box">
      <select v-model="targetSuite" class="bc-select" aria-label="目标套件" @change="targetDatasetId = ''">
        <option v-for="s in SUITE_OPTIONS" :key="s" :value="s">{{ suiteLabel(s) }} ({{ s }})</option>
      </select>
      <select v-model="targetDatasetId" class="bc-select" aria-label="目标数据集">
        <option value="">自动归入 online-bad-cases</option>
        <option v-for="ds in matchingDatasets" :key="ds.id" :value="String(ds.id)">
          {{ ds.name }} · {{ ds.version }}
        </option>
      </select>
      <input
        v-model="customTitle"
        type="text"
        maxlength="120"
        placeholder="用例标题（选填）"
        class="bc-input"
      />
      <button type="button" class="bc-btn-primary" :disabled="busy" @click="confirmPromote">
        确认升格
      </button>
      <button type="button" class="bc-btn-ghost" @click="showPromote = false">取消</button>
    </div>

    <footer class="bc-foot">
      <div class="bc-foot-meta num">
        上报 #{{ item.id }} · {{ formatDateTime(item.created_at) }}
        <span v-if="item.promoted_case_id"> · 已关联用例 #{{ item.promoted_case_id }}</span>
      </div>
      <div v-if="item.status === 'new'" class="bc-actions">
        <button
          type="button"
          class="bc-btn-ghost"
          :disabled="busy"
          :data-testid="`bc-dismiss-${item.id}`"
          @click="emit('dismiss', item.id)"
        >
          忽略
        </button>
        <button
          type="button"
          class="bc-btn-primary"
          :disabled="busy"
          :data-testid="`bc-promote-${item.id}`"
          @click="showPromote = !showPromote"
        >
          升格入回归集
        </button>
      </div>
    </footer>
  </article>
</template>

<style scoped>
.bc-card {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-md, 12px);
  padding: 16px;
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.bc-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.bc-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.bc-pill {
  font-size: 12px;
  font-weight: 500;
  padding: 2px 8px;
  border-radius: var(--radius-pill, 9999px);
  background: var(--semantic-neutral-fill, rgba(120, 120, 128, 0.12));
  color: var(--text-primary, #1d1d1f);
}

.bc-pill.is-subtle {
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.bc-redacted {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 6px;
  border-radius: var(--radius-xs, 6px);
  background: var(--accent-soft, rgba(0, 122, 255, 0.1));
  color: var(--accent, #007aff);
}

.bc-meta {
  font-size: 11.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
}

.bc-ttl {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.bc-ttl.is-urgent {
  color: var(--semantic-warning, #b25e09);
  font-weight: 600;
}

.bc-body {
  display: grid;
  grid-template-columns: 1fr;
  gap: 10px;
}

@media (min-width: 768px) {
  .bc-body {
    grid-template-columns: 1fr 1fr;
  }
}

.bc-col {
  background: var(--bg-grouped, #efeff4);
  border-radius: var(--radius-sm, 10px);
  padding: 10px 12px;
}

.bc-col-label {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  margin-bottom: 4px;
}

.bc-content {
  font-size: 13px;
  line-height: 1.5;
  color: var(--text-primary, #1d1d1f);
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 150px;
  overflow-y: auto;
}

.bc-note {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.bc-trace {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.bc-trace-label {
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.bc-trace-chip {
  font-size: 11.5px;
  padding: 2px 6px;
  border-radius: var(--radius-xs, 6px);
  background: var(--semantic-neutral-fill, rgba(120, 120, 128, 0.12));
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.bc-trace-chip.is-fail {
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  color: var(--semantic-urgent, #b3322a);
}

.bc-promote-box {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--radius-sm, 10px);
  background: var(--bg-grouped, #efeff4);
  align-items: center;
}

.bc-select,
.bc-input {
  min-height: 38px;
  padding: 0 10px;
  border-radius: var(--radius-xs, 6px);
  border: 0.5px solid var(--border-strong, rgba(60, 60, 67, 0.22));
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1d1f);
  font-size: 13px;
}

.bc-input {
  flex: 1 1 180px;
}

.bc-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-top: 8px;
  border-top: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
}

.bc-foot-meta {
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.bc-actions {
  display: flex;
  gap: 8px;
}

.bc-btn-ghost,
.bc-btn-primary {
  min-height: 38px;
  padding: 0 14px;
  border-radius: var(--radius-sm, 10px);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.bc-btn-ghost {
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: transparent;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.bc-btn-primary {
  border: none;
  background: var(--accent, #007aff);
  color: var(--text-on-accent, #ffffff);
  font-weight: 600;
}

.bc-btn-ghost:disabled,
.bc-btn-primary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

@media (max-width: 640px) {
  .bc-btn-ghost,
  .bc-btn-primary,
  .bc-select,
  .bc-input {
    min-height: 44px;
  }
}
</style>
