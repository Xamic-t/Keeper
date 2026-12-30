<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, getAuthHeaders, resolveApiUrl } from '@/api/client'
import type {
  ProductImportConfirmOut,
  ProductImportPreview,
  ProductImportStageOut,
  ProductOut,
  ProductStatus,
} from '@/api/types'
import KnowledgeBasePanel from '@/components/KnowledgeBasePanel.vue'
import PageHeader from '@/components/PageHeader.vue'
import { useProductsStore } from '@/stores/products'
import {
  KButton,
  KEmpty,
  KIcon,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KSkeleton,
  KSwitch,
  KTextarea,
  useConfirm,
  useToast,
} from '@/ui'

const route = useRoute()
const router = useRouter()
const toast = useToast()
const confirm = useConfirm()
const productsStore = useProductsStore()

const activeTab = ref<'products' | 'knowledge'>('products')
const SECTION_TABS = [
  { value: 'products', label: '产品目录' },
  { value: 'knowledge', label: '私有知识库' },
]

const products = ref<ProductOut[]>(productsStore.listLoaded ? productsStore.items : [])
const loading = ref(!productsStore.listLoaded)
const statusFilter = ref<'all' | ProductStatus>('all')
const downloadingTemplate = ref(false)

async function downloadProductTemplate() {
  if (downloadingTemplate.value) return
  downloadingTemplate.value = true
  try {
    const response = await fetch(resolveApiUrl('/products/import/template'), {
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
    link.download = 'akra-products-template.xlsx'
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
const keyword = ref('')
const busyId = ref<number | null>(null)

// ── 新增 / 编辑抽屉 ──────────────────────────────────────
const editOpen = ref(false)
const editingId = ref<number | null>(null)
const saving = ref(false)
const form = reactive({
  name: '',
  category: '未分类',
  price_min: '',
  price_max: '',
  status: 'active' as ProductStatus,
  selling_points: '',
  scene_tags: '',
  target_audience: '',
  avoid_taboos: '',
})

// ── 4 步 Excel/CSV 导入向导 ──────────────────────────────
const importOpen = ref(false)
const importStep = ref<1 | 2 | 3>(1)
const importFile = ref<File | null>(null)
const importBusy = ref(false)
const importError = ref('')
const preview = ref<ProductImportPreview | null>(null)
const mapping = reactive<Record<string, string>>({
  name: '',
  category: '',
  price: '',
  selling_points: '',
  status: '',
  avoid_taboos: '',
})
const aiEnrich = ref(true)
const staged = ref<ProductImportStageOut | null>(null)

interface ReviewRow {
  pending_id: number
  name: string
  category: string
  price_min: string | null
  price_max: string | null
  status: ProductStatus
  selling_points: string
  scene_tags_text: string
  target_audience: string
  avoid_taboos_text: string
  conflict_product_id: number | null
  conflict_name: string | null
  action: 'confirm' | 'overwrite' | 'skip'
}
const reviewRows = ref<ReviewRow[]>([])

const STATUS_OPTIONS = [
  { value: 'all', label: '全部' },
  { value: 'active', label: '在售' },
  { value: 'seasonal', label: '限定' },
  { value: 'archived', label: '已下架' },
]

const ITEM_STATUS_OPTIONS = [
  { value: 'active', label: '在售' },
  { value: 'seasonal', label: '季节限定' },
  { value: 'archived', label: '已下架' },
]

const STATUS_LABEL: Record<ProductStatus, string> = {
  active: '在售',
  seasonal: '季节限定',
  archived: '已下架',
}

const headerOptions = computed(() => [
  { label: '不映射', value: '' },
  ...(preview.value?.headers ?? []).map((h) => ({ label: h, value: h })),
])

const selectedCount = computed(() => reviewRows.value.filter((r) => r.action !== 'skip').length)

function splitTags(text: string): string[] {
  return text
    .split(/[,，、;；]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

async function load(opts?: { silent?: boolean }) {
  const isDefaultView = statusFilter.value === 'all' && !keyword.value.trim()
  const hasCached = isDefaultView && productsStore.listLoaded
  if (hasCached) products.value = productsStore.items
  if (!opts?.silent && !hasCached) loading.value = true
  try {
    const params = new URLSearchParams()
    if (statusFilter.value !== 'all') params.set('status', statusFilter.value)
    if (keyword.value.trim()) params.set('q', keyword.value.trim())
    const qs = params.toString()
    const payload = await api.raw<{
      data: ProductOut[]
      meta: { total: number; active_count: number }
    }>(`/products${qs ? `?${qs}` : ''}`)
    products.value = payload.data
    if (isDefaultView) {
      productsStore.setListCache(payload.data, payload.meta?.active_count ?? 0)
    } else {
      productsStore.setActiveCount(payload.meta?.active_count ?? 0)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '产品列表加载失败')
  } finally {
    loading.value = false
  }
}

function openAdd() {
  editingId.value = null
  form.name = ''
  form.category = '未分类'
  form.price_min = ''
  form.price_max = ''
  form.status = 'active'
  form.selling_points = ''
  form.scene_tags = ''
  form.target_audience = ''
  form.avoid_taboos = ''
  editOpen.value = true
}

function openEdit(item: ProductOut) {
  editingId.value = item.id
  form.name = item.name
  form.category = item.category
  form.price_min = item.price_min ?? ''
  form.price_max = item.price_max ?? ''
  form.status = item.status
  form.selling_points = item.selling_points ?? ''
  form.scene_tags = item.scene_tags.join('，')
  form.target_audience = item.target_audience ?? ''
  form.avoid_taboos = item.avoid_taboos.join('，')
  editOpen.value = true
}

async function saveProduct() {
  if (!form.name.trim()) {
    toast.warning('请填写产品名称')
    return
  }
  saving.value = true
  try {
    const body = {
      name: form.name.trim(),
      category: form.category.trim() || '未分类',
      price_min: form.price_min.trim() ? Number(form.price_min) : null,
      price_max: form.price_max.trim() ? Number(form.price_max) : null,
      status: form.status,
      selling_points: form.selling_points.trim() || null,
      scene_tags: splitTags(form.scene_tags),
      target_audience: form.target_audience.trim() || null,
      avoid_taboos: splitTags(form.avoid_taboos),
    }
    if (editingId.value) {
      await api.patch(`/products/${editingId.value}`, body)
      toast.success('已更新商品')
    } else {
      await api.post('/products', body)
      toast.success('已添加商品')
    }
    editOpen.value = false
    await load()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    saving.value = false
  }
}

async function quickStatus(item: ProductOut, next: ProductStatus) {
  if (item.status === next) return
  busyId.value = item.id
  try {
    const updated = await api.patch<ProductOut>(`/products/${item.id}`, { status: next })
    const idx = products.value.findIndex((p) => p.id === item.id)
    if (idx >= 0) products.value[idx] = updated
    await productsStore.refresh()
    toast.success(`已切换为「${STATUS_LABEL[next]}」`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '状态切换失败')
  } finally {
    busyId.value = null
  }
}

async function removeProduct(item: ProductOut) {
  const ok = await confirm({
    title: '删除商品',
    content: `确定删除「${item.name}」？关联的客户推品软建议会同步移除。`,
    confirmText: '确认删除',
    danger: true,
  })
  if (!ok) return
  busyId.value = item.id
  try {
    await api.delete(`/products/${item.id}`)
    products.value = products.value.filter((p) => p.id !== item.id)
    await productsStore.refresh()
    toast.success('已删除商品')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '删除失败')
  } finally {
    busyId.value = null
  }
}

// ── Excel 导入流程 ───────────────────────────────────────
function openImport() {
  importStep.value = 1
  importFile.value = null
  importError.value = ''
  preview.value = null
  staged.value = null
  reviewRows.value = []
  aiEnrich.value = true
  importOpen.value = true
}

async function onPickImportFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  importFile.value = file
  importError.value = ''
  importBusy.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    const data = await api.post<ProductImportPreview>('/products/import/preview', fd)
    preview.value = data
    for (const key of Object.keys(mapping)) {
      mapping[key] = data.suggested_mapping[key] ?? ''
    }
    importStep.value = 2
  } catch (err) {
    importError.value = err instanceof Error ? err.message : '表格解析失败'
  } finally {
    importBusy.value = false
  }
}

async function parseAndStage() {
  if (!importFile.value) return
  if (!mapping.name) {
    importError.value = '请先指定「产品名称」列'
    return
  }
  importBusy.value = true
  importError.value = ''
  try {
    const fd = new FormData()
    fd.append('file', importFile.value)
    fd.append('mapping_json', JSON.stringify(mapping))
    fd.append('ai_enrich', String(aiEnrich.value))
    const data = await api.post<ProductImportStageOut>('/products/import/parse', fd, {
      timeoutMs: 120_000,
    })
    staged.value = data
    reviewRows.value = data.items.map((item) => ({
      pending_id: item.id,
      name: item.name,
      category: item.category,
      price_min: item.price_min,
      price_max: item.price_max,
      status: item.status,
      selling_points: item.selling_points ?? '',
      scene_tags_text: item.scene_tags.join('，'),
      target_audience: item.target_audience ?? '',
      avoid_taboos_text: item.avoid_taboos.join('，'),
      conflict_product_id: item.conflict_product_id,
      conflict_name: item.conflict_name,
      action: item.conflict_product_id ? 'overwrite' : 'confirm',
    }))
    importStep.value = 3
  } catch (err) {
    importError.value = err instanceof Error ? err.message : '导入解析失败'
  } finally {
    importBusy.value = false
  }
}

async function confirmImport() {
  if (!staged.value) return
  importBusy.value = true
  importError.value = ''
  try {
    const decisions = reviewRows.value.map((row) => ({
      pending_id: row.pending_id,
      action: row.action,
      name: row.name.trim(),
      category: row.category.trim() || '未分类',
      price_min: row.price_min ? Number(row.price_min) : null,
      price_max: row.price_max ? Number(row.price_max) : null,
      status: row.status,
      selling_points: row.selling_points.trim() || null,
      scene_tags: splitTags(row.scene_tags_text),
      target_audience: row.target_audience.trim() || null,
      avoid_taboos: splitTags(row.avoid_taboos_text),
    }))
    const res = await api.post<ProductImportConfirmOut>(
      `/products/import/${staged.value.batch_id}/confirm`,
      { decisions },
      { timeoutMs: 120_000 },
    )
    toast.success(`导入完成：新增 ${res.created}，覆盖 ${res.updated}，跳过 ${res.skipped}`)
    importOpen.value = false
    if (route.query.review_batch) {
      const nextQuery = { ...route.query }
      delete nextQuery.review_batch
      void router.replace({ query: nextQuery })
    }
    await load()
  } catch (err) {
    importError.value = err instanceof Error ? err.message : '确认入库失败'
  } finally {
    importBusy.value = false
  }
}

async function openReviewBatch(batchId: string) {
  importError.value = ''
  importBusy.value = true
  try {
    const data = await api.get<ProductImportStageOut>(
      `/products/import/${encodeURIComponent(batchId)}`,
    )
    staged.value = data
    reviewRows.value = data.items.map((item) => ({
      pending_id: item.id,
      name: item.name,
      category: item.category,
      price_min: item.price_min,
      price_max: item.price_max,
      status: item.status,
      selling_points: item.selling_points ?? '',
      scene_tags_text: item.scene_tags.join('，'),
      target_audience: item.target_audience ?? '',
      avoid_taboos_text: item.avoid_taboos.join('，'),
      conflict_product_id: item.conflict_product_id,
      conflict_name: item.conflict_name,
      action: item.conflict_product_id ? 'overwrite' : 'confirm',
    }))
    importStep.value = 3
    importOpen.value = true
  } catch (err) {
    toast.info(err instanceof Error ? err.message : '该导入批次已审核完成或不存在')
  } finally {
    importBusy.value = false
  }
}

onMounted(() => {
  if (route.query.tab === 'knowledge') {
    activeTab.value = 'knowledge'
  }
  if (typeof route.query.q === 'string' && route.query.q.trim()) {
    keyword.value = route.query.q.trim()
  }
  void load()
  if (typeof route.query.review_batch === 'string' && route.query.review_batch.trim()) {
    void openReviewBatch(route.query.review_batch.trim())
  }
})
</script>

<template>
  <div class="mx-auto max-w-[820px]">
    <PageHeader
      :title="activeTab === 'knowledge' ? '私有知识库' : '产品'"
      :subtitle="
        activeTab === 'knowledge'
          ? '上传 PDF / Markdown / TXT / CSV 资料，供单客问答与推品安全检索。'
          : productsStore.activeCount > 0
            ? `当前 ${productsStore.activeCount} 件在售/限定商品参与单客推品匹配。`
            : '录入自家商品与成分禁忌后，档案页与助理将自动为你匹配推品与避雷。'
      "
    >
      <template #action>
        <div v-if="activeTab === 'products'" class="flex items-center gap-2">
          <KButton variant="line" size="sm" data-testid="import-excel-btn" @click="openImport">
            导入 Excel
          </KButton>
          <KButton variant="primary" size="sm" data-testid="add-product-btn" @click="openAdd">
            <KIcon name="plus" :size="15" />
            <span>新增单品</span>
          </KButton>
        </div>
      </template>
    </PageHeader>

    <div class="mb-4 max-w-[240px]">
      <KSegmented
        :model-value="activeTab"
        :options="SECTION_TABS"
        data-testid="products-section-tabs"
        @update:model-value="(v) => { activeTab = v === 'knowledge' ? 'knowledge' : 'products' }"
      />
    </div>

    <KnowledgeBasePanel v-if="activeTab === 'knowledge'" />

    <template v-else>
    <!-- 筛选与搜索 -->
    <div v-if="products.length || statusFilter !== 'all' || keyword" class="mb-4 flex flex-wrap items-center gap-2.5">
      <div class="w-full max-w-[280px]">
        <KSegmented
          :model-value="statusFilter"
          :options="STATUS_OPTIONS"
          @update:model-value="(v) => { statusFilter = v as typeof statusFilter; void load() }"
        />
      </div>
      <form class="flex min-w-[200px] flex-1 items-center gap-2" @submit.prevent="load()">
        <label class="flex h-[38px] min-w-0 flex-1 items-center gap-2 rounded-[10px] bg-bg-2 px-3 text-ink-3">
          <KIcon name="search" :size="15" />
          <input
            v-model="keyword"
            type="search"
            placeholder="搜商品名、分类或卖点"
            class="min-w-0 flex-1 border-0 bg-transparent text-[14px] text-ink outline-none placeholder:text-ink-3"
          />
        </label>
        <KButton variant="line" size="sm" type="submit">搜</KButton>
      </form>
    </div>

    <KSkeleton v-if="loading" variant="products" />

    <div v-else-if="products.length" class="k-fade-in divide-y divide-line border-t border-b border-line">
      <div
        v-for="item in products"
        :key="item.id"
        data-testid="product-row"
        class="py-4"
      >
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <div class="min-w-0 flex-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-serif text-[17.5px] font-bold text-ink">{{ item.name }}</span>
              <span class="rounded-[5px] bg-bg-2 px-1.5 py-0.5 text-[11.5px] text-ink-2">
                {{ item.category }}
              </span>
              <span
                v-if="item.price_label"
                class="num text-[13.5px] font-medium text-ink"
              >
                {{ item.price_label }}
              </span>
              <span
                v-if="item.status === 'seasonal'"
                class="rounded-[5px] bg-ochre-soft px-1.5 py-0.5 text-[11px] font-medium text-ochre"
              >
                季节限定
              </span>
              <span
                v-else-if="item.status === 'archived'"
                class="rounded-[5px] bg-bg-2 px-1.5 py-0.5 text-[11px] text-ink-3"
              >
                已下架
              </span>
            </div>
            <p v-if="item.selling_points" class="mt-1 text-[13.5px] leading-relaxed text-ink-2">
              {{ item.selling_points }}
            </p>
            <div class="mt-2 flex flex-wrap items-center gap-1.5 text-[11.5px]">
              <span
                v-for="tag in item.scene_tags"
                :key="`s-${tag}`"
                class="rounded-[5px] border border-line px-1.5 py-0.5 text-ink-2"
              >
                {{ tag }}
              </span>
              <span
                v-for="taboo in item.avoid_taboos"
                :key="`t-${taboo}`"
                class="rounded-[5px] bg-seal-soft px-1.5 py-0.5 font-medium text-seal"
              >
                忌·{{ taboo }}
              </span>
            </div>
          </div>

          <div class="flex shrink-0 items-center gap-2">
            <KSelect
              :model-value="item.status"
              :options="ITEM_STATUS_OPTIONS"
              :disabled="busyId === item.id"
              @update:model-value="(v) => quickStatus(item, String(v) as ProductStatus)"
            />
            <KButton variant="text" size="sm" @click="openEdit(item)">编辑</KButton>
            <KButton
              variant="text"
              size="sm"
              class="!text-seal"
              :disabled="busyId === item.id"
              @click="removeProduct(item)"
            >
              删
            </KButton>
          </div>
        </div>
      </div>
    </div>

    <KEmpty
      v-else
      title="还没有录入商品"
      description="支持一键导入 Excel / CSV 商品表或手动添加单品；录入后推品自动避开客户禁忌。"
      class="py-14"
    >
      <template #action>
        <div class="mt-4 flex justify-center gap-2.5">
          <KButton variant="primary" size="sm" @click="openImport">导入 Excel 商品表</KButton>
          <KButton variant="line" size="sm" @click="openAdd">手动添加单品</KButton>
        </div>
      </template>
    </KEmpty>

    <!-- 单品新增/编辑抽屉 -->
    <KSheet v-model:open="editOpen" :title="editingId ? '编辑商品' : '新增单品'">
      <form id="product-form" class="space-y-3.5" @submit.prevent="saveProduct">
        <KInput v-model="form.name" label="产品名称" placeholder="如：低糖核桃全麦欧包" maxlength="100" />
        <div class="grid grid-cols-2 gap-2.5">
          <KInput v-model="form.category" label="商品分类" placeholder="如：日常烘焙" maxlength="50" />
          <div>
            <label class="mb-1.5 block text-[13px] font-medium text-ink-2">售卖状态</label>
            <KSelect
              :model-value="form.status"
              :options="ITEM_STATUS_OPTIONS"
              @update:model-value="(v) => { form.status = String(v) as ProductStatus }"
            />
          </div>
        </div>
        <div class="grid grid-cols-2 gap-2.5">
          <KInput v-model="form.price_min" label="售价 / 最低价（元）" placeholder="68" />
          <KInput v-model="form.price_max" label="最高价（区间选填）" placeholder="可留空" />
        </div>
        <KTextarea
          v-model="form.selling_points"
          label="核心卖点"
          :rows="2"
          placeholder="口感、原料、规格或亮点"
        />
        <KInput
          v-model="form.scene_tags"
          label="适用场景（逗号分隔）"
          placeholder="控糖早餐，企业下午茶，伴手礼"
        />
        <KInput
          v-model="form.target_audience"
          label="适合人群"
          placeholder="如：注重健康的轻食人群、行政采购"
        />
        <KInput
          v-model="form.avoid_taboos"
          label="成分与禁忌标签（避雷关键，逗号分隔）"
          placeholder="含坚果，高糖，含乳制品，含酒精"
        />
      </form>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="editOpen = false">取消</KButton>
        <KButton variant="primary" type="submit" form="product-form" class="flex-1" :loading="saving">
          保存
        </KButton>
      </template>
    </KSheet>

    <!-- 4 步 Excel/CSV 导入向导 -->
    <KSheet v-model:open="importOpen" title="导入 Excel / CSV 商品表">
      <div v-if="importError" role="alert" class="mb-3 rounded-[10px] bg-seal-soft px-3 py-2 text-[13px] text-seal">
        {{ importError }}
      </div>

      <!-- 步骤 1：上传 -->
      <div v-if="importStep === 1" class="space-y-4">
        <p class="text-[13.5px] leading-relaxed text-ink-2">
          支持任意表头的 `.xlsx` 或 `.csv`（单次上限 500 行、5MB）。导入后会先进入人工审核，确认后才正式上架。
        </p>
        <div class="flex flex-wrap items-center gap-3">
          <label class="inline-flex cursor-pointer items-center gap-2 rounded-[10px] bg-ink px-4 py-2.5 text-[14px] font-medium text-bg hover:opacity-90">
            <span>{{ importBusy ? '解析中…' : '选择 Excel / CSV 文件' }}</span>
            <input type="file" accept=".xlsx,.csv" class="hidden" :disabled="importBusy" @change="onPickImportFile" />
          </label>
          <button
            type="button"
            class="min-h-[44px] text-[13.5px] text-ink-2 underline underline-offset-4 hover:text-ink disabled:opacity-50"
            :disabled="downloadingTemplate"
            data-testid="product-import-template-btn"
            @click="downloadProductTemplate"
          >
            {{ downloadingTemplate ? '正在下载模板…' : '下载 3 行标准模板 (.xlsx)' }}
          </button>
        </div>
      </div>

      <!-- 步骤 2：列映射预览 -->
      <div v-else-if="importStep === 2 && preview" class="space-y-4">
        <p class="text-[13px] text-ink-2">
          识别到 <strong class="num text-ink">{{ preview.total_rows }}</strong> 行商品，确认列对应关系：
        </p>
        <div class="grid grid-cols-2 gap-2.5">
          <div>
            <label class="mb-1 block text-[12px] text-ink-2">产品名称（必填）</label>
            <KSelect :model-value="mapping.name" :options="headerOptions" @update:model-value="(v) => { mapping.name = String(v ?? '') }" />
          </div>
          <div>
            <label class="mb-1 block text-[12px] text-ink-2">商品分类</label>
            <KSelect :model-value="mapping.category" :options="headerOptions" @update:model-value="(v) => { mapping.category = String(v ?? '') }" />
          </div>
          <div>
            <label class="mb-1 block text-[12px] text-ink-2">价格 / 区间</label>
            <KSelect :model-value="mapping.price" :options="headerOptions" @update:model-value="(v) => { mapping.price = String(v ?? '') }" />
          </div>
          <div>
            <label class="mb-1 block text-[12px] text-ink-2">核心卖点</label>
            <KSelect :model-value="mapping.selling_points" :options="headerOptions" @update:model-value="(v) => { mapping.selling_points = String(v ?? '') }" />
          </div>
          <div>
            <label class="mb-1 block text-[12px] text-ink-2">售卖状态</label>
            <KSelect :model-value="mapping.status" :options="headerOptions" @update:model-value="(v) => { mapping.status = String(v ?? '') }" />
          </div>
          <div>
            <label class="mb-1 block text-[12px] text-ink-2">成分与禁忌标签</label>
            <KSelect :model-value="mapping.avoid_taboos" :options="headerOptions" @update:model-value="(v) => { mapping.avoid_taboos = String(v ?? '') }" />
          </div>
        </div>

        <div class="flex items-center justify-between rounded-[10px] bg-bg-2 px-3 py-2.5">
          <div class="pr-3 text-[12.5px] text-ink-2">
            导入时由 AI 自动补全适用场景与成分禁忌标签
          </div>
          <KSwitch v-model="aiEnrich" />
        </div>

        <div class="overflow-x-auto rounded-[10px] border border-line text-[12px]">
          <table class="w-full border-collapse text-left">
            <thead>
              <tr class="border-b border-line bg-bg-2 text-ink-2">
                <th v-for="h in preview.headers" :key="h" class="px-2.5 py-1.5 font-medium">{{ h }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, rIdx) in preview.sample_rows" :key="rIdx" class="border-b border-line last:border-b-0">
                <td v-for="(cell, cIdx) in row" :key="cIdx" class="px-2.5 py-1.5 text-ink">{{ cell }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 步骤 3：人工审核确认闸门 -->
      <div v-else-if="importStep === 3 && staged" class="space-y-3">
        <div
          v-if="staged.ai_degraded"
          class="rounded-[10px] bg-ochre-soft px-3 py-2 text-[12.5px] text-ochre"
        >
          AI 标签补全暂时不可用，已保留 Excel 原始字段；你可直接在下方补充成分禁忌标签后确认入库。
        </div>
        <p class="text-[12.5px] text-ink-2">
          请重点核对高亮的<strong class="text-seal">成分禁忌标签</strong>与重名项（已选 {{ selectedCount }} / {{ reviewRows.length }} 条）：
        </p>

        <div class="max-h-[52vh] space-y-3 overflow-y-auto pr-1">
          <div
            v-for="row in reviewRows"
            :key="row.pending_id"
            class="rounded-[10px] border border-line p-3 text-[13px]"
            :class="row.action === 'skip' ? 'opacity-50' : ''"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="font-serif text-[15px] font-bold text-ink">
                {{ row.name }}
                <span v-if="row.conflict_product_id" class="ml-1.5 rounded-[4px] bg-ochre-soft px-1.5 py-0.5 font-sans text-[11px] font-medium text-ochre">
                  已存在重名
                </span>
              </div>
              <div class="flex items-center gap-1.5 text-[12px]">
                <template v-if="row.conflict_product_id">
                  <button
                    type="button"
                    class="rounded-[6px] border px-2 py-0.5"
                    :class="row.action === 'overwrite' ? 'border-ink bg-ink text-bg' : 'border-line text-ink-2'"
                    @click="row.action = 'overwrite'"
                  >
                    覆盖更新
                  </button>
                  <button
                    type="button"
                    class="rounded-[6px] border px-2 py-0.5"
                    :class="row.action === 'skip' ? 'border-ink bg-ink text-bg' : 'border-line text-ink-2'"
                    @click="row.action = 'skip'"
                  >
                    跳过保留原样
                  </button>
                </template>
                <template v-else>
                  <button
                    type="button"
                    class="rounded-[6px] border px-2 py-0.5"
                    :class="row.action === 'confirm' ? 'border-ink bg-ink text-bg' : 'border-line text-ink-2'"
                    @click="row.action = 'confirm'"
                  >
                    入库
                  </button>
                  <button
                    type="button"
                    class="rounded-[6px] border px-2 py-0.5"
                    :class="row.action === 'skip' ? 'border-ink bg-ink text-bg' : 'border-line text-ink-2'"
                    @click="row.action = 'skip'"
                  >
                    剔除
                  </button>
                </template>
              </div>
            </div>

            <div class="mt-2 grid grid-cols-2 gap-2">
              <KInput v-model="row.category" label="分类" />
              <KInput v-model="row.avoid_taboos_text" label="成分与禁忌（重点核对）" placeholder="如：含坚果，高糖" />
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <KButton variant="line" class="flex-1" @click="importOpen = false">取消</KButton>
        <KButton
          v-if="importStep === 2"
          variant="primary"
          class="flex-1"
          :loading="importBusy"
          @click="parseAndStage"
        >
          解析并进入审核
        </KButton>
        <KButton
          v-else-if="importStep === 3"
          variant="seal"
          class="flex-1"
          :loading="importBusy"
          :disabled="selectedCount === 0"
          @click="confirmImport"
        >
          确认入库 ({{ selectedCount }})
        </KButton>
      </template>
    </KSheet>
    </template>
  </div>
</template>
