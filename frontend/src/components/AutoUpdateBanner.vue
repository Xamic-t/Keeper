<script setup lang="ts">
import { computed, ref } from 'vue'

import type { ExtractionBatchDetailOut, ExtractionFactItem } from '@/api/types'
import { v110Api } from '@/api/v110'
import { KBadge, KButton, KIcon, KInput, KSheet, useConfirm, useToast } from '@/ui'

const props = withDefaults(
  defineProps<{
    logId: number
    count?: number
    personCount?: number
    compact?: boolean
  }>(),
  {
    count: undefined,
    personCount: undefined,
    compact: false,
  },
)

const emit = defineEmits<{
  revoked: [logId: number]
  dismissed: [logId: number]
  report: [payload: { rawInput: string; rawOutput: string }]
}>()

const toast = useToast()
const confirm = useConfirm()

const hidden = ref(false)
const sheetOpen = ref(false)
const loading = ref(false)
const revokingBatch = ref(false)
const detail = ref<ExtractionBatchDetailOut | null>(null)
const editingFactId = ref<number | null>(null)
const editingText = ref('')
const busyItemKey = ref<string | null>(null)

const CATEGORY_LABELS: Record<string, string> = {
  permanent: '基本',
  taboo: '禁忌',
  structure: '结构',
  preference: '偏好',
  situation: '近况',
  mood: '情绪',
}

const activeFacts = computed(() =>
  (detail.value?.facts ?? []).filter((f) => f.status !== 'revoked'),
)
const activeEvents = computed(() =>
  (detail.value?.events ?? []).filter((e) => e.status !== 'revoked'),
)
const activeLedgers = computed(() =>
  (detail.value?.ledgers ?? []).filter((l) => l.status !== 'revoked'),
)

const activeTotal = computed(() => {
  if (detail.value) {
    return activeFacts.value.length + activeEvents.value.length + activeLedgers.value.length
  }
  return props.count ?? 0
})

const hasHighRisk = computed(() =>
  activeFacts.value.some((f) => f.category === 'taboo' || f.category === 'permanent') ||
  activeLedgers.value.length > 0,
)

async function openDetail() {
  sheetOpen.value = true
  if (detail.value) return
  loading.value = true
  try {
    detail.value = await v110Api.getExtractionDetail(props.logId)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '加载更新明细失败')
  } finally {
    loading.value = false
  }
}

async function revokeBatch() {
  if (revokingBatch.value) return
  const ok = await confirm({
    title: '一键撤销本批自动更新？',
    content: '本批写入的事实、事件、往来和新增身份标签将一并撤回，不影响其他记录。',
    confirmText: '确认撤销',
    danger: true,
  })
  if (!ok) return
  revokingBatch.value = true
  try {
    await v110Api.revokeExtractionBatch(props.logId)
    hidden.value = true
    sheetOpen.value = false
    toast.success('已整批撤销')
    emit('revoked', props.logId)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '撤销失败，请稍后重试')
  } finally {
    revokingBatch.value = false
  }
}

function startEdit(fact: ExtractionFactItem) {
  editingFactId.value = fact.id
  editingText.value = fact.content
}

async function saveEdit(fact: ExtractionFactItem) {
  const next = editingText.value.trim()
  if (!next || next === fact.content) {
    editingFactId.value = null
    return
  }
  busyItemKey.value = `fact-${fact.id}`
  try {
    await v110Api.patchFact(fact.id, { content: next })
    fact.content = next
    editingFactId.value = null
    toast.success('已更正')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    busyItemKey.value = null
  }
}

async function revokeSingle(kind: 'fact' | 'event' | 'ledger', id: number) {
  const key = `${kind}-${id}`
  busyItemKey.value = key
  try {
    if (kind === 'fact') await v110Api.revokeFact(id)
    else if (kind === 'event') await v110Api.revokeEvent(id)
    else await v110Api.revokeLedger(id)

    if (detail.value) {
      if (kind === 'fact') {
        detail.value.facts = detail.value.facts.filter((x) => x.id !== id)
      } else if (kind === 'event') {
        detail.value.events = detail.value.events.filter((x) => x.id !== id)
      } else {
        detail.value.ledgers = detail.value.ledgers.filter((x) => x.id !== id)
      }
    }
    toast.success('已撤销该条')
    if (detail.value && activeTotal.value === 0) {
      hidden.value = true
      sheetOpen.value = false
      emit('revoked', props.logId)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '撤销失败')
  } finally {
    busyItemKey.value = null
  }
}

function dismissBanner() {
  hidden.value = true
  sheetOpen.value = false
  emit('dismissed', props.logId)
}
</script>

