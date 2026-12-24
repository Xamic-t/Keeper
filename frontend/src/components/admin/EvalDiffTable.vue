<script setup lang="ts">
/**
 * 四象限行级 Diff 表（regression / improved / both_pass / both_fail）+ 组件矩阵配置差异摘要。
 * 点击任意用例行可在右侧抽屉查看脱敏工具链轨迹与 outcome_diff。
 */
import { computed, ref } from 'vue'

import type {
  EvalCaseDiffRow,
  EvalDiffReport,
  EvalQuadrant,
} from '@/api/adminTypes'
import {
  configKeyLabel,
  formatDelta,
  formatMs,
  formatPercent,
  quadrantMeta,
} from '@/lib/adminFormat'
import { KBadge, KSheet } from '@/ui'

const props = defineProps<{
  diff: EvalDiffReport
}>()

type FilterKey = 'all' | EvalQuadrant
const filter = ref<FilterKey>('all')
const activeRow = ref<EvalCaseDiffRow | null>(null)

const filterOptions = computed<{ key: FilterKey; label: string; count: number; tone?: string }[]>(
  () => [
    { key: 'all', label: '全部', count: props.diff.cases.length },
    {
      key: 'regression',
      label: '退化',
      count: props.diff.quadrant_counts.regression ?? 0,
      tone: 'urgent',
    },
    {
      key: 'improved',
      label: '提升',
      count: props.diff.quadrant_counts.improved ?? 0,
      tone: 'success',
    },
    {
      key: 'both_fail',
      label: '双败',
      count: props.diff.quadrant_counts.both_fail ?? 0,
      tone: 'warning',
    },
    {
      key: 'both_pass',
      label: '双过',
      count: props.diff.quadrant_counts.both_pass ?? 0,
    },
  ],
)

const visibleRows = computed(() => {
  if (filter.value === 'all') return props.diff.cases
  return props.diff.cases.filter((r) => r.quadrant === filter.value)
})

const configDiffRows = computed(() =>
  Object.entries(props.diff.config_diff ?? {})
    .filter(([, entry]) => entry.baseline !== null || entry.candidate !== null)
    .map(([key, entry]) => ({
      key,
      label: configKeyLabel(key),
      baseline: entry.baseline === undefined || entry.baseline === null ? '—' : String(entry.baseline),
      candidate:
        entry.candidate === undefined || entry.candidate === null ? '—' : String(entry.candidate),
      changed: entry.changed,
    })),
)

function formatJsonPretty(obj: unknown): string {
  try {
    return JSON.stringify(obj ?? {}, null, 2)
  } catch {
    return String(obj)
  }
}

function rowHighlightClass(quad: EvalQuadrant): string {
  if (quad === 'regression') return 'diff-row-regression'
  if (quad === 'improved') return 'diff-row-improved'
  return ''
}
</script>

