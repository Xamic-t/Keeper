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
  PersonTagOut,
  ProfileFieldOut,
  TemperatureOut,
} from '@/api/types'
import type { LightboxImage } from '@/components/ImageLightbox.vue'
import PersonsListPane from '@/components/PersonsListPane.vue'
import AutoUpdateBanner from '@/components/AutoUpdateBanner.vue'
import BadCaseReportModal from '@/components/BadCaseReportModal.vue'
import PersonaTagPills from '@/components/person/PersonaTagPills.vue'
import PersonRecommendSection from '@/components/person/PersonRecommendSection.vue'
import PersonTemperatureCard from '@/components/person/PersonTemperatureCard.vue'
import { v110Api } from '@/api/v110'
import { useProductsStore } from '@/stores/products'
import {
  KButton,
  KEmpty,
  KIcon,
  KIconButton,
  KInput,
  KMenu,
  KSelect,
  KSheet,
  KSkeleton,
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
const ptab = ref<'timeline' | 'facts' | 'ledger' | 'events'>('timeline')
const loadedLedger = ref(false)
const loadedEvents = ref(false)
const profileFieldsLoaded = ref(false)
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

// ── 抽屉 / 编辑状态（按需挂载，首次点开才加载抽屉 chunk） ──
const editSheetOpen = ref(false)
const editSheetMounted = ref(false)
const ledgerSheetOpen = ref(false)
const ledgerSheetMounted = ref(false)
const followupSheetOpen = ref(false)
const followupSheetMounted = ref(false)
const manualFactOpen = ref(false)
const showTagAdder = ref(false)
const editingFactId = ref<number | null>(null)
const badCaseOpen = ref(false)
const badCaseTarget = ref({ rawInput: '', rawOutput: '', sourceChannel: 'extract' as 'extract' | 'recommend' })
const dismissedLogIds = ref<Set<number>>(new Set())

const latestFactBatch = computed(() => {
  const counts = new Map<number, number>()
  for (const f of facts.value) {
    if (f.extraction_log_id && f.status !== 'revoked' && !dismissedLogIds.value.has(f.extraction_log_id)) {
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
    toast.success('已撤销该条事实')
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

const STAGES: Record<string, string> = {
  new: '新识',
  familiar: '熟悉',
  core: '核心',
  cold: '冷淡',
}

const KIND_LABELS: Record<string, string> = {
  gift: '送礼',
  tip: '打赏',
  order: '订单',
  payment: '付款',
  refund: '退款',
}

const ROLE_LABELS: Record<string, string> = {
  customer: '客户',
  ge_jie: '哥姐',
  dealer: '经销商',
  supplier: '供应商',
  decision_maker: '决策人',
  end_user: '终端用户',
}
const roleLabel = (role: string) => ROLE_LABELS[role] ?? role
const rolesText = computed(() =>
  (detail.value?.relationship.roles ?? []).map(roleLabel).join(' / '),
)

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
const FACT_CAT_LABELS: Record<string, string> = Object.fromEntries(
  FACT_CATEGORIES.map((c) => [c.value, c.label]),
)

const isPool = computed(() => detail.value?.relationship.circle === 'pool')
const profileValues = computed<Record<string, unknown>>(
  () => (detail.value?.profile as Record<string, unknown>) ?? {},
)

const moreMenuItems = computed<MenuItem[]>(() => [
  { key: 'followup_script', label: '生成跟进话术', icon: 'chat' },
  { key: 'ingest_for_person', label: '给 TA 投喂', icon: 'photos' },
  {
    key: 'toggle_circle',
    label: isPool.value ? '移入核心圈' : '移回泛客池',
    icon: 'persons',
  },
  { key: 'export_md', label: '导出个人档案（Markdown）', icon: 'download' },
  { key: 'export_json', label: '导出个人档案（JSON）', icon: 'download' },
  { key: 'delete', label: '删除这个人', icon: 'trash', danger: true },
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
const derivedTags = computed<string[]>(() => detail.value?.derived_tags ?? [])

const lastContactText = computed(() => {
  const iso = detail.value?.relationship.last_interaction_at
  if (!iso) return ''
  const at = new Date(iso)
  if (Number.isNaN(at.getTime())) return ''
  const diff = Math.floor((Date.now() - at.getTime()) / 86400000)
  if (diff <= 0) return '今天'
  if (diff === 1) return '昨天'
  return `${diff} 天前`
})

const tabItems = computed<TabItem[]>(() => [
  { key: 'timeline', label: '时间线', count: timeline.value.length },
  { key: 'facts', label: '事实', count: facts.value.length },
  {
    key: 'ledger',
    label: '往来',
    count: loadedLedger.value ? ledger.value.length : (detail.value?.counts.ledger ?? 0),
  },
  {
    key: 'events',
    label: '事件',
    count: loadedEvents.value ? events.value.length : (detail.value?.counts.events ?? 0),
  },
])

/** 事实按 layer 三层分组 */
const factLayers = computed(() => {
  const order: { key: string; label: string }[] = [
    { key: 'meta', label: '元数据' },
    { key: 'behavior', label: '行为' },
    { key: 'attitude', label: '态度' },
    { key: 'other', label: '其它' },
  ]
  const grouped = new Map<string, FactOut[]>()
  for (const f of facts.value) {
    const k = f.layer && LAYER_LABELS[f.layer] ? f.layer : 'other'
    const list = grouped.get(k) ?? []
    list.push(f)
    grouped.set(k, list)
  }
  return order
    .map((o) => ({ ...o, items: grouped.get(o.key) ?? [] }))
    .filter((g) => g.items.length > 0)
})

/** 时间线按月分组 */
const timelineGroups = computed(() => {
  const map = new Map<string, { label: string; items: TimelineItem[] }>()
  for (const item of timeline.value) {
    const at = new Date(item.at)
    const key = Number.isNaN(at.getTime())
      ? '最近'
      : `${at.getFullYear()}-${String(at.getMonth() + 1).padStart(2, '0')}`
    const label = Number.isNaN(at.getTime())
      ? '最近'
      : `${at.getFullYear()} 年 ${at.getMonth() + 1} 月`
    let g = map.get(key)
    if (!g) {
      g = { label, items: [] }
      map.set(key, g)
    }
    g.items.push(item)
  }
  return [...map.values()]
})

function pad(n: number) {
  return String(n).padStart(2, '0')
}

function formatMoney(raw: string | number | undefined): string {
  const num = Number(raw ?? 0)
  if (!Number.isFinite(num)) return '0.00'
  return num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function formatAtShort(item: TimelineItem) {
  const at = new Date(item.at)
  if (Number.isNaN(at.getTime())) return ''
  return `${pad(at.getMonth() + 1)}-${pad(at.getDate())}`
}

function kindLabel(kind: string) {
  if (kind === 'ledger') return '往来'
  if (kind === 'event') return '事件'
  return '事实'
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

const showRecommendationSection = computed(() => {
  if (!detail.value) return false
  if (isPool.value) return hasProductCatalog.value
  return hasProductCatalog.value || inferredPrefs.value.length > 0
})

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
          ? '偏好事实不足 3 条，暂不强行推品'
          : '当前暂无契合且不触碰禁忌的推荐项',
      )
    } else {
      toast.success(`已匹配 ${rows.length} 条软建议`)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '匹配失败')
  } finally {
    matchingPrefs.value = false
  }
}

async function dismissRecommendation(pref: InferredPreferenceOut) {
  // 乐观更新：零延迟移除，失败自动回滚并 Toast 提示
  const prev = [...inferredPrefs.value]
  inferredPrefs.value = inferredPrefs.value.filter((item) => item.id !== pref.id)
  try {
    await api.post(`/inferred-preferences/${pref.id}/dismiss`)
    toast.info(`已忽略「${pref.label}」，后续不再推同类品`)
  } catch (err) {
    inferredPrefs.value = prev
    toast.error(err instanceof Error ? err.message : '忽略失败，已恢复')
  }
}

function locateEvidenceFact(factId: number) {
  ptab.value = 'facts'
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

async function refreshDetailOnly() {
  detail.value = await api.get<PersonDetail>(`/persons/${personId.value}`)
}

async function refreshFactsAndTimeline() {
  const [factList, timelineList] = await Promise.all([
    api.get<FactOut[]>(`/persons/${personId.value}/facts`),
    api.get<TimelineItem[]>(`/persons/${personId.value}/timeline`),
  ])
  facts.value = factList
  timeline.value = timelineList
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
  try {
    const [person, factList, timelineList, temperatureData, prefList, fieldList] =
      await Promise.all([
        api.get<PersonDetail>(`/persons/${personId.value}`),
        api.get<FactOut[]>(`/persons/${personId.value}/facts`),
        api.get<TimelineItem[]>(`/persons/${personId.value}/timeline`),
        api.get<TemperatureOut>(`/persons/${personId.value}/temperature`).catch(() => null),
        api.get<InferredPreferenceOut[]>(`/persons/${personId.value}/inferred-preferences`).catch(
          () => [],
        ),
        profileFieldsLoaded.value
          ? Promise.resolve(profileFields.value)
          : api.get<ProfileFieldOut[]>('/profile-fields').catch(() => []),
        productsStore.ensureLoaded(),
      ])
    detail.value = person
    temperature.value = temperatureData
    inferredPrefs.value = prefList
    profileFields.value = fieldList
    profileFieldsLoaded.value = true
    facts.value = factList
    timeline.value = timelineList
    if (ptab.value === 'ledger') void ensureLedgerLoaded(true)
    if (ptab.value === 'events') void ensureEventsLoaded(true)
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

async function onArchiveSaved() {
  await load({ silent: true })
  void listPaneRef.value?.reload()
}

async function onLedgerSaved() {
  ptab.value = 'ledger'
  await refreshLedgerAndDetail()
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
  // 乐观更新：立即翻转置顶并重排，失败自动回滚并 Toast 提示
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
  // 乐观更新：立即移除标签，失败自动回滚并 Toast 提示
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

async function tagFromEvent(item: PersonEventOut) {
  if (tagBusy.value) return
  tagBusy.value = true
  try {
    await api.post(`/persons/${personId.value}/tags`, {
      label: item.title.slice(0, 30),
      category: 'custom',
    })
    toast.success(`已把「${item.title}」设为标签`)
    await refreshDetailOnly()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '设为标签失败')
  } finally {
    tagBusy.value = false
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
    toast.success('事实已更新')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没保存成功')
  } finally {
    saving.value = false
  }
}

async function deleteFact(fact: FactOut) {
  const ok = await confirm({
    title: '删除事实',
    content: `删掉这条事实？\n\n${fact.content}`,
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
    toast.success('已补录一条事实')
    await refreshFactsAndTimeline()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '补录失败')
  } finally {
    saving.value = false
  }
}

async function deleteLedger(item: LedgerOut) {
  const ok = await confirm({
    title: '删除往来',
    content: `删掉这笔往来？${item.direction === 'in' ? '+' : '-'}${item.amount}`,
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
    toast.success('综述已重新生成')
    await refreshDetailOnly()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '生成失败（可能还没配模型 Key）')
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
    title: '删除这个人',
    content: '删掉这个人？档案、事实、截图、往来与日志会全部清除，且不可恢复。',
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
  if (key === 'followup_script') openFollowupSheet()
  if (key === 'ingest_for_person') goIngestForPerson()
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
  if (next === 'events') void ensureEventsLoaded()
})
watch(personId, (next, prev) => {
  if (next && next !== prev) {
    ptab.value = 'timeline'
    expandedFacts.value = new Set()
    void load()
  }
})
</script>

<template>
  <div
    class="mx-auto max-w-[1040px] @[900px]/app:-mx-14 @[900px]/app:grid @[900px]/app:min-h-full @[900px]/app:max-w-none @[900px]/app:grid-cols-[300px_minmax(0,1fr)]"
  >
    <!-- 桌面左列表（移动端不挂载，避免隐身发起 3 次无用 API 请求） -->
    <div
      v-if="isDesktop"
      class="hidden @[900px]/app:sticky @[900px]/app:top-0 @[900px]/app:block @[900px]/app:max-h-[100dvh] @[900px]/app:overflow-y-auto @[900px]/app:border-r @[900px]/app:border-line @[900px]/app:px-5 @[900px]/app:pb-10"
    >
      <PersonsListPane ref="listPaneRef" :selected-id="personId" />
    </div>

    <!-- 右档案详情 -->
    <div class="min-w-0 @[900px]/app:px-14 @[900px]/app:pb-20">
      <!-- 手机顶部返回栏 -->
      <div
        class="sticky top-0 z-10 -mx-2 flex h-[46px] items-center justify-between bg-bg @[900px]/app:hidden"
      >
        <button
          type="button"
          class="flex items-center gap-0.5 px-2 py-1.5 text-[15px] text-ink-2"
          @click="goBack"
        >
          <KIcon name="back" :size="20" />
          <span>人</span>
        </button>
        <div v-if="detail" class="flex items-center">
          <KButton variant="text" size="sm" data-testid="person-followup-btn-mobile" @click="openFollowupSheet">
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

      <!-- 桌面面包屑（修 docs/36 D8） -->
      <div
        class="hidden items-center gap-1.5 pt-10 text-[12.5px] text-ink-3 @[900px]/app:flex"
      >
        <button type="button" class="hover:text-ink" @click="goBack">人</button>
        <KIcon name="chev" :size="12" />
        <span class="text-ink-2">{{ detail?.nickname ?? '档案' }}</span>
        <div v-if="detail" class="ml-auto flex items-center gap-1.5">
          <KButton variant="text" size="sm" data-testid="person-followup-btn" @click="openFollowupSheet">
            跟进话术
          </KButton>
          <KButton variant="text" size="sm" @click="goIngestForPerson">给 TA 投喂</KButton>
          <KButton variant="line" size="sm" @click="openEditSheet">编辑</KButton>
          <KMenu :items="moreMenuItems" @select="onMoreSelect">
            <KIconButton label="更多" size="sm">
              <KIcon name="more" :size="17" />
            </KIconButton>
          </KMenu>
        </div>
      </div>

      <KSkeleton v-if="loading" variant="detail" />

      <div
        v-else-if="detail"
        class="k-fade-in flex flex-col @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_296px] @[900px]/app:items-start @[900px]/app:gap-[52px]"
      >
        <!-- 主列 -->
        <div class="contents @[900px]/app:block">
          <!-- 头部 + 标签 -->
          <header class="order-1 pt-2 pb-[18px] @[900px]/app:pt-4 @[900px]/app:pb-[22px]">
            <h1 class="type-title-1 text-[var(--text-primary)]">
              {{ detail.nickname }}
            </h1>
            <p v-if="detail.aliases.length" class="mt-1 text-[13px] text-[var(--text-tertiary)]">
              又称：{{ detail.aliases.join(' · ') }}
            </p>
            <div class="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13.5px] text-[var(--text-secondary)]">
              <span>{{ subjectLabel }}</span>
              <template v-if="rolesText">
                <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
                <span>{{ rolesText }}</span>
              </template>
              <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
              <span>
                {{ stageLabel }}<span v-if="stageIsManual" class="ml-1 text-[12px] text-[var(--text-tertiary)]">· 手动</span>
              </span>
              <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
              <span>{{ isPool ? '泛客池' : '核心圈' }}</span>
              <template v-if="lastContactText">
                <span class="h-[3px] w-[3px] rounded-full bg-[var(--text-tertiary)]" />
                <span class="num">最近联系 {{ lastContactText }}</span>
              </template>
            </div>

            <!-- v1.1.0 身份/人群小标签（一键增删改，预设 + 自定义） -->
            <div class="mt-3">
              <PersonaTagPills
                v-model="personaTagsModel"
                :person-id="personId"
              />
            </div>

            <!-- 轻量自动更新撤销条（本档案存在自动抽取批次时出现） -->
            <div v-if="latestFactBatch" class="mt-3.5">
              <AutoUpdateBanner
                :log-id="latestFactBatch.logId"
                :count="latestFactBatch.count"
                compact
                @revoked="onAutoBatchRevoked"
                @dismissed="onAutoBatchDismissed"
                @report="(p) => { badCaseTarget = { sourceChannel: 'extract', ...p }; badCaseOpen = true }"
              />
            </div>

            <!-- 人设标签 -->
            <div class="mt-3.5 flex flex-wrap items-center gap-1.5">
              <KTag
                v-for="tag in personaTags"
                :key="tag.id"
                :pinned="tag.is_pinned"
              >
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
                  class="relative ml-0.5 text-ink-3 hover:text-ink before:absolute before:-inset-[17px] before:content-[''] sm:before:hidden"
                  @click="removeTag(tag)"
                >
                  <KIcon name="x" :size="11" />
                </button>
              </KTag>
              <button
                type="button"
                class="relative inline-flex h-[26px] items-center gap-1 rounded-[6px] border border-line-2 px-2.5 text-[12.5px] text-ink-2 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-y-2.5 before:-inset-x-1 before:content-[''] sm:before:hidden"
                @click="showTagAdder = !showTagAdder"
              >
                <KIcon name="plus" :size="12" />
                <span>标签</span>
              </button>
            </div>

            <!-- 添加标签条（默认折叠，展开可添加；始终提供 testid 供交互） -->
            <div v-if="showTagAdder" class="mt-3 flex flex-wrap items-center gap-2">
              <div class="min-w-[160px] flex-1">
                <KInput
                  v-model="newTag.label"
                  placeholder="加一个人设标签，如 建材老板 / 40+"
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

            <div v-if="derivedTags.length" class="mt-2.5 flex flex-wrap items-center gap-1.5">
              <span class="text-[11.5px] text-ink-3">事实派生</span>
              <span
                v-for="tag in derivedTags"
                :key="tag"
                class="rounded-[5px] bg-bg-2/70 px-2 py-0.5 text-[11.5px] text-ink-3"
              >
                {{ tag }}
              </span>
            </div>
          </header>

          <!-- 综述 -->
          <section class="order-3 mt-2">
            <div class="mb-2.5 flex items-center justify-between">
              <div class="flex items-center gap-2 text-[12.5px] font-semibold tracking-[0.04em] text-ink-3">
                <span>综述</span>
                <span class="font-normal tracking-normal">AI 整理</span>
                <span
                  v-if="detail.summary_stale && (facts.length > 0 || Boolean(detail.summary))"
                  class="font-medium tracking-normal text-ochre"
                >
                  · 有新事实，更新中
                </span>
              </div>
              <KIconButton
                label="重写综述"
                size="sm"
                :disabled="rewriting"
                @click="rewriteSummary"
              >
                <KSpinner v-if="rewriting" size="sm" />
                <KIcon v-else name="refresh" :size="16" />
              </KIconButton>
            </div>
            <p
              v-if="detail.summary"
              class="max-w-[640px] border-l-2 border-line-2 pl-4 font-serif text-[17px] leading-[1.95] tracking-[0.01em] text-ink @[900px]/app:text-[18px]"
            >
              {{ detail.summary }}
            </p>
            <p v-else-if="isPool" class="flex items-center gap-3 text-[13.5px] text-ink-3">
              <span>泛客池默认不自动生成综述。</span>
              <KButton variant="line" size="sm" :loading="rewriting" @click="rewriteSummary">
                生成综述
              </KButton>
            </p>
            <p v-else class="text-[14px] text-ink-3">
              还没有综述。确认几条事实后会自动生成。
            </p>
          </section>

          <!-- 可推荐产品 / 礼赠灵感（双依据推荐） -->
          <PersonRecommendSection
            v-if="showRecommendationSection"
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

          <!-- 分页签：时间线 / 事实 / 往来 / 事件 -->
          <section class="order-5 mt-7">
            <KTabs
              :model-value="ptab"
              :items="tabItems"
              sticky
              @update:model-value="(v) => { ptab = v as typeof ptab }"
            />

            <!-- 时间线 -->
            <div v-if="ptab === 'timeline'" class="k-fade-in">
              <div v-if="timelineGroups.length">
                <div v-for="group in timelineGroups" :key="group.label">
                  <div class="pt-5 pb-1.5 text-[12px] font-semibold tracking-[0.06em] text-ink-3">
                    {{ group.label }}
                  </div>
                  <div class="divide-y divide-line">
                    <div
                      v-for="(item, idx) in group.items"
                      :key="idx"
                      class="grid grid-cols-[48px_1fr] gap-3 py-[11px]"
                    >
                      <span class="num pt-0.5 text-[12.5px] text-ink-3">
                        {{ formatAtShort(item) }}
                      </span>
                      <div class="min-w-0">
                        <div class="text-[11.5px] font-semibold tracking-[0.04em] text-ink-3">
                          {{ kindLabel(item.kind) }}
                        </div>
                        <div class="flex items-baseline justify-between gap-3">
                          <span class="text-[15px] leading-[1.6] text-ink">{{ item.title }}</span>
                          <span
                            v-if="item.amount"
                            class="num shrink-0 text-[14.5px] font-semibold"
                            :class="item.direction === 'out' ? 'text-ink-2' : 'text-ink'"
                          >
                            {{ item.direction === 'out' ? '−' : '+' }}¥{{ formatMoney(item.amount) }}
                          </span>
                        </div>
                        <p v-if="item.detail" class="mt-0.5 text-[12.5px] text-ink-3">
                          {{ item.detail }}
                        </p>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
              <KEmpty
                v-else
                title="时间线还是空的"
                description="确认几条事实后，这里按时间排出来"
              />
            </div>

            <!-- 事实（三层分组 + 出处折叠 + 编辑删除 + 手动补录） -->
            <div v-else-if="ptab === 'facts'" class="k-fade-in">
              <div v-if="factLayers.length">
                <div v-for="group in factLayers" :key="group.key">
                  <div class="pt-5 pb-1 text-[12px] font-semibold tracking-[0.08em] text-ink-3">
                    {{ group.label }}
                  </div>
                  <div class="divide-y divide-line">
                    <div
                      v-for="fact in group.items"
                      :key="fact.id"
                      :data-fact-id="fact.id"
                      class="py-[13px] transition-colors"
                      :class="highlightedFactId === fact.id ? 'bg-seal/8 px-2 -mx-2 rounded-[6px]' : ''"
                    >
                      <template v-if="editingFactId === fact.id">
                        <KTextarea v-model="factForm.content" :rows="3" maxlength="2000" />
                        <div class="mt-2.5 flex flex-wrap items-center gap-3">
                          <label class="flex items-center gap-2 text-[12.5px] text-ink-3">
                            <span>权重</span>
                            <input
                              v-model.number="factForm.weight"
                              type="range"
                              min="0"
                              max="1"
                              step="0.1"
                              class="w-28 accent-ink"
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
                        <div
                          class="cursor-pointer"
                          @click="toggleFactEvidence(fact.id)"
                        >
                          <div class="flex items-start justify-between gap-2">
                            <div class="text-[15px] leading-[1.6] text-ink">{{ fact.content }}</div>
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
                                class="!text-seal"
                                @click="deleteFact(fact)"
                              >
                                删
                              </KButton>
                              <button
                                type="button"
                                class="inline-flex h-7 w-7 items-center justify-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
                                title="报错"
                                aria-label="报错"
                                @click="reportFactBadCase(fact)"
                              >
                                <KIcon name="thumbsDown" :size="13" />
                              </button>
                            </div>
                          </div>
                          <div class="num mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12.5px] text-ink-3">
                            <span>{{ FACT_CAT_LABELS[fact.category] ?? fact.category }}</span>
                            <span :class="fact.confidence < 0.7 ? 'font-semibold text-ochre' : ''">
                              置信 {{ fact.confidence.toFixed(2) }}{{ fact.confidence < 0.7 ? ' · 存疑' : '' }}
                            </span>
                            <span>权重 {{ fact.weight.toFixed(2) }}</span>
                          </div>
                          <div
                            v-if="expandedFacts.has(fact.id)"
                            class="mt-2 space-y-2 rounded-[8px] bg-bg-2 px-3 py-2 text-[12.5px] text-ink-2"
                          >
                            <div class="flex items-start justify-between gap-2">
                              <span class="min-w-0 flex-1 leading-relaxed">
                                出处：{{ fact.evidence || '手动补录 / 未附出处' }}
                              </span>
                              <button
                                v-if="fact.thumb_url"
                                type="button"
                                data-testid="fact-view-image"
                                class="shrink-0 font-medium text-seal hover:underline"
                                @click.stop="openFactLightbox(fact.thumb_url)"
                              >
                                看原图
                              </button>
                            </div>
                            <div
                              v-if="fact.raw_text"
                              class="rounded-[6px] border border-line bg-surface px-2.5 py-1.5 text-[12px] leading-relaxed text-ink-3"
                            >
                              原文：{{ fact.raw_text }}
                            </div>
                          </div>
                        </div>
                      </template>
                    </div>
                  </div>
                </div>
              </div>
              <KEmpty
                v-else
                title="还没有确认的事实"
                description="投喂截图后去「确认」里过一遍，或直接手动补录"
              />

              <div class="py-4">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 text-[13px] text-ink-2 hover:text-ink"
                  @click="manualFactOpen = true"
                >
                  <KIcon name="plus" :size="14" />
                  <span>手动补一条</span>
                </button>
              </div>
            </div>

            <!-- 往来 -->
            <div v-else-if="ptab === 'ledger'" class="k-fade-in">
              <div class="mt-2 divide-y divide-line border-b border-line">
                <div class="flex justify-between py-3 text-[14px]">
                  <span class="text-ink-3">TA 付我</span>
                  <span class="num font-semibold text-ink">
                    ¥{{ formatMoney(detail.relationship.total_in) }}
                  </span>
                </div>
                <div class="flex justify-between py-3 text-[14px]">
                  <span class="text-ink-3">我付 TA</span>
                  <span class="num text-ink">
                    ¥{{ formatMoney(detail.relationship.total_out) }}
                  </span>
                </div>
              </div>

              <div v-if="ledger.length" class="divide-y divide-line">
                <div
                  v-for="item in ledger"
                  :key="item.id"
                  class="flex items-center justify-between gap-3 py-3 text-[14px]"
                  data-testid="ledger-row"
                >
                  <div class="min-w-0">
                    <div class="text-ink">
                      <span class="num text-ink-3">{{ item.occurred_at }}</span>
                      <span> · {{ KIND_LABELS[item.kind] ?? item.kind }}</span>
                    </div>
                    <div v-if="item.note" class="mt-0.5 truncate text-[12.5px] text-ink-3">
                      {{ item.note }}
                    </div>
                  </div>
                  <div class="flex shrink-0 items-center gap-2">
                    <span
                      class="num font-semibold"
                      :class="item.direction === 'in' ? 'text-ink' : 'text-ink-2'"
                    >
                      {{ item.direction === 'in' ? '+' : '−' }}¥{{ formatMoney(item.amount) }}
                    </span>
                    <KButton
                      variant="text"
                      size="sm"
                      class="!text-seal"
                      data-testid="ledger-delete"
                      @click="deleteLedger(item)"
                    >
                      删
                    </KButton>
                  </div>
                </div>
              </div>
              <KEmpty v-else title="还没有往来记录" />

              <div class="py-4">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 text-[13px] text-ink-2 hover:text-ink"
                  @click="openLedgerSheet"
                >
                  <KIcon name="plus" :size="14" />
                  <span>记一笔</span>
                </button>
              </div>
            </div>

            <!-- 事件 -->
            <div v-else-if="ptab === 'events'" class="k-fade-in">
              <div v-if="events.length" class="divide-y divide-line">
                <div
                  v-for="item in events"
                  :key="item.id"
                  class="flex items-center gap-3 py-3.5"
                  data-testid="event-row"
                >
                  <span class="w-1 self-stretch rounded-full bg-line-2" />
                  <div class="min-w-0 flex-1">
                    <div class="text-[15px] font-medium text-ink">{{ item.title }}</div>
                    <div class="num text-[12.5px] text-ink-3">{{ item.occurs_on }}</div>
                  </div>
                  <KButton
                    variant="text"
                    size="sm"
                    :disabled="tagBusy"
                    @click="tagFromEvent(item)"
                  >
                    设为标签
                  </KButton>
                </div>
              </div>
              <KEmpty v-else title="还没有事件" />
            </div>
          </section>
        </div>

        <!-- 侧栏（温度 + 关键信息） -->
        <aside class="contents @[900px]/app:sticky @[900px]/app:top-6 @[900px]/app:block @[900px]/app:pt-8">
          <!-- 关系温度（泛客池隐藏，Batch M1；高内聚子组件） -->
          <PersonTemperatureCard
            v-if="temperature && !isPool"
            :temperature="temperature"
            :reset-key="personId"
          />

          <!-- 禁忌 + 关键信息 -->
          <section class="order-4 divide-y divide-line">
            <div
              v-if="detail.relationship.taboo.length"
              class="flex items-center gap-3 py-3.5"
            >
              <SealMark text="忌" size="sm" />
              <div class="text-[14.5px] text-ink">
                <div>{{ detail.relationship.taboo.join(' · ') }}</div>
                <span class="block text-[12.5px] text-ink-3">聊天时避开</span>
              </div>
            </div>

            <div v-if="birthdayText" class="flex items-baseline justify-between gap-3 py-3 text-[14px]">
              <span class="text-[13px] text-ink-3">生日</span>
              <span class="num text-right text-ink">{{ birthdayText }}</span>
            </div>

            <div v-if="budgetText" class="flex items-baseline justify-between gap-3 py-3 text-[14px]">
              <span class="text-[13px] text-ink-3">送礼预算</span>
              <span class="num text-right text-ink">{{ budgetText }}</span>
            </div>

            <div class="flex items-baseline justify-between gap-3 py-3 text-[14px]">
              <span class="text-[13px] text-ink-3">往来</span>
              <div class="text-right">
                <div class="num text-ink">TA 付我 ¥{{ formatMoney(detail.relationship.total_in) }}</div>
                <div class="num text-[12px] text-ink-3">
                  我付 TA ¥{{ formatMoney(detail.relationship.total_out) }}
                </div>
                <button
                  type="button"
                  class="mt-1 text-[12.5px] font-medium text-ink-2 underline decoration-line-2 underline-offset-4 hover:text-ink"
                  @click="openLedgerSheet"
                >
                  记一笔
                </button>
              </div>
            </div>

            <div v-if="detail.note" class="py-3 text-[13.5px]">
              <div class="mb-1 text-[12.5px] text-ink-3">备注</div>
              <p class="whitespace-pre-wrap leading-relaxed text-ink-2">{{ detail.note }}</p>
            </div>

            <template v-for="field in profileFields" :key="field.id">
              <div
                v-if="profileValues[field.key] !== undefined && profileValues[field.key] !== '' && profileValues[field.key] !== null"
                class="flex items-baseline justify-between gap-3 py-3 text-[14px]"
              >
                <span class="text-[13px] text-ink-3">{{ field.label }}</span>
                <span class="text-right text-ink">
                  {{
                    Array.isArray(profileValues[field.key])
                      ? (profileValues[field.key] as string[]).join('、')
                      : typeof profileValues[field.key] === 'boolean'
                        ? profileValues[field.key]
                          ? '是'
                          : '否'
                        : String(profileValues[field.key])
                  }}
                </span>
              </div>
            </template>
          </section>
        </aside>
      </div>

      <KEmpty v-else title="找不到这个人" />
    </div>

    <!-- 编辑档案抽屉（按需懒载） -->
    <PersonEditSheet
      v-if="detail && editSheetMounted"
      v-model:open="editSheetOpen"
      :person-id="personId"
      :detail="detail"
      :profile-fields="profileFields"
      @saved="onArchiveSaved"
      @fields-updated="(next) => { profileFields = next }"
    />

    <!-- 记一笔往来抽屉（按需懒载） -->
    <PersonLedgerSheet
      v-if="ledgerSheetMounted"
      v-model:open="ledgerSheetOpen"
      :person-id="personId"
      @saved="onLedgerSaved"
    />

    <!-- 双风格跟进话术抽屉（按需懒载，v1.1.6） -->
    <FollowupScriptSheet
      v-if="followupSheetMounted"
      v-model:open="followupSheetOpen"
      :person-id="personId"
      :person-name="detail?.nickname ?? ''"
    />

    <!-- 手动补录事实抽屉 -->
    <KSheet v-model:open="manualFactOpen" title="手动补一条事实">
      <div class="space-y-4">
        <KTextarea
          v-model="manualFact.content"
          label="内容"
          placeholder="比如：爱喝白茶，口味偏淡"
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
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="manualFactOpen = false">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="saving"
          @click="createManualFact"
        >
          记下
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
