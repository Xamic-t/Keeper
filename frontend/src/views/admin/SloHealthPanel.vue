<script setup lang="ts">
/**
 * /admin SLO 与 PostgreSQL 表/索引健康观测面板（v1.1.8，仅 Owner 可见）。
 * 严守零隐私红线：只展示延迟分位、错误率、队列深度与脱敏数据库系统统计，绝不展示客户内容或 SQL 原文。
 */
import { computed, onMounted, ref } from 'vue'

import { type SloHealthOut, type SloStatus, v118Api } from '@/api/v118'
import AdminMetricStrip, { type MetricStripItem } from '@/components/admin/AdminMetricStrip.vue'
import { formatBytes, formatMs, formatNumber, formatPercent } from '@/lib/adminFormat'
import { KBadge, KButton, KIcon, KSpinner } from '@/ui'

const WINDOW_OPTIONS = [
  { label: '6 小时', hours: 6 },
  { label: '24 小时', hours: 24 },
  { label: '72 小时', hours: 72 },
  { label: '7 天', hours: 168 },
]

const windowHours = ref(24)
const loading = ref(true)
const error = ref('')
const data = ref<SloHealthOut | null>(null)

function statusTone(status: SloStatus): 'moss' | 'ochre' | 'seal' | 'mute' {
  if (status === 'healthy') return 'moss'
  if (status === 'degraded') return 'ochre'
  if (status === 'critical') return 'seal'
  return 'mute'
}

function statusText(status: SloStatus): string {
  if (status === 'healthy') return '健康'
  if (status === 'degraded') return '需关注'
  if (status === 'critical') return '告警'
  return '暂无样本'
}

const stripItems = computed<MetricStripItem[]>(() => {
  const s = data.value
  if (!s) return []
  return [
    {
      key: 'api',
      label: 'API P50 / P95',
      value: s.api.p95_ms !== null ? `${formatMs(s.api.p50_ms)} / ${formatMs(s.api.p95_ms)}` : '—',
      sub: `${formatNumber(s.api.sample_count)} 样本 · 错误率 ${formatPercent(s.api.error_rate)}`,
      delta: statusText(s.api.status),
      deltaTone:
        s.api.status === 'healthy'
          ? 'positive'
          : s.api.status === 'critical'
            ? 'negative'
            : s.api.status === 'degraded'
              ? 'warning'
              : 'neutral',
    },
    {
      key: 'llm',
      label: 'LLM 助理 P50 / P95',
      value: s.llm.p95_ms !== null ? `${formatMs(s.llm.p50_ms)} / ${formatMs(s.llm.p95_ms)}` : '—',
      sub: `${formatNumber(s.llm.total_runs)} 轮 · 失败 ${formatNumber(s.llm.failed_runs)}`,
      delta: statusText(s.llm.status),
      deltaTone:
        s.llm.status === 'healthy'
          ? 'positive'
          : s.llm.status === 'critical'
            ? 'negative'
            : s.llm.status === 'degraded'
              ? 'warning'
              : 'neutral',
    },
    {
      key: 'extract',
      label: '抽取 P50 / P95',
      value:
        s.llm.extraction_p95_ms !== null
          ? `${formatMs(s.llm.extraction_p50_ms)} / ${formatMs(s.llm.extraction_p95_ms)}`
          : '—',
      sub: `${formatNumber(s.llm.extraction_count)} 次 · 异常 ${formatNumber(s.llm.extraction_failed)}`,
    },
    {
      key: 'queue',
      label: '后台队列深度',
      value: `${formatNumber(s.job_queue.pending)} 待处理`,
      sub: `运行 ${s.job_queue.running} · 失败 ${s.job_queue.failed} · 卡死 ${s.job_queue.stale_running}`,
      delta: statusText(s.job_queue.status),
      deltaTone:
        s.job_queue.status === 'healthy'
          ? 'positive'
          : s.job_queue.status === 'critical'
            ? 'negative'
            : 'warning',
    },
  ]
})

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    data.value = await v118Api.fetchSloHealth(windowHours.value)
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'SLO 数据拉取失败'
  } finally {
    loading.value = false
  }
}

function selectWindow(hours: number): void {
  if (windowHours.value === hours) return
  windowHours.value = hours
  void load()
}

onMounted(() => {
  void load()
})
</script>

