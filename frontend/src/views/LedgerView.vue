<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'

import { api, ApiError } from '@/api/client'
import type { LedgerOut, LedgerPageMeta, LedgerSummaryOut, PersonListItem } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import {
  KButton,
  KChip,
  KEmpty,
  KIcon,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KSpinner,
  useConfirm,
  useToast,
} from '@/ui'

const KINDS = [
  { value: 'order', label: '订单' },
  { value: 'payment', label: '付款' },
  { value: 'gift', label: '送礼' },
  { value: 'tip', label: '打赏' },
  { value: 'refund', label: '退款' },
]

const KIND_LABELS: Record<string, string> = Object.fromEntries(KINDS.map((k) => [k.value, k.label]))

const DIRECTION_SEGMENTS = [
  { label: '全部', value: 'all' },
  { label: 'TA 付我', value: 'in' },
  { label: '我付 TA', value: 'out' },
]

const KIND_OPTIONS = [{ label: '全部类型', value: 'all' }, ...KINDS]

const SETTLED_OPTIONS = [
  { label: '全部状态', value: 'all' },
  { label: '未结清', value: 'unsettled' },
  { label: '已结清', value: 'settled' },
]

const RANGE_OPTIONS = [
  { label: '全部时间', value: 'all' },
  { label: '近 30 天', value: '30d' },
  { label: '近 90 天', value: '90d' },
  { label: '今年', value: 'year' },
]

const CREATE_DIRECTIONS = [
  { label: 'TA 付我', value: 'in' },
  { label: '我付 TA', value: 'out' },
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

function shortDay(dateStr: string): string {
  return dateStr.length >= 10 ? dateStr.slice(5, 10) : dateStr
}

const router = useRouter()
const toast = useToast()
const confirm = useConfirm()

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
const mobileActionRow = ref<LedgerOut | null>(null)

const form = reactive({
  person_id: null as number | null,
  direction: 'in' as 'in' | 'out',
  kind: 'order',
  amount: '',
  occurred_at: todayStr(),
  due_date: '',
  note: '',
})

const personOptions = computed(() =>
  persons.value.map((p) => ({ label: p.nickname, value: p.id })),
)

const subtitle = computed(() => {
  if (loading.value && items.value.length === 0) return '加载中…'
  return `订单、付款、送礼、退款、打赏，一本账 · 共 ${total.value} 笔`
})

/** 按月分组，当月收付小计基于当前页数据计算并标注「当页」 */
const monthGroups = computed(() => {
  const map = new Map<
    string,
    { key: string; label: string; totalIn: number; totalOut: number; rows: LedgerOut[] }
  >()
  for (const item of items.value) {
    const key = item.occurred_at?.slice(0, 7) || '未知日期'
    let group = map.get(key)
    if (!group) {
      const [y, m] = key.split('-')
      const label = y && m ? `${y} 年 ${Number(m)} 月` : key
      group = { key, label, totalIn: 0, totalOut: 0, rows: [] }
      map.set(key, group)
    }
    const amt = Number(item.amount)
    if (Number.isFinite(amt)) {
      if (item.direction === 'in') group.totalIn += amt
      else group.totalOut += amt
    }
    group.rows.push(item)
  }
  return [...map.values()]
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
    // 失败不阻断往来展示
  }
}

function toggleUnsettledQuick() {
  settledFilter.value = settledFilter.value === 'unsettled' ? 'all' : 'unsettled'
}

async function submitCreate() {
  if (!form.person_id) {
    toast.warning('请先选择联系人')
    return
  }
  const amountNum = Number(form.amount)
  if (!Number.isFinite(amountNum) || amountNum <= 0) {
    toast.warning('金额必须大于 0')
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
    form.due_date = ''
    form.note = ''
    showForm.value = false
    toast.success('记下了')
    page.value = 1
    await loadLedger()
  } catch (err) {
    toast.error(err instanceof ApiError ? err.message : '记账失败')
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
    mobileActionRow.value = null
    toast.success('已标记结清，日历到期提醒已同步清除')
  } catch (err) {
    toast.error(err instanceof ApiError ? err.message : '操作失败')
  }
}

async function confirmDelete(item: LedgerOut) {
  mobileActionRow.value = null
  const ok = await confirm({
    title: '删掉这笔往来？',
    content: `${item.person_nickname || '联系人'} · ¥${formatMoney(item.amount)}（删后累计会自动回退）`,
    confirmText: '确认',
    cancelText: '取消',
    danger: true,
  })
  if (!ok) return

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
    toast.success('已删除')
  } catch (err) {
    toast.error(err instanceof ApiError ? err.message : '删除失败')
  }
}