<template>
  <div class="diff-wrap">
    <!-- 组件矩阵配置差异摘要 -->
    <div v-if="configDiffRows.length" class="config-diff-card">
      <div class="section-cap">配置矩阵对比（变更项已高亮）</div>
      <div class="config-diff-grid">
        <div
          v-for="item in configDiffRows"
          :key="item.key"
          class="config-diff-item"
          :class="{ 'is-changed': item.changed }"
        >
          <div class="config-diff-key">{{ item.label }}</div>
          <div class="config-diff-val num">
            <span class="val-base">{{ item.baseline }}</span>
            <span class="val-arrow">→</span>
            <span class="val-cand" :class="{ 'is-accent': item.changed }">{{ item.candidate }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 四象限筛选胶囊 -->
    <div class="quadrant-toolbar">
      <div class="quadrant-pills" role="tablist" aria-label="四象限筛选">
        <button
          v-for="opt in filterOptions"
          :key="opt.key"
          type="button"
          class="q-pill"
          :class="[
            filter === opt.key ? 'is-active' : '',
            opt.tone ? `tone-${opt.tone}` : '',
          ]"
          :data-testid="`diff-filter-${opt.key}`"
          @click="filter = opt.key"
        >
          <span>{{ opt.label }}</span>
          <span class="q-count num">{{ opt.count }}</span>
        </button>
      </div>
      <span class="diff-hint">退化用例自动置顶；点击行查看脱敏轨迹</span>
    </div>

    <!-- 行级 Diff 表 -->
    <div class="table-scroll">
      <table class="diff-table">
        <thead>
          <tr>
            <th>Case Code</th>
            <th>象限</th>
            <th class="text-right">Baseline</th>
            <th class="text-right">Candidate</th>
            <th class="text-right">耗时 Δ</th>
            <th class="text-right">明细</th>
          </tr>
        </thead>
        <tbody>
          <tr v-if="!visibleRows.length">
            <td colspan="6" class="empty-cell">当前筛选下没有对比用例</td>
          </tr>
          <tr
            v-for="row in visibleRows"
            :key="row.case_code"
            class="diff-row"
            :class="rowHighlightClass(row.quadrant)"
            @click="activeRow = row"
          >
            <td class="mono-code">{{ row.case_code }}</td>
            <td>
              <KBadge :tone="quadrantMeta(row.quadrant).tone">
                {{ quadrantMeta(row.quadrant).short }}
              </KBadge>
            </td>
            <td class="num text-right">
              <span :class="row.baseline_passed ? 'pass-dot' : 'fail-dot'">
                {{ row.baseline_passed ? 'PASS' : 'FAIL' }}
              </span>
              <span class="rate-sub">{{ formatPercent(row.baseline_pass_rate, 0) }}</span>
            </td>
            <td class="num text-right">
              <span :class="row.candidate_passed ? 'pass-dot' : 'fail-dot'">
                {{ row.candidate_passed ? 'PASS' : 'FAIL' }}
              </span>
              <span class="rate-sub">{{ formatPercent(row.candidate_pass_rate, 0) }}</span>
            </td>
            <td
              class="num text-right"
              :class="
                row.latency_delta_ms < 0
                  ? 'delta-good'
                  : row.latency_delta_ms > 150
                    ? 'delta-bad'
                    : 'delta-mute'
              "
            >
              {{ formatDelta(row.latency_delta_ms, { digits: 0, suffix: 'ms' }) }}
            </td>
            <td class="text-right">
              <button
                type="button"
                class="row-detail-btn"
                @click.stop="activeRow = row"
              >
                轨迹 ›
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 轨迹与 Outcome Diff 抽屉 -->
    <KSheet
      :open="Boolean(activeRow)"
      :title="activeRow ? `用例对比 · ${activeRow.case_code}` : '用例对比'"
      :description="activeRow ? quadrantMeta(activeRow.quadrant).label : ''"
      @update:open="(v) => { if (!v) activeRow = null }"
    >
      <div v-if="activeRow" class="trace-sheet-body">
        <div class="trace-compare-grid">
          <div class="trace-side">
            <div class="trace-side-head">
              <span>Baseline · Run #{{ diff.baseline.id }}</span>
              <KBadge :tone="activeRow.baseline_passed ? 'moss' : 'seal'">
                {{ activeRow.baseline_passed ? 'PASS' : 'FAIL' }}
              </KBadge>
            </div>
            <div class="trace-meta num">
              平均耗时 {{ formatMs(activeRow.baseline.avg_latency_ms) }}
              <template v-if="activeRow.baseline.avg_judge_score !== null">
                · 裁判 {{ activeRow.baseline.avg_judge_score }}
              </template>
            </div>
            <div class="trace-block-label">评分明细</div>
            <pre class="trace-pre">{{ formatJsonPretty(activeRow.baseline.code_scores) }}</pre>
            <div v-if="activeRow.baseline.transcript?.length" class="trace-block-label">
              脱敏轨迹（{{ activeRow.baseline.transcript.length }} 步）
            </div>
            <pre v-if="activeRow.baseline.transcript?.length" class="trace-pre">{{
              formatJsonPretty(activeRow.baseline.transcript)
            }}</pre>
          </div>

          <div class="trace-side">
            <div class="trace-side-head">
              <span>Candidate · Run #{{ diff.candidate.id }}</span>
              <KBadge :tone="activeRow.candidate_passed ? 'moss' : 'seal'">
                {{ activeRow.candidate_passed ? 'PASS' : 'FAIL' }}
              </KBadge>
            </div>
            <div class="trace-meta num">
              平均耗时 {{ formatMs(activeRow.candidate.avg_latency_ms) }}
              <template v-if="activeRow.candidate.avg_judge_score !== null">
                · 裁判 {{ activeRow.candidate.avg_judge_score }}
              </template>
            </div>
            <div class="trace-block-label">评分明细</div>
            <pre class="trace-pre">{{ formatJsonPretty(activeRow.candidate.code_scores) }}</pre>
            <div v-if="activeRow.candidate.transcript?.length" class="trace-block-label">
              脱敏轨迹（{{ activeRow.candidate.transcript.length }} 步）
            </div>
            <pre v-if="activeRow.candidate.transcript?.length" class="trace-pre">{{
              formatJsonPretty(activeRow.candidate.transcript)
            }}</pre>
          </div>
        </div>
      </div>
    </KSheet>
  </div>
</template>

