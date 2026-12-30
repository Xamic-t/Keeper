<script setup lang="ts">
import { computed, ref } from 'vue'

import { api, getAuthHeaders, resolveApiUrl } from '@/api/client'
import type {
  Circle,
  PersonImportConfirmOut,
  PersonImportPreviewOut,
  PersonImportRowPreviewOut,
} from '@/api/types'
import { KBadge, KButton, KSelect, KSheet, useToast } from '@/ui'

interface EditableImportRow extends PersonImportRowPreviewOut {
  action: 'create' | 'merge' | 'skip'
}

const open = defineModel<boolean>('open', { required: true })
const emit = defineEmits<{
  imported: [result: PersonImportConfirmOut]
}>()

const toast = useToast()

const step = ref<'upload' | 'review'>('upload')
const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const busy = ref(false)
const confirming = ref(false)
const error = ref('')

const headers = ref<string[]>([])
const mapping = ref<Record<string, string | null>>({})
const rows = ref<EditableImportRow[]>([])
const duplicateCount = ref(0)

const MAPPING_FIELDS: { key: string; label: string }[] = [
  { key: 'nickname', label: '称呼（必填）' },
  { key: 'aliases', label: '别名' },
  { key: 'circle', label: '圈层' },
  { key: 'roles', label: '角色' },
  { key: 'birthday', label: '生日' },
  { key: 'taboo', label: '禁忌' },
  { key: 'budget', label: '预算' },
  { key: 'note', label: '备注' },
]

const headerOptions = computed(() => [
  { label: '— 不导入 —', value: '' },
  ...headers.value.map((h) => ({ label: h, value: h })),
])

const ROLE_LABELS: Record<string, string> = {
  customer: '客户',
  ge_jie: '核心贵人',
  dealer: '渠道伙伴',
  supplier: '供应商',
  decision_maker: '决策人',
  end_user: '终端用户',
}

function formatRoles(roles: string[]): string {
  return roles.map((r) => ROLE_LABELS[r] ?? r).join(' / ')
}

const duplicateSummary = computed(() => {
  const matched = rows.value.filter((r) => r.matched_person_id !== null).length
  const inFile = rows.value.filter((r) => r.matched_person_id === null && Boolean(r.match_reason)).length
  const parts: string[] = []
  if (matched > 0) parts.push(`${matched} 位命中已有档案（默认合并）`)
  if (inFile > 0) parts.push(`${inFile} 行表内重复（默认跳过）`)
  return parts.join('，')
})

const summaryCounts = computed(() => {
  let create = 0
  let merge = 0
  let skip = 0
  for (const row of rows.value) {
    if (row.action === 'create') create += 1
    else if (row.action === 'merge') merge += 1
    else skip += 1
  }
  return { create, merge, skip }
})

function resetState() {
  step.value = 'upload'
  selectedFile.value = null
  headers.value = []
  mapping.value = {}
  rows.value = []
  duplicateCount.value = 0
  error.value = ''
  if (fileInput.value) fileInput.value.value = ''
}

function onFileChange(event: Event) {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  selectedFile.value = file
  error.value = ''
}

async function runPreview(customMapping?: Record<string, string | null>) {
  if (!selectedFile.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const fd = new FormData()
    fd.append('file', selectedFile.value)
    if (customMapping) fd.append('mapping', JSON.stringify(customMapping))
    const data = await api.post<PersonImportPreviewOut>('/persons/import/preview', fd)
    headers.value = data.headers
    mapping.value = { ...data.suggested_mapping }
    duplicateCount.value = data.duplicate_count
    rows.value = data.items.map((item: PersonImportRowPreviewOut) => ({
      ...item,
      action: item.default_action,
    }))
    step.value = 'review'
  } catch (err) {
    error.value = err instanceof Error ? err.message : '表格解析失败，请检查文件格式'
  } finally {
    busy.value = false
  }
}

function updateMapping(key: string, value: string | number | null) {
  const next = { ...mapping.value, [key]: value ? String(value) : null }
  mapping.value = next
  void runPreview(next)
}

function formatBirthday(row: EditableImportRow): string {
  if (row.birthday_type === 'solar' && row.birthday_solar) return row.birthday_solar
  if (row.birthday_type === 'lunar' && row.birthday_lunar) {
    return `农历${row.birthday_lunar.is_leap ? '闰' : ''}${row.birthday_lunar.month}月${row.birthday_lunar.day}日`
  }
  return ''
}

