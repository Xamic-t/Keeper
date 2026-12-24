<script setup lang="ts">
/**
 * ③ 👎 Bad Case 脱敏池与一键升格回归集。
 * 后端状态枚举：`new` / `promoted` / `ignored`；操作后本地原地更新不跳动。
 */
import { computed, onMounted, ref } from 'vue'

import {
  dismissBadCase,
  fetchBadCases,
  fetchEvalDatasets,
  promoteBadCase,
} from '@/api/adminHub'
import type {
  BadCaseReportItem,
  BadCaseStatus,
  EvalDatasetItem,
  EvalSuite,
} from '@/api/adminTypes'
import AdminMetricStrip, { type MetricStripItem } from '@/components/admin/AdminMetricStrip.vue'
import BadCaseReviewCard from '@/components/admin/BadCaseReviewCard.vue'
import { KSpinner, useToast } from '@/ui'

const toast = useToast()

const STATUS_OPTIONS: Array<{ key: '' | BadCaseStatus; label: string }> = [
  { key: '', label: '全部' },
  { key: 'new', label: '待审阅' },
  { key: 'promoted', label: '已升格' },
  { key: 'ignored', label: '已忽略' },
]

const statusFilter = ref<'' | BadCaseStatus>('')
const typeFilter = ref('')
const page = ref(1)
const pageSize = 20
const total = ref(0)

const items = ref<BadCaseReportItem[]>([])
const datasets = ref<EvalDatasetItem[]>([])
const loading = ref(true)
const error = ref('')
const busyId = ref<number | null>(null)

const availableTypes = computed(() => {
  const set = new Set<string>()
  for (const r of items.value) {
    if (r.feedback_type) set.add(r.feedback_type)
  }
  return Array.from(set).sort()
})

const visibleItems = computed(() => {
  if (!typeFilter.value) return items.value
  return items.value.filter((i) => i.feedback_type === typeFilter.value)
})

const metricItems = computed<MetricStripItem[]>(() => {
  const newCnt = items.value.filter((x) => x.status === 'new').length
  const promotedCnt = items.value.filter((x) => x.status === 'promoted').length
  const ignoredCnt = items.value.filter((x) => x.status === 'ignored').length
  return [
    { key: 'total', label: '筛选总数', value: total.value, sub: `当前第 ${page.value} 页` },
    {
      key: 'new',
      label: '待审阅（本页）',
      value: newCnt,
      deltaTone: newCnt > 0 ? 'warning' : 'neutral',
    },
    { key: 'promoted', label: '已升格（本页）', value: promotedCnt, deltaTone: 'positive' },
    { key: 'ignored', label: '已忽略（本页）', value: ignoredCnt, deltaTone: 'neutral' },
  ]
})

async function loadList() {
  loading.value = true
  error.value = ''
  try {
    const res = await fetchBadCases({
      status: statusFilter.value,
      page: page.value,
      size: pageSize,
    })
    items.value = res.data ?? []
    total.value = res.meta?.total ?? items.value.length
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Bad Case 候选池加载失败'
  } finally {
    loading.value = false
  }
}

async function loadDatasets() {
  try {
    datasets.value = await fetchEvalDatasets()
  } catch {
    datasets.value = []
  }
}

async function onStatusChange(next: '' | BadCaseStatus) {
  if (statusFilter.value === next) return
  statusFilter.value = next
  page.value = 1
  typeFilter.value = ''
  await loadList()
}

async function onPromote(payload: {
  reportId: number
  suite: EvalSuite
  dataset_id: number | null
  title: string
}) {
  busyId.value = payload.reportId
  try {
    const res = await promoteBadCase(payload.reportId, {
      suite: payload.suite,
      dataset_id: payload.dataset_id,
      title: payload.title || null,
    })
    // 原地更新，避免列表跳动
    const idx = items.value.findIndex((x) => x.id === payload.reportId)
    if (idx !== -1) items.value[idx] = res.report
    toast.success(`已升格为回归用例 ${res.case_code}`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '升格失败')
  } finally {
    busyId.value = null
  }
}

