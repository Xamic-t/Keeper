<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type {
  FactOut,
  InferredPreferenceOut,
  LedgerOut,
  PersonDetail,
  PersonEventOut,
  PersonListItem,
  PersonTagOut,
  ProfileFieldOut,
  TemperatureOut,
} from '@/api/types'
import { v110Api } from '@/api/v110'
import {
  type EpisodicMemoryItem,
  type MemoryFactItem,
  type PersonMemoryLayers,
  type PersonRelationItem,
  v120Api,
} from '@/api/v120'
import AutoUpdateBanner from '@/components/AutoUpdateBanner.vue'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import type { LightboxImage } from '@/components/ImageLightbox.vue'
import PersonsListPane from '@/components/PersonsListPane.vue'
import PersonaTagPills from '@/components/person/PersonaTagPills.vue'
import PersonRecommendSection from '@/components/person/PersonRecommendSection.vue'
import PersonTemperatureCard from '@/components/person/PersonTemperatureCard.vue'
import { useProductsStore } from '@/stores/products'
import {
  KBadge,
  KButton,
  KEmpty,
  KIcon,
  KIconButton,
  KInput,
  KMenu,
  KSegmented,
  KSelect,
  KSheet,
  KSpinner,
  KTabs,
  KTag,
  KTextarea,
  SealMark,
  useConfirm,
  useToast,
  type MenuItem,
  type TabItem,
} from '@/ui'

const ImageLightbox = defineAsyncComponent(() => import('@/components/ImageLightbox.vue'))
const PersonEditSheet = defineAsyncComponent(
  () => import('@/components/person/PersonEditSheet.vue'),
)
const PersonLedgerSheet = defineAsyncComponent(
  () => import('@/components/person/PersonLedgerSheet.vue'),
)
const FollowupScriptSheet = defineAsyncComponent(
  () => import('@/components/person/FollowupScriptSheet.vue'),
)

interface TimelineItem {
  at: string
  precision: 'minute' | 'day' | string
  kind: string
  title: string
  detail: string | null
  amount: string | null
  direction: string | null
}

const route = useRoute()
const router = useRouter()
const toast = useToast()
const confirm = useConfirm()
const productsStore = useProductsStore()

const personId = computed(() => Number(route.params.id))
const listPaneRef = ref<InstanceType<typeof PersonsListPane> | null>(null)

const detail = ref<PersonDetail | null>(null)
const facts = ref<FactOut[]>([])
const memoryLayers = ref<PersonMemoryLayers | null>(null)
const relations = ref<PersonRelationItem[]>([])
const allPersons = ref<PersonListItem[]>([])
const inferredPrefs = ref<InferredPreferenceOut[]>([])
const matchingPrefs = ref(false)
const poolMatchTriggered = ref(false)
const highlightedFactId = ref<number | null>(null)
const profileFields = ref<ProfileFieldOut[]>([])
const ledger = ref<LedgerOut[]>([])
const events = ref<PersonEventOut[]>([])
const temperature = ref<TemperatureOut | null>(null)
const timeline = ref<TimelineItem[]>([])

const loading = ref(true)
const rewriting = ref(false)
const saving = ref(false)
const tagBusy = ref(false)
const ptab = ref<'timeline' | 'ledger' | 'relations'>('timeline')
const loadedLedger = ref(false)
const loadedEvents = ref(false)
const loadedRelations = ref(false)
const profileFieldsLoaded = ref(false)
const showSuperseded = ref(false)

const isDesktop = ref(
  typeof window !== 'undefined' ? window.matchMedia('(min-width: 900px)').matches : true,
)
let desktopMql: MediaQueryList | null = null
const onDesktopMqlChange = (ev: MediaQueryListEvent) => {
  isDesktop.value = ev.matches
}

const expandedFacts = ref<Set<number>>(new Set())
const factLightboxOpen = ref(false)
const factLightboxMounted = ref(false)
const factLightboxIndex = ref(0)

const factLightboxImages = computed<LightboxImage[]>(() => {
  const seen = new Map<string, LightboxImage>()
  for (const fact of facts.value) {
    if (fact.thumb_url && !seen.has(fact.thumb_url)) {
      seen.set(fact.thumb_url, {
        id: fact.raw_input_id ?? fact.id,
        url: fact.thumb_url,
        title: fact.content,
      })
    }
  }
  return [...seen.values()]
})

function openFactLightbox(url: string) {
  const idx = factLightboxImages.value.findIndex((img) => img.url === url)
  if (idx >= 0) {
    factLightboxMounted.value = true
    factLightboxIndex.value = idx
    factLightboxOpen.value = true
  }
}

// ── 抽屉 / 编辑状态 ─────────────────────────────────────────
const editSheetOpen = ref(false)
const editSheetMounted = ref(false)
const ledgerSheetOpen = ref(false)
const ledgerSheetMounted = ref(false)
const followupSheetOpen = ref(false)
const followupSheetMounted = ref(false)
const manualFactOpen = ref(false)
const reminderSheetOpen = ref(false)
const relationSheetOpen = ref(false)
const showTagAdder = ref(false)
const editingFactId = ref<number | null>(null)
const badCaseOpen = ref(false)
const badCaseTarget = ref({
  rawInput: '',
  rawOutput: '',
  sourceChannel: 'extract' as 'extract' | 'recommend',
})
const dismissedLogIds = ref<Set<number>>(new Set())

const latestFactBatch = computed(() => {
  const counts = new Map<number, number>()
  for (const f of facts.value) {
    if (
      f.extraction_log_id &&
      f.status !== 'revoked' &&
      !dismissedLogIds.value.has(f.extraction_log_id)
    ) {
      counts.set(f.extraction_log_id, (counts.get(f.extraction_log_id) ?? 0) + 1)
    }
  }
  const latest = [...counts.entries()].sort((a, b) => b[0] - a[0])[0]
  return latest ? { logId: latest[0], count: latest[1] } : null
})

const personaTagsModel = computed({
  get: () => detail.value?.persona_tags ?? [],
  set: (val: string[]) => {
    if (detail.value) detail.value.persona_tags = val
  },
})

async function revokeFactItem(fact: FactOut) {
  saving.value = true
  try {
    await v110Api.revokeFact(fact.id)
    facts.value = facts.value.filter((f) => f.id !== fact.id)
    toast.success('已撤销该条记忆')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '撤销失败')
  } finally {
    saving.value = false
  }
}

function reportFactBadCase(fact: FactOut) {
  badCaseTarget.value = {
    sourceChannel: 'extract',
    rawInput: fact.evidence || fact.raw_text || fact.content,
    rawOutput: fact.content,
  }
  badCaseOpen.value = true
}

function onAutoBatchRevoked(logId: number) {
  facts.value = facts.value.filter((f) => f.extraction_log_id !== logId)
  dismissedLogIds.value = new Set(dismissedLogIds.value).add(logId)
}

function onAutoBatchDismissed(logId: number) {
  dismissedLogIds.value = new Set(dismissedLogIds.value).add(logId)
}

