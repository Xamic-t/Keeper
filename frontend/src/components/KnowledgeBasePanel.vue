<script setup lang="ts">
/**
 * 私有知识库上传与混合语义检索面板（v1.2.0 · Apple HIG / Keeper 档案风）。
 *
 * 克制设计：
 *  - 分隔线代替层叠卡片、无渐变发光、单主按钮墨色；
 *  - 印章红仅用于禁忌门禁提示与删除二次确认；
 *  - 列表上传/删除后本地原地更新，不触发全量重排跳动。
 */
import { computed, onMounted, ref } from 'vue'

import {
  type KnowledgeDocItem,
  type KnowledgeDocType,
  type KnowledgeSearchOut,
  v120Api,
} from '@/api/v120'
import { formatBytes } from '@/lib/adminFormat'
import { KBadge, KSpinner, useToast } from '@/ui'

const props = withDefaults(
  defineProps<{
    personId?: number
  }>(),
  {
    personId: undefined,
  },
)

const toast = useToast()

const DOC_TYPE_OPTIONS: Array<{ value: KnowledgeDocType; label: string }> = [
  { value: 'markdown', label: 'Markdown' },
  { value: 'txt', label: '纯文本 TXT' },
  { value: 'csv', label: '表格 CSV' },
  { value: 'pdf', label: 'PDF 文档' },
]

const DOC_TYPE_LABELS: Record<string, string> = {
  markdown: 'Markdown',
  txt: '纯文本 TXT',
  csv: '表格 CSV',
  pdf: 'PDF 文档',
}

// 文档清单状态
const docs = ref<KnowledgeDocItem[]>([])
const loadingDocs = ref(true)
const docsError = ref('')
const deletingId = ref<number | null>(null)
const pendingDeleteId = ref<number | null>(null)

// 上传表单状态
const showUpload = ref(false)
const uploadTitle = ref('')
const uploadType = ref<KnowledgeDocType>('markdown')
const uploadContent = ref('')
const selectedFile = ref<File | null>(null)
const uploading = ref(false)

// 语义检索状态
const searchQuery = ref('')
const searchType = ref<KnowledgeDocType | ''>('')
const searching = ref(false)
const searchResult = ref<KnowledgeSearchOut | null>(null)
const searchError = ref('')

const totalChunks = computed(() => docs.value.reduce((sum, d) => sum + (d.chunk_count || 0), 0))
const totalBytes = computed(() => docs.value.reduce((sum, d) => sum + (d.byte_size || 0), 0))

const canSubmitUpload = computed(() => {
  if (uploading.value) return false
  if (selectedFile.value) return Boolean(uploadTitle.value.trim() || selectedFile.value.name)
  return Boolean(uploadTitle.value.trim() && uploadContent.value.trim())
})

function docTypeLabel(raw: string): string {
  return DOC_TYPE_LABELS[raw] ?? raw
}

async function loadDocs() {
  loadingDocs.value = true
  docsError.value = ''
  try {
    docs.value = await v120Api.listKnowledgeDocs()
  } catch (err) {
    docsError.value = err instanceof Error ? err.message : '知识库文档列表加载失败'
  } finally {
    loadingDocs.value = false
  }
}

function inferDocType(filename: string): KnowledgeDocType | null {
  const lower = filename.toLowerCase()
  if (lower.endsWith('.md') || lower.endsWith('.markdown')) return 'markdown'
  if (lower.endsWith('.csv')) return 'csv'
  if (lower.endsWith('.pdf')) return 'pdf'
  if (lower.endsWith('.txt')) return 'txt'
  return null
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  selectedFile.value = file
  if (file) {
    if (!uploadTitle.value.trim()) {
      uploadTitle.value = file.name.replace(/\.[^.]+$/, '')
    }
    const inferred = inferDocType(file.name)
    if (inferred) uploadType.value = inferred
  }
}