function formatBudget(row: EditableImportRow): string {
  if (row.gift_budget_min && row.gift_budget_max) {
    if (row.gift_budget_min === row.gift_budget_max) return `¥${row.gift_budget_min}`
    return `¥${row.gift_budget_min}–${row.gift_budget_max}`
  }
  return ''
}

function cycleCircle(row: EditableImportRow) {
  row.circle = (row.circle === 'core' ? 'pool' : 'core') as Circle
}

async function confirmAll() {
  if (confirming.value || !rows.value.length) return
  confirming.value = true
  error.value = ''
  try {
    const payload = {
      items: rows.value.map((row) => ({
        action: row.action,
        nickname: row.nickname,
        aliases: row.aliases,
        circle: row.circle,
        roles: row.roles,
        birthday_type: row.birthday_type,
        birthday_solar: row.birthday_solar,
        birthday_lunar: row.birthday_lunar,
        taboo: row.taboo,
        gift_budget_min: row.gift_budget_min,
        gift_budget_max: row.gift_budget_max,
        note: row.note,
        matched_person_id: row.matched_person_id,
      })),
    }
    const res = await api.post<PersonImportConfirmOut>('/persons/import/confirm', payload)
    toast.success(`已导入：新建 ${res.created} 位 · 合并 ${res.merged} 位`)
    emit('imported', res)
    open.value = false
    resetState()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '导入确认失败，请稍后重试'
  } finally {
    confirming.value = false
  }
}

const downloadingTemplate = ref(false)

async function downloadPersonsTemplate() {
  if (downloadingTemplate.value) return
  downloadingTemplate.value = true
  try {
    const response = await fetch(resolveApiUrl('/persons/import/template'), {
      credentials: 'include',
      headers: getAuthHeaders(),
    })
    if (!response.ok) {
      throw new Error(`模板下载失败（HTTP ${response.status}）`)
    }
    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'akra-persons-template.xlsx'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '模板下载失败，请稍后重试')
  } finally {
    downloadingTemplate.value = false
  }
}

function close() {
  open.value = false
  resetState()
}
</script>