// ── 表单与常量 ──────────────────────────────────────────────
function localTodayIso() {
  const now = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`
}

const newTag = reactive({ label: '', category: 'custom' as PersonTagOut['category'] })
const factForm = reactive({ content: '', weight: 1 })
const manualFact = reactive({
  content: '',
  category: 'preference' as
    | 'permanent'
    | 'taboo'
    | 'structure'
    | 'preference'
    | 'situation'
    | 'mood',
  layer: 'behavior' as 'meta' | 'behavior' | 'attitude',
})

const reminderForm = reactive({
  kind: 'todo' as 'todo' | 'event',
  title: '',
  date: localTodayIso(),
  detail: '',
})

const relationForm = reactive({
  targetPersonId: null as number | null,
  relationType: 'colleague',
  note: '',
})

const STAGES: Record<string, string> = {
  new: '新识',
  familiar: '熟悉',
  core: '核心',
  cold: '冷淡',
}

// 消费级「人情与往来」语义，兼容后端 enum（gift/tip/payment/order/refund）
const KIND_LABELS: Record<string, string> = {
  gift: '送礼',
  tip: '请客',
  payment: '帮忙',
  order: '订单',
  refund: '其他',
}

const ROLE_LABELS: Record<string, string> = {
  customer: '客户',
  ge_jie: '核心贵人',
  dealer: '渠道伙伴',
  supplier: '供应商',
  decision_maker: '决策人',
  end_user: '终端用户',
}
const roleLabel = (role: string) => ROLE_LABELS[role] ?? role
const rolesText = computed(() =>
  (detail.value?.relationship.roles ?? []).map(roleLabel).join(' · '),
)

const RELATION_TYPE_OPTIONS = [
  { label: '上级 / 领导', value: 'boss' },
  { label: '下属 / 团队', value: 'subordinate' },
  { label: '推荐人 / 介绍人', value: 'referrer' },
  { label: '合作伙伴 / 合伙人', value: 'partner' },
  { label: '同事', value: 'colleague' },
  { label: '家人', value: 'family' },
  { label: '配偶', value: 'spouse' },
  { label: '好友', value: 'friend' },
  { label: '客户', value: 'client' },
  { label: '供应商', value: 'supplier' },
]

const RELATION_TYPE_LABELS: Record<string, string> = {
  boss: '上级',
  subordinate: '下属',
  referrer: '介绍人',
  referred_by: '被介绍人',
  partner: '合作伙伴',
  colleague: '同事',
  family: '家人',
  spouse: '配偶',
  friend: '好友',
  client: '客户',
  supplier: '供应商',
}

const TAG_CATEGORIES = [
  { label: '自定义', value: 'custom' },
  { label: '角色', value: 'role' },
  { label: '职业', value: 'career' },
  { label: '年龄段', value: 'age' },
  { label: '财富层级', value: 'wealth' },
]

const SUBJECT_LABELS: Record<string, string> = {
  personal: '个人',
  company: '企业客户',
  end_user: '终端用户',
  decision_team: '决策团队',
}

const FIELD_LAYERS = [
  { label: '元数据', value: 'meta' },
  { label: '行为', value: 'behavior' },
  { label: '态度', value: 'attitude' },
]

const LAYER_LABELS: Record<string, string> = {
  meta: '元数据',
  behavior: '行为',
  attitude: '态度',
}

const FACT_CATEGORIES = [
  { label: '偏好', value: 'preference' },
  { label: '近况', value: 'situation' },
  { label: '基本', value: 'permanent' },
  { label: '结构', value: 'structure' },
  { label: '情绪', value: 'mood' },
  { label: '禁忌', value: 'taboo' },
]
const FACT_CAT_LABELS: Record<string, string> = {
  ...Object.fromEntries(FACT_CATEGORIES.map((c) => [c.value, c.label])),
  trait: '特质',
  work: '工作',
  family: '家庭',
  goal: '目标',
}

const isPool = computed(() => detail.value?.relationship.circle === 'pool')
const profileValues = computed<Record<string, unknown>>(
  () => (detail.value?.profile as Record<string, unknown>) ?? {},
)

const moreMenuItems = computed<MenuItem[]>(() => [
  { key: 'ingest_for_person', label: '语音 / 截图录入', icon: 'photos' },
  { key: 'add_ledger', label: '记一笔人情往来', icon: 'ledger' },
  {
    key: 'toggle_circle',
    label: isPool.value ? '移入核心圈' : '移回泛客池',
    icon: 'persons',
  },
  { key: 'export_md', label: '导出档案（Markdown）', icon: 'download' },
  { key: 'export_json', label: '导出档案（JSON）', icon: 'download' },
  { key: 'delete', label: '删除这位客户', icon: 'trash', danger: true },
])

const subjectLabel = computed(
  () => SUBJECT_LABELS[detail.value?.subject_type ?? 'personal'] ?? '个人',
)
const stageLabel = computed(() => STAGES[detail.value?.relationship.stage ?? ''] ?? '未知')
const stageIsManual = computed(() => detail.value?.relationship.stage_source === 'manual')

const budgetText = computed(() => {
  const rel = detail.value?.relationship
  if (!rel?.gift_budget_min && !rel?.gift_budget_max) return ''
  return `¥${rel.gift_budget_min ?? '—'} – ${rel.gift_budget_max ?? '—'}`
})

const birthdayText = computed(() => {
  const rel = detail.value?.relationship
  if (!rel) return ''
  if (rel.birthday_type === 'lunar' && rel.birthday_lunar) {
    const { month, day, is_leap } = rel.birthday_lunar
    return month ? `农历${is_leap ? '闰' : ''}${month}月${day}日` : ''
  }
  return rel.birthday_solar ?? ''
})

const personaTags = computed<PersonTagOut[]>(() => detail.value?.person_tags ?? [])

const lastContactText = computed(() => {
  const iso = detail.value?.relationship.last_interaction_at
  if (!iso) return '暂未记录互动'
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return '暂未记录互动'
  const diff = Math.floor((Date.now() - at.getTime()) / 86400000)
  if (diff <= 0) return '今日刚联系'
  if (diff === 1) return '昨天联系'
  return `${diff} 天前联系`
})

// ── 30 秒速览计算属性：整体概括 / 最近动态 / 置顶禁忌 / 核心要点 ──
const overallSummary = computed(() => {
  const s = detail.value?.summary?.trim()
  if (s) return s
  const coreSummary = memoryLayers.value?.core?.summary
  if (typeof coreSummary === 'string' && coreSummary.trim()) return coreSummary.trim()
  return ''
})

interface RecentDynamicRow {
  id: string
  dateLabel: string
  text: string
  topics?: string[]
  source: 'episodic' | 'fact' | 'event' | 'timeline'
}

function shortDate(raw?: string | null): string {
  if (!raw) return '近期'
  const m = raw.match(/(\d{4})-(\d{2})-(\d{2})/)
  if (m) return `${m[2]}-${m[3]}`
  const dt = new Date(raw)
  if (Number.isNaN(dt.getTime())) return '近期'
  return `${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`
}

const recentDynamics = computed<RecentDynamicRow[]>(() => {
  const out: RecentDynamicRow[] = []
  const seenText = new Set<string>()

  const episodes: EpisodicMemoryItem[] = memoryLayers.value?.episodic ?? []
  for (const ep of episodes.slice(0, 2)) {
    const text = ep.summary?.trim()
    if (!text || seenText.has(text)) continue
    seenText.add(text)
    const range =
      ep.period_start && ep.period_end && ep.period_start !== ep.period_end
        ? `${shortDate(ep.period_start)}～${shortDate(ep.period_end)}`
        : shortDate(ep.period_end || ep.period_start)
    out.push({
      id: `ep-${ep.id}`,
      dateLabel: range,
      text,
      topics: (ep.key_topics ?? []).slice(0, 3),
      source: 'episodic',
    })
  }

  // 补充最近的 situation / mood 事实或时间线条目（最多合计 3 条）
  if (out.length < 3) {
    const dynamicFacts = [...facts.value]
      .filter((f) => f.status !== 'revoked' && (f.category === 'situation' || f.category === 'mood'))
      .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''))
    for (const f of dynamicFacts) {
      if (out.length >= 3) break
      const text = f.content.trim()
      if (!text || seenText.has(text)) continue
      seenText.add(text)
      out.push({
        id: `fact-${f.id}`,
        dateLabel: shortDate(f.captured_at || f.created_at),
        text,
        source: 'fact',
      })
    }
  }

  if (out.length < 3) {
    for (const item of timeline.value) {
      if (out.length >= 3) break
      const text = item.title?.trim()
      if (!text || seenText.has(text)) continue
      seenText.add(text)
      out.push({
        id: `tl-${item.at}-${text.slice(0, 12)}`,
        dateLabel: shortDate(item.at),
        text,
        source: 'timeline',
      })
    }
  }

  return out
})

const pinnedTaboos = computed<string[]>(() => {
  const seen = new Set<string>()
  const result: string[] = []
  for (const t of detail.value?.relationship.taboo ?? []) {
    const clean = t.trim()
    if (clean && !seen.has(clean)) {
      seen.add(clean)
      result.push(clean)
    }
  }
  for (const f of facts.value) {
    if (f.category === 'taboo' && f.status !== 'revoked') {
      const clean = f.content.trim()
      if (clean && !seen.has(clean)) {
        seen.add(clean)
        result.push(clean)
      }
    }
  }
  return result
})

const HIGHLIGHT_CATEGORIES = new Set([
  'preference',
  'permanent',
  'structure',
  'situation',
  'trait',
  'family',
  'work',
  'goal',
])

const coreHighlights = computed<FactOut[]>(() => {
  const candidates = facts.value.filter(
    (f) => f.status !== 'revoked' && f.category !== 'taboo',
  )
  return [...candidates]
    .sort((a, b) => {
      const prefA = HIGHLIGHT_CATEGORIES.has(a.category) ? 1 : 0
      const prefB = HIGHLIGHT_CATEGORIES.has(b.category) ? 1 : 0
      if (prefA !== prefB) return prefB - prefA
      if (b.weight !== a.weight) return b.weight - a.weight
      if (b.confidence !== a.confidence) return b.confidence - a.confidence
      return (b.created_at || '').localeCompare(a.created_at || '')
    })
    .slice(0, 5)
})

const filledProfileFields = computed(() =>
  profileFields.value
    .map((field) => {
      const raw = profileValues.value[field.key]
      if (raw === undefined || raw === null || raw === '') return null
      const display = Array.isArray(raw)
        ? (raw as string[]).join('、')
        : typeof raw === 'boolean'
          ? raw
            ? '是'
            : '否'
          : String(raw)
      return { id: field.id, label: field.label, value: display }
    })
    .filter((x): x is { id: number; label: string; value: string } => x !== null),
)

// ── 记忆时间线（支持 Memory 2.0 superseded_by 演进历史） ──────
const sortedFacts = computed(() =>
  [...facts.value].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || '')),
)

const supersededFacts = computed<MemoryFactItem[]>(
  () => memoryLayers.value?.semantic?.superseded_facts ?? [],
)

const updatedFactIds = computed(() => {
  const set = new Set<number>()
  for (const sf of supersededFacts.value) {
    if (sf.superseded_by) set.add(sf.superseded_by)
  }
  return set
})

const tabItems = computed<TabItem[]>(() => [
  {
    key: 'timeline',
    label: '记忆时间线',
    count: facts.value.length,
    testId: 'person-tab-timeline',
  },
  {
    key: 'ledger',
    label: '人情与往来',
    count: loadedLedger.value ? ledger.value.length : (detail.value?.counts.ledger ?? 0),
    testId: 'person-tab-ledger',
  },
  {
    key: 'relations',
    label: '关联人',
    count: relations.value.length,
    testId: 'person-tab-relations',
  },
])

function formatMoney(raw: string | number | undefined): string {
  const num = Number(raw ?? 0)
  if (!Number.isFinite(num)) return '0.00'
  return num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function toggleFactEvidence(id: number) {
  const next = new Set(expandedFacts.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedFacts.value = next
}

const factById = computed(() => {
  const m = new Map<number, FactOut>()
  for (const f of facts.value) m.set(f.id, f)
  return m
})

const preferenceFactCount = computed(
  () => facts.value.filter((f) => f.category === 'preference').length,
)

const hasProductCatalog = computed(() => productsStore.activeCount > 0)

async function refreshRecommendations(temporary = false) {
  if (matchingPrefs.value) return
  matchingPrefs.value = true
  try {
    const query = temporary ? '?temporary=true' : ''
    const rows = await api.post<InferredPreferenceOut[]>(
      `/persons/${personId.value}/inferred-preferences/refresh${query}`,
    )
    inferredPrefs.value = rows
    if (temporary) poolMatchTriggered.value = true
    if (rows.length === 0) {
      toast.info(
        preferenceFactCount.value < 3
          ? '偏好记忆不足 3 条，暂不强行推荐'
          : '当前暂无契合且避开禁忌的建议项',
      )
    } else {
      toast.success(`已匹配 ${rows.length} 条建议`)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '匹配失败')
  } finally {
    matchingPrefs.value = false
  }
}

async function dismissRecommendation(pref: InferredPreferenceOut) {
  const prev = [...inferredPrefs.value]
  inferredPrefs.value = inferredPrefs.value.filter((item) => item.id !== pref.id)
  try {
    await api.post(`/inferred-preferences/${pref.id}/dismiss`)
    toast.info(`已标记「${pref.label}」不合适，后续不再推同类项`)
  } catch (err) {
    inferredPrefs.value = prev
    toast.error(err instanceof Error ? err.message : '操作失败，已恢复')
  }
}

function locateEvidenceFact(factId: number) {
  ptab.value = 'timeline'
  const next = new Set(expandedFacts.value)
  next.add(factId)
  expandedFacts.value = next
  highlightedFactId.value = factId
  window.setTimeout(() => {
    const el = document.querySelector(`[data-fact-id="${factId}"]`)
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }, 60)
  window.setTimeout(() => {
    if (highlightedFactId.value === factId) highlightedFactId.value = null
  }, 2600)
}

function openProductCatalogItem(label: string) {
  void router.push({ name: 'products', query: { q: label } })
}

async function ensureLedgerLoaded(force = false) {
  if (loadedLedger.value && !force) return
  try {
    ledger.value = await api.get<LedgerOut[]>(`/persons/${personId.value}/ledger`)
    loadedLedger.value = true
  } catch {
    if (!loadedLedger.value) ledger.value = []
  }
}

async function ensureEventsLoaded(force = false) {
  if (loadedEvents.value && !force) return
  try {
    events.value = await api.get<PersonEventOut[]>(`/persons/${personId.value}/events`)
    loadedEvents.value = true
  } catch {
    if (!loadedEvents.value) events.value = []
  }
}

async function ensureRelationsLoaded(force = false) {
  if (loadedRelations.value && !force) return
  try {
    relations.value = await v120Api.listPersonRelations(personId.value)
    loadedRelations.value = true
  } catch {
    if (!loadedRelations.value) relations.value = memoryLayers.value?.relations ?? []
  }
}

async function ensureAllPersonsLoaded() {
  if (allPersons.value.length) return
  try {
    const payload = await api.raw<{ data: PersonListItem[] }>('/persons', { size: 100 })
    allPersons.value = payload.data ?? []
  } catch {
    allPersons.value = []
  }
}

const relationPersonOptions = computed(() =>
  allPersons.value
    .filter((p) => p.id !== personId.value)
    .map((p) => ({ label: p.nickname, value: p.id })),
)

async function refreshDetailOnly() {
  detail.value = await api.get<PersonDetail>(`/persons/${personId.value}`)
}

async function refreshFactsAndTimeline() {
  const [factList, timelineList, layers] = await Promise.all([
    api.get<FactOut[]>(`/persons/${personId.value}/facts`),
    api.get<TimelineItem[]>(`/persons/${personId.value}/timeline`),
    v120Api.getPersonMemoryLayers(personId.value).catch(() => null),
  ])
  facts.value = factList
  timeline.value = timelineList
  if (layers) {
    memoryLayers.value = layers
    relations.value = layers.relations ?? relations.value
  }
  if (detail.value) {
    detail.value = {
      ...detail.value,
      counts: { ...detail.value.counts, facts: factList.length },
    }
  }
}

async function refreshLedgerAndDetail() {
  const [person, ledgerList, timelineList] = await Promise.all([
    api.get<PersonDetail>(`/persons/${personId.value}`),
    api.get<LedgerOut[]>(`/persons/${personId.value}/ledger`),
    api.get<TimelineItem[]>(`/persons/${personId.value}/timeline`),
  ])
  detail.value = person
  ledger.value = ledgerList
  loadedLedger.value = true
  timeline.value = timelineList
}

async function load(opts?: { silent?: boolean }) {
  if (!opts?.silent) loading.value = true
  poolMatchTriggered.value = false
  loadedLedger.value = false
  loadedEvents.value = false
  loadedRelations.value = false
  try {
    const [person, factList, timelineList, temperatureData, prefList, fieldList, layers] =
      await Promise.all([
        api.get<PersonDetail>(`/persons/${personId.value}`),
        api.get<FactOut[]>(`/persons/${personId.value}/facts`),
        api.get<TimelineItem[]>(`/persons/${personId.value}/timeline`),
        api.get<TemperatureOut>(`/persons/${personId.value}/temperature`).catch(() => null),
        api
          .get<InferredPreferenceOut[]>(`/persons/${personId.value}/inferred-preferences`)
          .catch(() => []),
        profileFieldsLoaded.value
          ? Promise.resolve(profileFields.value)
          : api.get<ProfileFieldOut[]>('/profile-fields').catch(() => []),
        v120Api.getPersonMemoryLayers(personId.value).catch(() => null),
        productsStore.ensureLoaded().catch(() => undefined),
      ])
    detail.value = person
    temperature.value = temperatureData
    inferredPrefs.value = prefList
    profileFields.value = fieldList
    profileFieldsLoaded.value = true
    facts.value = factList
    timeline.value = timelineList
    memoryLayers.value = layers
    if (layers) {
      relations.value = layers.relations ?? []
      loadedRelations.value = true
    } else {
      relations.value = []
    }
    if (ptab.value === 'ledger') void ensureLedgerLoaded(true)
    if (ptab.value === 'relations' && !loadedRelations.value) void ensureRelationsLoaded(true)
    void ensureEventsLoaded()
    applyRouteFactFocus()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '加载失败')
  } finally {
    if (!opts?.silent) loading.value = false
  }
}

function applyRouteFactFocus() {
  const raw = route.query.fact_id
  const fid = Number(Array.isArray(raw) ? raw[0] : raw)
  if (Number.isFinite(fid) && fid > 0 && facts.value.some((f) => f.id === fid)) {
    locateEvidenceFact(fid)
  }
}

watch(
  () => route.query.fact_id,
  () => {
    applyRouteFactFocus()
  },
)

function goBack() {
  void router.push({ name: 'persons' })
}

function openEditSheet() {
  if (!detail.value) return
  editSheetMounted.value = true
  editSheetOpen.value = true
}

function openLedgerSheet() {
  ledgerSheetMounted.value = true
  ledgerSheetOpen.value = true
}

function openFollowupSheet() {
  followupSheetMounted.value = true
  followupSheetOpen.value = true
}

function openReminderSheet() {
  reminderForm.kind = 'todo'
  reminderForm.title = ''
  reminderForm.date = localTodayIso()
  reminderForm.detail = ''
  reminderSheetOpen.value = true
}

function openRelationSheet() {
  relationForm.targetPersonId = null
  relationForm.relationType = 'colleague'
  relationForm.note = ''
  relationSheetOpen.value = true
  void ensureAllPersonsLoaded()
}

async function onArchiveSaved() {
  await load({ silent: true })
  void listPaneRef.value?.reload()
}

async function onLedgerSaved() {
  ptab.value = 'ledger'
  await refreshLedgerAndDetail()
}

// ── 快捷设提醒（跟进待办 / 重要日程） ────────────────────────
async function createQuickReminder() {
  const title = reminderForm.title.trim()
  if (!title || saving.value) {
    if (!title) toast.warning('请填写提醒内容')
    return
  }
  saving.value = true
  try {
    if (reminderForm.kind === 'todo') {
      await api.post('/todos', {
        person_id: personId.value,
        title,
        due_date: reminderForm.date || null,
        detail: reminderForm.detail.trim() || null,
        remind_policy: 'once',
        remind_offsets: [0],
      })
      toast.success('已添加跟进待办')
    } else {
      await api.post('/events', {
        person_id: personId.value,
        title,
        type: 'custom',
        occurs_on: reminderForm.date || localTodayIso(),
      })
      toast.success('已添加重要日程')
      void ensureEventsLoaded(true)
    }
    reminderSheetOpen.value = false
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存提醒失败')
  } finally {
    saving.value = false
  }
}

// ── 关联人网络增删 ──────────────────────────────────────────
async function submitAddRelation() {
  if (!relationForm.targetPersonId || saving.value) {
    if (!relationForm.targetPersonId) toast.warning('请先选择关联客户')
    return
  }
  saving.value = true
  try {
    const created = await v120Api.addPersonRelation(personId.value, {
      target_person_id: relationForm.targetPersonId,
      relation_type: relationForm.relationType,
      note: relationForm.note.trim() || undefined,
    })
    relations.value = [created, ...relations.value.filter((r) => r.id !== created.id)]
    relationSheetOpen.value = false
    toast.success('已添加关联人')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '添加关联人失败')
  } finally {
    saving.value = false
  }
}

async function removeRelation(rel: PersonRelationItem) {
  const ok = await confirm({
    title: '移除关联关系',
    content: `确定移除与「${rel.peer_nickname || `客户 #${rel.peer_person_id ?? rel.target_person_id}`}」的关联吗？`,
    confirmText: '确认移除',
    danger: true,
  })
  if (!ok) return
  saving.value = true
  try {
    await v120Api.deletePersonRelation(personId.value, rel.id)
    relations.value = relations.value.filter((r) => r.id !== rel.id)
    toast.success('已移除关联关系')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '移除失败')
  } finally {
    saving.value = false
  }
}

// ── 人设标签 ────────────────────────────────────────────
async function addTag() {
  const label = newTag.label.trim()
  if (!label || tagBusy.value) return
  tagBusy.value = true
  try {
    await api.post(`/persons/${personId.value}/tags`, { label, category: newTag.category })
    newTag.label = ''
    toast.success('标签已加')
    await refreshDetailOnly()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '标签没加上')
  } finally {
    tagBusy.value = false
  }
}

async function togglePin(tag: PersonTagOut) {
  if (!detail.value) return
  const prevTags = (detail.value.person_tags ?? []).map((t) => ({ ...t }))
  const nextPinned = !tag.is_pinned
  const nextTags = prevTags
    .map((t) => (t.id === tag.id ? { ...t, is_pinned: nextPinned } : t))
    .sort((a, b) => Number(b.is_pinned) - Number(a.is_pinned))
  detail.value = { ...detail.value, person_tags: nextTags }
  try {
    await api.patch(`/persons/${personId.value}/tags/${tag.id}`, { is_pinned: nextPinned })
  } catch (err) {
    if (detail.value) detail.value = { ...detail.value, person_tags: prevTags }
    toast.error(err instanceof Error ? err.message : '置顶没改成功，已恢复')
  }
}

async function removeTag(tag: PersonTagOut) {
  if (!detail.value) return
  const prevTags = (detail.value.person_tags ?? []).map((t) => ({ ...t }))
  detail.value = {
    ...detail.value,
    person_tags: prevTags.filter((t) => t.id !== tag.id),
  }
  try {
    await api.delete(`/persons/${personId.value}/tags/${tag.id}`)
    toast.success('标签已删')
  } catch (err) {
    if (detail.value) detail.value = { ...detail.value, person_tags: prevTags }
    toast.error(err instanceof Error ? err.message : '标签删不掉，已恢复')
  }
}

// ── 事实增删改 ──────────────────────────────────────────
function startEditFact(fact: FactOut) {
  editingFactId.value = fact.id
  factForm.content = fact.content
  factForm.weight = fact.weight
}

async function saveFact(id: number) {
  if (!factForm.content.trim()) {
    toast.warning('内容不能为空')
    return
  }
  saving.value = true
  try {
    await api.patch(`/facts/${id}`, {
      content: factForm.content.trim(),
      weight: factForm.weight,
    })
    const idx = facts.value.findIndex((f) => f.id === id)
    if (idx >= 0) {
      facts.value[idx] = {
        ...facts.value[idx],
        content: factForm.content.trim(),
        weight: factForm.weight,
      }
    }
    editingFactId.value = null
    toast.success('记忆已更新')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没保存成功')
  } finally {
    saving.value = false
  }
}

async function deleteFact(fact: FactOut) {
  const ok = await confirm({
    title: '删除记忆',
    content: `删掉这条记忆？\n\n${fact.content}`,
    confirmText: '确认',
    danger: true,
  })
  if (!ok) return
  saving.value = true
  try {
    await api.delete(`/facts/${fact.id}`)
    facts.value = facts.value.filter((f) => f.id !== fact.id)
    toast.success('已删除')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没删掉')
  } finally {
    saving.value = false
  }
}

async function createManualFact() {
  if (!manualFact.content.trim() || saving.value) return
  saving.value = true
  try {
    await api.post(`/persons/${personId.value}/facts`, {
      content: manualFact.content.trim(),
      category: manualFact.category,
      layer: manualFact.layer,
    })
    manualFact.content = ''
    manualFactOpen.value = false
    toast.success('已记入人物档案')
    await refreshFactsAndTimeline()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '记录失败')
  } finally {
    saving.value = false
  }
}

async function deleteLedger(item: LedgerOut) {
  const ok = await confirm({
    title: '删除人情往来',
    content: `删掉这笔记录？${item.direction === 'in' ? '+' : '−'}¥${item.amount}`,
    confirmText: '确认',
    danger: true,
  })
  if (!ok) return
  saving.value = true
  try {
    await api.delete(`/ledger/${item.id}`)
    toast.success('已删除')
    await refreshLedgerAndDetail()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没删掉')
  } finally {
    saving.value = false
  }
}

// ── 综述 / 导出 / 删除 ──────────────────────────────────
async function rewriteSummary() {
  rewriting.value = true
  try {
    await api.post(`/persons/${personId.value}/summary/rewrite`, undefined, { timeoutMs: 90_000 })
    toast.success('整体概括已刷新')
    await refreshDetailOnly()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '刷新失败（可能还没配模型 Key）')
  } finally {
    rewriting.value = false
  }
}

async function exportDossier(format: 'md' | 'json') {
  try {
    const { exportPersonDossier } = await import('@/lib/personExport')
    const res = await exportPersonDossier(personId.value, format, detail.value?.nickname)
    toast.success(`已导出 ${res.filename}`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '导出失败')
  }
}

async function removePerson() {
  const ok = await confirm({
    title: '删除这位客户',
    content: '删掉这位客户？档案、记忆、截图、人情往来与关联关系会全部清除，且不可恢复。',
    confirmText: '确认',
    danger: true,
  })
  if (!ok) return
  try {
    await api.delete(`/persons/${personId.value}`)
    toast.success('已删除')
    void router.push({ name: 'persons' })
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没删掉')
  }
}

async function toggleCircle() {
  if (!detail.value) return
  const next = isPool.value ? 'core' : 'pool'
  try {
    await api.patch(`/persons/${personId.value}/circle`, { circle: next })
    toast.success(next === 'core' ? '已移入核心圈' : '已移回泛客池')
    await load()
    void listPaneRef.value?.reload()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '切换圈层失败')
  }
}

function goIngestForPerson() {
  void router.push({ name: 'ingest', query: { person_id: String(personId.value) } })
}

function onMoreSelect(key: string) {
  if (key === 'ingest_for_person') goIngestForPerson()
  if (key === 'add_ledger') openLedgerSheet()
  if (key === 'toggle_circle') void toggleCircle()
  if (key === 'export_md') void exportDossier('md')
  if (key === 'export_json') void exportDossier('json')
  if (key === 'delete') void removePerson()
}

onMounted(() => {
  if (typeof window !== 'undefined') {
    desktopMql = window.matchMedia('(min-width: 900px)')
    isDesktop.value = desktopMql.matches
    desktopMql.addEventListener('change', onDesktopMqlChange)
  }
  void load()
})
onUnmounted(() => {
  desktopMql?.removeEventListener('change', onDesktopMqlChange)
})
watch(ptab, (next) => {
  if (next === 'ledger') void ensureLedgerLoaded()
  if (next === 'relations') void ensureRelationsLoaded()
})
watch(personId, (next, prev) => {
  if (next && next !== prev) {
    ptab.value = 'timeline'
    expandedFacts.value = new Set()
    showSuperseded.value = false
    void load()
  }
})
</script>

<template>
  <div
    class="mx-auto max-w-[1040px] @[900px]/app:-mx-14 @[900px]/app:grid @[900px]/app:min-h-full @[900px]/app:max-w-none @[900px]/app:grid-cols-[300px_minmax(0,1fr)]"
  >
    <!-- 桌面左列表 -->
    <div
      v-if="isDesktop"
      class="hidden @[900px]/app:sticky @[900px]/app:top-0 @[900px]/app:block @[900px]/app:max-h-[100dvh] @[900px]/app:overflow-y-auto @[900px]/app:border-r @[900px]/app:border-[var(--border-hairline)] @[900px]/app:px-5 @[900px]/app:pb-10"
    >
      <PersonsListPane ref="listPaneRef" :selected-id="personId" />
    </div>

    <!-- 右档案详情：见面前 30 秒速览 -->
    <div class="min-w-0 pb-12 @[900px]/app:px-10 @[900px]/app:pb-20">
      <div class="mx-auto max-w-[740px]">
        <!-- 手机顶部返回栏 -->
        <div
          class="akra-safe-top sticky top-0 z-10 -mx-2 flex min-h-[48px] items-center justify-between bg-[var(--bg-canvas)]/95 backdrop-blur-md @[900px]/app:hidden"
        >
          <button
            type="button"
            class="inline-flex min-h-[44px] items-center gap-0.5 px-2 text-[15px] text-[var(--text-secondary)]"
            @click="goBack"
          >
            <KIcon name="back" :size="20" />
            <span>客户</span>
          </button>
          <div v-if="detail" class="flex items-center">
            <KButton
              variant="text"
              size="sm"
              data-testid="person-followup-btn-mobile"
              @click="openFollowupSheet"
            >
              话术
            </KButton>
            <KButton variant="text" size="sm" @click="openEditSheet">编辑</KButton>
            <KMenu :items="moreMenuItems" @select="onMoreSelect">
              <KIconButton label="更多">
                <KIcon name="more" :size="19" />
              </KIconButton>
            </KMenu>
          </div>
        </div>

        <!-- 桌面面包屑 -->
        <div
          class="hidden items-center gap-1.5 pt-8 pb-4 text-[12.5px] text-[var(--text-tertiary)] @[900px]/app:flex"
        >
          <button type="button" class="hover:text-[var(--text-primary)]" @click="goBack">
            客户
          </button>
          <KIcon name="chev" :size="12" />
          <span class="text-[var(--text-secondary)]">{{ detail?.nickname ?? '人物档案' }}</span>
          <div v-if="detail" class="ml-auto flex items-center gap-1.5">
            <KButton
              variant="text"
              size="sm"
              data-testid="person-followup-btn"
              @click="openFollowupSheet"
            >
              跟进话术
            </KButton>
            <KButton variant="line" size="sm" @click="openEditSheet">编辑档案</KButton>
            <KMenu :items="moreMenuItems" @select="onMoreSelect">
              <KIconButton label="更多" size="sm">
                <KIcon name="more" :size="17" />
              </KIconButton>
            </KMenu>
          </div>
        </div>

        <!-- 1. 档案级 GPU Shimmer 骨架屏 -->
        <div
          v-if="loading"
          class="space-y-4 pt-2"
          aria-busy="true"
          aria-label="加载人物档案中"
          data-testid="person-archive-skeleton"
        >
          <div class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
            <div class="k-shimmer h-7 w-36 rounded-[8px]" />
            <div class="mt-3 flex gap-2">
              <div class="k-shimmer h-5 w-16 rounded-full" />
              <div class="k-shimmer h-5 w-20 rounded-full" />
              <div class="k-shimmer h-5 w-24 rounded-full" />
            </div>
            <div class="k-shimmer mt-4 h-11 w-full rounded-[var(--radius-md)]" />
          </div>

          <div class="space-y-4 rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
            <div class="space-y-2">
              <div class="k-shimmer h-3.5 w-20 rounded-[4px]" />
              <div class="k-shimmer h-4 w-full rounded-[6px]" />
              <div class="k-shimmer h-4 w-4/5 rounded-[6px]" />
            </div>
            <div class="space-y-2 border-t border-[var(--border-hairline)] pt-4">
              <div class="k-shimmer h-3.5 w-24 rounded-[4px]" />
              <div class="k-shimmer h-4 w-11/12 rounded-[6px]" />
              <div class="k-shimmer h-4 w-3/4 rounded-[6px]" />
            </div>
          </div>

          <div class="grid grid-cols-3 gap-2.5">
            <div class="k-shimmer h-11 rounded-[var(--radius-md)]" />
            <div class="k-shimmer h-11 rounded-[var(--radius-md)]" />
            <div class="k-shimmer h-11 rounded-[var(--radius-md)]" />
          </div>
        </div>

        <!-- 2. 主档案内容：见面前 30 秒速览 + 推品/送礼 + 清爽 3 段 Tab -->
        <div v-else-if="detail" class="space-y-4">
          <!-- 2.1 人物头卡 -->
          <section
            class="k-spring-card space-y-3.5 rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
            data-testid="person-header-card"
          >
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="min-w-0">
                <div class="flex flex-wrap items-center gap-2">
                  <h1 class="type-title-1 text-[var(--text-primary)]">
                    {{ detail.nickname }}
                  </h1>
                  <KBadge :tone="isPool ? 'mute' : 'ochre'">
                    {{ isPool ? '泛客池' : '核心圈' }}
                  </KBadge>
                  <KBadge tone="mute">
                    {{ stageLabel }}{{ stageIsManual ? ' · 手动' : '' }}
                  </KBadge>
                </div>
                <p
                  v-if="detail.aliases.length"
                  class="mt-1 text-[13px] text-[var(--text-tertiary)]"
                >
                  又称：{{ detail.aliases.join(' · ') }}
                </p>
              </div>

              <span
                class="num inline-flex items-center rounded-full bg-[var(--bg-grouped)] px-3 py-1 text-[12.5px] font-medium text-[var(--text-secondary)]"
                data-testid="person-last-contact"
              >
                {{ lastContactText }}
              </span>
            </div>

            <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] text-[var(--text-secondary)]">
              <span>{{ subjectLabel }}</span>
              <template v-if="rolesText">
                <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
                <span>{{ rolesText }}</span>
              </template>
              <template v-if="birthdayText">
                <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
                <span class="num">生日 {{ birthdayText }}</span>
              </template>
              <template v-if="budgetText">
                <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
                <span class="num">礼赠预算 {{ budgetText }}</span>
              </template>
            </div>

            <!-- 1 行关系温度（点击可展开五维明细与 30 天趋势） -->
            <PersonTemperatureCard
              v-if="temperature && !isPool"
              :temperature="temperature"
              :reset-key="personId"
              inline
            />

            <!-- 身份与风格小标签 -->
            <PersonaTagPills v-model="personaTagsModel" :person-id="personId" />

            <!-- 轻量自动更新撤销条 -->
            <AutoUpdateBanner
              v-if="latestFactBatch"
              :log-id="latestFactBatch.logId"
              :count="latestFactBatch.count"
              compact
              @revoked="onAutoBatchRevoked"
              @dismissed="onAutoBatchDismissed"
              @report="(p) => { badCaseTarget = { sourceChannel: 'extract', ...p }; badCaseOpen = true }"
            />

            <!-- 自定义置顶标签（有旧标签或展开添加器时显示） -->
            <div v-if="personaTags.length || showTagAdder" class="space-y-2 border-t border-[var(--border-subtle)] pt-3">
              <div class="flex flex-wrap items-center gap-1.5">
                <KTag v-for="tag in personaTags" :key="tag.id" :pinned="tag.is_pinned">
                  <button
                    type="button"
                    class="inline-flex items-center gap-1"
                    :title="tag.is_pinned ? '取消置顶' : '置顶'"
                    @click="togglePin(tag)"
                  >
                    <KIcon v-if="tag.is_pinned" name="pin" :size="12" />
                    <span>{{ tag.label }}</span>
                  </button>
                  <button
                    type="button"
                    aria-label="删除标签"
                    class="ml-0.5 text-[var(--text-tertiary)] hover:text-[var(--text-primary)]"
                    @click="removeTag(tag)"
                  >
                    <KIcon name="x" :size="11" />
                  </button>
                </KTag>
                <button
                  type="button"
                  class="inline-flex h-[26px] items-center gap-1 rounded-[6px] border border-[var(--border-strong)] px-2 text-[12px] text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                  @click="showTagAdder = !showTagAdder"
                >
                  <KIcon name="plus" :size="12" />
                  <span>标签</span>
                </button>
              </div>

              <div v-if="showTagAdder" class="flex flex-wrap items-center gap-2">
                <div class="min-w-[160px] flex-1">
                  <KInput
                    v-model="newTag.label"
                    placeholder="加一个自定义标签，如 投委会 / 偏爱白茶"
                    maxlength="30"
                    data-testid="tag-input"
                    @keydown.enter="addTag"
                  />
                </div>
                <div class="w-28 shrink-0">
                  <KSelect
                    :model-value="newTag.category"
                    :options="TAG_CATEGORIES"
                    data-testid="tag-category"
                    @update:model-value="(v) => { newTag.category = (v as PersonTagOut['category']) || 'custom' }"
                  />
                </div>
                <KButton
                  variant="line"
                  size="sm"
                  class="h-11"
                  data-testid="tag-add"
                  :loading="tagBusy"
                  @click="addTag"
                >
                  添加
                </KButton>
              </div>
            </div>
          </section>

          <!-- 2.2 整体概括 + 最近动态概括（30 秒速览必显） -->
          <section
            class="k-spring-card divide-y divide-[var(--border-hairline)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
            data-testid="person-30s-brief"
          >
            <!-- 整人一句话概括 -->
            <div class="p-5" data-testid="person-overall-summary">
              <div class="mb-2 flex items-center justify-between gap-2">
                <div class="flex items-center gap-2">
                  <span class="type-caption text-[var(--text-tertiary)]">整体概括</span>
                  <span class="text-[12px] text-[var(--text-quaternary)]">AI 整理</span>
                  <span
                    v-if="detail.summary_stale && (facts.length > 0 || Boolean(overallSummary))"
                    class="text-[12px] font-medium text-[var(--semantic-warning)]"
                  >
                    · 有新记忆，可刷新
                  </span>
                </div>
                <KIconButton
                  label="刷新整体概括"
                  size="sm"
                  :disabled="rewriting"
                  data-testid="person-rewrite-summary"
                  @click="rewriteSummary"
                >
                  <KSpinner v-if="rewriting" size="sm" />
                  <KIcon v-else name="refresh" :size="16" />
                </KIconButton>
              </div>

              <p
                v-if="overallSummary"
                class="border-l-2 border-[var(--border-strong)] pl-3.5 text-[15.5px] leading-[1.75] text-[var(--text-primary)]"
              >
                {{ overallSummary }}
              </p>
              <div
                v-else-if="isPool"
                class="flex flex-wrap items-center justify-between gap-2 text-[13.5px] text-[var(--text-tertiary)]"
              >
                <span>泛客池默认按需生成概括。</span>
                <KButton variant="line" size="sm" :loading="rewriting" @click="rewriteSummary">
                  生成概括
                </KButton>
              </div>
              <p v-else class="text-[13.5px] text-[var(--text-tertiary)]">
                暂无整体概括。随手录入几条偏好或沟通记录后会自动整理成一段速览。
              </p>
            </div>

            <!-- 最近动态概括 -->
            <div class="p-5" data-testid="person-recent-dynamics">
              <div class="mb-2.5 flex items-center justify-between gap-2">
                <span class="type-caption text-[var(--text-tertiary)]">最近动态</span>
                <span class="text-[12px] text-[var(--text-quaternary)]">见面前先看近况</span>
              </div>

              <ul v-if="recentDynamics.length" class="space-y-2.5">
                <li
                  v-for="row in recentDynamics"
                  :key="row.id"
                  class="flex items-start gap-3 text-[14px] leading-relaxed"
                >
                  <span class="num mt-0.5 shrink-0 rounded-[5px] bg-[var(--bg-grouped)] px-2 py-0.5 text-[11.5px] text-[var(--text-tertiary)]">
                    {{ row.dateLabel }}
                  </span>
                  <div class="min-w-0 flex-1">
                    <div class="text-[var(--text-primary)]">{{ row.text }}</div>
                    <div
                      v-if="row.topics && row.topics.length"
                      class="mt-1 flex flex-wrap gap-1.5"
                    >
                      <span
                        v-for="topic in row.topics"
                        :key="topic"
                        class="rounded-full bg-[var(--semantic-neutral-fill)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)]"
                      >
                        {{ topic }}
                      </span>
                    </div>
                  </div>
                </li>
              </ul>
              <p v-else class="text-[13.5px] text-[var(--text-tertiary)]">
                暂无近期动态，会后 10 秒记一笔会自动汇总在这里。
              </p>
            </div>
          </section>

          <!-- 2.3 ⚠️ 雷区 / 禁忌置顶红条（仅当存在禁忌时出现，克制印章红） -->
          <section
            v-if="pinnedTaboos.length"
            class="k-spring-card flex items-start gap-3 rounded-[var(--radius-md)] border border-[var(--semantic-urgent)]/25 bg-[var(--semantic-urgent-soft)] px-4 py-3.5"
            data-testid="person-taboo-banner"
          >
            <SealMark text="忌" size="sm" class="mt-0.5 shrink-0" />
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5 text-[12.5px] font-semibold text-[var(--semantic-urgent)]">
                <span>⚠️ 雷区禁忌 · 聊天与送礼务必避开</span>
              </div>
              <ul class="mt-1.5 space-y-1 text-[14px] font-medium leading-relaxed text-[var(--text-primary)]">
                <li v-for="item in pinnedTaboos" :key="item">· {{ item }}</li>
              </ul>
            </div>
          </section>

          <!-- 2.4 核心画像要点（Top 3–5 高权重要点 + 关键备注） -->
          <section
            v-if="coreHighlights.length || detail.note || filledProfileFields.length"
            class="k-spring-card rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
            data-testid="person-core-highlights"
          >
            <div class="mb-3 flex items-center justify-between gap-2">
              <span class="type-caption text-[var(--text-tertiary)]">核心画像要点</span>
              <span class="num text-[12px] text-[var(--text-quaternary)]">
                共 {{ facts.length }} 条记忆
              </span>
            </div>

            <div
              v-if="coreHighlights.length"
              class="divide-y divide-[var(--border-subtle)]"
            >
              <button
                v-for="fact in coreHighlights"
                :key="fact.id"
                type="button"
                class="flex min-h-[44px] w-full items-start justify-between gap-3 py-2.5 text-left transition-colors hover:text-[var(--accent)]"
                @click="locateEvidenceFact(fact.id)"
              >
                <div class="min-w-0 flex-1 text-[14.5px] leading-relaxed text-[var(--text-primary)]">
                  {{ fact.content }}
                </div>
                <span class="mt-0.5 shrink-0 rounded-full bg-[var(--semantic-neutral-fill)] px-2 py-0.5 text-[11.5px] text-[var(--text-secondary)]">
                  {{ FACT_CAT_LABELS[fact.category] ?? fact.category }}
                </span>
              </button>
            </div>

            <div
              v-if="detail.note || filledProfileFields.length"
              class="mt-3 space-y-2 border-t border-[var(--border-subtle)] pt-3 text-[13px]"
            >
              <div v-if="detail.note" class="leading-relaxed text-[var(--text-secondary)]">
                <span class="mr-2 text-[var(--text-tertiary)]">备注</span>
                <span class="whitespace-pre-wrap">{{ detail.note }}</span>
              </div>
              <div
                v-if="filledProfileFields.length"
                class="flex flex-wrap gap-x-4 gap-y-1 text-[12.5px] text-[var(--text-secondary)]"
              >
                <span v-for="pf in filledProfileFields" :key="pf.id">
                  <span class="text-[var(--text-tertiary)]">{{ pf.label }}：</span>{{ pf.value }}
                </span>
              </div>
            </div>
          </section>

          <!-- 2.5 一键动作栏（生成话术 · 记一笔 · 设提醒） -->
          <section
            class="grid grid-cols-3 gap-2.5"
            data-testid="person-quick-actions"
          >
            <KButton
              variant="primary"
              class="min-h-[46px] justify-center"
              data-testid="person-action-script"
              @click="openFollowupSheet"
            >
              <KIcon name="chat" :size="16" />
              <span>生成话术</span>
            </KButton>
            <KButton
              variant="line"
              class="min-h-[46px] justify-center"
              data-testid="person-action-note"
              @click="manualFactOpen = true"
            >
              <KIcon name="edit" :size="16" />
              <span>记一笔</span>
            </KButton>
            <KButton
              variant="line"
              class="min-h-[46px] justify-center"
              data-testid="person-action-remind"
              @click="openReminderSheet"
            >
              <KIcon name="bell" :size="16" />
              <span>设提醒</span>
            </KButton>
          </section>

          <!-- 3. 保留「推品 / 送礼建议」入口（永远可见，不默认隐藏） -->
          <PersonRecommendSection
            :inferred-prefs="inferredPrefs"
            :is-pool="isPool"
            :pool-match-triggered="poolMatchTriggered"
            :matching-prefs="matchingPrefs"
            :has-product-catalog="hasProductCatalog"
            :preference-fact-count="preferenceFactCount"
            :fact-by-id="factById"
            :persona-tags="detail.persona_tags"
            @refresh="refreshRecommendations"
            @dismiss="dismissRecommendation"
            @locate-fact="locateEvidenceFact"
            @open-product="openProductCatalogItem"
          />

          <!-- 4. 下方清爽 3 段 Tab：记忆时间线 / 人情与往来 / 关联人 -->
          <section class="pt-2" data-testid="person-detail-tabs">
            <KTabs
              :model-value="ptab"
              :items="tabItems"
              sticky
              @update:model-value="(v) => { ptab = v as typeof ptab }"
            />

            <!-- Tab 1 · 记忆时间线（记忆 2.0 演进历史 + 事实 + 事件） -->
            <div v-if="ptab === 'timeline'" class="k-fade-in pt-3" data-testid="person-panel-timeline">
              <!-- 记忆 2.0 阶段性摘要条 -->
              <div
                v-if="memoryLayers?.episodic?.length"
                class="mb-4 rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 py-3 shadow-[var(--shadow-card)]"
              >
                <div class="mb-2 text-[12px] font-medium text-[var(--text-tertiary)]">
                  阶段性记忆归档
                </div>
                <div class="divide-y divide-[var(--border-subtle)]">
                  <div
                    v-for="ep in memoryLayers.episodic"
                    :key="ep.id"
                    class="py-2 text-[13.5px] first:pt-0 last:pb-0"
                  >
                    <div class="num text-[11.5px] text-[var(--text-tertiary)]">
                      {{ ep.period_start }} ～ {{ ep.period_end }}
                      <span v-if="ep.source_count"> · 汇总 {{ ep.source_count }} 条</span>
                    </div>
                    <p class="mt-0.5 leading-relaxed text-[var(--text-primary)]">{{ ep.summary }}</p>
                  </div>
                </div>
              </div>

              <!-- 活跃记忆列表 -->
              <div
                v-if="sortedFacts.length"
                class="divide-y divide-[var(--border-hairline)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] px-4 shadow-[var(--shadow-card)]"
              >
                <div
                  v-for="fact in sortedFacts"
                  :key="fact.id"
                  :data-fact-id="fact.id"
                  class="py-3.5 transition-colors"
                  :class="highlightedFactId === fact.id ? 'bg-[var(--semantic-urgent-soft)] -mx-4 px-4' : ''"
                >
                  <template v-if="editingFactId === fact.id">
                    <KTextarea v-model="factForm.content" :rows="3" maxlength="2000" />
                    <div class="mt-2.5 flex flex-wrap items-center gap-3">
                      <label class="flex items-center gap-2 text-[12.5px] text-[var(--text-tertiary)]">
                        <span>权重</span>
                        <input
                          v-model.number="factForm.weight"
                          type="range"
                          min="0"
                          max="1"
                          step="0.1"
                          class="w-28 accent-[var(--accent)]"
                        />
                        <span class="num">{{ factForm.weight.toFixed(1) }}</span>
                      </label>
                      <div class="ml-auto flex gap-2">
                        <KButton variant="line" size="sm" @click="editingFactId = null">
                          取消
                        </KButton>
                        <KButton
                          variant="primary"
                          size="sm"
                          :disabled="saving"
                          @click="saveFact(fact.id)"
                        >
                          保存
                        </KButton>
                      </div>
                    </div>
                  </template>

                  <template v-else>
                    <div class="cursor-pointer" @click="toggleFactEvidence(fact.id)">
                      <div class="flex items-start justify-between gap-2">
                        <div class="min-w-0 flex-1">
                          <div class="flex flex-wrap items-center gap-1.5">
                            <span
                              class="rounded-full px-2 py-0.5 text-[11px] font-medium"
                              :class="
                                fact.category === 'taboo'
                                  ? 'bg-[var(--semantic-urgent-soft)] text-[var(--semantic-urgent)]'
                                  : 'bg-[var(--semantic-neutral-fill)] text-[var(--text-secondary)]'
                              "
                            >
                              {{ FACT_CAT_LABELS[fact.category] ?? fact.category }}
                            </span>
                            <span
                              v-if="fact.layer && LAYER_LABELS[fact.layer]"
                              class="text-[11.5px] text-[var(--text-tertiary)]"
                            >
                              {{ LAYER_LABELS[fact.layer] }}
                            </span>
                            <KBadge
                              v-if="updatedFactIds.has(fact.id)"
                              tone="ochre"
                              data-testid="memory-evolution-badge"
                            >
                              已更新
                            </KBadge>
                            <span class="num ml-auto text-[11.5px] text-[var(--text-tertiary)]">
                              {{ shortDate(fact.captured_at || fact.created_at) }}
                            </span>
                          </div>
                          <div class="mt-1.5 text-[15px] leading-[1.6] text-[var(--text-primary)]">
                            {{ fact.content }}
                          </div>
                        </div>

                        <div class="flex shrink-0 items-center gap-0.5" @click.stop>
                          <KButton variant="text" size="sm" @click="startEditFact(fact)">
                            改
                          </KButton>
                          <KButton
                            v-if="fact.extraction_log_id"
                            variant="text"
                            size="sm"
                            :disabled="saving"
                            @click="revokeFactItem(fact)"
                          >
                            撤销
                          </KButton>
                          <KButton
                            variant="text"
                            size="sm"
                            class="!text-[var(--semantic-urgent)]"
                            @click="deleteFact(fact)"
                          >
                            删
                          </KButton>
                          <button
                            type="button"
                            class="inline-flex h-8 w-8 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                            title="反馈有误"
                            aria-label="反馈有误"
                            @click="reportFactBadCase(fact)"
                          >
                            <KIcon name="thumbsDown" :size="13" />
                          </button>
                        </div>
                      </div>

                      <div
                        v-if="expandedFacts.has(fact.id)"
                        class="mt-2.5 space-y-2 rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3 py-2 text-[12.5px] text-[var(--text-secondary)]"
                      >
                        <div class="flex items-start justify-between gap-2">
                          <span class="min-w-0 flex-1 leading-relaxed">
                            出处：{{ fact.evidence || '手动补录 / 未附出处' }}
                          </span>
                          <button
                            v-if="fact.thumb_url"
                            type="button"
                            data-testid="fact-view-image"
                            class="shrink-0 font-medium text-[var(--semantic-urgent)] hover:underline"
                            @click.stop="openFactLightbox(fact.thumb_url)"
                          >
                            看原图
                          </button>
                        </div>
                        <div
                          v-if="fact.raw_text"
                          class="rounded-[6px] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-[12px] leading-relaxed text-[var(--text-tertiary)]"
                        >
                          原文：{{ fact.raw_text }}
                        </div>
                      </div>
                    </div>
                  </template>
                </div>
              </div>

              <KEmpty
                v-else
                title="还没有记录任何记忆"
                description="点上方「记一笔」或发语音 / 截图，系统会自动清洗去重并归档到这里。"
              />

              <!-- Memory 2.0 已被替代的历史记忆演进折叠区 -->
              <div
                v-if="supersededFacts.length"
                class="mt-4 overflow-hidden rounded-[var(--radius-md)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
              >
                <button
                  type="button"
                  class="flex min-h-[46px] w-full items-center justify-between gap-2 px-4 py-2.5 text-left text-[13px] font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)]/50"
                  :aria-expanded="showSuperseded"
                  data-testid="memory-superseded-toggle"
                  @click="showSuperseded = !showSuperseded"
                >
                  <span>已更新的历史记忆（<span class="num">{{ supersededFacts.length }}</span> 条）</span>
                  <KIcon
                    name="down"
                    :size="14"
                    class="transition-transform duration-200"
                    :class="showSuperseded ? 'rotate-180' : ''"
                  />
                </button>
                <div
                  v-if="showSuperseded"
                  class="divide-y divide-[var(--border-subtle)] border-t border-[var(--border-hairline)] px-4"
                >
                  <div
                    v-for="oldFact in supersededFacts"
                    :key="oldFact.id"
                    class="py-3 text-[13px]"
                  >
                    <div class="flex items-center gap-2 text-[11.5px] text-[var(--text-tertiary)]">
                      <KBadge tone="mute">已被新记忆替代</KBadge>
                      <span class="num">{{ shortDate(oldFact.created_at) }}</span>
                    </div>
                    <p class="mt-1 text-[var(--text-tertiary)] line-through">
                      {{ oldFact.content }}
                    </p>
                  </div>
                </div>
              </div>

              <!-- 关联日程 / 重要日子（轻量附在时间线末尾，不额外占一个 Tab） -->
              <div
                v-if="events.length"
                class="mt-4 overflow-hidden rounded-[var(--radius-md)] bg-[var(--bg-surface)] px-4 py-3 shadow-[var(--shadow-card)]"
              >
                <div class="mb-2 text-[12px] font-medium text-[var(--text-tertiary)]">
                  重要日程与纪念日（<span class="num">{{ events.length }}</span>）
                </div>
                <div class="divide-y divide-[var(--border-subtle)]">
                  <div
                    v-for="ev in events"
                    :key="ev.id"
                    class="flex items-center justify-between gap-3 py-2 text-[13.5px]"
                    data-testid="event-row"
                  >
                    <span class="text-[var(--text-primary)]">{{ ev.title }}</span>
                    <span class="num shrink-0 text-[12px] text-[var(--text-tertiary)]">
                      {{ ev.occurs_on }}
                    </span>
                  </div>
                </div>
              </div>

              <div class="pt-4">
                <KButton variant="text" size="sm" @click="manualFactOpen = true">
                  <KIcon name="plus" :size="14" />
                  <span>手动补一条记忆</span>
                </KButton>
              </div>
            </div>

            <!-- Tab 2 · 人情与往来 -->
            <div v-else-if="ptab === 'ledger'" class="k-fade-in pt-3" data-testid="person-panel-ledger">
              <div class="overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
                <div class="grid grid-cols-2 divide-x divide-[var(--border-hairline)] border-b border-[var(--border-hairline)]">
                  <div class="px-4 py-3.5">
                    <div class="text-[12px] text-[var(--text-tertiary)]">我付 TA（送礼 / 请客）</div>
                    <div class="num mt-1 text-[18px] font-semibold text-[var(--text-primary)]">
                      ¥{{ formatMoney(detail.relationship.total_out) }}
                    </div>
                  </div>
                  <div class="px-4 py-3.5">
                    <div class="text-[12px] text-[var(--text-tertiary)]">TA 付我（回礼 / 订单）</div>
                    <div class="num mt-1 text-[18px] font-semibold text-[var(--text-primary)]">
                      ¥{{ formatMoney(detail.relationship.total_in) }}
                    </div>
                  </div>
                </div>

                <div v-if="ledger.length" class="divide-y divide-[var(--border-subtle)] px-4">
                  <div
                    v-for="item in ledger"
                    :key="item.id"
                    class="flex min-h-[52px] items-center justify-between gap-3 py-3 text-[14px]"
                    data-testid="ledger-row"
                  >
                    <div class="min-w-0">
                      <div class="flex items-center gap-2 text-[var(--text-primary)]">
                        <KBadge tone="mute">{{ KIND_LABELS[item.kind] ?? item.kind }}</KBadge>
                        <span class="num text-[12.5px] text-[var(--text-tertiary)]">
                          {{ item.occurred_at }}
                        </span>
                      </div>
                      <div
                        v-if="item.note"
                        class="mt-1 truncate text-[13px] text-[var(--text-secondary)]"
                      >
                        {{ item.note }}
                      </div>
                    </div>
                    <div class="flex shrink-0 items-center gap-2">
                      <span
                        class="num font-semibold"
                        :class="
                          item.direction === 'in'
                            ? 'text-[var(--text-primary)]'
                            : 'text-[var(--text-secondary)]'
                        "
                      >
                        {{ item.direction === 'in' ? '+' : '−' }}¥{{ formatMoney(item.amount) }}
                      </span>
                      <KButton
                        variant="text"
                        size="sm"
                        class="!text-[var(--semantic-urgent)]"
                        data-testid="ledger-delete"
                        @click="deleteLedger(item)"
                      >
                        删
                      </KButton>
                    </div>
                  </div>
                </div>
                <div v-else class="px-4 py-8">
                  <KEmpty
                    title="还没有人情与往来记录"
                    description="记录送礼、请客、互相帮忙或订单金额，日后往来心里有数。"
                  />
                </div>
              </div>

              <div class="pt-4">
                <KButton variant="line" size="sm" @click="openLedgerSheet">
                  <KIcon name="plus" :size="14" />
                  <span>记一笔人情 / 往来</span>
                </KButton>
              </div>
            </div>

            <!-- Tab 3 · 关联人 -->
            <div v-else-if="ptab === 'relations'" class="k-fade-in pt-3" data-testid="person-panel-relations">
              <div
                v-if="relations.length"
                class="divide-y divide-[var(--border-hairline)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
              >
                <div
                  v-for="rel in relations"
                  :key="rel.id"
                  class="flex min-h-[56px] items-center justify-between gap-3 px-4 py-3"
                  data-testid="relation-row"
                >
                  <RouterLink
                    :to="{
                      name: 'person',
                      params: { id: rel.peer_person_id ?? rel.target_person_id },
                    }"
                    class="flex min-w-0 flex-1 items-center gap-3 text-left transition-colors hover:text-[var(--accent)]"
                  >
                    <div class="min-w-0 flex-1">
                      <div class="flex flex-wrap items-center gap-2">
                        <span class="text-[15px] font-semibold text-[var(--text-primary)]">
                          {{ rel.peer_nickname || `客户 #${rel.peer_person_id ?? rel.target_person_id}` }}
                        </span>
                        <KBadge tone="mute">
                          {{ rel.relation_label || RELATION_TYPE_LABELS[rel.relation_type] || rel.relation_type }}
                        </KBadge>
                      </div>
                      <p
                        v-if="rel.note || rel.peer_summary"
                        class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]"
                      >
                        {{ rel.note || rel.peer_summary }}
                      </p>
                    </div>
                    <KIcon name="chev" :size="15" class="shrink-0 text-[var(--text-tertiary)]" />
                  </RouterLink>
                  <KButton
                    variant="text"
                    size="sm"
                    class="shrink-0 !text-[var(--semantic-urgent)]"
                    data-testid="relation-delete"
                    @click="removeRelation(rel)"
                  >
                    移除
                  </KButton>
                </div>
              </div>

              <div
                v-else
                class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] px-4 py-8 shadow-[var(--shadow-card)]"
              >
                <KEmpty
                  title="还没有关联人"
                  description="记录 TA 的上级、下属、介绍人、合作伙伴或家人，见面前一眼看清人脉网。"
                />
              </div>

              <div class="pt-4">
                <KButton variant="line" size="sm" data-testid="relation-add-btn" @click="openRelationSheet">
                  <KIcon name="plus" :size="14" />
                  <span>添加关联人</span>
                </KButton>
              </div>
            </div>
          </section>
        </div>

        <KEmpty v-else title="找不到这位客户" />
      </div>
    </div>

    <!-- 编辑档案抽屉 -->
    <PersonEditSheet
      v-if="detail && editSheetMounted"
      v-model:open="editSheetOpen"
      :person-id="personId"
      :detail="detail"
      :profile-fields="profileFields"
      @saved="onArchiveSaved"
      @fields-updated="(next) => { profileFields = next }"
    />

    <!-- 记一笔人情 / 往来抽屉 -->
    <PersonLedgerSheet
      v-if="ledgerSheetMounted"
      v-model:open="ledgerSheetOpen"
      :person-id="personId"
      @saved="onLedgerSaved"
    />

    <!-- 双风格跟进话术抽屉 -->
    <FollowupScriptSheet
      v-if="followupSheetMounted"
      v-model:open="followupSheetOpen"
      :person-id="personId"
      :person-name="detail?.nickname ?? ''"
    />

    <!-- 记一笔（手动补录记忆 / 跳转语音截图录入） -->
    <KSheet v-model:open="manualFactOpen" title="记一笔">
      <div class="space-y-4">
        <KTextarea
          v-model="manualFact.content"
          label="记忆内容"
          placeholder="比如：汇报喜欢先听结论、不喝咖啡偏爱老白茶、下周二去上海出差"
          :rows="3"
          maxlength="2000"
        />
        <div class="grid grid-cols-2 gap-2.5">
          <KSelect
            :model-value="manualFact.category"
            label="类别"
            :options="FACT_CATEGORIES"
            @update:model-value="(v) => { manualFact.category = (v as typeof manualFact.category) || 'preference' }"
          />
          <KSelect
            :model-value="manualFact.layer"
            label="层级"
            :options="FIELD_LAYERS"
            @update:model-value="(v) => { manualFact.layer = (v as typeof manualFact.layer) || 'behavior' }"
          />
        </div>
        <div class="flex items-center justify-between rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3.5 py-2.5 text-[12.5px]">
          <span class="text-[var(--text-secondary)]">有聊天截图或语音需要批量整理？</span>
          <button
            type="button"
            class="font-medium text-[var(--accent)] hover:underline"
            @click="() => { manualFactOpen = false; goIngestForPerson() }"
          >
            去语音 / 截图录入
          </button>
        </div>
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="manualFactOpen = false">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="saving"
          @click="createManualFact"
        >
          记入档案
        </KButton>
      </template>
    </KSheet>

    <!-- 设提醒（跟进待办 / 重要日程） -->
    <KSheet v-model:open="reminderSheetOpen" title="设提醒">
      <form id="person-quick-reminder-form" class="space-y-4" @submit.prevent="createQuickReminder">
        <KSegmented
          :model-value="reminderForm.kind"
          :options="[
            { label: '跟进待办', value: 'todo' },
            { label: '重要日程', value: 'event' },
          ]"
          full-width
          @update:model-value="(v) => { reminderForm.kind = v as 'todo' | 'event' }"
        />
        <KInput
          v-model="reminderForm.title"
          label="提醒内容"
          placeholder="比如：汇报 Q4 复盘材料、提前一周准备生日伴手礼"
          maxlength="120"
        />
        <KInput
          v-model="reminderForm.date"
          label="日期"
          type="date"
          tabular
        />
        <KTextarea
          v-if="reminderForm.kind === 'todo'"
          v-model="reminderForm.detail"
          label="备注（可选）"
          placeholder="补充背景或需要提前准备的事项"
          :rows="2"
          maxlength="500"
        />
      </form>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="reminderSheetOpen = false">取消</KButton>
        <KButton
          variant="primary"
          type="submit"
          form="person-quick-reminder-form"
          class="flex-1"
          :loading="saving"
        >
          保存提醒
        </KButton>
      </template>
    </KSheet>

    <!-- 添加关联人抽屉 -->
    <KSheet v-model:open="relationSheetOpen" title="添加关联人">
      <div class="space-y-4">
        <KSelect
          :model-value="relationForm.targetPersonId"
          label="关联客户"
          :options="relationPersonOptions"
          placeholder="选择一位已有客户…"
          @update:model-value="(v) => { relationForm.targetPersonId = typeof v === 'number' ? v : null }"
        />
        <KSelect
          :model-value="relationForm.relationType"
          label="关系类型"
          :options="RELATION_TYPE_OPTIONS"
          @update:model-value="(v) => { relationForm.relationType = String(v || 'colleague') }"
        />
        <KInput
          v-model="relationForm.note"
          label="关系说明（可选）"
          placeholder="比如：同一项目决策人、由陈总引荐认识"
          maxlength="120"
        />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="relationSheetOpen = false">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="saving"
          @click="submitAddRelation"
        >
          添加关联
        </KButton>
      </template>
    </KSheet>

    <ImageLightbox
      v-if="factLightboxMounted"
      v-model:show="factLightboxOpen"
      v-model:index="factLightboxIndex"
      :images="factLightboxImages"
    />

    <BadCaseReportModal
      v-model:open="badCaseOpen"
      :source-channel="badCaseTarget.sourceChannel"
      :raw-input="badCaseTarget.rawInput"
      :raw-output="badCaseTarget.rawOutput"
    />
  </div>
</template>