<template>
  <section class="space-y-5" data-testid="slo-health-panel">
    <!-- 顶栏：总态 + 时间窗 + 刷新 -->
    <div class="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
      <div class="flex items-center gap-2.5">
        <h2 class="font-serif text-[18px] font-bold text-ink">SLO 与数据库索引健康</h2>
        <KBadge v-if="data" :tone="statusTone(data.overall_status)">
          {{ statusText(data.overall_status) }}
        </KBadge>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <div class="flex items-center gap-1 rounded-[8px] border border-line bg-bg-2 p-0.5">
          <button
            v-for="opt in WINDOW_OPTIONS"
            :key="opt.hours"
            type="button"
            class="rounded-[6px] px-2.5 py-1 text-[12px] font-medium transition-colors"
            :class="
              windowHours === opt.hours
                ? 'bg-surface text-ink shadow-xs'
                : 'text-ink-2 hover:text-ink'
            "
            @click="selectWindow(opt.hours)"
          >
            {{ opt.label }}
          </button>
        </div>
        <KButton variant="line" size="sm" :loading="loading" @click="load">
          <KIcon name="refresh" :size="13" />
          <span>刷新</span>
        </KButton>
      </div>
    </div>

    <div v-if="error" role="alert" class="rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13px] text-seal">
      {{ error }}
    </div>

    <div v-if="loading && !data" class="flex items-center justify-center py-12">
      <KSpinner />
    </div>

    <template v-else-if="data">
      <AdminMetricStrip :items="stripItems" />

      <!-- PostgreSQL 缓存命中与慢查询概览 -->
      <div class="border-t border-line pt-4">
        <div class="mb-2.5 flex flex-wrap items-center justify-between gap-2">
          <h3 class="font-serif text-[15px] font-bold text-ink">PostgreSQL 表与索引健康</h3>
          <div class="num flex flex-wrap items-center gap-3 text-[12.5px] text-ink-2">
            <span>
              缓存命中率：
              <strong class="text-ink">
                {{ data.postgres.cache_hit_ratio !== null ? `${data.postgres.cache_hit_ratio}%` : '—' }}
              </strong>
            </span>
            <span>
              当前慢查询（&gt;2s）：
              <strong :class="data.postgres.slow_queries.active_slow_count > 0 ? 'text-seal' : 'text-ink'">
                {{ data.postgres.slow_queries.active_slow_count }}
              </strong>
            </span>
            <span class="text-ink-3">来源：{{ data.postgres.slow_queries.source }}</span>
          </div>
        </div>

        <div
          v-if="!data.postgres.available"
          class="rounded-[8px] border border-line bg-bg-2 px-3 py-2.5 text-[12.5px] text-ink-2"
        >
          PostgreSQL 系统统计视图当前不可用（已安全降级）：{{ data.postgres.warnings.join(', ') }}
        </div>

        <div v-else class="overflow-x-auto border-y border-line">
          <table class="w-full min-w-[600px] border-collapse text-left text-[12.5px]">
            <thead>
              <tr class="border-b border-line text-ink-3">
                <th class="py-2 pr-3 font-medium">表名</th>
                <th class="px-2 py-2 text-right font-medium">活元组</th>
                <th class="px-2 py-2 text-right font-medium">死元组</th>
                <th class="px-2 py-2 text-right font-medium">顺序扫描</th>
                <th class="px-2 py-2 text-right font-medium">索引扫描</th>
                <th class="px-2 py-2 text-right font-medium">索引占比</th>
                <th class="py-2 pl-2 text-right font-medium">状态</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in data.postgres.tables"
                :key="row.table"
                class="border-b border-line/60 last:border-b-0"
              >
                <td class="py-2 pr-3 font-mono text-[12px] text-ink">{{ row.table }}</td>
                <td class="num px-2 py-2 text-right text-ink-2">{{ formatNumber(row.live_tuples) }}</td>
                <td
                  class="num px-2 py-2 text-right"
                  :class="row.bloat_warning ? 'font-semibold text-seal' : 'text-ink-2'"
                >
                  {{ formatNumber(row.dead_tuples) }} ({{ row.dead_ratio_pct }}%)
                </td>
                <td class="num px-2 py-2 text-right text-ink-2">{{ formatNumber(row.seq_scan) }}</td>
                <td class="num px-2 py-2 text-right text-ink-2">{{ formatNumber(row.idx_scan) }}</td>
                <td class="num px-2 py-2 text-right text-ink-2">
                  {{ row.index_usage_pct !== null ? `${row.index_usage_pct}%` : '—' }}
                </td>
                <td class="py-2 pl-2 text-right">
                  <KBadge v-if="row.seq_scan_heavy" tone="seal">顺序扫描偏高</KBadge>
                  <KBadge v-else-if="row.bloat_warning" tone="ochre">建议 VACUUM</KBadge>
                  <KBadge v-else tone="moss">正常</KBadge>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- 低频未使用索引 -->
        <div v-if="data.postgres.unused_indexes.length" class="mt-4">
          <h4 class="mb-2 text-[13px] font-semibold text-ink-2">
            零扫描非唯一索引（{{ data.postgres.unused_indexes.length }} 个）
          </h4>
          <div class="divide-y divide-line border-y border-line text-[12px]">
            <div
              v-for="idx in data.postgres.unused_indexes"
              :key="idx.index"
              class="flex items-center justify-between gap-3 py-1.5"
            >
              <span class="truncate font-mono text-ink">
                {{ idx.table }} · {{ idx.index }}
              </span>
              <span class="num shrink-0 text-ink-3">{{ formatBytes(idx.size_bytes) }}</span>
            </div>
          </div>
        </div>
      </div>

      <p class="num text-right text-[11.5px] text-ink-3">
        SLO 目标：API P95 ≤ {{ data.slo_targets.api_p95_ms }}ms · LLM P95 ≤ {{ data.slo_targets.llm_p95_ms }}ms · 错误率 ≤ {{ formatPercent(data.slo_targets.error_rate_max) }} · 生成于 {{ data.generated_at }}
      </p>
    </template>
  </section>
</template>