async function submitUpload() {
  if (!canSubmitUpload.value) return
  uploading.value = true
  try {
    let created: KnowledgeDocItem
    if (selectedFile.value) {
      const form = new FormData()
      form.append('file', selectedFile.value)
      form.append('title', uploadTitle.value.trim() || selectedFile.value.name)
      form.append('doc_type', uploadType.value)
      created = await v120Api.uploadKnowledgeDoc(form)
    } else {
      created = await v120Api.uploadKnowledgeDoc({
        title: uploadTitle.value.trim(),
        doc_type: uploadType.value,
        content: uploadContent.value.trim(),
      })
    }
    docs.value = [created, ...docs.value]
    uploadTitle.value = ''
    uploadContent.value = ''
    selectedFile.value = null
    showUpload.value = false
    toast.success(`已入库「${created.title}」（${created.chunk_count} 个片段）`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '文档上传入库失败')
  } finally {
    uploading.value = false
  }
}

async function confirmDelete(doc: KnowledgeDocItem) {
  if (pendingDeleteId.value !== doc.id) {
    pendingDeleteId.value = doc.id
    return
  }
  deletingId.value = doc.id
  try {
    await v120Api.deleteKnowledgeDoc(doc.id)
    docs.value = docs.value.filter((d) => d.id !== doc.id)
    pendingDeleteId.value = null
    toast.success(`已移除「${doc.title}」`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '删除文档失败')
  } finally {
    deletingId.value = null
  }
}

async function runSearch() {
  const q = searchQuery.value.trim()
  if (!q || searching.value) return
  searching.value = true
  searchError.value = ''
  try {
    searchResult.value = await v120Api.searchKnowledgeBase({
      query: q,
      limit: 5,
      doc_type: searchType.value || undefined,
      person_id: props.personId,
    })
  } catch (err) {
    searchError.value = err instanceof Error ? err.message : '语义检索失败'
  } finally {
    searching.value = false
  }
}

onMounted(() => {
  void loadDocs()
})
</script>

