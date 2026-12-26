<script setup lang="ts">
/**
 * Owner 实时计量与租户配额治理面板（v1.2.0）。
 *
 * 纯运维资源监控与软预警/硬熔断阈值热配置（严禁出现商业定价、订阅套餐或销售引导）。
 * 列表编辑后原地更新，不整表重载跳动。
 */
import { computed, onMounted, ref } from 'vue'

import {
  type AdminMeteringOverview,
  type AdminMeteringTenantRow,
  type TenantQuotaPatchIn,
  v120Api,
} from '@/api/v120'
import AdminMetricStrip, { type MetricStripItem } from '@/components/admin/AdminMetricStrip.vue'
import {
  formatBytes,
  formatCurrencyCny,
  formatNumber,
  formatPercent,
} from '@/lib/adminFormat'
import { KBadge, KSpinner, useToast } from '@/ui'

const toast = useToast()

const WINDOW_OPTIONS = [
  { label: '7 天', days: 7 },
  { label: '14 天', days: 14 },
  { label: '30 天', days: 30 },
  { label: '90 天', days: 90 },
]

const windowDays = ref(30)
const overview = ref<AdminMeteringOverview | null>(null)
const loading = ref(true)
const error = ref('')

// 当前正在编辑配额阈值的租户 ID 及表单草稿
const editingUserId = ref<number | null>(null)
const savingUserId = ref<number | null>(null)
const draft = ref({
  daily_token_limit: 200_000,
  monthly_token_limit: 3_000_000,
  daily_vision_limit: 100,
  monthly_asr_seconds_limit: 7_200,
  kb_max_mb: 50,
  soft_warn_pct: 80,
  hard_stop_enabled: true,
})

const metricItems = computed<MetricStripItem[]>(() => {
  const ov = overview.value
  if (!ov) return []
  return [
    {
      key: 'tenants',
      label: '活跃租户',
      value: `${formatNumber(ov.active_tenants)} / ${formatNumber(ov.total_tenants)}`,
      sub:
        ov.exceeded_tenants > 0
          ? `${ov.exceeded_tenants} 户触发熔断`
          : ov.warning_tenants > 0
            ? `${ov.warning_tenants} 户接近软预警`
            : '全部处于健康区间',
      deltaTone:
        ov.exceeded_tenants > 0 ? 'negative' : ov.warning_tenants > 0 ? 'warning' : 'positive',
    },
    {
      key: 'tokens',
      label: `${ov.window_days}d 总 Token 消耗`,
      value: formatNumber(ov.total_tokens),
      sub: `识图 ${formatNumber(ov.total_vision_calls)} 次 · 语音 ${Math.ceil(ov.total_asr_seconds / 60)} 分钟`,
    },
    {
      key: 'cache',
      label: 'Prompt Cache 命中率',
      value: formatPercent(ov.cache_hit_rate),
      sub: `${formatNumber(ov.total_cache_read_tokens)} cache tokens`,
      deltaTone: ov.cache_hit_rate >= 0.75 ? 'positive' : 'neutral',
    },
    {
      key: 'unit_cost',
      label: '均千 Token 单位成本',
      value: formatCurrencyCny(ov.avg_unit_cost_per_1k_tokens, 4),
      sub: `窗口总算力成本 ${formatCurrencyCny(ov.total_cost_yuan)}`,
    },
    {
      key: 'kb',
      label: '私有知识库总占用',
      value: formatBytes(ov.total_kb_bytes),
      sub: `户均成本 ${formatCurrencyCny(ov.avg_cost_per_active_tenant)}`,
    },
  ]
})

function statusMeta(status: AdminMeteringTenantRow['status']): {
  label: string
  tone: 'moss' | 'ochre' | 'seal'
} {
  if (status === 'exceeded') return { label: '已熔断', tone: 'seal' }
  if (status === 'warning') return { label: '软预警', tone: 'ochre' }
  return { label: '正常', tone: 'moss' }
}

function tokenRatio(used: number, limit: number): number {
  if (limit <= 0) return used > 0 ? 1 : 0
  return Math.min(1, used / limit)
}

async function loadOverview() {
  loading.value = true
  error.value = ''
  try {
    overview.value = await v120Api.getAdminMeteringOverview(windowDays.value)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '实时计量总览加载失败'
  } finally {
    loading.value = false
  }
}

