<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NDatePicker,
  NInput,
  NSelect,
  NSpin,
  NTag,
  useDialog,
  useMessage,
} from 'naive-ui'

import { api, ApiError } from '@/api/client'
import type { LedgerOut, LedgerPageMeta, LedgerSummaryOut, PersonListItem } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import { inputTestId } from '@/lib/testid'

const KINDS = [
  { value: 'order', label: '订单' },
  { value: 'payment', label: '付款' },
  { value: 'gift', label: '送礼' },
  { value: 'tip', label: '打赏' },
  { value: 'refund', label: '退款' },
]

const KIND_LABELS: Record<string, string> = Object.fromEntries(KINDS.map((k) => [k.value, k.label]))

const DIRECTION_OPTIONS = [
  { label: '全部方向', value: 'all' },
  { label: '他给我（收）', value: 'in' },
  { label: '我给他（支）', value: 'out' },
]

const KIND_OPTIONS = [{ label: '全部类型', value: 'all' }, ...KINDS]

const SETTLED_OPTIONS = [
  { label: '全部状态', value: 'all' },
  { label: '未结清（欠着）', value: 'unsettled' },
  { label: '已结清', value: 'settled' },
]

const RANGE_OPTIONS = [
  { label: '全部时间', value: 'all' },
  { label: '近 30 天', value: '30d' },
  { label: '近 90 天', value: '90d' },
  { label: '今年', value: 'year' },
]

const CREATE_DIRECTIONS = [
  { label: '他给我（收到）', value: 'in' },
  { label: '我给他（支出）', value: 'out' },
]