<template>
  <div v-if="!hidden && activeTotal > 0" data-testid="auto-update-banner">
    <div
      class="flex items-center justify-between gap-3 rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-3.5 shadow-[var(--shadow-card)]"
      :class="compact ? 'min-h-[38px] py-1.5 text-[12.5px]' : 'min-h-[44px] py-2 text-[13.5px]'"
    >
      <div class="flex min-w-0 items-center gap-2">
        <span
          class="h-2 w-2 shrink-0 rounded-full"
          :class="hasHighRisk ? 'bg-[var(--semantic-warning)]' : 'bg-[var(--accent)]'"
        />
        <span class="truncate text-[var(--text-primary)]">
          AI 已自动更新 <span class="num font-semibold">{{ activeTotal }}</span> 条信息<template
            v-if="personCount && personCount > 1"
          >
            · 涉及 <span class="num">{{ personCount }}</span> 人
          </template>
        </span>
      </div>

      <div class="flex shrink-0 items-center gap-1">
        <button
          type="button"
          class="min-h-[32px] rounded-[8px] px-2.5 font-medium text-[var(--accent)] transition-colors hover:bg-[var(--accent-soft)]"
          data-testid="auto-update-view-btn"
          @click="openDetail"
        >
          查看
        </button>
        <button
          type="button"
          class="inline-flex min-h-[32px] items-center gap-1 rounded-[8px] px-2.5 text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
          :disabled="revokingBatch"
          data-testid="auto-update-undo-btn"
          @click="revokeBatch"
        >
          <KIcon name="undo" :size="13" />
          <span>一键撤销</span>
        </button>
      </div>
    </div>

    <KSheet
      v-model:open="sheetOpen"
      title="自动更新明细"
      description="AI 已直接写入档案；有误可随时行内编辑或单条撤销。"
    >
      <div v-if="loading" class="py-10 text-center text-[13.5px] text-[var(--text-tertiary)]">
        正在加载本批更新…
      </div>

      <div v-else-if="detail" class="space-y-4">
        <div
          v-if="detail.added_persona_tags.length"
          class="flex flex-wrap items-center gap-1.5 rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3 py-2 text-[12.5px]"
        >
          <span class="text-[var(--text-tertiary)]">同步补充身份</span>
          <span
            v-for="tag in detail.added_persona_tags"
            :key="tag"
            class="rounded-full bg-[var(--bg-surface)] px-2.5 py-0.5 text-[var(--text-primary)]"
          >
            {{ tag }}
          </span>
        </div>

        <div class="divide-y divide-[var(--border-hairline)]">
          <!-- 事实 -->
          <div v-for="fact in activeFacts" :key="`fact-${fact.id}`" class="space-y-2 py-3.5">
            <div class="flex items-center justify-between gap-2">
              <div class="flex items-center gap-1.5">
                <KBadge :tone="fact.category === 'taboo' ? 'seal' : 'mute'">
                  {{ CATEGORY_LABELS[fact.category] ?? fact.category }}
                </KBadge>
                <span
                  v-if="fact.category === 'taboo' || fact.category === 'permanent'"
                  class="text-[11.5px] font-medium text-[var(--semantic-warning)]"
                >
                  高敏感项 · 请留意核对
                </span>
              </div>
              <div class="flex items-center gap-1">
                <button
                  type="button"
                  class="rounded-[6px] px-2 py-1 text-[12px] text-[var(--accent)] hover:bg-[var(--accent-soft)]"
                  @click="startEdit(fact)"
                >
                  编辑
                </button>
                <button
                  type="button"
                  class="rounded-[6px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)]"
                  :disabled="busyItemKey === `fact-${fact.id}`"
                  @click="revokeSingle('fact', fact.id)"
                >
                  撤销
                </button>
                <button
                  type="button"
                  class="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                  title="报错"
                  @click="
                    emit('report', {
                      rawInput: fact.evidence || fact.content,
                      rawOutput: fact.content,
                    })
                  "
                >
                  <KIcon name="thumbsDown" :size="13" />
                </button>
              </div>
            </div>

            <div v-if="editingFactId === fact.id" class="flex items-center gap-2">
              <div class="min-w-0 flex-1">
                <KInput v-model="editingText" @keydown.enter="saveEdit(fact)" />
              </div>
              <KButton size="sm" variant="primary" @click="saveEdit(fact)">保存</KButton>
              <KButton size="sm" variant="text" @click="editingFactId = null">取消</KButton>
            </div>
            <p v-else class="text-[14.5px] leading-relaxed text-[var(--text-primary)]">
              {{ fact.content }}
            </p>
            <p
              v-if="fact.evidence"
              class="rounded-[8px] bg-[var(--bg-grouped)] px-2.5 py-1.5 text-[12px] text-[var(--text-secondary)]"
            >
              依据：{{ fact.evidence }}
            </p>
          </div>

          <!-- 事件 -->
          <div v-for="ev in activeEvents" :key="`event-${ev.id}`" class="py-3.5">
            <div class="flex items-center justify-between gap-2">
              <KBadge tone="mute">事件 · {{ ev.occurs_on }}</KBadge>
              <button
                type="button"
                class="rounded-[6px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)]"
                :disabled="busyItemKey === `event-${ev.id}`"
                @click="revokeSingle('event', ev.id)"
              >
                撤销
              </button>
            </div>
            <p class="mt-1.5 text-[14.5px] text-[var(--text-primary)]">{{ ev.title }}</p>
          </div>

          <!-- 往来 -->
          <div v-for="ld in activeLedgers" :key="`ledger-${ld.id}`" class="py-3.5">
            <div class="flex items-center justify-between gap-2">
              <KBadge tone="ochre">往来 · ¥{{ ld.amount }}</KBadge>
              <button
                type="button"
                class="rounded-[6px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)]"
                :disabled="busyItemKey === `ledger-${ld.id}`"
                @click="revokeSingle('ledger', ld.id)"
              >
                撤销
              </button>
            </div>
            <p class="mt-1.5 text-[14.5px] text-[var(--text-primary)]">
              {{ ld.note || `${ld.kind} · ${ld.occurred_at}` }}
            </p>
          </div>
        </div>
      </div>

      <template #footer>
        <KButton
          variant="line"
          class="flex-1 !text-[var(--semantic-urgent)]"
          :loading="revokingBatch"
          @click="revokeBatch"
        >
          撤销本批（{{ activeTotal }} 条）
        </KButton>
        <KButton variant="primary" class="flex-1" @click="dismissBanner">知道了</KButton>
      </template>
    </KSheet>
  </div>
</template>
