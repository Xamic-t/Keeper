<script setup lang="ts">
/**
 * ② 评测中台与多维组件 / 版本 Diff + HITL 人工签核 + MD / CSV / JSON 导出。
 */
import { computed, onMounted, ref } from 'vue'

import {
  downloadEvalExport,
  fetchEvalDatasets,
  fetchEvalDiff,
  fetchEvalRunDetail,
  fetchEvalRuns,
  signoffEvalRun,
} from '@/api/adminHub'
import {
  fetchEvalCandidates,
  promoteEvalCandidate,
  type EvalCandidateItem,
} from '@/api/v116'
import type {
  EvalDatasetItem,
  EvalDiffReport,
  EvalExportFormat,
  EvalRunDetail,
  EvalRunItem,
  EvalSuite,
} from '@/api/adminTypes'
import AdminMetricStrip, { type MetricStripItem } from '@/components/admin/AdminMetricStrip.vue'
import EvalDiffTable from '@/components/admin/EvalDiffTable.vue'
import HitlSignoffBar from '@/components/admin/HitlSignoffBar.vue'
import {
  formatCurrencyCny,
  formatDateTime,
  formatDelta,
  formatMs,
  formatPercent,
  hasVetoFailure,
  signoffMeta,
  suiteLabel,
  summarizeConfigSnapshot,
} from '@/lib/adminFormat'
import { KBadge, KSheet, KSpinner, useToast } from '@/ui'

const toast = useToast()

const SUITE_FILTERS: Array<{ key: '' | EvalSuite; label: string }> = [
  { key: '', label: '全部套件' },
  { key: 'rag', label: 'RAG' },
  { key: 'recommend', label: '推荐/感知' },
  { key: 'harness', label: 'Harness' },
  { key: 'extract', label: '抽取' },
  { key: 'perception', label: '感知专项' },
]

const suiteFilter = ref<'' | EvalSuite>('')
const datasets = ref<EvalDatasetItem[]>([])
const runs = ref<EvalRunItem[]>([])
const totalRuns = ref(0)
const loading = ref(true)
const error = ref('')

const baselineId = ref<number | null>(null)
const candidateId = ref<number | null>(null)
const diff = ref<EvalDiffReport | null>(null)
const diffLoading = ref(false)
const diffError = ref('')
const signingOff = ref(false)
const exportingFmt = ref<EvalExportFormat | null>(null)

const detailOpen = ref(false)
const detailLoading = ref(false)
const detail = ref<EvalRunDetail | null>(null)

const flywheelCandidates = ref<EvalCandidateItem[]>([])
const flywheelLoading = ref(false)
const flywheelError = ref('')
const promotingCandidateKey = ref<string | null>(null)
const VALID_EVAL_SUITES = new Set<EvalSuite>(['harness', 'rag', 'extract', 'recommend', 'perception'])

function resolveCandidateSuite(raw: string | undefined): EvalSuite {
  return raw && VALID_EVAL_SUITES.has(raw as EvalSuite) ? (raw as EvalSuite) : 'extract'
}

const candidateRun = computed<EvalRunItem | null>(
  () => diff.value?.candidate ?? runs.value.find((r) => r.id === candidateId.value) ?? null,
)

