<script setup lang="ts">
/**
 * ① 数据中台与成本 / Prompt Cache + 只读 Prompt Git 真源表。
 * 零隐私红线：只展示跨租户脱敏聚合指标与纠偏计数；Prompt 文件严格只读（严禁任何编辑表单或保存按钮）。
 */
import { computed, onMounted, ref } from 'vue'

import {
  fetchDataHubOverview,
  fetchPromptVersions,
  triggerDataHubRollup,
} from '@/api/adminHub'
import type { DataHubOverview, EvalSuite, PromptVersionItem } from '@/api/adminTypes'
import {
  fetchEvalCandidates,
  promoteEvalCandidate,
  type EvalCandidateItem,
  type EvalCandidatesResponse,
} from '@/api/v116'
import AdminMetricStrip, { type MetricStripItem } from '@/components/admin/AdminMetricStrip.vue'
import {
  formatBytes,
  formatCurrencyCny,
  formatMs,
  formatNumber,
  formatPercent,
  shortHash,
} from '@/lib/adminFormat'
import { KBadge, KSpinner, useToast } from '@/ui'

const toast = useToast()

const WINDOW_OPTIONS = [
  { label: '7 天', days: 7 },
  { label: '14 天', days: 14 },
  { label: '30 天', days: 30 },
  { label: '90 天', days: 90 },
]

const windowDays = ref(14)
const overview = ref<DataHubOverview | null>(null)
const prompts = ref<PromptVersionItem[]>([])
const flywheel = ref<EvalCandidatesResponse | null>(null)
const flywheelLoading = ref(true)
const flywheelError = ref('')
const promotingKey = ref<string | null>(null)
const VALID_EVAL_SUITES = new Set<EvalSuite>(['harness', 'rag', 'extract', 'recommend', 'perception'])

function resolveCandidateSuite(raw: string | undefined): EvalSuite {
  return raw && VALID_EVAL_SUITES.has(raw as EvalSuite) ? (raw as EvalSuite) : 'extract'
}
const loading = ref(true)
const promptsLoading = ref(true)
const rollingUp = ref(false)
const error = ref('')

const totalRuns = computed(() =>
  (overview.value?.dau_trend ?? []).reduce((sum, d) => sum + d.runs, 0),
)
const peakDau = computed(() =>
  (overview.value?.dau_trend ?? []).reduce((max, d) => Math.max(max, d.dau), 0),
)
const maxDailyRuns = computed(() =>
  Math.max(1, ...(overview.value?.dau_trend ?? []).map((d) => d.runs)),
)

const metricItems = computed<MetricStripItem[]>(() => {
  const ov = overview.value
  if (!ov) return []
  return [
    {
      key: 'dau',
      label: '峰值日活（DAU）',
      value: formatNumber(peakDau.value),
      sub: `${ov.window_days} 天窗口`,
    },
    {
      key: 'runs',
      label: '总调用轮次',
      value: formatNumber(totalRuns.value),
      sub: `${formatNumber(ov.rollup_rows)} 条汇总行`,
    },
    {
      key: 'cost',
      label: '预估 AI 成本',
      value: formatCurrencyCny(ov.ai_cost.est_cost_cny),
      sub: `${formatNumber(ov.ai_cost.total_tokens)} tokens`,
    },
    {
      key: 'cache',
      label: 'Prompt Cache 命中',
      value: formatPercent(ov.ai_cost.cache_hit_rate),
      sub: `${formatNumber(ov.ai_cost.cache_read_tokens)} 命中`,
      deltaTone: (ov.ai_cost.cache_hit_rate ?? 0) >= 0.4 ? 'positive' : 'neutral',
    },
    {
      key: 'steps',
      label: '均 LLM 步数',
      value: ov.ai_cost.avg_llm_steps !== null ? ov.ai_cost.avg_llm_steps.toFixed(2) : '—',
      sub: `首步 P95 ${formatMs(ov.ai_cost.first_step_ms_p95)}`,
    },
  ]
})

async function loadOverview() {
  loading.value = true
  error.value = ''
  try {
    overview.value = await fetchDataHubOverview(windowDays.value)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '数据中台指标加载失败'
  } finally {
    loading.value = false
  }
}