function onRowTap(item: LedgerOut) {
  if (window.innerWidth < 900) {
    mobileActionRow.value = item
  }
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
  <div class="mx-auto max-w-[1040px]">
    <PageHeader title="往来" :subtitle="subtitle">
      <template #action>
        <KButton variant="primary" @click="showForm = true">
          + 记一笔
        </KButton>
      </template>
    </PageHeader>

    <!-- 概览条 -->
    <div
      class="grid grid-cols-3 border-t border-b border-line"
      data-testid="ledger-summary"
    >
      <div class="py-3.5 pr-3 @[900px]/app:py-[18px]">
        <div class="text-[12px] text-ink-3">TA 付我</div>
        <div
          class="num mt-0.5 text-[19px] font-semibold tracking-tight text-ink @[900px]/app:text-[24px]"
          data-testid="ledger-total-in"
        >
          ¥{{ formatMoney(summary.total_in) }}
        </div>
      </div>

      <div class="border-l border-line py-3.5 pl-3.5 @[900px]/app:py-[18px] @[900px]/app:pl-[22px]">
        <div class="text-[12px] text-ink-3">我给他</div>
        <div
          class="num mt-0.5 text-[19px] font-semibold tracking-tight text-ink @[900px]/app:text-[24px]"
          data-testid="ledger-total-out"
        >
          ¥{{ formatMoney(summary.total_out) }}
        </div>
      </div>

      <button
        type="button"
        class="border-l border-line py-3.5 pl-3.5 text-left transition-colors @[900px]/app:py-[18px] @[900px]/app:pl-[22px]"
        :class="settledFilter === 'unsettled' ? 'bg-seal-soft' : 'hover:bg-line/50'"
        data-testid="ledger-unsettled-toggle"
        @click="toggleUnsettledQuick"
      >
        <div class="text-[12px] text-seal">
          待结清 <span class="num">{{ summary.unsettled_count }}</span> 笔
        </div>
        <div
          class="num mt-0.5 text-[19px] font-semibold tracking-tight text-seal @[900px]/app:text-[24px]"
          data-testid="ledger-unsettled-amount"
        >
          ¥{{ formatMoney(summary.unsettled_amount) }}
        </div>
      </button>
    </div>

    <!-- 筛选栏 -->
    <div class="flex flex-wrap items-center gap-2 pt-3.5 pb-1">
      <KSegmented
        :model-value="directionFilter"
        :options="DIRECTION_SEGMENTS"
        data-testid="ledger-filter-direction"
        @update:model-value="(v) => { directionFilter = v as 'all' | 'in' | 'out' }"
      />
      <KSelect
        :model-value="kindFilter"
        variant="chip"
        :active="kindFilter !== 'all'"
        :options="KIND_OPTIONS"
        placeholder="类型"
        data-testid="ledger-filter-kind"
        @update:model-value="(v) => { kindFilter = String(v ?? 'all') }"
      />
      <KSelect
        :model-value="settledFilter"
        variant="chip"
        :active="settledFilter !== 'all'"
        :options="SETTLED_OPTIONS"
        placeholder="状态"
        data-testid="ledger-filter-settled"
        @update:model-value="(v) => { settledFilter = (v as 'all' | 'unsettled' | 'settled') || 'all' }"
      />
      <KSelect
        :model-value="rangeFilter"
        variant="chip"
        :active="rangeFilter !== 'all'"
        :options="RANGE_OPTIONS"
        placeholder="时间"
        data-testid="ledger-filter-range"
        @update:model-value="(v) => { rangeFilter = (v as 'all' | '30d' | '90d' | 'year') || 'all' }"
      />
    </div>

    <div
      v-if="error"
      role="alert"
      class="mt-4 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
    >
      {{ error }}
    </div>

    <div v-if="loading && items.length === 0" class="flex items-center justify-center py-12">
      <KSpinner />
    </div>

    <KEmpty
      v-else-if="items.length === 0"
      title="没有符合条件的往来"
      description="点右上角「+ 记一笔」，或在聊天截图里自动抽取并确认。"
    />

    <!-- 按月分组列表 -->
    <div v-else>
      <section v-for="group in monthGroups" :key="group.key">
        <div
          class="flex items-baseline justify-between border-b border-line pt-6 pb-2 text-[12.5px] text-ink-3"
        >
          <b class="font-semibold tracking-[0.04em] text-ink-2">{{ group.label }}</b>
          <span class="num">
            当页 收 ¥{{ formatMoney(group.totalIn) }} · 付 ¥{{ formatMoney(group.totalOut) }}
          </span>
        </div>

        <div class="divide-y divide-line">
          <div
            v-for="item in group.rows"
            :key="item.id"
            class="group grid grid-cols-[46px_minmax(0,1fr)_auto] items-center gap-3 py-[13px] transition-colors @[900px]/app:-mx-2.5 @[900px]/app:grid-cols-[68px_140px_minmax(0,1fr)_160px_136px] @[900px]/app:rounded-[8px] @[900px]/app:px-2.5 @[900px]/app:hover:bg-line"
            data-testid="ledger-row"
            @click="onRowTap(item)"
          >
            <span class="num text-[12.5px] text-ink-3">{{ shortDay(item.occurred_at) }}</span>

            <div class="min-w-0 @[900px]/app:contents">
              <RouterLink
                :to="{ name: 'person', params: { id: item.person_id } }"
                class="block truncate font-serif text-[15.5px] font-bold text-ink hover:underline"
                data-testid="ledger-person-link"
                @click.stop
              >
                {{ item.person_nickname || `联系人 #${item.person_id}` }}
              </RouterLink>
              <div class="truncate text-[12.5px] text-ink-3 @[900px]/app:text-[13.5px] @[900px]/app:text-ink-2">
                {{ item.direction === 'in' ? 'TA 付我' : '我付 TA' }} ·
                {{ KIND_LABELS[item.kind] ?? item.kind }}<span v-if="item.note"> · {{ item.note }}</span>
              </div>
            </div>

            <div class="text-right">
              <span
                class="num block whitespace-nowrap text-[16px]"
                :class="item.direction === 'in' ? 'font-semibold text-ink' : 'font-medium text-ink-2'"
              >
                {{ item.direction === 'in' ? '+' : '−' }}¥{{ formatMoney(item.amount) }}
              </span>
              <span
                v-if="item.due_date && !item.settled_at"
                class="num block text-[11.5px] font-semibold text-seal"
                data-testid="ledger-unsettled-badge"
              >
                未结 · {{ shortDay(item.due_date) }} 到期
              </span>
              <span v-else-if="item.settled_at" class="block text-[11.5px] text-ink-3">
                已结清
              </span>
            </div>

            <!-- 桌面悬停操作（用 opacity-0，不用 display:none，确保 Playwright 可点） -->
            <div
              class="hidden items-center justify-end gap-1 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 @[900px]/app:flex"
              @click.stop
            >
              <KButton
                v-if="item.due_date && !item.settled_at"
                variant="line"
                size="sm"
                data-testid="ledger-settle"
                @click="markSettled(item)"
              >
                结清
              </KButton>
              <KButton
                variant="text"
                size="sm"
                data-testid="ledger-delete"
                @click="confirmDelete(item)"
              >
                删除
              </KButton>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- 分页 -->
    <div v-if="page > 1 || hasNext" class="flex items-center justify-center gap-3 py-6">
      <KButton variant="line" size="sm" :disabled="page <= 1" @click="page -= 1; loadLedger()">
        上一页
      </KButton>
      <span class="num text-[12.5px] text-ink-3">第 {{ page }} 页</span>
      <KButton variant="line" size="sm" :disabled="!hasNext" @click="page += 1; loadLedger()">
        下一页
      </KButton>
    </div>

    <!-- 记一笔抽屉 -->
    <KSheet v-model:open="showForm" title="记一笔">
      <div class="space-y-4">
        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">方向</div>
          <KSegmented
            :model-value="form.direction"
            :options="CREATE_DIRECTIONS"
            full-width
            data-testid="ledger-form-direction"
            @update:model-value="(v) => { form.direction = v as 'in' | 'out' }"
          />
        </div>

        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">类型</div>
          <div class="flex flex-wrap gap-2" data-testid="ledger-form-kind">
            <KChip
              v-for="k in KINDS"
              :key="k.value"
              :active="form.kind === k.value"
              @click="form.kind = k.value"
            >
              {{ k.label }}
            </KChip>
          </div>
        </div>

        <KSelect
          :model-value="form.person_id"
          label="和谁"
          placeholder="选联系人"
          :options="personOptions"
          data-testid="ledger-form-person"
          @update:model-value="(v) => { form.person_id = typeof v === 'number' ? v : null }"
        />

        <KInput
          v-model="form.amount"
          label="金额"
          inputmode="decimal"
          tabular
          placeholder="¥ 0"
          data-testid="ledger-form-amount"
        />

        <div class="grid grid-cols-2 gap-2.5">
          <KInput v-model="form.occurred_at" label="发生日期" type="date" tabular />
          <KInput v-model="form.due_date" label="结款日（可空）" type="date" tabular />
        </div>

        <KInput
          v-model="form.note"
          label="备注"
          placeholder="比如：白茶礼盒尾款"
          data-testid="ledger-form-note"
        />
      </div>

      <template #footer>
        <KButton variant="line" class="flex-1" @click="showForm = false">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="submitting"
          data-testid="ledger-form-submit"
          @click="submitCreate"
        >
          记下
        </KButton>
      </template>
    </KSheet>

    <!-- 手机端行操作面板 -->
    <KSheet
      :open="Boolean(mobileActionRow)"
      :title="
        mobileActionRow
          ? `${mobileActionRow.person_nickname || '联系人'} · ¥${formatMoney(mobileActionRow.amount)}`
          : ''
      "
      @update:open="(v) => { if (!v) mobileActionRow = null }"
    >
      <div v-if="mobileActionRow" class="divide-y divide-line">
        <button
          v-if="mobileActionRow.due_date && !mobileActionRow.settled_at"
          type="button"
          class="flex w-full items-center gap-3 py-3.5 text-left text-[16px] text-ink"
          @click="markSettled(mobileActionRow)"
        >
          <KIcon name="check" :size="20" />
          <span>标记结清</span>
        </button>
        <button
          type="button"
          class="flex w-full items-center gap-3 py-3.5 text-left text-[16px] text-ink"
          @click="
            router.push({ name: 'person', params: { id: mobileActionRow.person_id } });
            mobileActionRow = null
          "
        >
          <KIcon name="person" :size="20" />
          <span>看 {{ mobileActionRow.person_nickname || '联系人' }} 的档案</span>
        </button>
        <button
          type="button"
          class="flex w-full items-center gap-3 py-3.5 text-left text-[16px] text-seal"
          @click="confirmDelete(mobileActionRow)"
        >
          <KIcon name="x" :size="20" />
          <span>删除这笔</span>
        </button>
      </div>
    </KSheet>
  </div>
</template>