<template>
  <section class="kb-panel" data-testid="knowledge-base-panel">
    <!-- 页头与统计摘要 -->
    <header class="kb-header">
      <div>
        <h2 class="kb-title">私有知识库</h2>
        <p class="kb-meta num">
          {{ docs.length }} 份文档 · {{ totalChunks }} 个检索片段 · {{ formatBytes(totalBytes) }}
        </p>
      </div>
      <button
        type="button"
        class="btn-ink"
        data-testid="kb-toggle-upload"
        @click="showUpload = !showUpload"
      >
        {{ showUpload ? '收起录入' : '录入资料' }}
      </button>
    </header>

    <!-- 折叠式上传/粘贴表单 -->
    <form
      v-if="showUpload"
      class="kb-upload-box"
      data-testid="kb-upload-form"
      @submit.prevent="submitUpload"
    >
      <div class="upload-row">
        <label class="kb-field">
          <span>文档标题</span>
          <input
            v-model="uploadTitle"
            type="text"
            placeholder="例如：2026 茶礼选品与报价备忘"
            data-testid="kb-title-input"
          />
        </label>
        <label class="kb-field kb-field-narrow">
          <span>分类</span>
          <select v-model="uploadType" data-testid="kb-type-select">
            <option v-for="opt in DOC_TYPE_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </label>
      </div>

      <div class="upload-row">
        <label class="kb-field">
          <span>上传文件（支持 Markdown / TXT / CSV / PDF）</span>
          <input
            type="file"
            accept=".md,.markdown,.txt,.csv,.pdf"
            data-testid="kb-file-input"
            @change="onFileChange"
          />
        </label>
      </div>

      <label v-if="!selectedFile" class="kb-field">
        <span>或直接粘贴正文（按标题层级自动切块）</span>
        <textarea
          v-model="uploadContent"
          rows="5"
          placeholder="# 标题&#10;支持粘贴话术、价目表或礼仪要点，系统按章节路径建立双路检索索引…"
          data-testid="kb-content-textarea"
        />
      </label>

      <div class="upload-actions">
        <span v-if="selectedFile" class="file-hint num">
          已选文件：{{ selectedFile.name }}（{{ formatBytes(selectedFile.size) }}）
        </span>
        <div class="btn-group">
          <button type="button" class="btn-ghost" @click="showUpload = false">取消</button>
          <button
            type="submit"
            class="btn-ink"
            data-testid="kb-submit-upload"
            :disabled="!canSubmitUpload"
          >
            {{ uploading ? '切块入库中…' : '确认入库' }}
          </button>
        </div>
      </div>
    </form>

    <!-- 混合语义检索区 -->
    <form class="kb-search-bar" @submit.prevent="runSearch">
      <input
        v-model="searchQuery"
        type="search"
        class="kb-search-input"
        placeholder="输入问题或关键词，跨文档混合检索权威片段…"
        data-testid="kb-search-input"
      />
      <select v-model="searchType" class="kb-filter-select" aria-label="文档分类过滤">
        <option value="">全部分类</option>
        <option v-for="opt in DOC_TYPE_OPTIONS" :key="opt.value" :value="opt.value">
          {{ opt.label }}
        </option>
      </select>
      <button
        type="submit"
        class="btn-ghost"
        data-testid="kb-search-btn"
        :disabled="searching || !searchQuery.trim()"
      >
        {{ searching ? '检索中…' : '检索' }}
      </button>
    </form>

    <div v-if="searchError" class="kb-error">{{ searchError }}</div>

    <!-- 检索命中结果 -->
    <div v-if="searchResult" class="kb-results" data-testid="kb-search-results">
      <div class="results-head">
        <span class="results-count num">
          命中 {{ searchResult.items.length }} 条相关片段
        </span>
        <KBadge v-if="searchResult.gate_stats.blocked_taboo > 0" tone="seal">
          禁忌门禁已过滤 {{ searchResult.gate_stats.blocked_taboo }} 条
        </KBadge>
      </div>

      <div v-if="searchResult.items.length === 0" class="kb-empty">
        未找到高相关片段，请换个关键词或补充对应文档。
      </div>
      <ul v-else class="hit-list">
        <li v-for="hit in searchResult.items" :key="hit.id" class="hit-item">
          <div class="hit-top">
            <span class="hit-path">
              {{ hit.doc_title }}
              <template v-if="hit.heading_path"> · {{ hit.heading_path }}</template>
            </span>
            <span class="hit-score num">相关度 {{ (hit.score * 100).toFixed(0) }}%</span>
          </div>
          <p class="hit-content">{{ hit.content }}</p>
        </li>
      </ul>
    </div>

    <!-- 已入库文档清单 -->
    <div class="kb-docs-section">
      <div class="section-label">已入库文档</div>

      <div v-if="loadingDocs" class="kb-state">
        <KSpinner />
        <span>正在读取私有知识库…</span>
      </div>
      <div v-else-if="docsError" class="kb-error">{{ docsError }}</div>
      <div v-else-if="docs.length === 0" class="kb-empty">
        尚未录入私有资料。点击右上角「录入资料」上传话术手册或产品目录。
      </div>

      <ul v-else class="doc-list" data-testid="kb-doc-list">
        <li v-for="doc in docs" :key="doc.id" class="doc-row" :data-testid="`kb-doc-${doc.id}`">
          <div class="doc-info">
            <div class="doc-title-line">
              <span class="doc-title">{{ doc.title }}</span>
              <KBadge tone="mute">{{ docTypeLabel(doc.doc_type) }}</KBadge>
            </div>
            <div class="doc-sub num">
              {{ doc.chunk_count }} 片段 · {{ formatBytes(doc.byte_size) }}
              <template v-if="doc.source_filename"> · {{ doc.source_filename }}</template>
            </div>
          </div>
          <div class="doc-actions">
            <button
              type="button"
              class="btn-delete"
              :class="{ confirm: pendingDeleteId === doc.id }"
              :disabled="deletingId === doc.id"
              :data-testid="`kb-delete-${doc.id}`"
              @click="confirmDelete(doc)"
            >
              {{
                deletingId === doc.id
                  ? '删除中…'
                  : pendingDeleteId === doc.id
                    ? '确认删除'
                    : '移除'
              }}
            </button>
          </div>
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.kb-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  color: var(--text-primary, #1d1915);
}