async function loadPrompts() {
  promptsLoading.value = true
  try {
    prompts.value = await fetchPromptVersions()
  } catch {
    prompts.value = []
  } finally {
    promptsLoading.value = false
  }
}

async function loadFlywheelCandidates() {
  flywheelLoading.value = true
  flywheelError.value = ''
  try {
    flywheel.value = await fetchEvalCandidates({ days: windowDays.value, min_count: 2 })
  } catch (err) {
    flywheel.value = null
    flywheelError.value = err instanceof Error ? err.message : '评测飞轮候选加载失败'
  } finally {
    flywheelLoading.value = false
  }
}

async function handlePromoteCandidate(item: EvalCandidateItem) {
  if (promotingKey.value || item.status === 'promoted') return
  promotingKey.value = item.candidate_key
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
    // 本地更新避免滚动跳动
    if (flywheel.value) {
      flywheel.value = {
        ...flywheel.value,
        pending_eval_candidates: flywheel.value.pending_eval_candidates.map((c) =>
          c.candidate_key === item.candidate_key
            ? { ...c, status: 'promoted', promoted_case_id: res.case_id }
            : c,
        ),
        pending_count: Math.max(0, flywheel.value.pending_count - (res.created ? 1 : 0)),
        promoted_count: flywheel.value.promoted_count + (res.created ? 1 : 0),
      }
    }
    toast.success(`已升格黄金用例 ${res.case_code}`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '升格黄金用例失败')
  } finally {
    promotingKey.value = null
  }
}

async function onChangeWindow(days: number) {
  if (windowDays.value === days) return
  windowDays.value = days
  await Promise.all([loadOverview(), loadFlywheelCandidates()])
}

async function runRollupNow() {
  if (rollingUp.value) return
  rollingUp.value = true
  try {
    const res = await triggerDataHubRollup()
    toast.success(
      `日汇总完成：扫描 ${res.users_scanned} 租户，写入 ${res.rows_written} 行${
        res.failed_users > 0 ? `（${res.failed_users} 失败）` : ''
      }`,
    )
    await loadOverview()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '触发日汇总失败')
  } finally {
    rollingUp.value = false
  }
}

onMounted(() => {
  void loadOverview()
  void loadPrompts()
  void loadFlywheelCandidates()
})
</script>

