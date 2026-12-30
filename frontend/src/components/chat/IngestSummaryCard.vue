<script setup lang="ts">
/**
 * 弹性展开「已记入档案」摘要卡（向上管理 · Akra）：
 *  · 支持直接消费后端 `written_items` 或按 `logId` 懒加载批次明细
 *  · 高风险项（禁忌 / 生日 / 金额 / 重要身份）以克制印章红点睛提示，不阻塞用户
 *  · 单条 1 秒「撤销」（乐观 FLIP 收起）+ 事实行内「编辑」+ 底部「整批撤销」
 */
import { computed, onMounted, ref, watch } from 'vue'

import { api } from '@/api/client'
import type { ExtractionBatchDetailOut, WrittenItemOut } from '@/api/types'
import { v110Api } from '@/api/v110'
import { triggerHaptic } from '@/lib/native'
import { KBadge, KButton, KIcon, KInput, KSpinner, useConfirm, useToast } from '@/ui'

const props = withDefaults(
  defineProps<{
    logId?: number | null
    items?: WrittenItemOut[]
    count?: number
    personCount?: number
    defaultExpanded?: boolean
    title?: string
  }>(),
  {
    logId: null,
    items: undefined,
    count: undefined,
    personCount: undefined,
    defaultExpanded: true,
    title: '已记入档案',
  },
)

const emit = defineEmits<{
  revoked: [logId: number | null]
  report: [payload: { rawInput: string; rawOutput: string }]
}>()

const toast = useToast()
const confirm = useConfirm()

const expanded = ref(props.defaultExpanded)
const dismissed = ref(false)
const loading = ref(false)
const revokingBatch = ref(false)
const busyKey = ref<string | null>(null)
const editingKey = ref<string | null>(null)
const editingText = ref('')
const localItems = ref<WrittenItemOut[]>(props.items ? [...props.items] : [])
const addedPersonaTags = ref<string[]>([])
const fetchedLogId = ref<number | null>(null)

watch(
  () => props.items,
  (next) => {
    if (next) {
      localItems.value = [...next]
    }
  },
)

const CATEGORY_LABELS: Record<string, string> = {
  permanent: '基本',
  taboo: '禁忌',
  structure: '结构',
  preference: '偏好',
  situation: '近况',
  mood: '情绪',
  birthday: '生日',
  payment_due: '结款',
  custom: '日程',
}

function itemKey(item: WrittenItemOut): string {
  return `${item.entity_type}-${item.id}`
}

function isHighRisk(item: WrittenItemOut): boolean {
  if (item.is_high_risk) return true
  if (item.entity_type === 'ledger') return true
  if (item.category === 'taboo' || item.category === 'birthday' || item.category === 'payment_due') {
    return true
  }
  return false
}

function tagLabel(item: WrittenItemOut): string {
  if (item.entity_type === 'ledger') return '往来'
  if (item.entity_type === 'todo') return '待办'
  if (item.entity_type === 'event') {
    return CATEGORY_LABELS[item.category ?? ''] ?? '日程'
  }
  return CATEGORY_LABELS[item.category ?? ''] ?? '档案'
}

const displayCount = computed(() => {
  if (localItems.value.length > 0 || fetchedLogId.value !== null || props.items !== undefined) {
    return localItems.value.length
  }
  return props.count ?? 0
})

const hasHighRisk = computed(() => localItems.value.some(isHighRisk))

function mapDetailToItems(detail: ExtractionBatchDetailOut): WrittenItemOut[] {
  const factEvidenceById = new Map<number, string | null>()
  for (const f of detail.facts ?? []) {
    factEvidenceById.set(f.id, f.evidence ?? null)
  }

  if (detail.written_items && detail.written_items.length > 0) {
    return detail.written_items.map((item) => ({
      ...item,
      evidence:
        item.evidence ??
        (item.entity_type === 'fact' ? (factEvidenceById.get(item.id) ?? null) : null),
    }))
  }

  const out: WrittenItemOut[] = []
  for (const f of detail.facts ?? []) {
    if (f.status === 'revoked') continue
    out.push({
      entity_type: 'fact',
      id: f.id,
      person_id: f.person_id,
      category: f.category,
      is_high_risk: f.category === 'taboo' || f.category === 'permanent',
      summary: f.content,
      evidence: f.evidence ?? null,
    })
  }
  for (const e of detail.events ?? []) {
    if (e.status === 'revoked') continue
    out.push({
      entity_type: 'event',
      id: e.id,
      person_id: e.person_id,
      category: e.type,
      is_high_risk: e.type === 'birthday' || e.type === 'payment_due',
      summary: `${e.title}（${e.occurs_on}）`,
    })
  }
  for (const l of detail.ledgers ?? []) {
    if (l.status === 'revoked') continue
    out.push({
      entity_type: 'ledger',
      id: l.id,
      person_id: l.person_id,
      category: l.kind,
      is_high_risk: true,
      summary: `¥${l.amount} · ${l.note || l.kind}`,
    })
  }
  return out
}

