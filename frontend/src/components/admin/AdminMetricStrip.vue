<script setup lang="ts">
/**
 * 极简顶部指标条（Apple HIG：单行容器 + hairline 分隔，零花哨渐变）。
 * 移动端自动 2 列网格折行，桌面端单行均分。
 */
export interface MetricStripItem {
  key: string
  label: string
  value: string | number
  sub?: string
  delta?: string
  deltaTone?: 'positive' | 'negative' | 'warning' | 'neutral'
}

defineProps<{
  items: MetricStripItem[]
}>()

function deltaClass(tone: MetricStripItem['deltaTone']): string {
  if (tone === 'positive') return 'metric-delta-pos'
  if (tone === 'negative') return 'metric-delta-neg'
  if (tone === 'warning') return 'metric-delta-warn'
  return 'metric-delta-neutral'
}
</script>

<template>
  <div class="metric-strip" :style="{ '--cols': Math.max(1, Math.min(items.length, 6)) }">
    <div v-for="(item, idx) in items" :key="item.key" class="metric-cell" :data-idx="idx">
      <div class="metric-label">{{ item.label }}</div>
      <div class="metric-value num">{{ item.value }}</div>
      <div v-if="item.delta || item.sub" class="metric-foot">
        <span v-if="item.delta" class="metric-delta num" :class="deltaClass(item.deltaTone)">
          {{ item.delta }}
        </span>
        <span v-if="item.sub" class="metric-sub">{{ item.sub }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.metric-strip {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 16px);
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
  overflow: hidden;
}

.metric-cell {
  padding: 14px 16px;
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  min-width: 0;
}

.metric-cell:nth-child(even) {
  border-left: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
}

.metric-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  letter-spacing: 0.01em;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.metric-value {
  margin-top: 4px;
  font-size: 22px;
  font-weight: 600;
  line-height: 1.2;
  letter-spacing: -0.02em;
  color: var(--text-primary, #1d1d1f);
  font-variant-numeric: tabular-nums;
}

.metric-foot {
  margin-top: 4px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  line-height: 1.3;
}

.metric-delta {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.metric-delta-pos {
  color: var(--semantic-success, #248a3d);
}

.metric-delta-neg {
  color: var(--semantic-urgent, #b3322a);
}

.metric-delta-warn {
  color: var(--semantic-warning, #b25e09);
}

.metric-delta-neutral {
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.metric-sub {
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

@media (min-width: 900px) {
  .metric-strip {
    grid-template-columns: repeat(var(--cols, 4), minmax(0, 1fr));
  }

  .metric-cell {
    border-bottom: none;
    padding: 16px 18px;
  }

  .metric-cell + .metric-cell {
    border-left: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  }
}
</style>
