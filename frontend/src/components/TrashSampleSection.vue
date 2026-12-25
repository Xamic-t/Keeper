<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  v117Api,
  type MonthlySummaryOut,
  type SamplePreviewOut,
  type TrashEntityType,
  type TrashItemOut,
} from '@/api/v117'
import { KBadge, KButton, KSheet, SectionHeader, useToast } from '@/ui'

const props = withDefaults(
  defineProps<{
    demoMode?: boolean
  }>(),
  {
    demoMode: false,
  },
)

const emit = defineEmits<{
  restored: [item: TrashItemOut]
  sampleChanged: []
}>()

const toast = useToast()

// ── 常量 ────────────────────────────────────────────────────
const ENTITY_LABELS: Record<TrashEntityType, string> = {
  person: '联系人',
  fact: '事实',
  event: '日程',
  todo: '待办',
  product: '产品',
  ledger: '往来',
}

const SAMPLE_TABLE_LABELS: Array<{ key: keyof SamplePreviewOut['counts']; label: string }> = [
  { key: 'persons', label: '示例联系人' },
  { key: 'products', label: '示例产品' },
  { key: 'facts', label: '示例事实' },
  { key: 'events', label: '示例日程' },
  { key: 'todos', label: '示例待办' },
  { key: 'ledger', label: '示例往来' },
]

// ── 状态 ────────────────────────────────────────────────────
const loadingTrash = ref(false)
const trashItems = ref<TrashItemOut[]>([])
const retentionDays = ref(30)
const restoringKey = ref<string | null>(null)

const samplePreview = ref<SamplePreviewOut | null>(null)
const sampleBusy = ref(false)
const clearModalOpen = ref(false)

function formatShanghaiMonth(date: Date): string {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
  }).formatToParts(date)
  const y = parts.find((p) => p.type === 'year')?.value ?? String(date.getFullYear())
  const m = parts.find((p) => p.type === 'month')?.value ?? String(date.getMonth() + 1).padStart(2, '0')
  return `${y}-${m}`
}

const currentMonthStr = ref(formatShanghaiMonth(new Date()))
const selectedMonth = ref(currentMonthStr.value)
const monthlySummary = ref<MonthlySummaryOut | null>(null)
const loadingSummary = ref(false)

const canGoNextMonth = computed(() => selectedMonth.value < currentMonthStr.value)