const diffMetricStrip = computed<MetricStripItem[]>(() => {
  const d = diff.value
  if (!d) return []
  const items: MetricStripItem[] = [
    {
      key: 'reg',
      label: '退化 Regression',
      value: d.quadrant_counts.regression ?? 0,
      deltaTone: (d.quadrant_counts.regression ?? 0) > 0 ? 'negative' : 'positive',
      delta: (d.quadrant_counts.regression ?? 0) === 0 ? '零退化' : '需重点排查',
    },
    {
      key: 'imp',
      label: '提升 Improved',
      value: d.quadrant_counts.improved ?? 0,
      deltaTone: (d.quadrant_counts.improved ?? 0) > 0 ? 'positive' : 'neutral',
      delta: `双过 ${d.quadrant_counts.both_pass ?? 0}`,
    },
  ]
  const pickKeys = ['pass_at_1', 'pass_pow_k', 'mrr', 'recall_at_3', 'taboo_violation_rate']
  for (const k of pickKeys) {
    const m = d.metric_deltas.find((x) => x.metric === k)
    if (!m) continue
    const isRatio = k !== 'avg_latency_ms' && k !== 'p95_latency_ms' && k !== 'estimated_cost_cny'
    items.push({
      key: k,
      label: k,
      value: isRatio ? formatPercent(m.candidate) : String(m.candidate),
      delta: formatDelta(m.delta, { isPercentRatio: isRatio }),
      deltaTone:
        m.is_improved === true ? 'positive' : m.is_improved === false ? 'negative' : 'neutral',
      sub: `基线 ${isRatio ? formatPercent(m.baseline) : m.baseline}`,
    })
    if (items.length >= 6) break
  }
  return items
})

function metricNum(run: EvalRunItem, key: string): number | null {
  const v = run.summary_metrics?.[key]
  return typeof v === 'number' && !Number.isNaN(v) ? v : null
}

function runCost(run: EvalRunItem): number | null {
  const a = run.summary_metrics?.estimated_cost_cny
  if (typeof a === 'number') return a
  const b = run.config_snapshot?.estimated_cost_cny
  return typeof b === 'number' ? b : null
}

async function loadData() {
  loading.value = true
  error.value = ''
  try {
    const [dsList, runPage] = await Promise.all([
      fetchEvalDatasets(suiteFilter.value),
      fetchEvalRuns({ suite: suiteFilter.value, size: 100 }),
    ])
    datasets.value = dsList
    runs.value = runPage.data ?? []
    totalRuns.value = runPage.meta?.total ?? runs.value.length

    // 默认自动挑选同套件最近两条可对比实验，首屏即有直观 Diff
    if (runs.value.length >= 2) {
      const sameSuite = runs.value.filter((r) => r.suite === runs.value[0].suite)
      if (
        !baselineId.value ||
        !candidateId.value ||
        !runs.value.some((r) => r.id === baselineId.value) ||
        !runs.value.some((r) => r.id === candidateId.value)
      ) {
        if (sameSuite.length >= 2) {
          candidateId.value = sameSuite[0].id
          baselineId.value = sameSuite[1].id
          void runCompare()
        } else {
          candidateId.value = runs.value[0].id
          baselineId.value = runs.value[1].id
          diff.value = null
        }
      }
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : '评测台账加载失败'
  } finally {
    loading.value = false
  }
}

async function onSuiteFilter(next: '' | EvalSuite) {
  if (suiteFilter.value === next) return
  suiteFilter.value = next
  baselineId.value = null
  candidateId.value = null
  diff.value = null
  await loadData()
}

async function runCompare() {
  if (!baselineId.value || !candidateId.value) return
  if (baselineId.value === candidateId.value) {
    diffError.value = '请选择两条不同的 Run 进行对比'
    return
  }
  diffLoading.value = true
  diffError.value = ''
  try {
    diff.value = await fetchEvalDiff(baselineId.value, candidateId.value)
  } catch (err) {
    diff.value = null
    diffError.value = err instanceof Error ? err.message : '对比计算失败'
  } finally {
    diffLoading.value = false
  }
}

function setAsBaseline(run: EvalRunItem) {
  baselineId.value = run.id
  if (candidateId.value && candidateId.value !== run.id) void runCompare()
}

function setAsCandidate(run: EvalRunItem) {
  candidateId.value = run.id
  if (baselineId.value && baselineId.value !== run.id) void runCompare()
}

async function openRunDetail(runId: number) {
  detailOpen.value = true
  detailLoading.value = true
  detail.value = null
  try {
    detail.value = await fetchEvalRunDetail(runId)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '获取实验详情失败')
    detailOpen.value = false
  } finally {
    detailLoading.value = false
  }
}