<template>
  <section class="panel-stack" data-testid="data-hub-panel">
    <!-- 顶部工具栏 -->
    <div class="toolbar">
      <div class="window-pills" role="tablist" aria-label="时间窗口">
        <button
          v-for="opt in WINDOW_OPTIONS"
          :key="opt.days"
          type="button"
          class="pill-btn"
          :class="{ 'is-active': windowDays === opt.days }"
          @click="onChangeWindow(opt.days)"
        >
          {{ opt.label }}
        </button>
      </div>
      <div class="toolbar-actions">
        <button
          type="button"
          class="btn-secondary"
          :disabled="loading"
          @click="loadOverview"
        >
          刷新
        </button>
        <button
          type="button"
          class="btn-primary"
          :disabled="rollingUp"
          data-testid="data-hub-rollup-btn"
          @click="runRollupNow"
        >
          {{ rollingUp ? '汇总中…' : '触发今日汇总' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="error-bar" role="alert">{{ error }}</div>

    <div v-if="loading && !overview" class="loading-row">
      <KSpinner size="sm" />
      <span>正在读取零隐私聚合数据…</span>
    </div>

    <template v-else-if="overview">
      <!-- 指标条 -->
      <AdminMetricStrip :items="metricItems" />

      <!-- 轻量 CSS 柱状趋势（零图表依赖） -->
      <div class="surface-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">每日调用与活跃趋势</h2>
            <p class="card-sub num">{{ overview.start_date }} 至 {{ overview.end_date }}</p>
          </div>
          <span class="card-hint">柱高 = 调用轮次 · 数字 = DAU</span>
        </div>
        <div v-if="!overview.dau_trend.length" class="empty-inline">暂无趋势数据</div>
        <div v-else class="trend-bars" role="img" aria-label="每日调用轮次趋势图">
          <div
            v-for="point in overview.dau_trend"
            :key="point.date"
            class="trend-col"
            :title="`${point.date} · DAU ${point.dau} · ${point.runs} 轮`"
          >
            <div class="bar-track">
              <div
                class="bar-fill"
                :style="{ height: `${point.runs > 0 ? Math.max(6, Math.round((point.runs / maxDailyRuns) * 100)) : 2}%` }"
                :class="{ 'is-empty': point.runs === 0 }"
              />
            </div>
            <div class="bar-dau num">{{ point.dau > 0 ? point.dau : '' }}</div>
            <div class="bar-date num">{{ point.date.slice(5) }}</div>
          </div>
        </div>
      </div>

      <!-- Agent / Harness 编排切片 -->
      <div class="surface-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">Harness / 原生对话切片</h2>
            <p class="card-sub">按通道、Prompt 版本与模型汇总成本、Cache 命中、步数与 SOP 遵循率</p>
          </div>
        </div>
        <div class="table-scroll">
          <table class="hig-table">
            <thead>
              <tr>
                <th>通道</th>
                <th>Prompt</th>
                <th>模型</th>
                <th class="text-right">轮次</th>
                <th class="text-right">成功/降级/失败</th>
                <th class="text-right">Cache 命中</th>
                <th class="text-right">均步数</th>
                <th class="text-right">首步 P95</th>
                <th class="text-right">SOP / 工具成功</th>
                <th class="text-right">预估成本</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="!overview.agent_slices.length">
                <td colspan="10" class="empty-cell">当前窗口暂无对话汇总行，可点击「触发今日汇总」生成</td>
              </tr>
              <tr v-for="(s, idx) in overview.agent_slices" :key="`${s.channel}-${s.prompt_version}-${s.model}-${idx}`">
                <td><KBadge :tone="s.channel === 'harness' ? 'moss' : 'mute'">{{ s.channel }}</KBadge></td>
                <td class="mono">{{ s.prompt_version }}</td>
                <td class="mono cell-mute">{{ s.model }}</td>
                <td class="num text-right">{{ formatNumber(s.run_count) }}</td>
                <td class="num text-right cell-mute">
                  {{ s.ok_count }} / {{ s.degraded_count }} /
                  <span :class="s.failed_count > 0 ? 'text-urgent' : ''">{{ s.failed_count }}</span>
                </td>
                <td class="num text-right">{{ formatPercent(s.cache_hit_rate) }}</td>
                <td class="num text-right">{{ s.avg_llm_steps !== null ? s.avg_llm_steps.toFixed(2) : '—' }}</td>
                <td class="num text-right">{{ formatMs(s.first_step_ms_p95) }}</td>
                <td class="num text-right cell-mute">
                  {{ formatPercent(s.sop_compliance_rate) }} / {{ formatPercent(s.tool_business_ok_rate) }}
                </td>
                <td class="num text-right font-semibold">{{ formatCurrencyCny(s.est_cost_cny) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 抽取准确率与纠偏矩阵 -->
      <div class="split-grid">
        <div class="surface-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">真实抽取准确率（基于 user_edits）</h2>
              <p class="card-sub">无原文隐私，仅统计直接采纳 / 编辑 / 驳回 / 撤销比例</p>
            </div>
          </div>
          <div class="table-scroll">
            <table class="hig-table">
              <thead>
                <tr>
                  <th>Prompt</th>
                  <th>模型</th>
                  <th class="text-right">批次</th>
                  <th class="text-right">采纳</th>
                  <th class="text-right">编辑</th>
                  <th class="text-right">驳回/撤销</th>
                  <th class="text-right">均耗时</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="!overview.extract_slices.length">
                  <td colspan="7" class="empty-cell">暂无抽取反馈汇总</td>
                </tr>
                <tr v-for="(e, idx) in overview.extract_slices" :key="`${e.prompt_version}-${e.model}-${idx}`">
                  <td class="mono">{{ e.prompt_version }}</td>
                  <td class="mono cell-mute">{{ e.model }}</td>
                  <td class="num text-right">{{ formatNumber(e.run_count) }}</td>
                  <td class="num text-right text-success">{{ formatPercent(e.accept_rate) }}</td>
                  <td class="num text-right">{{ formatPercent(e.edit_rate) }}</td>
                  <td class="num text-right cell-mute">
                    {{ formatPercent(e.reject_rate) }} / {{ formatPercent(e.revoke_rate) }}
                  </td>
                  <td class="num text-right">{{ formatMs(e.avg_latency_ms) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div class="surface-card">
          <div class="card-head">
            <div>
              <h2 class="card-title">分类与层级纠偏矩阵</h2>
              <p class="card-sub">高频 AI 误判迁移对，用于定向升级 Prompt 黄金集</p>
            </div>
          </div>
          <div class="matrix-section">
            <div class="matrix-label">分类纠偏（category_diffs）</div>
            <div v-if="!overview.confusion_matrix.category_diffs.length" class="empty-inline">
              暂无分类纠偏记录
            </div>
            <div v-else class="matrix-list">
              <div
                v-for="item in overview.confusion_matrix.category_diffs"
                :key="`cat-${item.transition}`"
                class="matrix-row"
              >
                <span class="mono">{{ item.transition }}</span>
                <span class="num matrix-count">{{ item.count }}</span>
              </div>
            </div>
          </div>
          <div class="matrix-section">
            <div class="matrix-label">层级纠偏（layer_diffs）</div>
            <div v-if="!overview.confusion_matrix.layer_diffs.length" class="empty-inline">
              暂无层级纠偏记录
            </div>
            <div v-else class="matrix-list">
              <div
                v-for="item in overview.confusion_matrix.layer_diffs"
                :key="`lay-${item.transition}`"
                class="matrix-row"
              >
                <span class="mono">{{ item.transition }}</span>
                <span class="num matrix-count">{{ item.count }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- 评测飞轮自动化：高频 user_edits 纠偏候选池（v1.1.6） -->
    <div class="surface-card" data-testid="data-hub-flywheel-candidates">
      <div class="card-head">
        <div>
          <h2 class="card-title">评测飞轮待升格候选</h2>
          <p class="card-sub">
            自动聚类窗口内高频 user_edits 纠偏模式（零原文隐私），一键升格为黄金回归用例
          </p>
        </div>
        <div class="toolbar-actions">
          <KBadge v-if="flywheel" tone="moss">
            待升格 {{ flywheel.pending_count }} · 已升格 {{ flywheel.promoted_count }}
          </KBadge>
          <button
            type="button"
            class="btn-secondary"
            :disabled="flywheelLoading"
            @click="loadFlywheelCandidates"
          >
            刷新候选
          </button>
        </div>
      </div>
      <div v-if="flywheelLoading" class="loading-row">
        <KSpinner size="sm" />
        <span>正在聚类高频 user_edits 纠偏模式…</span>
      </div>
      <div v-else-if="flywheelError" class="error-bar" role="alert">{{ flywheelError }}</div>
      <div v-else class="table-scroll">
        <table class="hig-table">
          <thead>
            <tr>
              <th>候选模式</th>
              <th>模式键</th>
              <th class="text-right">频次 / 租户数</th>
              <th>涉及 Prompt</th>
              <th>状态</th>
              <th class="text-right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!flywheel?.pending_eval_candidates.length">
              <td colspan="6" class="empty-cell">当前窗口暂无达到聚类阈值的高频纠偏候选</td>
            </tr>
            <tr
              v-for="item in flywheel?.pending_eval_candidates ?? []"
              :key="item.candidate_key"
            >
              <td>
                <div class="font-medium">{{ item.title }}</div>
                <div class="mono cell-mute">{{ item.candidate_key }}</div>
              </td>
              <td class="mono cell-mute">{{ item.pattern_key }}</td>
              <td class="num text-right">
                {{ item.occurrence_count }} 次 / {{ item.affected_tenants }} 户
              </td>
              <td class="mono cell-mute">
                {{ item.prompt_versions.length ? item.prompt_versions.join(', ') : '—' }}
              </td>
              <td>
                <KBadge :tone="item.status === 'promoted' ? 'moss' : 'seal'">
                  {{ item.status === 'promoted' ? `已升格 #${item.promoted_case_id}` : '待升格' }}
                </KBadge>
              </td>
              <td class="text-right">
                <button
                  type="button"
                  class="btn-secondary"
                  :disabled="item.status === 'promoted' || promotingKey === item.candidate_key"
                  :data-testid="`promote-candidate-${item.candidate_key}`"
                  @click="handlePromoteCandidate(item)"
                >
                  {{
                    item.status === 'promoted'
                      ? '已入库'
                      : promotingKey === item.candidate_key
                        ? '升格中…'
                        : '升格为黄金用例'
                  }}
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 只读 Prompt Git 真源表（严禁任何在线编辑表单或保存按钮） -->
    <div class="surface-card" data-testid="prompt-readonly-table">
      <div class="card-head">
        <div>
          <h2 class="card-title">Prompt Git 真源盘点</h2>
          <p class="card-sub">严格只读 · 变更必须通过 Git 提交新 vN 文件并走评测门禁</p>
        </div>
        <KBadge tone="mute">只读真源</KBadge>
      </div>
      <div v-if="promptsLoading" class="loading-row">
        <KSpinner size="sm" />
        <span>扫描 backend/prompts/*.md…</span>
      </div>
      <div v-else class="table-scroll">
        <table class="hig-table">
          <thead>
            <tr>
              <th>版本</th>
              <th>文件名</th>
              <th>分组</th>
              <th>Git Commit</th>
              <th>SHA-256 Hash</th>
              <th class="text-right">大小</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!prompts.length">
              <td colspan="6" class="empty-cell">未扫描到 Prompt 文件</td>
            </tr>
            <tr v-for="p in prompts" :key="p.filename">
              <td><KBadge tone="mute">{{ p.prompt_version }}</KBadge></td>
              <td class="mono">{{ p.filename }}</td>
              <td class="cell-mute">{{ p.group }}</td>
              <td class="mono cell-mute">{{ shortHash(p.git_commit, 8) }}</td>
              <td class="mono cell-mute" :title="p.sha256_hash">{{ shortHash(p.sha256_hash, 12) }}</td>
              <td class="num text-right cell-mute">{{ formatBytes(p.size_bytes) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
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

.window-pills {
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

.toolbar-actions {
  display: flex;
  gap: 8px;
}

.btn-primary,
.btn-secondary {
  min-height: 38px;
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

.loading-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 20px 0;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  font-size: 13.5px;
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

.card-hint {
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.trend-bars {
  display: flex;
  align-items: flex-end;
  gap: 4px;
  height: 120px;
  overflow-x: auto;
  padding-top: 8px;
}

.trend-col {
  flex: 1 0 20px;
  display: flex;
  flex-direction: column;
  align-items: center;
  height: 100%;
  min-width: 18px;
}

.bar-track {
  flex: 1;
  width: 100%;
  max-width: 24px;
  display: flex;
  align-items: flex-end;
  justify-content: center;
}

.bar-fill {
  width: 100%;
  border-radius: 4px 4px 2px 2px;
  background: var(--accent, #007aff);
  opacity: 0.85;
  transition: height 200ms ease;
}

.bar-fill.is-empty {
  background: var(--border-hairline, rgba(60, 60, 67, 0.12));
  opacity: 1;
}

.bar-dau {
  height: 14px;
  font-size: 10px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  margin-top: 2px;
}

.bar-date {
  font-size: 10px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.split-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 16px;
}

@media (min-width: 1024px) {
  .split-grid {
    grid-template-columns: 1.45fr 1fr;
  }
}

.table-scroll {
  overflow-x: auto;
}

.hig-table {
  width: 100%;
  min-width: 600px;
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
  padding: 10px;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  color: var(--text-primary, #1d1d1f);
  white-space: nowrap;
}

.hig-table tbody tr:last-child td {
  border-bottom: none;
}

.cell-mute {
  color: var(--text-secondary, rgba(29, 29, 31, 0.68)) !important;
}

.text-urgent {
  color: var(--semantic-urgent, #b3322a);
  font-weight: 600;
}

.text-success {
  color: var(--semantic-success, #248a3d);
  font-weight: 600;
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 12px;
}

.empty-cell {
  text-align: center;
  padding: 22px 12px !important;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.empty-inline {
  padding: 10px 0;
  font-size: 12.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.matrix-section + .matrix-section {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
}

.matrix-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  margin-bottom: 6px;
}

.matrix-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.matrix-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  border-radius: var(--radius-xs, 6px);
  background: var(--bg-grouped, #efeff4);
  font-size: 12.5px;
}

.matrix-count {
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

@media (max-width: 640px) {
  .pill-btn,
  .btn-primary,
  .btn-secondary {
    min-height: 44px;
  }
}
</style>