async function ensureDetailLoaded() {
  if (!props.logId || props.items?.length) return
  if (fetchedLogId.value === props.logId || loading.value) return
  loading.value = true
  try {
    const detail = await v110Api.getExtractionDetail(props.logId)
    fetchedLogId.value = props.logId
    localItems.value = mapDetailToItems(detail)
    addedPersonaTags.value = detail.added_persona_tags ?? []
  } catch {
    // 加载明细失败时保留摘要计数，不阻塞主对话
  } finally {
    loading.value = false
  }
}

function toggleExpand() {
  expanded.value = !expanded.value
  triggerHaptic('selection')
  if (expanded.value) {
    void ensureDetailLoaded()
  }
}

function startEdit(item: WrittenItemOut) {
  if (item.entity_type !== 'fact') return
  editingKey.value = itemKey(item)
  editingText.value = item.summary
}

async function saveEdit(item: WrittenItemOut) {
  const next = editingText.value.trim()
  if (!next || next === item.summary) {
    editingKey.value = null
    return
  }
  const key = itemKey(item)
  busyKey.value = key
  try {
    await v110Api.patchFact(item.id, { content: next })
    item.summary = next
    editingKey.value = null
    triggerHaptic('success')
    toast.success('已更正')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    busyKey.value = null
  }
}

async function revokeSingle(item: WrittenItemOut) {
  const key = itemKey(item)
  if (busyKey.value) return
  busyKey.value = key
  try {
    if (item.entity_type === 'fact') {
      await v110Api.revokeFact(item.id)
    } else if (item.entity_type === 'event') {
      await v110Api.revokeEvent(item.id)
    } else if (item.entity_type === 'ledger') {
      await v110Api.revokeLedger(item.id)
    } else if (item.entity_type === 'todo') {
      await api.delete(`/todos/${item.id}`)
    }
    localItems.value = localItems.value.filter((x) => itemKey(x) !== key)
    triggerHaptic('light')
    toast.success('已撤销该条')
    if (localItems.value.length === 0) {
      dismissed.value = true
      emit('revoked', props.logId ?? null)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '撤销失败')
  } finally {
    busyKey.value = null
  }
}

async function revokeBatch() {
  if (!props.logId || revokingBatch.value) return
  const ok = await confirm({
    title: '整批撤销本轮写入？',
    content: '本轮写入的事实、日程与往来将全部撤回，不影响历史档案。',
    confirmText: '确认撤销',
    danger: true,
  })
  if (!ok) return
  revokingBatch.value = true
  try {
    await v110Api.revokeExtractionBatch(props.logId)
    dismissed.value = true
    triggerHaptic('warning')
    toast.success('已整批撤销')
    emit('revoked', props.logId)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '整批撤销失败')
  } finally {
    revokingBatch.value = false
  }
}

function onBeforeListLeave(el: Element) {
  const htmlEl = el as HTMLElement
  const { width } = htmlEl.getBoundingClientRect()
  htmlEl.style.top = `${htmlEl.offsetTop}px`
  htmlEl.style.left = `${htmlEl.offsetLeft}px`
  htmlEl.style.width = `${width}px`
}

function onCleanListLeave(el: Element) {
  const htmlEl = el as HTMLElement
  htmlEl.style.top = ''
  htmlEl.style.left = ''
  htmlEl.style.width = ''
}

onMounted(() => {
  if (expanded.value && props.logId && !props.items?.length) {
    void ensureDetailLoaded()
  }
})
</script>