async function onDismiss(reportId: number) {
  busyId.value = reportId
  try {
    const updated = await dismissBadCase(reportId)
    const idx = items.value.findIndex((x) => x.id === reportId)
    if (idx !== -1) items.value[idx] = updated
    toast.success('已忽略该条 Bad Case')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '忽略失败')
  } finally {
    busyId.value = null
  }
}

async function changePage(nextPage: number) {
  page.value = nextPage
  await loadList()
}

onMounted(() => {
  void loadList()
  void loadDatasets()
})
</script>

<template>
  <section class="panel-stack" data-testid="bad-case-pool-panel">
    <AdminMetricStrip :items="metricItems" />

    <div class="toolbar">
      <div class="filter-pills" role="tablist" aria-label="状态筛选">
        <button
          v-for="opt in STATUS_OPTIONS"
          :key="opt.key || 'all'"
          type="button"
          class="pill-btn"
          :class="{ 'is-active': statusFilter === opt.key }"
          @click="onStatusChange(opt.key)"
        >
          {{ opt.label }}
        </button>
      </div>

      <div class="toolbar-right">
        <select v-if="availableTypes.length" v-model="typeFilter" class="type-select" aria-label="类别筛选">
          <option value="">全部原因类别</option>
          <option v-for="t in availableTypes" :key="t" :value="t">{{ t }}</option>
        </select>
        <button type="button" class="btn-secondary" :disabled="loading" @click="loadList">
          刷新
        </button>
      </div>
    </div>

    <div class="privacy-note">
      所有 Bad Case 均经服务端确定性脱敏（无原始 <code>user_id</code>、人名、电话、邮箱与金额），并附带 30 天 TTL 自动清理。
    </div>

    <div v-if="error" class="error-bar" role="alert">{{ error }}</div>

    <div v-if="loading && !items.length" class="loading-row">
      <KSpinner size="sm" />
      <span>正在加载脱敏 Bad Case…</span>
    </div>

    <div v-else-if="!visibleItems.length" class="empty-card">
      当前筛选下暂无脱敏 Bad Case 上报
    </div>

    <div v-else class="card-list">
      <BadCaseReviewCard
        v-for="item in visibleItems"
        :key="item.id"
        :item="item"
        :datasets="datasets"
        :busy="busyId === item.id"
        @promote="onPromote"
        @dismiss="onDismiss"
      />
    </div>

    <div v-if="total > pageSize" class="pager">
      <span class="num pager-info">共 {{ total }} 条</span>
      <div class="pager-btns">
        <button
          type="button"
          class="btn-secondary"
          :disabled="page <= 1 || loading"
          @click="changePage(page - 1)"
        >
          上一页
        </button>
        <button
          type="button"
          class="btn-secondary"
          :disabled="page * pageSize >= total || loading"
          @click="changePage(page + 1)"
        >
          下一页
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.panel-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.filter-pills {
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

.toolbar-right {
  display: flex;
  gap: 8px;
  align-items: center;
}

.type-select {
  min-height: 38px;
  padding: 0 10px;
  border-radius: var(--radius-sm, 10px);
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1d1f);
  font-size: 13px;
}

.btn-secondary {
  min-height: 38px;
  padding: 0 14px;
  border-radius: var(--radius-sm, 10px);
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1d1f);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}

.btn-secondary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.privacy-note {
  font-size: 12.5px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  background: var(--accent-soft, rgba(0, 122, 255, 0.08));
  padding: 9px 14px;
  border-radius: var(--radius-md, 12px);
}

.privacy-note code {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 12px;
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

.empty-card {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 16px);
  padding: 36px 18px;
  text-align: center;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  font-size: 13.5px;
  box-shadow: var(--shadow-card, 0 0 0 0.5px rgba(60, 60, 67, 0.12));
}

.card-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 4px;
}

.pager-info {
  font-size: 12.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.pager-btns {
  display: flex;
  gap: 8px;
}

@media (max-width: 640px) {
  .pill-btn,
  .type-select,
  .btn-secondary {
    min-height: 44px;
  }
}
</style>