function shiftMonth(month: string, delta: number): string {
  const [y, m] = month.split('-').map(Number)
  const dt = new Date(y, m - 1 + delta, 1)
  return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}`
}

// ── 数据加载 ────────────────────────────────────────────────
async function loadTrash() {
  if (props.demoMode) return
  loadingTrash.value = true
  try {
    const res = await v117Api.listTrash()
    trashItems.value = res.items
    retentionDays.value = res.retention_days
  } catch {
    // 非阻断
  } finally {
    loadingTrash.value = false
  }
}

async function loadSampleStatus() {
  if (props.demoMode) return
  try {
    samplePreview.value = await v117Api.previewClearSample()
  } catch {
    // 非阻断
  }
}

async function loadMonthlySummary(month?: string) {
  if (props.demoMode) return
  loadingSummary.value = true
  try {
    const res = await v117Api.getMonthlySummary(month)
    monthlySummary.value = res
    if (!month && res.month) {
      currentMonthStr.value = res.month
      selectedMonth.value = res.month
    }
  } catch {
    // 非阻断
  } finally {
    loadingSummary.value = false
  }
}

async function changeMonth(delta: number) {
  const next = shiftMonth(selectedMonth.value, delta)
  if (next > currentMonthStr.value) return
  selectedMonth.value = next
  await loadMonthlySummary(next)
}

// ── 回收站一键恢复（本地更新，不抖动列表） ──────────────────
async function restoreItem(item: TrashItemOut) {
  const key = `${item.entity_type}:${item.entity_id}`
  if (restoringKey.value || props.demoMode) return
  restoringKey.value = key
  try {
    await v117Api.restoreTrash(item.entity_type, item.entity_id)
    trashItems.value = trashItems.value.filter(
      (i) => !(i.entity_type === item.entity_type && i.entity_id === item.entity_id),
    )
    toast.success(`已恢复「${item.title}」`)
    emit('restored', item)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '恢复失败，请重试')
  } finally {
    restoringKey.value = null
  }
}

// ── 示例工作区：加载 / 清空前预览 / 确认清空 ────────────────
async function handleLoadSample() {
  if (sampleBusy.value || props.demoMode) return
  sampleBusy.value = true
  try {
    const res = await v117Api.loadSampleWorkspace()
    samplePreview.value = {
      has_sample: res.total > 0,
      counts: res.counts,
      total: res.total,
    }
    toast.success(
      res.already_loaded
        ? '示例工作区已在当前账号中'
        : `已加载示例工作区（${res.counts.persons} 位联系人、${res.counts.products} 件产品）`,
    )
    emit('sampleChanged')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '加载示例工作区失败')
  } finally {
    sampleBusy.value = false
  }
}

async function openClearSamplePreview() {
  if (sampleBusy.value || props.demoMode) return
  sampleBusy.value = true
  try {
    samplePreview.value = await v117Api.previewClearSample()
    clearModalOpen.value = true
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '无法读取示例数据统计')
  } finally {
    sampleBusy.value = false
  }
}

async function confirmClearSample() {
  if (sampleBusy.value || props.demoMode) return
  sampleBusy.value = true
  try {
    const res = await v117Api.clearSampleWorkspace()
    clearModalOpen.value = false
    if (samplePreview.value) {
      const prev = samplePreview.value.counts
      const nextCounts = {
        persons: Math.max(0, prev.persons - res.deleted.persons),
        facts: Math.max(0, prev.facts - res.deleted.facts),
        events: Math.max(0, prev.events - res.deleted.events),
        todos: Math.max(0, prev.todos - res.deleted.todos),
        products: Math.max(0, prev.products - res.deleted.products),
        ledger: Math.max(0, prev.ledger - res.deleted.ledger),
      }
      const nextTotal =
        nextCounts.persons +
        nextCounts.facts +
        nextCounts.events +
        nextCounts.todos +
        nextCounts.products +
        nextCounts.ledger
      samplePreview.value = {
        has_sample: nextTotal > 0,
        counts: nextCounts,
        total: nextTotal,
      }
    }
    // 以服务端真实状态为准回刷示例计数与回收站（避免误隐藏受保护的关联示例记录）
    await Promise.all([loadSampleStatus(), loadTrash()])
    toast.success(`已清空 ${res.total} 条示例数据，真实档案 100% 保留`)
    emit('sampleChanged')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '清空示例失败，请稍后重试')
  } finally {
    sampleBusy.value = false
  }
}

onMounted(() => {
  void loadMonthlySummary()
  void loadSampleStatus()
  void loadTrash()
})
</script>

<template>
  <div class="space-y-8" data-testid="trash-sample-section">
    <!-- 1. 月度维护简报（克制档案风，零 CRM 图表） -->
    <div data-testid="monthly-summary-card">
      <SectionHeader title="月度维护简报">
        <template #action>
          <div class="flex items-center gap-1">
            <KButton
              variant="text"
              size="sm"
              :disabled="loadingSummary || demoMode"
              data-testid="monthly-summary-prev"
              @click="changeMonth(-1)"
            >
              上月
            </KButton>
            <span class="num px-1 tabular-nums text-[12.5px] text-ink-2" data-testid="monthly-summary-month">
              {{ selectedMonth }}
            </span>
            <KButton
              variant="text"
              size="sm"
              :disabled="!canGoNextMonth || loadingSummary || demoMode"
              data-testid="monthly-summary-next"
              @click="changeMonth(1)"
            >
              下月
            </KButton>
          </div>
        </template>
      </SectionHeader>

      <div v-if="monthlySummary" class="mt-3">
        <p class="font-serif text-[14.5px] leading-relaxed text-ink" data-testid="monthly-summary-note">
          {{ monthlySummary.note }}
        </p>
        <dl class="mt-3 divide-y divide-line border-t border-b border-line text-[13.5px]">
          <div class="flex items-center justify-between py-2.5">
            <dt class="text-ink-2">维护关系档案</dt>
            <dd class="num tabular-nums text-ink" data-testid="monthly-persons">
              {{ monthlySummary.persons_maintained }} 位
            </dd>
          </div>
          <div class="flex items-center justify-between py-2.5">
            <dt class="text-ink-2">沉淀档案事实</dt>
            <dd class="num tabular-nums text-ink" data-testid="monthly-facts">
              {{ monthlySummary.facts_recorded }} 条
            </dd>
          </div>
          <div class="flex items-center justify-between py-2.5">
            <dt class="text-ink-2">完成跟进待办</dt>
            <dd class="num tabular-nums text-ink" data-testid="monthly-followups">
              {{ monthlySummary.followups_completed }} 次
            </dd>
          </div>
          <div class="flex items-center justify-between py-2.5">
            <dt class="text-ink-2">已响应提醒</dt>
            <dd class="num tabular-nums text-ink" data-testid="monthly-reminders">
              {{ monthlySummary.reminders_acted_on }} 次
            </dd>
          </div>
          <div class="flex items-center justify-between py-2.5">
            <dt class="text-ink-2">确认往来记录</dt>
            <dd class="num tabular-nums text-ink" data-testid="monthly-ledger">
              {{ monthlySummary.ledger_entries }} 笔
            </dd>
          </div>
        </dl>
      </div>
      <p v-else class="mt-3 text-[13px] text-ink-3">
        {{ demoMode ? '离线演示模式下不统计月度简报。' : '正在整理本月归档记录…' }}
      </p>
    </div>

    <!-- 2. 严格隔离示例工作区 -->
    <div data-testid="sample-workspace-panel">
      <SectionHeader title="示例工作区">
        <template #action>
          <KBadge v-if="samplePreview?.has_sample" tone="ochre" data-testid="sample-active-badge">
            已加载 · {{ samplePreview.total }} 条
          </KBadge>
          <KBadge v-else tone="mute">未加载</KBadge>
        </template>
      </SectionHeader>
      <p class="mt-2.5 text-[13px] leading-relaxed text-ink-3">
        一键体验完整档案流（预置 3 位示例联系人、5 件示例产品及示例事实/日程）。全部示例数据独立标记，清空时绝不触碰你的真实客户与记录。
      </p>
      <div class="mt-3.5 flex flex-wrap items-center gap-2.5">
        <KButton
          v-if="!samplePreview?.has_sample"
          variant="line"
          size="sm"
          :loading="sampleBusy"
          :disabled="sampleBusy || demoMode"
          data-testid="sample-load-btn"
          @click="handleLoadSample"
        >
          加载示例工作区
        </KButton>
        <KButton
          v-else
          variant="line"
          size="sm"
          class="text-ink-2"
          :loading="sampleBusy"
          :disabled="sampleBusy || demoMode"
          data-testid="sample-preview-clear-btn"
          @click="openClearSamplePreview"
        >
          预览并清空示例数据
        </KButton>
      </div>
    </div>

    <!-- 3. 30 天回收站 -->
    <div data-testid="trash-list-panel">
      <SectionHeader :title="`${retentionDays} 天回收站`" :count="trashItems.length" />
      <p class="mt-2.5 text-[13px] leading-relaxed text-ink-3">
        误删的联系人、事实、日程、待办、产品与往来记录会在此保留 {{ retentionDays }} 天，随时可一键恢复原位。
      </p>

      <div v-if="trashItems.length" class="mt-3 divide-y divide-line border-t border-b border-line">
        <div
          v-for="item in trashItems"
          :key="`${item.entity_type}:${item.entity_id}`"
          class="flex items-center justify-between gap-3 py-3"
          data-testid="trash-item-row"
        >
          <div class="min-w-0 space-y-0.5">
            <div class="flex flex-wrap items-center gap-1.5">
              <KBadge tone="mute">{{ ENTITY_LABELS[item.entity_type] }}</KBadge>
              <KBadge v-if="item.is_sample" tone="ochre">示例</KBadge>
              <span class="truncate text-[14px] font-medium text-ink">{{ item.title }}</span>
            </div>
            <div class="num flex flex-wrap items-center gap-x-2.5 text-[12px] text-ink-3">
              <span v-if="item.subtitle">{{ item.subtitle }}</span>
              <span :class="item.days_remaining <= 3 ? 'text-seal font-medium' : ''">
                剩余 {{ item.days_remaining }} 天自动清理
              </span>
            </div>
          </div>
          <KButton
            variant="line"
            size="sm"
            class="shrink-0"
            :loading="restoringKey === `${item.entity_type}:${item.entity_id}`"
            :disabled="restoringKey !== null || demoMode"
            :data-testid="`trash-restore-btn-${item.entity_type}-${item.entity_id}`"
            @click="restoreItem(item)"
          >
            恢复
          </KButton>
        </div>
      </div>
      <p v-else class="mt-3 text-[13px] text-ink-3" data-testid="trash-empty-state">
        {{ loadingTrash ? '正在读取回收站…' : '回收站为空，当前没有待清理的记录。' }}
      </p>
    </div>

    <!-- 清空示例前预览确认抽屉 -->
    <KSheet
      :open="clearModalOpen"
      title="清空示例数据前确认"
      description="仅删除带有示例标记的数据，你的真实档案 100% 不受影响"
      center
      data-testid="sample-clear-modal"
      @update:open="(v) => { clearModalOpen = v }"
    >
      <div v-if="samplePreview" class="space-y-4">
        <p class="text-[13px] leading-relaxed text-ink-2">
          以下为当前账号中将被清空的示例记录精确条数，清空后无法从回收站找回：
        </p>
        <dl class="divide-y divide-line border-t border-b border-line text-[13.5px]">
          <div
            v-for="row in SAMPLE_TABLE_LABELS"
            :key="row.key"
            class="flex items-center justify-between py-2"
          >
            <dt class="text-ink-2">{{ row.label }}</dt>
            <dd class="num tabular-nums text-ink" :data-testid="`sample-preview-${row.key}`">
              {{ samplePreview.counts[row.key] }} 条
            </dd>
          </div>
          <div class="flex items-center justify-between py-2.5 font-semibold">
            <dt class="text-ink">合计清空</dt>
            <dd class="num tabular-nums text-ink" data-testid="sample-preview-total">
              {{ samplePreview.total }} 条
            </dd>
          </div>
        </dl>
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="clearModalOpen = false">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="sampleBusy"
          :disabled="sampleBusy"
          data-testid="sample-confirm-clear-btn"
          @click="confirmClearSample"
        >
          确认清空示例
        </KButton>
      </template>
    </KSheet>
  </div>
</template>