<template>
  <div
    v-if="!dismissed && displayCount > 0"
    data-testid="ingest-summary-card"
    class="akra-spring-card overflow-hidden rounded-[var(--radius-lg)] border border-[var(--border-hairline)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
  >
    <!-- 顶部折叠栏 -->
    <button
      type="button"
      class="flex w-full items-center justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-[var(--bg-grouped)]/60"
      :aria-expanded="expanded"
      data-testid="ingest-summary-toggle"
      @click="toggleExpand"
    >
      <div class="flex min-w-0 items-center gap-2.5">
        <span
          class="h-2 w-2 shrink-0 rounded-full"
          :class="hasHighRisk ? 'bg-[var(--semantic-urgent)]' : 'bg-[var(--accent)]'"
        />
        <span class="truncate text-[13.5px] font-semibold text-[var(--text-primary)]">
          {{ title }}
          <span class="num ml-0.5 text-[var(--text-secondary)]">· {{ displayCount }} 条</span>
        </span>
        <span
          v-if="personCount && personCount > 1"
          class="num hidden text-[12px] text-[var(--text-tertiary)] sm:inline"
        >
          涉及 {{ personCount }} 人
        </span>
        <span
          v-if="hasHighRisk"
          class="rounded-full bg-[var(--semantic-urgent-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--semantic-urgent)]"
        >
          含高敏感项
        </span>
      </div>

      <span class="inline-flex shrink-0 items-center gap-1 text-[12px] text-[var(--text-tertiary)]">
        <span>{{ expanded ? '收起' : '展开' }}</span>
        <KIcon
          name="chev"
          :size="13"
          class="transition-transform duration-200"
          :class="expanded ? 'rotate-90' : ''"
        />
      </span>
    </button>

    <!-- 弹性展开明细 -->
    <Transition name="k-collapse">
      <div v-if="expanded" class="border-t border-[var(--border-subtle)]">
        <div
          v-if="loading"
          class="flex items-center justify-center gap-2 py-6 text-[13px] text-[var(--text-tertiary)]"
        >
          <KSpinner size="sm" />
          <span>正在加载写入明细…</span>
        </div>

        <div v-else>
          <div
            v-if="addedPersonaTags.length"
            class="flex flex-wrap items-center gap-1.5 border-b border-[var(--border-subtle)] bg-[var(--bg-grouped)]/50 px-4 py-2 text-[12px]"
          >
            <span class="text-[var(--text-tertiary)]">补充标签</span>
            <span
              v-for="tag in addedPersonaTags"
              :key="tag"
              class="rounded-full bg-[var(--bg-surface)] px-2 py-0.5 text-[var(--text-primary)]"
            >
              {{ tag }}
            </span>
          </div>

          <TransitionGroup
            v-if="localItems.length"
            name="k-flip-list"
            tag="div"
            class="k-flip-list-container divide-y divide-[var(--border-subtle)]"
            @before-leave="onBeforeListLeave"
            @after-leave="onCleanListLeave"
            @leave-cancelled="onCleanListLeave"
          >
            <div
              v-for="item in localItems"
              :key="itemKey(item)"
              class="px-4 py-3"
              :class="isHighRisk(item) ? 'bg-[var(--semantic-urgent-soft)]/35' : ''"
              :data-testid="`summary-item-${itemKey(item)}`"
            >
              <div class="flex items-start justify-between gap-2">
                <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                  <KBadge :tone="isHighRisk(item) ? 'seal' : 'mute'">
                    {{ tagLabel(item) }}
                  </KBadge>
                  <RouterLink
                    v-if="item.person_id && item.person_name"
                    :to="{ name: 'person', params: { id: item.person_id } }"
                    class="text-[12.5px] font-medium text-[var(--accent)] hover:underline"
                  >
                    {{ item.person_name }}
                  </RouterLink>
                  <span
                    v-if="isHighRisk(item)"
                    class="text-[11px] font-medium text-[var(--semantic-urgent)]"
                  >
                    请留意核对
                  </span>
                </div>

                <div class="flex shrink-0 items-center gap-1">
                  <button
                    v-if="item.entity_type === 'fact'"
                    type="button"
                    class="rounded-[6px] px-2 py-1 text-[12px] text-[var(--accent)] hover:bg-[var(--accent-soft)]"
                    @click="startEdit(item)"
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    class="rounded-[6px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--semantic-urgent)]"
                    :disabled="busyKey === itemKey(item)"
                    :data-testid="`summary-revoke-${itemKey(item)}`"
                    @click="revokeSingle(item)"
                  >
                    撤销
                  </button>
                  <button
                    type="button"
                    class="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                    title="反馈抽取有误"
                    @click="
                      emit('report', {
                        rawInput: item.evidence || item.summary,
                        rawOutput: item.summary,
                      })
                    "
                  >
                    <KIcon name="thumbsDown" :size="12" />
                  </button>
                </div>
              </div>

              <div v-if="editingKey === itemKey(item)" class="mt-2 flex items-center gap-2">
                <div class="min-w-0 flex-1">
                  <KInput v-model="editingText" @keydown.enter="saveEdit(item)" />
                </div>
                <KButton size="sm" variant="primary" @click="saveEdit(item)">保存</KButton>
                <KButton size="sm" variant="text" @click="editingKey = null">取消</KButton>
              </div>
              <p v-else class="mt-1.5 text-[14px] leading-relaxed text-[var(--text-primary)]">
                {{ item.summary }}
              </p>
              <p
                v-if="item.evidence"
                class="mt-1.5 rounded-[7px] bg-[var(--bg-grouped)] px-2.5 py-1 text-[11.5px] text-[var(--text-secondary)]"
              >
                依据：{{ item.evidence }}
              </p>
            </div>
          </TransitionGroup>

          <div
            v-if="logId"
            class="flex items-center justify-between gap-2 border-t border-[var(--border-subtle)] bg-[var(--bg-grouped)]/40 px-4 py-2"
          >
            <span class="text-[11.5px] text-[var(--text-tertiary)]">
              已按证据清洗去重入档，有误可随时单条或整批撤销
            </span>
            <button
              type="button"
              class="inline-flex shrink-0 items-center gap-1 rounded-[7px] px-2.5 py-1 text-[12px] font-medium text-[var(--semantic-urgent)] transition-colors hover:bg-[var(--semantic-urgent-soft)]"
              :disabled="revokingBatch"
              data-testid="ingest-summary-revoke-batch"
              @click="revokeBatch"
            >
              <KIcon name="undo" :size="12" />
              <span>{{ revokingBatch ? '撤销中…' : '整批撤销' }}</span>
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </div>
</template>