function todayStr(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function daysAgoStr(days: number): string {
  const target = new Date()
  target.setDate(target.getDate() - days)
  const y = target.getFullYear()
  const m = String(target.getMonth() + 1).padStart(2, '0')
  const d = String(target.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function formatMoney(raw: string | number | undefined): string {
  const num = Number(raw ?? 0)
  if (!Number.isFinite(num)) return '0.00'
  return num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

const dialog = useDialog()
const message = useMessage()

const loading = ref(true)
const error = ref('')
const items = ref<LedgerOut[]>([])
const persons = ref<PersonListItem[]>([])
const page = ref(1)
const pageSize = 50
const total = ref(0)
const hasNext = ref(false)
const summary = ref<LedgerSummaryOut>({
  total_in: '0.00',
  total_out: '0.00',
  unsettled_count: 0,
  unsettled_amount: '0.00',
})

const directionFilter = ref<'all' | 'in' | 'out'>('all')
const kindFilter = ref<string>('all')
const settledFilter = ref<'all' | 'unsettled' | 'settled'>('all')
const rangeFilter = ref<'all' | '30d' | '90d' | 'year'>('all')

const showForm = ref(false)
const submitting = ref(false)
const form = reactive({
  person_id: null as number | null,
  direction: 'in' as 'in' | 'out',
  kind: 'order',
  amount: '',
  occurred_at: todayStr(),
  due_date: null as string | null,
  note: '',
})

const personOptions = computed(() =>
  persons.value.map((p) => ({ label: p.nickname, value: p.id })),
)

const subtitle = computed(() => {
  if (loading.value && items.value.length === 0) return '加载中…'
  return `当前筛选 ${total.value} 笔 · 点人名直达档案`
})

function buildQuery(): Record<string, unknown> {
  const query: Record<string, unknown> = { page: page.value, size: pageSize }
  if (directionFilter.value !== 'all') query.direction = directionFilter.value
  if (kindFilter.value !== 'all') query.kind = kindFilter.value
  if (settledFilter.value === 'unsettled') query.settled = false
  else if (settledFilter.value === 'settled') query.settled = true
  if (rangeFilter.value === '30d') query.date_from = daysAgoStr(30)
  else if (rangeFilter.value === '90d') query.date_from = daysAgoStr(90)
  else if (rangeFilter.value === 'year') query.date_from = `${new Date().getFullYear()}-01-01`
  return query
}

async function loadLedger() {
  loading.value = true
  error.value = ''
  try {
    const payload = await api.raw<{ data: LedgerOut[]; meta: LedgerPageMeta }>(
      '/ledger',
      buildQuery(),
    )
    items.value = payload.data
    total.value = payload.meta.total
    hasNext.value = payload.meta.has_next
    summary.value = payload.meta.summary
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '拉取往来失败'
  } finally {
    loading.value = false
  }
}

async function loadPersons() {
  try {
    persons.value = await api.get<PersonListItem[]>('/persons', { size: 100 })
  } catch {
    // 人列表只用于记账选择器，失败不阻断往来展示
  }
}

function toggleUnsettledQuick() {
  settledFilter.value = settledFilter.value === 'unsettled' ? 'all' : 'unsettled'
}

async function submitCreate() {
  if (!form.person_id) {
    message.warning('请先选择联系人')
    return
  }
  const amountNum = Number(form.amount)
  if (!Number.isFinite(amountNum) || amountNum <= 0) {
    message.warning('金额必须大于 0')
    return
  }
  submitting.value = true
  try {
    await api.post<LedgerOut>('/ledger', {
      person_id: form.person_id,
      direction: form.direction,
      kind: form.kind,
      amount: amountNum.toFixed(2),
      occurred_at: form.occurred_at || todayStr(),
      due_date: form.due_date || null,
      note: form.note.trim() || null,
    })
    form.amount = ''
    form.due_date = null
    form.note = ''
    showForm.value = false
    message.success('已记一笔往来')
    page.value = 1
    await loadLedger()
  } catch (err) {
    message.error(err instanceof ApiError ? err.message : '记账失败')
  } finally {
    submitting.value = false
  }
}

async function markSettled(item: LedgerOut) {
  try {
    const updated = await api.patch<LedgerOut>(`/ledger/${item.id}`, { settled_at: todayStr() })
    item.settled_at = updated.settled_at
    if (settledFilter.value === 'unsettled') {
      items.value = items.value.filter((row) => row.id !== item.id)
      total.value = Math.max(0, total.value - 1)
    }
    const nextCount = Math.max(0, summary.value.unsettled_count - 1)
    const nextAmt = Math.max(0, Number(summary.value.unsettled_amount) - Number(item.amount))
    summary.value = {
      ...summary.value,
      unsettled_count: nextCount,
      unsettled_amount: nextAmt.toFixed(2),
    }
    message.success('已标记结清，日历到期提醒已同步清除')
  } catch (err) {
    message.error(err instanceof ApiError ? err.message : '操作失败')
  }
}

function confirmDelete(item: LedgerOut) {
  dialog.warning({
    title: '删掉这笔往来？',
    content: `${item.person_nickname || '联系人'} · ¥${formatMoney(item.amount)}（删后累计会自动回退）`,
    positiveText: '确认',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await api.delete(`/ledger/${item.id}`)
        items.value = items.value.filter((row) => row.id !== item.id)
        total.value = Math.max(0, total.value - 1)
        const nextIn =
          item.direction === 'in'
            ? Math.max(0, Number(summary.value.total_in) - Number(item.amount))
            : Number(summary.value.total_in)
        const nextOut =
          item.direction === 'out'
            ? Math.max(0, Number(summary.value.total_out) - Number(item.amount))
            : Number(summary.value.total_out)
        const wasUnsettled = Boolean(item.due_date && !item.settled_at)
        const nextUnsettledCount = wasUnsettled
          ? Math.max(0, summary.value.unsettled_count - 1)
          : summary.value.unsettled_count
        const nextUnsettledAmt = wasUnsettled
          ? Math.max(0, Number(summary.value.unsettled_amount) - Number(item.amount))
          : Number(summary.value.unsettled_amount)
        summary.value = {
          total_in: nextIn.toFixed(2),
          total_out: nextOut.toFixed(2),
          unsettled_count: nextUnsettledCount,
          unsettled_amount: nextUnsettledAmt.toFixed(2),
        }
        message.success('已删除')
      } catch (err) {
        message.error(err instanceof ApiError ? err.message : '删除失败')
      }
    },
  })
}

watch([directionFilter, kindFilter, settledFilter, rangeFilter], () => {
  page.value = 1
  void loadLedger()
})

onMounted(() => {
  void Promise.all([loadLedger(), loadPersons()])
})
</script>

<template>
  <PageHeader
    title="往来"
    :subtitle="subtitle"
    :action-label="showForm ? '收起' : '+ 记一笔'"
    @action="showForm = !showForm"
  />

  <!-- 收付汇总：一屏看完"谁给过钱、支出多少、谁欠着" -->
  <div
    class="mb-4 grid grid-cols-3 divide-x divide-border rounded-xl border border-border bg-surface"
    data-testid="ledger-summary"
  >
    <div class="px-3 py-3 sm:px-4">
      <div class="text-[11px] text-ink-soft">他给我（收）</div>
      <div
        class="mt-1 text-base font-medium tabular-nums text-success sm:text-lg"
        data-testid="ledger-total-in"
      >
        +¥{{ formatMoney(summary.total_in) }}
      </div>
    </div>
    <div class="px-3 py-3 sm:px-4">
      <div class="text-[11px] text-ink-soft">我给他（支）</div>
      <div
        class="mt-1 text-base font-medium tabular-nums text-ink sm:text-lg"
        data-testid="ledger-total-out"
      >
        -¥{{ formatMoney(summary.total_out) }}
      </div>
    </div>
    <button
      type="button"
      class="px-3 py-3 text-left transition-colors hover:bg-bg-alt sm:px-4"
      :class="settledFilter === 'unsettled' ? 'bg-accent-soft/40' : ''"
      data-testid="ledger-unsettled-toggle"
      @click="toggleUnsettledQuick"
    >
      <div class="text-[11px] text-ink-soft">
        待结清（{{ summary.unsettled_count }} 笔）
      </div>
      <div
        class="mt-1 text-base font-medium tabular-nums sm:text-lg"
        :class="summary.unsettled_count > 0 ? 'text-accent-deep' : 'text-ink-soft'"
        data-testid="ledger-unsettled-amount"
      >
        ¥{{ formatMoney(summary.unsettled_amount) }}
      </div>
    </button>
  </div>

  <!-- 折叠新增表单 -->
  <NCard v-if="showForm" class="mb-4 p-4" :content-style="{ padding: 0 }">
    <div class="mb-3 text-sm font-medium text-ink">记一笔新往来</div>
    <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <NSelect
        v-model:value="form.person_id"
        filterable
        placeholder="选联系人"
        :options="personOptions"
        data-testid="ledger-form-person"
      />
      <NSelect
        v-model:value="form.direction"
        :options="CREATE_DIRECTIONS"
        data-testid="ledger-form-direction"
      />
      <NSelect v-model:value="form.kind" :options="KINDS" data-testid="ledger-form-kind" />
      <NInput
        v-model:value="form.amount"
        placeholder="金额（正数，如 520）"
        :input-props="inputTestId('ledger-form-amount')"
      />
      <NDatePicker
        v-model:formatted-value="form.occurred_at"
        type="date"
        value-format="yyyy-MM-dd"
        placeholder="发生日期"
        class="w-full"
      />
      <NDatePicker
        v-model:formatted-value="form.due_date"
        type="date"
        value-format="yyyy-MM-dd"
        clearable
        placeholder="结款日（可选，自动进日历）"
        class="w-full"
      />
      <div class="sm:col-span-2">
        <NInput
          v-model:value="form.note"
          placeholder="备注（可选，如白茶礼盒尾款）"
          :input-props="inputTestId('ledger-form-note')"
        />
      </div>
    </div>
    <div class="mt-3 flex justify-end gap-2">
      <NButton size="small" @click="showForm = false">取消</NButton>
      <NButton
        type="primary"
        size="small"
        :loading="submitting"
        data-testid="ledger-form-submit"
        @click="submitCreate"
      >
        保存
      </NButton>
    </div>
  </NCard>

  <!-- 筛选条 -->
  <div class="mb-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
    <NSelect
      v-model:value="directionFilter"
      size="small"
      :options="DIRECTION_OPTIONS"
      data-testid="ledger-filter-direction"
    />
    <NSelect
      v-model:value="kindFilter"
      size="small"
      :options="KIND_OPTIONS"
      data-testid="ledger-filter-kind"
    />
    <NSelect
      v-model:value="settledFilter"
      size="small"
      :options="SETTLED_OPTIONS"
      data-testid="ledger-filter-settled"
    />
    <NSelect
      v-model:value="rangeFilter"
      size="small"
      :options="RANGE_OPTIONS"
      data-testid="ledger-filter-range"
    />
  </div>

  <NAlert v-if="error" type="error" class="mb-4" :show-icon="false">
    {{ error }}
  </NAlert>

  <div v-if="loading && items.length === 0" class="flex justify-center py-12">
    <NSpin />
  </div>

  <EmptyState
    v-else-if="items.length === 0"
    title="暂无匹配的往来记录"
    hint="点右上角「+ 记一笔」，或在聊天截图里自动抽取并确认。"
  />

  <NCard v-else class="divide-y divide-border" :content-style="{ padding: 0 }">
    <div
      v-for="item in items"
      :key="item.id"
      class="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
      data-testid="ledger-row"
    >
      <div class="min-w-0 flex-1">
        <div class="flex flex-wrap items-center gap-2">
          <RouterLink
            :to="{ name: 'person', params: { id: item.person_id } }"
            class="text-sm font-medium text-ink hover:text-accent hover:underline"
            data-testid="ledger-person-link"
          >
            {{ item.person_nickname || `联系人 #${item.person_id}` }}
          </RouterLink>
          <NTag size="small" :bordered="false" round>
            {{ KIND_LABELS[item.kind] ?? item.kind }}
          </NTag>
          <NTag
            v-if="item.due_date && !item.settled_at"
            size="small"
            type="warning"
            :bordered="false"
            round
            data-testid="ledger-unsettled-badge"
          >
            待结 · {{ item.due_date }}
          </NTag>
          <NTag
            v-else-if="item.settled_at"
            size="small"
            type="success"
            :bordered="false"
            round
          >
            已结清
          </NTag>
        </div>
        <div class="mt-1 text-xs text-ink-soft">
          <span>{{ item.occurred_at }}</span>
          <span v-if="item.note"> · {{ item.note }}</span>
        </div>
      </div>

      <div class="flex items-center justify-between gap-3 sm:justify-end">
        <span
          class="text-base font-medium tabular-nums"
          :class="item.direction === 'in' ? 'text-success' : 'text-ink'"
        >
          {{ item.direction === 'in' ? '+' : '-' }}¥{{ formatMoney(item.amount) }}
        </span>
        <div class="flex items-center gap-1">
          <NButton
            v-if="item.due_date && !item.settled_at"
            size="tiny"
            quaternary
            type="primary"
            data-testid="ledger-settle"
            @click="markSettled(item)"
          >
            标记结清
          </NButton>
          <NButton
            size="tiny"
            quaternary
            type="error"
            data-testid="ledger-delete"
            @click="confirmDelete(item)"
          >
            删
          </NButton>
        </div>
      </div>
    </div>
  </NCard>

  <div v-if="page > 1 || hasNext" class="mt-4 flex items-center justify-center gap-3">
    <NButton size="small" :disabled="page <= 1" @click="page -= 1; loadLedger()">上一页</NButton>
    <span class="text-xs text-ink-soft">第 {{ page }} 页</span>
    <NButton size="small" :disabled="!hasNext" @click="page += 1; loadLedger()">下一页</NButton>
  </div>
</template>