async function onSignoff(payload: { decision: 'approved' | 'rejected'; note: string }) {
  const target = candidateRun.value
  if (!target || signingOff.value) return
  signingOff.value = true
  try {
    const updated = await signoffEvalRun(target.id, {
      decision: payload.decision,
      note: payload.note || null,
    })
    // 本地更新台账与 Diff，不跳动滚动条
    const idx = runs.value.findIndex((r) => r.id === updated.id)
    if (idx !== -1) runs.value[idx] = updated
    if (diff.value && diff.value.candidate.id === updated.id) {
      diff.value = { ...diff.value, candidate: updated }
    }
    toast.success(`已记录签核：Run #${updated.id} → ${signoffMeta(updated.signoff_status).label}`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '签核提交失败')
  } finally {
    signingOff.value = false
  }
}

async function onExport(format: EvalExportFormat) {
  const target = candidateRun.value
  if (!target || exportingFmt.value) return
  exportingFmt.value = format
  try {
    const filename = await downloadEvalExport(
      target.id,
      format,
      baselineId.value && baselineId.value !== target.id ? baselineId.value : null,
    )
    toast.success(`已导出 ${filename}`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '导出失败')
  } finally {
    exportingFmt.value = null
  }
}

async function loadFlywheelCandidates() {
  flywheelLoading.value = true
  flywheelError.value = ''
  try {
    const res = await fetchEvalCandidates({ days: 30, min_count: 2 })
    flywheelCandidates.value = res.pending_eval_candidates ?? []
  } catch (err) {
    flywheelCandidates.value = []
    flywheelError.value = err instanceof Error ? err.message : '纠偏飞轮候选加载失败'
  } finally {
    flywheelLoading.value = false
  }
}

async function handlePromoteFlywheel(item: EvalCandidateItem) {
  if (promotingCandidateKey.value || item.status === 'promoted') return
  promotingCandidateKey.value = item.candidate_key
  try {
    const res = await promoteEvalCandidate({
      candidate_key: item.candidate_key,
      pattern_key: item.pattern_key,
      kind: item.kind,
      from_value: item.from_value,
      to_value: item.to_value,
      occurrence_count: item.occurrence_count,
      prompt_versions: item.prompt_versions,
      suite: resolveCandidateSuite(item.suggested_suite),
      title: item.title,
      tags: item.suggested_tags,
    })
    flywheelCandidates.value = flywheelCandidates.value.map((c) =>
      c.candidate_key === item.candidate_key
        ? { ...c, status: 'promoted', promoted_case_id: res.case_id }
        : c,
    )
    toast.success(`已升格黄金用例 ${res.case_code}`)
    void fetchEvalDatasets(suiteFilter.value)
      .then((list) => {
        datasets.value = list
      })
      .catch(() => undefined)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '升格失败')
  } finally {
    promotingCandidateKey.value = null
  }
}

onMounted(() => {
  void loadData()
  void loadFlywheelCandidates()
})
</script>