async function onChangeWindow(days: number) {
  if (windowDays.value === days) return
  windowDays.value = days
  await loadOverview()
}

function openEditor(row: AdminMeteringTenantRow) {
  if (editingUserId.value === row.user_id) {
    editingUserId.value = null
    return
  }
  editingUserId.value = row.user_id
  draft.value = {
    daily_token_limit: row.daily_token_limit,
    monthly_token_limit: row.monthly_token_limit,
    daily_vision_limit: row.daily_vision_limit,
    monthly_asr_seconds_limit: row.monthly_asr_seconds_limit,
    kb_max_mb: Math.max(1, Math.round(row.kb_max_bytes / (1024 * 1024))),
    soft_warn_pct: Math.round(row.soft_warn_ratio * 100),
    hard_stop_enabled: row.hard_stop_enabled,
  }
}

function cancelEditor() {
  editingUserId.value = null
}

async function saveQuota(row: AdminMeteringTenantRow) {
  if (savingUserId.value !== null) return
  savingUserId.value = row.user_id
  const payload: TenantQuotaPatchIn = {
    daily_token_limit: Math.max(0, Math.round(draft.value.daily_token_limit)),
    monthly_token_limit: Math.max(0, Math.round(draft.value.monthly_token_limit)),
    daily_vision_limit: Math.max(0, Math.round(draft.value.daily_vision_limit)),
    monthly_asr_seconds_limit: Math.max(0, Math.round(draft.value.monthly_asr_seconds_limit)),
    kb_max_bytes: Math.max(0, Math.round(draft.value.kb_max_mb * 1024 * 1024)),
    soft_warn_ratio: Math.min(1, Math.max(0.05, Number((draft.value.soft_warn_pct / 100).toFixed(2)))),
    hard_stop_enabled: draft.value.hard_stop_enabled,
  }

  try {
    const updated = await v120Api.updateAdminTenantQuota(row.user_id, payload)
    // 原地更新行数据，避免整表刷新导致滚动跳动
    if (overview.value) {
      const target = overview.value.tenants.find((t) => t.user_id === row.user_id)
      if (target) {
        target.daily_token_limit = updated.daily_token_limit
        target.monthly_token_limit = updated.monthly_token_limit
        target.daily_vision_limit = updated.daily_vision_limit
        target.monthly_asr_seconds_limit = updated.monthly_asr_seconds_limit
        target.kb_max_bytes = updated.kb_max_bytes
        target.soft_warn_ratio = updated.soft_warn_ratio
        target.hard_stop_enabled = updated.hard_stop_enabled

        const ratios = [
          target.daily_token_limit > 0 ? target.daily_tokens / target.daily_token_limit : 0,
          target.monthly_token_limit > 0 ? target.monthly_tokens / target.monthly_token_limit : 0,
          target.daily_vision_limit > 0 ? target.daily_vision / target.daily_vision_limit : 0,
          target.monthly_asr_seconds_limit > 0
            ? target.monthly_asr_seconds / target.monthly_asr_seconds_limit
            : 0,
          target.kb_max_bytes > 0 ? target.kb_bytes / target.kb_max_bytes : 0,
        ]
        target.max_ratio = Number(Math.max(...ratios, 0).toFixed(4))
        if (target.max_ratio >= 1 && target.hard_stop_enabled) {
          target.status = 'exceeded'
        } else if (target.max_ratio >= target.soft_warn_ratio) {
          target.status = 'warning'
        } else {
          target.status = 'normal'
        }
      }
    }
    editingUserId.value = null
    toast.success(`已更新租户 #${row.user_id} 运行配额阈值`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存配额阈值失败')
  } finally {
    savingUserId.value = null
  }
}

onMounted(() => {
  void loadOverview()
})
</script>

<template>
  <section class="panel-stack" data-testid="metering-quota-panel">
    <!-- 顶部时间窗与刷新控制 -->
    <div class="toolbar">
      <div class="window-pills" role="tablist" aria-label="计量滑动窗">
        <button
          v-for="opt in WINDOW_OPTIONS"
          :key="opt.days"
          type="button"
          class="pill-btn"
          :class="{ active: windowDays === opt.days }"
          :data-testid="`metering-window-${opt.days}`"
          @click="onChangeWindow(opt.days)"
        >
          {{ opt.label }}
        </button>
      </div>
      <div class="toolbar-actions">
        <button
          type="button"
          class="btn-secondary"
          data-testid="metering-refresh-btn"
          :disabled="loading"
          @click="loadOverview"
        >
          刷新实时计量
        </button>
      </div>
    </div>

    <div v-if="loading && !overview" class="state-box">
      <KSpinner />
      <span>正在汇总各租户实时计量与配额状态…</span>
    </div>

    <div v-else-if="error" class="error-box" data-testid="metering-error">
      <span>{{ error }}</span>
      <button type="button" class="btn-secondary" @click="loadOverview">重试</button>
    </div>

    <template v-else-if="overview">
      <AdminMetricStrip :items="metricItems" />

      <!-- 模型分层分布与 Prompt Cache 效率 -->
      <div class="hig-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">模型分层算力与缓存命中分布</h2>
            <p class="card-sub">
              按模型档位统计近 {{ overview.window_days }} 天 Token 消耗、Prompt Cache 命中率与单位算力成本
            </p>
          </div>
        </div>

        <div v-if="overview.model_distribution.length === 0" class="empty-inline">
          当前窗口内暂无 Token 计量流水
        </div>
        <div v-else class="model-list" data-testid="metering-model-dist">
          <div
            v-for="item in overview.model_distribution"
            :key="item.model_name"
            class="model-row"
          >
            <div class="model-meta">
              <span class="mono model-name">{{ item.model_name }}</span>
              <span class="model-stats num">
                {{ formatNumber(item.tokens) }} tokens · Cache {{ formatPercent(item.cache_hit_rate) }} ·
                {{ formatCurrencyCny(item.cost_yuan, 4) }}
              </span>
            </div>
            <div class="bar-track" aria-hidden="true">
              <div
                class="bar-fill"
                :style="{ width: `${Math.max(2, Math.round((item.share ?? 0) * 100))}%` }"
              />
            </div>
          </div>
        </div>
      </div>

      <!-- 租户实时用量分布与热配置阈值表 -->
      <div class="hig-card">
        <div class="card-head">
          <div>
            <h2 class="card-title">租户实时用量分布与配额熔断控制</h2>
            <p class="card-sub">
              仅用于系统容量保护与算力成本观测；支持单户热调整软预警比例与 100% 硬熔断开关
            </p>
          </div>
        </div>

        <div class="table-scroll">
          <table class="hig-table" data-testid="metering-tenant-table">
            <thead>
              <tr>
                <th>租户</th>
                <th>24h / 30d Token</th>
                <th>识图 / 语音 / 知识库</th>
                <th>Cache 命中</th>
                <th>单位成本</th>
                <th>状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-if="overview.tenants.length === 0">
                <td colspan="7" class="empty-cell">暂无租户计量记录</td>
              </tr>
              <template v-for="row in overview.tenants" :key="row.user_id">
                <tr :data-testid="`metering-tenant-row-${row.user_id}`">
                  <td>
                    <div class="tenant-cell">
                      <span class="tenant-name">{{ row.username }}</span>
                      <span class="mono cell-mute">#{{ row.user_id }}</span>
                    </div>
                  </td>
                  <td>
                    <div class="usage-cell num">
                      <div>
                        <span>24h {{ formatNumber(row.daily_tokens) }}</span>
                        <span class="cell-mute"> / {{ formatNumber(row.daily_token_limit) }}</span>
                      </div>
                      <div class="mini-bar">
                        <div
                          class="mini-bar-fill"
                          :class="{
                            urgent: tokenRatio(row.daily_tokens, row.daily_token_limit) >= 1,
                            warn:
                              tokenRatio(row.daily_tokens, row.daily_token_limit) >=
                                row.soft_warn_ratio &&
                              tokenRatio(row.daily_tokens, row.daily_token_limit) < 1,
                          }"
                          :style="{
                            width: `${Math.round(tokenRatio(row.daily_tokens, row.daily_token_limit) * 100)}%`,
                          }"
                        />
                      </div>
                      <div class="cell-mute sub-line">
                        30d {{ formatNumber(row.monthly_tokens) }} /
                        {{ formatNumber(row.monthly_token_limit) }}
                      </div>
                    </div>
                  </td>
                  <td class="num">
                    <div>识图 {{ row.daily_vision }} / {{ row.daily_vision_limit }}</div>
                    <div class="cell-mute sub-line">
                      语音 {{ Math.ceil(row.monthly_asr_seconds / 60) }} /
                      {{ Math.ceil(row.monthly_asr_seconds_limit / 60) }}m · 知识库
                      {{ formatBytes(row.kb_bytes) }} / {{ formatBytes(row.kb_max_bytes) }}
                    </div>
                  </td>
                  <td class="num">
                    <span :class="{ 'text-success': row.cache_hit_rate >= 0.75 }">
                      {{ formatPercent(row.cache_hit_rate) }}
                    </span>
                  </td>
                  <td class="num">
                    <div>{{ formatCurrencyCny(row.unit_cost_per_1k_tokens, 4) }}/1K</div>
                    <div class="cell-mute sub-line">{{ formatCurrencyCny(row.cost_yuan, 4) }}</div>
                  </td>
                  <td>
                    <KBadge :tone="statusMeta(row.status).tone">
                      {{ statusMeta(row.status).label }}
                    </KBadge>
                    <div class="cell-mute sub-line num">
                      预警 {{ Math.round(row.soft_warn_ratio * 100) }}% ·
                      {{ row.hard_stop_enabled ? '硬熔断开' : '仅观察' }}
                    </div>
                  </td>
                  <td>
                    <button
                      type="button"
                      class="btn-link"
                      :data-testid="`edit-quota-btn-${row.user_id}`"
                      @click="openEditor(row)"
                    >
                      {{ editingUserId === row.user_id ? '收起' : '调整阈值' }}
                    </button>
                  </td>
                </tr>

                <!-- 行内热配置编辑器 -->
                <tr
                  v-if="editingUserId === row.user_id"
                  class="editor-row"
                  :data-testid="`quota-editor-${row.user_id}`"
                >
                  <td colspan="7">
                    <form class="quota-form" @submit.prevent="saveQuota(row)">
                      <div class="form-grid">
                        <label class="field">
                          <span>24h Token 上限</span>
                          <input
                            v-model.number="draft.daily_token_limit"
                            type="number"
                            min="0"
                            step="10000"
                            data-testid="input-daily-token-limit"
                          />
                        </label>
                        <label class="field">
                          <span>30d Token 上限</span>
                          <input
                            v-model.number="draft.monthly_token_limit"
                            type="number"
                            min="0"
                            step="100000"
                            data-testid="input-monthly-token-limit"
                          />
                        </label>
                        <label class="field">
                          <span>24h 识图上限（次）</span>
                          <input
                            v-model.number="draft.daily_vision_limit"
                            type="number"
                            min="0"
                            data-testid="input-daily-vision-limit"
                          />
                        </label>
                        <label class="field">
                          <span>30d 语音上限（秒）</span>
                          <input
                            v-model.number="draft.monthly_asr_seconds_limit"
                            type="number"
                            min="0"
                            step="60"
                            data-testid="input-monthly-asr-limit"
                          />
                        </label>
                        <label class="field">
                          <span>知识库容量上限（MB）</span>
                          <input
                            v-model.number="draft.kb_max_mb"
                            type="number"
                            min="1"
                            data-testid="input-kb-max-mb"
                          />
                        </label>
                        <label class="field">
                          <span>软预警阈值（%）</span>
                          <input
                            v-model.number="draft.soft_warn_pct"
                            type="number"
                            min="5"
                            max="100"
                            data-testid="input-soft-warn-pct"
                          />
                        </label>
                      </div>

                      <div class="form-foot">
                        <label class="toggle-label">
                          <input
                            v-model="draft.hard_stop_enabled"
                            type="checkbox"
                            data-testid="input-hard-stop-enabled"
                          />
                          <span>启用 100% 硬熔断（关闭后超额仅触发软预警）</span>
                        </label>
                        <div class="form-actions">
                          <button type="button" class="btn-secondary" @click="cancelEditor">
                            取消
                          </button>
                          <button
                            type="submit"
                            class="btn-primary"
                            data-testid="save-quota-btn"
                            :disabled="savingUserId === row.user_id"
                          >
                            {{ savingUserId === row.user_id ? '保存中…' : '保存阈值' }}
                          </button>
                        </div>
                      </div>
                    </form>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </div>
    </template>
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
  display: inline-flex;
  padding: 3px;
  border-radius: 10px;
  background: var(--bg-grouped, #eeebe4);
  gap: 2px;
}