.kb-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.12));
}

.kb-title {
  margin: 0;
  font-family: var(--font-serif, serif);
  font-size: 20px;
  font-weight: 600;
  letter-spacing: -0.01em;
}

.kb-meta {
  margin: 4px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary, #958c81);
}

.btn-ink {
  padding: 8px 14px;
  border: none;
  border-radius: 4px;
  background: var(--text-primary, #1d1915);
  color: var(--bg-canvas, #f6f4ef);
  font-size: 13px;
  font-weight: 600;
}

.btn-ink:disabled {
  opacity: 0.45;
}

.btn-ghost {
  padding: 7px 12px;
  border: 1px solid var(--border-strong, rgba(29, 25, 21, 0.2));
  border-radius: 4px;
  background: transparent;
  color: var(--text-primary, #1d1915);
  font-size: 13px;
  font-weight: 500;
}

.kb-upload-box {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  background: var(--bg-grouped, #eeebe4);
  border-radius: 4px;
}

.upload-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}

.kb-field {
  flex: 1 1 220px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--text-secondary, #5b544c);
}

.kb-field-narrow {
  flex: 0 1 160px;
}

.kb-field input,
.kb-field select,
.kb-field textarea {
  padding: 8px 10px;
  border: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.16));
  border-radius: 4px;
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1915);
  font-size: 13.5px;
}

.upload-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.file-hint {
  font-size: 12px;
  color: var(--text-secondary, #5b544c);
}

.btn-group {
  display: flex;
  gap: 8px;
  margin-left: auto;
}

.kb-search-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.kb-search-input {
  flex: 1 1 240px;
  padding: 8px 10px;
  border: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.16));
  border-radius: 4px;
  background: var(--bg-surface, #ffffff);
  font-size: 13.5px;
}

.kb-filter-select {
  padding: 8px 10px;
  border: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.16));
  border-radius: 4px;
  background: var(--bg-surface, #ffffff);
  font-size: 13px;
}

.kb-results {
  border-top: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.12));
  padding-top: 12px;
}

.results-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.results-count,
.section-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-tertiary, #958c81);
  letter-spacing: 0.02em;
}

.hit-list,
.doc-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.hit-item {
  padding: 10px 0;
  border-bottom: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.1));
}

.hit-top {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--text-secondary, #5b544c);
  margin-bottom: 4px;
}

.hit-path {
  font-weight: 600;
}

.hit-score {
  color: var(--text-tertiary, #958c81);
}

.hit-content {
  margin: 0;
  font-size: 13.5px;
  line-height: 1.55;
  white-space: pre-wrap;
}

.kb-docs-section {
  border-top: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.12));
  padding-top: 12px;
}

.doc-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 11px 0;
  border-bottom: 1px solid var(--border-hairline, rgba(29, 25, 21, 0.1));
}

.doc-title-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.doc-title {
  font-family: var(--font-serif, serif);
  font-size: 15px;
  font-weight: 600;
}

.doc-sub {
  margin-top: 3px;
  font-size: 12px;
  color: var(--text-tertiary, #958c81);
}

.btn-delete {
  padding: 4px 8px;
  border: none;
  background: transparent;
  font-size: 12.5px;
  color: var(--text-tertiary, #958c81);
}

.btn-delete.confirm {
  color: var(--semantic-urgent, #b3322a);
  font-weight: 600;
}

.kb-state,
.kb-empty,
.kb-error {
  padding: 16px 0;
  font-size: 13px;
  color: var(--text-tertiary, #958c81);
  display: flex;
  align-items: center;
  gap: 8px;
}

.kb-error {
  color: var(--semantic-urgent, #b3322a);
}

.num {
  font-variant-numeric: tabular-nums;
}
</style>