<style scoped>
.diff-wrap {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.config-diff-card {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-md, 12px);
  padding: 14px 16px;
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
}

.section-cap {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  margin-bottom: 10px;
}

.config-diff-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(190px, 1fr));
  gap: 8px;
}

.config-diff-item {
  padding: 8px 10px;
  border-radius: var(--radius-sm, 10px);
  background: var(--bg-grouped, #efeff4);
  border: 0.5px solid transparent;
}

.config-diff-item.is-changed {
  background: var(--accent-soft, rgba(0, 122, 255, 0.1));
  border-color: var(--accent, #007aff);
}

.config-diff-key {
  font-size: 11px;
  font-weight: 500;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.config-diff-val {
  margin-top: 2px;
  font-size: 12.5px;
  color: var(--text-primary, #1d1d1f);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  font-family: var(--font-mono, ui-monospace, monospace);
}

.val-base {
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.val-arrow {
  color: var(--text-quaternary, rgba(29, 29, 31, 0.28));
}

.val-cand.is-accent {
  color: var(--accent, #007aff);
  font-weight: 600;
}

.quadrant-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.quadrant-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.q-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 36px;
  padding: 0 12px;
  border-radius: var(--radius-pill, 9999px);
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background 150ms ease, color 150ms ease, border-color 150ms ease;
}

.q-pill:hover {
  color: var(--text-primary, #1d1d1f);
  background: var(--bg-grouped, #efeff4);
}

.q-pill.is-active {
  background: var(--accent-soft, rgba(0, 122, 255, 0.1));
  border-color: var(--accent, #007aff);
  color: var(--accent, #007aff);
  font-weight: 600;
}

.q-pill.is-active.tone-urgent {
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  border-color: var(--semantic-urgent, #b3322a);
  color: var(--semantic-urgent, #b3322a);
}

.q-pill.is-active.tone-success {
  background: var(--semantic-success-soft, rgba(52, 199, 89, 0.12));
  border-color: var(--semantic-success, #248a3d);
  color: var(--semantic-success, #248a3d);
}

.q-pill.is-active.tone-warning {
  background: var(--semantic-warning-soft, rgba(255, 149, 0, 0.12));
  border-color: var(--semantic-warning, #b25e09);
  color: var(--semantic-warning, #b25e09);
}

.q-count {
  font-size: 12px;
  opacity: 0.85;
}

.diff-hint {
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.table-scroll {
  overflow-x: auto;
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 16px);
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
}

.diff-table {
  width: 100%;
  min-width: 600px;
  border-collapse: collapse;
  font-size: 13.5px;
}

.diff-table th {
  padding: 10px 14px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  text-align: left;
  white-space: nowrap;
}

.diff-table td {
  padding: 11px 14px;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  color: var(--text-primary, #1d1d1f);
}

.diff-table tbody tr:last-child td {
  border-bottom: none;
}

.diff-row {
  cursor: pointer;
  transition: background 120ms ease;
}

.diff-row:hover {
  background: var(--bg-grouped, #efeff4);
}

.diff-row-regression {
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
}

.diff-row-improved {
  background: var(--semantic-success-soft, rgba(52, 199, 89, 0.07));
}

.mono-code {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 12.5px;
  font-weight: 600;
}

.pass-dot {
  color: var(--semantic-success, #248a3d);
  font-weight: 600;
  font-size: 12px;
}

.fail-dot {
  color: var(--semantic-urgent, #b3322a);
  font-weight: 600;
  font-size: 12px;
}

.rate-sub {
  margin-left: 6px;
  font-size: 11.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.delta-good {
  color: var(--semantic-success, #248a3d);
  font-weight: 500;
}

.delta-bad {
  color: var(--semantic-urgent, #b3322a);
  font-weight: 500;
}

.delta-mute {
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.row-detail-btn {
  min-height: 32px;
  padding: 0 8px;
  border: none;
  background: transparent;
  color: var(--accent, #007aff);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.empty-cell {
  text-align: center;
  padding: 28px 16px !important;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.trace-sheet-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.trace-compare-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 14px;
}

.trace-side {
  border-radius: var(--radius-md, 12px);
  background: var(--bg-grouped, #efeff4);
  padding: 12px;
}

.trace-side-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.trace-meta {
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.trace-block-label {
  margin-top: 10px;
  margin-bottom: 4px;
  font-size: 11px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.trace-pre {
  margin: 0;
  padding: 8px 10px;
  border-radius: var(--radius-xs, 6px);
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1d1f);
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 11.5px;
  line-height: 1.45;
  overflow-x: auto;
  max-height: 220px;
}

@media (max-width: 640px) {
  .q-pill {
    min-height: 44px;
  }
}
</style>