.pill-btn {
  padding: 6px 12px;
  border: none;
  border-radius: 8px;
  background: transparent;
  font-size: 13px;
  font-weight: 500;
  color: var(--text-secondary, #5b544c);
}

.pill-btn.active {
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1915);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.06);
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.btn-primary {
  padding: 7px 14px;
  border: none;
  border-radius: 8px;
  background: var(--text-primary, #1d1915);
  color: var(--bg-canvas, #f6f4ef);
  font-size: 13px;
  font-weight: 600;
}

.btn-secondary {
  padding: 7px 12px;
  border: 0.5px solid var(--border-strong, rgba(60, 60, 67, 0.22));
  border-radius: 8px;
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1915);
  font-size: 13px;
  font-weight: 500;
}

.btn-link {
  padding: 4px 8px;
  border: none;
  background: transparent;
  color: var(--text-primary, #1d1915);
  font-size: 13px;
  font-weight: 500;
  text-decoration: underline;
  text-underline-offset: 3px;
}

.state-box,
.error-box {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 32px 16px;
  border-radius: var(--radius-lg, 14px);
  background: var(--bg-surface, #ffffff);
  color: var(--text-secondary, #5b544c);
  font-size: 13.5px;
}

.error-box {
  color: var(--semantic-urgent, #b3322a);
}

.hig-card {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 14px);
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
  padding: 16px 18px;
}

.card-head {
  margin-bottom: 12px;
}

.card-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary, #1d1915);
}

.card-sub {
  margin: 3px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary, #958c81);
}

.model-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.model-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.model-meta {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
}

.model-name {
  font-weight: 600;
  color: var(--text-primary, #1d1915);
}

.model-stats {
  color: var(--text-secondary, #5b544c);
}

.bar-track,
.mini-bar {
  height: 6px;
  border-radius: 3px;
  background: var(--bg-grouped, #eeebe4);
  overflow: hidden;
}

.mini-bar {
  height: 4px;
  margin: 4px 0;
  max-width: 180px;
}

.bar-fill,
.mini-bar-fill {
  height: 100%;
  background: var(--text-primary, #1d1915);
  border-radius: 3px;
  transition: width 0.2s ease;
}

.mini-bar-fill.warn {
  background: var(--semantic-warning, #b25e09);
}

.mini-bar-fill.urgent {
  background: var(--semantic-urgent, #b3322a);
}

.table-scroll {
  overflow-x: auto;
}

.hig-table {
  width: 100%;
  min-width: 720px;
  border-collapse: collapse;
  font-size: 13px;
}

.hig-table th {
  padding: 9px 10px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-tertiary, #958c81);
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.14));
  text-align: left;
  white-space: nowrap;
}

.hig-table td {
  padding: 11px 10px;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  color: var(--text-primary, #1d1915);
  vertical-align: top;
}

.tenant-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.tenant-name {
  font-weight: 600;
}

.sub-line {
  font-size: 11.5px;
  margin-top: 2px;
}

.cell-mute {
  color: var(--text-tertiary, #958c81);
}

.text-success {
  color: var(--semantic-success, #248a3d);
  font-weight: 600;
}

.num {
  font-variant-numeric: tabular-nums;
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 12px;
}

.empty-cell,
.empty-inline {
  text-align: center;
  padding: 20px 10px;
  color: var(--text-tertiary, #958c81);
  font-size: 13px;
}

.editor-row td {
  background: var(--bg-grouped, #f6f4ef);
  padding: 14px;
}

.quota-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 10px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--text-secondary, #5b544c);
}

.field input {
  padding: 6px 8px;
  border: 0.5px solid var(--border-strong, rgba(60, 60, 67, 0.22));
  border-radius: 6px;
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1915);
  font-variant-numeric: tabular-nums;
}

.form-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.toggle-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--text-primary, #1d1915);
  cursor: pointer;
}

.form-actions {
  display: flex;
  gap: 8px;
}
</style>