<template>
  <section class="panel-stack" data-testid="eval-hub-panel">
    <!-- 套件筛选 + 数据集摘要 -->
    <div class="toolbar">
      <div class="suite-pills" role="tablist" aria-label="评测套件筛选">
        <button
          v-for="s in SUITE_FILTERS"
          :key="s.key || 'all'"
          type="button"
          class="pill-btn"
          :class="{ 'is-active': suiteFilter === s.key }"
          @click="onSuiteFilter(s.key)"
        >
          {{ s.label }}
        </button>
      </div>
      <div class="toolbar-meta num">
        {{ datasets.length }} 个数据集 · 共 {{ totalRuns }} 条 Run
      </div>
    </div>

    <div v-if="error" class="error-bar" role="alert">{{ error }}</div>

    <!-- 数据集紧凑条 -->
    <div v-if="datasets.length" class="dataset-strip">
      <div v-for="ds in datasets" :key="ds.id" class="dataset-chip">
        <span class="ds-suite">{{ ds.suite }}</span>
        <span class="ds-name">{{ ds.name }}</span>
        <span class="ds-ver mono">{{ ds.version }}</span>
        <span class="ds-cnt num">{{ ds.case_count ?? 0 }} 用例</span>
      </div>
    </div>

    <!-- 对比控制栏 -->
    <div class="compare-bar">
      <div class="compare-selects">
        <label class="cmp-label">
          <span>Baseline (A)</span>
          <select v-model.number="baselineId" class="cmp-select">
            <option :value="null">选择基线 Run…</option>
            <option v-for="r in runs" :key="`b-${r.id}`" :value="r.id">
              #{{ r.id }} · [{{ r.suite }}] {{ r.label }}
            </option>
          </select>
        </label>
        <span class="cmp-vs">vs</span>
        <label class="cmp-label">
          <span>Candidate (B)</span>
          <select v-model.number="candidateId" class="cmp-select">
            <option :value="null">选择候选 Run…</option>
            <option v-for="r in runs" :key="`c-${r.id}`" :value="r.id">
              #{{ r.id }} · [{{ r.suite }}] {{ r.label }}
            </option>
          </select>
        </label>
      </div>
      <div class="compare-actions">
        <button
          type="button"
          class="btn-primary"
          :disabled="!baselineId || !candidateId || diffLoading"
          data-testid="eval-compare-btn"
          @click="runCompare"
        >
          {{ diffLoading ? '对比中…' : '运行 Diff' }}
        </button>
        <button
          type="button"
          class="btn-secondary"
          :disabled="!candidateRun || exportingFmt !== null"
          data-testid="eval-export-md"
          @click="onExport('md')"
        >
          {{ exportingFmt === 'md' ? '导出中…' : '导出 MD' }}
        </button>
        <button
          type="button"
          class="btn-secondary"
          :disabled="!candidateRun || exportingFmt !== null"
          data-testid="eval-export-csv"
          @click="onExport('csv')"
        >
          {{ exportingFmt === 'csv' ? '导出中…' : 'CSV (防注入)' }}
        </button>
        <button
          type="button"
          class="btn-secondary"
          :disabled="!candidateRun || exportingFmt !== null"
          data-testid="eval-export-json"
          @click="onExport('json')"
        >
          {{ exportingFmt === 'json' ? '导出中…' : 'JSON' }}
        </button>
      </div>
    </div>

    <div v-if="diffError" class="error-bar" role="alert">{{ diffError }}</div>

    <!-- A/B Diff 主区 -->
    <template v-if="diff">
      <AdminMetricStrip :items="diffMetricStrip" />
      <HitlSignoffBar
        :run="diff.candidate"
        :veto-failed="hasVetoFailure(diff.candidate.summary_metrics)"
        :regression-count="diff.quadrant_counts.regression"
        :submitting="signingOff"
        @signoff="onSignoff"
      />
      <EvalDiffTable :diff="diff" />
    </template>

    <!-- Run 台账表 -->
    <div class="surface-card">
      <div class="card-head">
        <div>
          <h2 class="card-title">评测实验台账</h2>
          <p class="card-sub">含 config_snapshot 组件矩阵（Embedding / Rerank / 标签加权 / Prompt / 模型）</p>
        </div>
        <button type="button" class="btn-secondary" :disabled="loading" @click="loadData">
          刷新
        </button>
      </div>

      <div v-if="loading" class="loading-row">
        <KSpinner size="sm" />
        <span>正在加载实验台账…</span>
      </div>
      <div v-else class="table-scroll">
        <table class="hig-table">
          <thead>
            <tr>
              <th>Run</th>
              <th>套件 / 标签</th>
              <th>组件快照（config_snapshot）</th>
              <th class="text-right">pass@k / pass^k</th>
              <th>门禁</th>
              <th class="text-right">费用</th>
              <th>签核</th>
              <th class="text-right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!runs.length">
              <td colspan="8" class="empty-cell">暂无评测实验记录</td>
            </tr>
            <tr
              v-for="r in runs"
              :key="r.id"
              :class="{
                'is-baseline': r.id === baselineId,
                'is-candidate': r.id === candidateId,
              }"
            >
              <td class="num mono">
                #{{ r.id }}
                <span v-if="r.id === baselineId" class="ab-tag is-a">A</span>
                <span v-if="r.id === candidateId" class="ab-tag is-b">B</span>
              </td>
              <td>
                <div class="run-label">{{ r.label }}</div>
                <div class="run-sub">{{ suiteLabel(r.suite) }} · {{ formatDateTime(r.created_at) }}</div>
              </td>
              <td>
                <div class="cfg-chips">
                  <span v-for="chip in summarizeConfigSnapshot(r.config_snapshot)" :key="chip" class="cfg-chip">
                    {{ chip }}
                  </span>
                  <span v-if="!summarizeConfigSnapshot(r.config_snapshot).length" class="cell-mute">—</span>
                </div>
              </td>
              <td class="num text-right">
                <span>{{ formatPercent(metricNum(r, 'pass_at_k') ?? metricNum(r, 'pass_at_1')) }}</span>
                <span class="cell-sep">/</span>
                <span>{{ formatPercent(metricNum(r, 'pass_pow_k')) }}</span>
              </td>
              <td>
                <KBadge :tone="hasVetoFailure(r.summary_metrics) ? 'seal' : 'moss'">
                  {{ hasVetoFailure(r.summary_metrics) ? 'Veto' : 'PASS' }}
                </KBadge>
              </td>
              <td class="num text-right">{{ formatCurrencyCny(runCost(r)) }}</td>
              <td>
                <KBadge :tone="signoffMeta(r.signoff_status).tone">
                  {{ signoffMeta(r.signoff_status).label }}
                </KBadge>
              </td>
              <td class="text-right">
                <div class="row-actions">
                  <button type="button" class="link-btn" @click="setAsBaseline(r)">设为 A</button>
                  <button type="button" class="link-btn" @click="setAsCandidate(r)">设为 B</button>
                  <button type="button" class="link-btn" @click="openRunDetail(r.id)">详情</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 评测飞轮高频纠偏待升格候选（v1.1.6） -->
    <div class="surface-card" data-testid="eval-hub-flywheel-candidates">
      <div class="card-head">
        <div>
          <h2 class="card-title">线上纠偏飞轮候选</h2>
          <p class="card-sub">近 30 天高频 user_edits 聚类，一键沉淀至 extract 黄金回归集</p>
        </div>
        <button
          type="button"
          class="btn-secondary"
          :disabled="flywheelLoading"
          @click="loadFlywheelCandidates"
        >
          {{ flywheelLoading ? '扫描中…' : '刷新飞轮' }}
        </button>
      </div>
      <div v-if="flywheelError" class="error-bar" role="alert">{{ flywheelError }}</div>
      <div class="table-scroll">
        <table class="hig-table">
          <thead>
            <tr>
              <th>聚类候选</th>
              <th>模式</th>
              <th class="text-right">频次 / 租户</th>
              <th>状态</th>
              <th class="text-right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!flywheelCandidates.length">
              <td colspan="5" class="empty-cell">暂无待升格的高频纠偏聚类</td>
            </tr>
            <tr v-for="cand in flywheelCandidates" :key="cand.candidate_key">
              <td>
                <div class="run-label">{{ cand.title }}</div>
                <div class="run-sub mono">{{ cand.candidate_key }}</div>
              </td>
              <td class="mono cell-mute">{{ cand.pattern_key }}</td>
              <td class="num text-right">
                {{ cand.occurrence_count }} 次 / {{ cand.affected_tenants }} 户
              </td>
              <td>
                <KBadge :tone="cand.status === 'promoted' ? 'moss' : 'seal'">
                  {{ cand.status === 'promoted' ? `已升格 #${cand.promoted_case_id}` : '待升格' }}
                </KBadge>
              </td>
              <td class="text-right">
                <button
                  type="button"
                  class="link-btn"
                  :disabled="cand.status === 'promoted' || promotingCandidateKey === cand.candidate_key"
                  @click="handlePromoteFlywheel(cand)"
                >
                  {{
                    cand.status === 'promoted'
                      ? '已入库'
                      : promotingCandidateKey === cand.candidate_key
                        ? '升格中…'
                        : '升格用例'
                  }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 单次 Run 详情抽屉 -->
    <KSheet
      :open="detailOpen"
      :title="detail ? `Run #${detail.run.id} · ${detail.run.label}` : '实验详情'"
      :description="detail ? `${suiteLabel(detail.run.suite)} · ${detail.dataset?.name ?? ''} ${detail.dataset?.version ?? ''}` : ''"
      @update:open="(v) => { if (!v) detailOpen = false }"
    >
      <div v-if="detailLoading" class="loading-row">
        <KSpinner size="sm" />
        <span>正在读取逐条结果…</span>
      </div>
      <div v-else-if="detail" class="detail-body">
        <div class="cfg-chips">
          <span v-for="chip in summarizeConfigSnapshot(detail.run.config_snapshot)" :key="chip" class="cfg-chip">
            {{ chip }}
          </span>
        </div>
        <div class="detail-meta num">
          共 {{ detail.results.length }} 条试验 · 均耗时 {{ formatMs(metricNum(detail.run, 'avg_latency_ms')) }} ·
          费用 {{ formatCurrencyCny(runCost(detail.run)) }}
        </div>
        <div class="detail-list">
          <div v-for="res in detail.results" :key="res.id" class="detail-item">
            <div class="detail-item-head">
              <span class="mono">{{ res.case_code }} (t{{ res.trial_index }})</span>
              <KBadge :tone="res.passed ? 'moss' : 'seal'">{{ res.passed ? 'PASS' : 'FAIL' }}</KBadge>
            </div>
            <div class="detail-item-sub num">
              耗时 {{ formatMs(res.latency_ms) }}
              <template v-if="res.judge_score !== null"> · 裁判 {{ res.judge_score }}</template>
              <template v-if="res.tokens_used !== null"> · {{ res.tokens_used }} tokens</template>
            </div>
            <div v-if="res.judge_reason" class="detail-reason">{{ res.judge_reason }}</div>
          </div>
        </div>
      </div>
    </KSheet>
  </section>
</template>

<style scoped>
.panel-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.suite-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.pill-btn {
  min-height: 36px;
  padding: 0 12px;
  border-radius: var(--radius-pill, 9999px);
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.pill-btn.is-active {
  background: var(--accent-soft, rgba(0, 122, 255, 0.1));
  border-color: var(--accent, #007aff);
  color: var(--accent, #007aff);
  font-weight: 600;
}

.toolbar-meta {
  font-size: 12.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.dataset-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.dataset-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px;
  border-radius: var(--radius-pill, 9999px);
  background: var(--bg-surface, #ffffff);
  box-shadow: var(--shadow-card, 0 0 0 0.5px rgba(60, 60, 67, 0.12));
  font-size: 12px;
}

.ds-suite {
  font-weight: 600;
  color: var(--accent, #007aff);
}

.ds-name {
  color: var(--text-primary, #1d1d1f);
}

.ds-ver,
.ds-cnt {
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.compare-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-radius: var(--radius-lg, 16px);
  background: var(--bg-surface, #ffffff);
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
}

.compare-selects {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
  flex: 1 1 360px;
}

.cmp-label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 1 1 180px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.cmp-select {
  min-height: 40px;
  padding: 0 10px;
  border-radius: var(--radius-sm, 10px);
  border: 0.5px solid var(--border-strong, rgba(60, 60, 67, 0.22));
  background: var(--bg-grouped, #efeff4);
  color: var(--text-primary, #1d1d1f);
  font-size: 13px;
}

.cmp-vs {
  padding-bottom: 10px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-quaternary, rgba(29, 29, 31, 0.28));
}

.compare-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.btn-primary,
.btn-secondary {
  min-height: 40px;
  padding: 0 14px;
  border-radius: var(--radius-sm, 10px);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.btn-primary {
  border: none;
  background: var(--accent, #007aff);
  color: var(--text-on-accent, #ffffff);
}

.btn-secondary {
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1d1f);
}

.btn-primary:disabled,
.btn-secondary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.error-bar {
  padding: 12px 14px;
  border-radius: var(--radius-md, 12px);
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  color: var(--semantic-urgent, #b3322a);
  font-size: 13px;
}

.surface-card {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 16px);
  padding: 16px 18px;
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
}

.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}

.card-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.card-sub {
  margin: 2px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.loading-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 20px 0;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  font-size: 13.5px;
}

.table-scroll {
  overflow-x: auto;
}

.hig-table {
  width: 100%;
  min-width: 820px;
  border-collapse: collapse;
  font-size: 13px;
}

.hig-table th {
  padding: 9px 10px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  text-align: left;
  white-space: nowrap;
}

.hig-table td {
  padding: 11px 10px;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  color: var(--text-primary, #1d1d1f);
  vertical-align: middle;
}

.hig-table tbody tr:last-child td {
  border-bottom: none;
}

.hig-table tbody tr.is-baseline {
  background: var(--bg-grouped, #efeff4);
}

.hig-table tbody tr.is-candidate {
  background: var(--accent-soft, rgba(0, 122, 255, 0.08));
}

.ab-tag {
  display: inline-block;
  margin-left: 4px;
  padding: 0 5px;
  border-radius: 4px;
  font-size: 10.5px;
  font-weight: 700;
}

.ab-tag.is-a {
  background: var(--semantic-neutral-fill, rgba(120, 120, 128, 0.18));
  color: var(--text-primary, #1d1d1f);
}

.ab-tag.is-b {
  background: var(--accent, #007aff);
  color: var(--text-on-accent, #ffffff);
}

.run-label {
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.run-sub {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.cfg-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  max-width: 300px;
}

.cfg-chip {
  font-size: 11px;
  padding: 2px 6px;
  border-radius: var(--radius-xs, 6px);
  background: var(--semantic-neutral-fill, rgba(120, 120, 128, 0.12));
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  font-family: var(--font-mono, ui-monospace, monospace);
}

.cell-sep {
  margin: 0 3px;
  color: var(--text-quaternary, rgba(29, 29, 31, 0.28));
}

.cell-mute {
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.row-actions {
  display: inline-flex;
  gap: 6px;
}

.link-btn {
  min-height: 30px;
  padding: 0 6px;
  border: none;
  background: transparent;
  color: var(--accent, #007aff);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 12px;
}

.empty-cell {
  text-align: center;
  padding: 24px 12px !important;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.detail-meta {
  font-size: 12.5px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.detail-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.detail-item {
  border-radius: var(--radius-sm, 10px);
  background: var(--bg-grouped, #efeff4);
  padding: 10px 12px;
}

.detail-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.detail-item-sub {
  margin-top: 3px;
  font-size: 11.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.detail-reason {
  margin-top: 4px;
  font-size: 12px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

@media (max-width: 640px) {
  .pill-btn,
  .btn-primary,
  .btn-secondary,
  .cmp-select {
    min-height: 44px;
  }
}
</style>