<template>
  <KSheet v-model:open="open" title="批量导入老客名单" @update:open="(v) => { if (!v) resetState() }">
    <div class="space-y-4">
      <div
        v-if="error"
        role="alert"
        class="rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13px] text-seal"
      >
        {{ error }}
      </div>

      <!-- 第一步：下载模板与上传文件 -->
      <div v-if="step === 'upload'" class="space-y-4" data-testid="person-import-upload-step">
        <p class="text-[13.5px] leading-relaxed text-ink-2">
          支持上传 <code class="font-mono">.xlsx</code> 或 <code class="font-mono">.csv</code>（≤5MB、≤500 行）。
          系统会自动识别称呼、别名、圈层、角色、生日、禁忌、预算与备注，并与已有档案查重；<strong>所有条目必须经你预览确认后才落库</strong>。
        </p>

        <div class="flex flex-wrap items-center gap-2">
          <button
            type="button"
            class="inline-flex min-h-[44px] items-center rounded-[10px] border border-line px-3.5 text-[13px] font-medium text-ink transition-colors hover:bg-bg-2 disabled:opacity-50"
            :disabled="downloadingTemplate"
            data-testid="person-import-template-link"
            @click="downloadPersonsTemplate"
          >
            {{ downloadingTemplate ? '正在下载模板…' : '下载标准模板 (.xlsx)' }}
          </button>
        </div>

        <label
          class="flex cursor-pointer flex-col items-center justify-center rounded-[12px] border border-dashed border-line-2 bg-bg-2/50 px-4 py-7 text-center transition-colors hover:border-ink-2"
        >
          <input
            ref="fileInput"
            type="file"
            accept=".xlsx,.csv"
            class="sr-only"
            data-testid="person-import-file-input"
            @change="onFileChange"
          />
          <span class="text-[14px] font-medium text-ink">
            {{ selectedFile ? selectedFile.name : '点击选择老客表格（.xlsx / .csv）' }}
          </span>
          <span class="mt-1 text-[12px] text-ink-3">
            上传仅做字段解析与查重预览，不会直接写入档案
          </span>
        </label>
      </div>

      <!-- 第二步：列映射微调 + 逐行人工审核 -->
      <div v-else class="space-y-4" data-testid="person-import-review-step">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-line pb-3 text-[13px]">
          <span class="text-ink">
            共识别 <strong class="num">{{ rows.length }}</strong> 位联系人
            <span v-if="duplicateSummary" class="text-seal">
              · {{ duplicateSummary }}
            </span>
          </span>
          <KButton variant="text" size="sm" @click="step = 'upload'">重选文件</KButton>
        </div>

        <!-- 折叠列映射微调 -->
        <details class="rounded-[10px] border border-line px-3.5 py-2.5 text-[13px]">
          <summary class="cursor-pointer select-none font-medium text-ink-2">
            调整列映射（已自动匹配表头）
          </summary>
          <div class="mt-3 grid grid-cols-2 gap-2.5">
            <div v-for="field in MAPPING_FIELDS" :key="field.key">
              <label class="mb-1 block text-[12px] text-ink-3">{{ field.label }}</label>
              <KSelect
                :model-value="mapping[field.key] ?? ''"
                :options="headerOptions"
                @update:model-value="updateMapping(field.key, $event)"
              />
            </div>
          </div>
        </details>

        <!-- 逐行预览清单 -->
        <div class="max-h-[45vh] divide-y divide-line overflow-y-auto border-t border-b border-line">
          <div
            v-for="row in rows"
            :key="row.row_index"
            class="space-y-1.5 py-3 text-[13px]"
            :class="row.action === 'skip' ? 'opacity-50' : ''"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-serif text-[15px] font-bold text-ink">{{ row.nickname }}</span>
                <button
                  type="button"
                  class="rounded-[6px] border border-line px-1.5 py-0.5 text-[11.5px] text-ink-2 hover:text-ink"
                  @click="cycleCircle(row)"
                >
                  {{ row.circle === 'core' ? '核心圈' : '泛客池' }}
                </button>
                <KBadge v-if="row.matched_person_id" tone="seal">
                  {{ row.match_reason }} → {{ row.matched_nickname }}
                </KBadge>
                <KBadge v-else-if="row.match_reason" tone="ochre">
                  {{ row.match_reason }}
                </KBadge>
              </div>

              <div class="flex items-center gap-1">
                <button
                  type="button"
                  class="rounded-[6px] px-2 py-1 text-[12px] transition-colors"
                  :class="row.action === 'create' ? 'bg-ink text-bg font-medium' : 'text-ink-2 hover:bg-bg-2'"
                  @click="row.action = 'create'"
                >
                  新建
                </button>
                <button
                  v-if="row.matched_person_id"
                  type="button"
                  class="rounded-[6px] px-2 py-1 text-[12px] transition-colors"
                  :class="row.action === 'merge' ? 'bg-seal text-white font-medium' : 'text-ink-2 hover:bg-bg-2'"
                  @click="row.action = 'merge'"
                >
                  合并
                </button>
                <button
                  type="button"
                  class="rounded-[6px] px-2 py-1 text-[12px] transition-colors"
                  :class="row.action === 'skip' ? 'bg-bg-2 text-ink font-medium' : 'text-ink-3 hover:bg-bg-2'"
                  @click="row.action = 'skip'"
                >
                  跳过
                </button>
              </div>
            </div>

            <div class="flex flex-wrap gap-x-3 gap-y-0.5 text-[12px] text-ink-3">
              <span v-if="row.aliases.length">别名：{{ row.aliases.join('、') }}</span>
              <span v-if="row.roles.length">角色：{{ formatRoles(row.roles) }}</span>
              <span v-if="formatBirthday(row)">生日：{{ formatBirthday(row) }}</span>
              <span v-if="formatBudget(row)">预算：{{ formatBudget(row) }}</span>
              <span v-if="row.taboo.length" class="text-seal">禁忌：{{ row.taboo.join('、') }}</span>
            </div>
            <p v-if="row.note" class="truncate text-[12px] text-ink-2">{{ row.note }}</p>
          </div>
        </div>
      </div>
    </div>

    <template #footer>
      <KButton variant="line" class="flex-1" @click="close">取消</KButton>
      <KButton
        v-if="step === 'upload'"
        variant="primary"
        class="flex-1"
        :loading="busy"
        :disabled="!selectedFile || busy"
        data-testid="person-import-preview-btn"
        @click="runPreview()"
      >
        {{ busy ? '解析中…' : '预览并查重' }}
      </KButton>
      <KButton
        v-else
        variant="primary"
        class="flex-1"
        :loading="confirming"
        :disabled="confirming || (summaryCounts.create === 0 && summaryCounts.merge === 0)"
        data-testid="person-import-confirm-btn"
        @click="confirmAll"
      >
        {{
          confirming
            ? '导入中…'
            : `确认导入（新建 ${summaryCounts.create} · 合并 ${summaryCounts.merge}）`
        }}
      </KButton>
    </template>
  </KSheet>
</template>
