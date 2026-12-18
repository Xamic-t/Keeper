<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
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
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import PersonsListPane from '@/components/PersonsListPane.vue'
import { useProductsStore } from '@/stores/products'
import {
  KBadge,
  KButton,
  KCheck,
  KChip,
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
  SectionHeader,
  useConfirm,
  useToast,
  type MenuItem,
  type TabItem,
} from '@/ui'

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
const profileForm = reactive<Record<string, unknown>>({})
const ledger = ref<LedgerOut[]>([])
const events = ref<PersonEventOut[]>([])
const temperature = ref<TemperatureOut | null>(null)
const timeline = ref<TimelineItem[]>([])

const loading = ref(true)
const rewriting = ref(false)
const saving = ref(false)
const tagBusy = ref(false)
const addingField = ref(false)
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
const tempOpen = ref(false)
const expandedFacts = ref<Set<number>>(new Set())
const factLightboxOpen = ref(false)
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
    factLightboxIndex.value = idx
    factLightboxOpen.value = true
  }
}

// ── 抽屉 / 编辑状态 ─────────────────────────────────────
const editSheetOpen = ref(false)
const ledgerSheetOpen = ref(false)
const manualFactOpen = ref(false)
const showTagAdder = ref(false)
const editingFactId = ref<number | null>(null)
const customRoleInput = ref('')

const newTag = reactive({ label: '', category: 'custom' as PersonTagOut['category'] })
const newField = reactive({ label: '', type: 'text', layer: 'meta' })

const editForm = reactive({
  nickname: '',
  aliases: '',
  note: '',
  subject_type: 'personal',
  stage: 'familiar',
  roles: [] as string[],
  budget_min: '',
  budget_max: '',
  birthday_type: 'none' as 'none' | 'solar' | 'lunar',
  birthday_solar: '',
  birthday_lunar_month: '',
  birthday_lunar_day: '',
  birthday_lunar_leap: false,
  taboo: '',
})

const BIRTHDAY_TYPE_OPTIONS = [
  { value: 'none', label: '未填' },
  { value: 'solar', label: '公历' },
  { value: 'lunar', label: '农历' },
]

const factForm = reactive({ content: '', weight: 1 })
const manualFact = reactive({
  content: '',
  category: 'preference' as 'permanent' | 'taboo' | 'structure' | 'preference' | 'situation' | 'mood',
  layer: 'behavior' as 'meta' | 'behavior' | 'attitude',
})

const ledgerForm = reactive({
  direction: 'out' as 'in' | 'out',
  kind: 'gift',
  amount: '',
  occurred_at: todayInput(),
  note: '',
})

const STAGES = [
  { value: 'new', label: '新识' },
  { value: 'familiar', label: '熟悉' },
  { value: 'core', label: '核心' },
  { value: 'cold', label: '冷淡' },
]

const KINDS = [
  { value: 'gift', label: '送礼' },
  { value: 'tip', label: '打赏' },
  { value: 'order', label: '订单' },
  { value: 'payment', label: '付款' },
  { value: 'refund', label: '退款' },
]
const KIND_LABELS: Record<string, string> = Object.fromEntries(KINDS.map((k) => [k.value, k.label]))

const DIRECTIONS = [
  { value: 'in', label: '他给我' },
  { value: 'out', label: '我给他' },
]

const ROLE_LABELS: Record<string, string> = {
  customer: '客户',
  ge_jie: '哥姐',
  dealer: '经销商',
  supplier: '供应商',
  decision_maker: '决策人',
  end_user: '终端用户',
}
const ROLE_OPTIONS = Object.entries(ROLE_LABELS).map(([value, label]) => ({ value, label }))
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
const SUBJECT_OPTIONS = Object.entries(SUBJECT_LABELS).map(([value, label]) => ({ value, label }))

const FIELD_TYPES = [
  { label: '文本', value: 'text' },
  { label: '数字', value: 'number' },
  { label: '日期', value: 'date' },
  { label: '单选', value: 'select' },
  { label: '多选', value: 'multi_select' },
  { label: '是/否', value: 'bool' },
]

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

const moreMenuItems = computed<MenuItem[]>(() => [
  { key: 'ingest_for_person', label: '给 TA 投喂', icon: 'photos' },
  {
    key: 'toggle_circle',
    label: isPool.value ? '移入核心圈' : '移回泛客池',
    icon: 'persons',
  },
  { key: 'export', label: '导出 JSON', icon: 'download' },
  { key: 'delete', label: '删除这个人', icon: 'trash', danger: true },
])

const subjectLabel = computed(
  () => SUBJECT_LABELS[detail.value?.subject_type ?? 'personal'] ?? '个人',
)
const stageLabel = computed(
  () => STAGES.find((item) => item.value === detail.value?.relationship.stage)?.label ?? '未知',
)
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

/** 温度走势折线图路径 */
const sparkData = computed(() => {
  const hist = (temperature.value?.history ?? [])
    .map((h) => h.score)
    .filter((s): s is number => typeof s === 'number')
  if (hist.length < 2) return null
  const w = 260
  const ht = 44
  const mn = Math.min(...hist) - 4
  const mx = Math.max(...hist) + 4
  const span = Math.max(1, mx - mn)
  const pts = hist.map((v, i) => [
    (i / (hist.length - 1)) * w,
    ht - ((v - mn) / span) * ht,
  ])
  const line = pts
    .map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`)
    .join(' ')
  const area = `${line} L${w} ${ht} L0 ${ht}Z`
  const last = pts[pts.length - 1]
  return { w, ht, line, area, lastX: last[0], lastY: last[1] }
})

const tempTone = computed<'seal' | 'ochre' | 'mute'>(() => {
  const q = temperature.value?.quadrant
  if (q === 'act') return 'seal'
  if (q === 'care') return 'ochre'
  return 'mute'
})

function pad(n: number) {
  return String(n).padStart(2, '0')
}

function todayInput() {
  const now = new Date()
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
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

function fieldOptions(field: ProfileFieldOut): { label: string; value: string }[] {
  return field.options.map((item) => {
    if (typeof item === 'string') return { label: item, value: item }
    const record = item as { label?: string; value?: unknown }
    return { label: record.label ?? String(record.value ?? ''), value: String(record.value ?? '') }
  })
}

const profileText = (key: string): string => {
  const value = profileForm[key]
  return value === undefined || value === null ? '' : String(value)
}

const setProfileText = (key: string, value: string) => {
  profileForm[key] = value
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

const recommendationHeading = computed(() => {
  if (inferredPrefs.value.some((p) => p.kind === 'product') || hasProductCatalog.value) {
    return '可推荐产品'
  }
  return '礼赠灵感'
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
  try {
    await api.post(`/inferred-preferences/${pref.id}/dismiss`)
    // 本地更新视图不重拉全页，避免屏幕跳动
    inferredPrefs.value = inferredPrefs.value.filter((item) => item.id !== pref.id)
    toast.info(`已忽略「${pref.label}」，后续不再推同类品`)
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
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
  const person = await api.get<PersonDetail>(`/persons/${personId.value}`)
  detail.value = person
  for (const key of Object.keys(profileForm)) delete profileForm[key]
  Object.assign(profileForm, (person.profile as Record<string, unknown>) ?? {})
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
    for (const key of Object.keys(profileForm)) delete profileForm[key]
    Object.assign(profileForm, (person.profile as Record<string, unknown>) ?? {})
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

// ── 编辑档案抽屉（合并基本信息 + 关系状态 + 自定义字段） ──
function openEditSheet() {
  if (!detail.value) return
  const rel = detail.value.relationship
  editForm.nickname = detail.value.nickname
  editForm.aliases = (detail.value.aliases ?? []).join('、')
  editForm.note = detail.value.note ?? ''
  editForm.subject_type = detail.value.subject_type ?? 'personal'
  editForm.stage = rel.stage
  editForm.roles = [...(rel.roles ?? [])]
  editForm.budget_min = rel.gift_budget_min ?? ''
  editForm.budget_max = rel.gift_budget_max ?? ''
  editForm.birthday_type =
    rel.birthday_type === 'lunar' ? 'lunar' : rel.birthday_type === 'solar' ? 'solar' : 'none'
  editForm.birthday_solar = rel.birthday_solar ?? ''
  editForm.birthday_lunar_month = rel.birthday_lunar?.month ? String(rel.birthday_lunar.month) : ''
  editForm.birthday_lunar_day = rel.birthday_lunar?.day ? String(rel.birthday_lunar.day) : ''
  editForm.birthday_lunar_leap = Boolean(rel.birthday_lunar?.is_leap)
  editForm.taboo = rel.taboo.join('、')
  customRoleInput.value = ''
  editSheetOpen.value = true
}

function toggleRole(val: string) {
  if (editForm.roles.includes(val)) {
    editForm.roles = editForm.roles.filter((r) => r !== val)
  } else if (editForm.roles.length < 5) {
    editForm.roles = [...editForm.roles, val]
  }
}

function addCustomRole() {
  const val = customRoleInput.value.trim()
  if (!val) return
  if (!editForm.roles.includes(val) && editForm.roles.length < 5) {
    editForm.roles = [...editForm.roles, val]
  }
  customRoleInput.value = ''
}

async function saveArchive() {
  if (!detail.value || saving.value) return
  if (!editForm.nickname.trim()) {
    toast.warning('称呼不能为空')
    return
  }
  if (editForm.birthday_type === 'solar' && !editForm.birthday_solar) {
    toast.warning('选了公历生日，请填具体日期')
    return
  }
  if (editForm.birthday_type === 'lunar') {
    const m = Number(editForm.birthday_lunar_month)
    const d = Number(editForm.birthday_lunar_day)
    if (!Number.isInteger(m) || m < 1 || m > 12 || !Number.isInteger(d) || d < 1 || d > 30) {
      toast.warning('农历生日请填合法的月（1-12）和日（1-30）')
      return
    }
  }
  saving.value = true
  try {
    // B-09：以已有 profile 为底合并，保留被停用自定义字段的历史值不丢失
    const profilePayload: Record<string, unknown> = {
      ...((detail.value.profile as Record<string, unknown>) ?? {}),
    }
    for (const field of profileFields.value) {
      const value = profileForm[field.key]
      if (value === undefined || value === null || value === '') {
        delete profilePayload[field.key]
      } else {
        profilePayload[field.key] = value
      }
    }

    const aliases = editForm.aliases
      .split(/[、,，\n]+/)
      .map((item) => item.trim())
      .filter((item, idx, arr) => Boolean(item) && arr.indexOf(item) === idx)

    await api.patch(`/persons/${personId.value}`, {
      nickname: editForm.nickname.trim(),
      aliases,
      note: editForm.note.trim(),
      subject_type: editForm.subject_type,
      profile: profilePayload,
    })

    const relBody: Record<string, unknown> = {
      stage: editForm.stage,
      roles: editForm.roles,
      gift_budget_min: editForm.budget_min.trim() || null,
      gift_budget_max: editForm.budget_max.trim() || null,
      taboo: editForm.taboo
        .split(/[、,，\s]+/)
        .map((item) => item.trim())
        .filter(Boolean),
    }

    if (editForm.birthday_type === 'solar') {
      relBody.birthday_type = 'solar'
      relBody.birthday_solar = editForm.birthday_solar
      relBody.birthday_lunar = null
    } else if (editForm.birthday_type === 'lunar') {
      relBody.birthday_type = 'lunar'
      relBody.birthday_solar = null
      relBody.birthday_lunar = {
        month: Number(editForm.birthday_lunar_month),
        day: Number(editForm.birthday_lunar_day),
        is_leap: editForm.birthday_lunar_leap,
      }
    } else {
      relBody.birthday_type = null
      relBody.birthday_solar = null
      relBody.birthday_lunar = null
    }

    await api.patch(`/persons/${personId.value}/relationship`, relBody)
    editSheetOpen.value = false
    toast.success('已保存')
    await load({ silent: true })
    void listPaneRef.value?.reload()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没保存成功')
  } finally {
    saving.value = false
  }
}

async function addProfileField() {
  if (addingField.value) return
  if (!newField.label.trim()) {
    toast.warning('字段名不能为空')
    return
  }
  addingField.value = true
  try {
    const key = `f_${Date.now().toString(36)}`
    await api.post('/profile-fields', {
      key,
      label: newField.label.trim(),
      type: newField.type,
      layer: newField.layer,
    })
    profileFields.value = await api.get<ProfileFieldOut[]>('/profile-fields')
    newField.label = ''
    toast.success('字段已添加')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '加字段失败')
  } finally {
    addingField.value = false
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
  if (tagBusy.value) return
  tagBusy.value = true
  try {
    await api.patch(`/persons/${personId.value}/tags/${tag.id}`, { is_pinned: !tag.is_pinned })
    await refreshDetailOnly()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '置顶没改成功')
  } finally {
    tagBusy.value = false
  }
}

async function removeTag(tag: PersonTagOut) {
  if (tagBusy.value) return
  tagBusy.value = true
  try {
    await api.delete(`/persons/${personId.value}/tags/${tag.id}`)
    toast.success('标签已删')
    await refreshDetailOnly()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '标签删不掉')
  } finally {
    tagBusy.value = false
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
    editingFactId.value = null
    toast.success('事实已更新')
    await refreshFactsAndTimeline()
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

// ── 往来 ────────────────────────────────────────────────
async function addLedger() {
  const amount = Number(ledgerForm.amount)
  if (!Number.isFinite(amount) || amount <= 0) {
    toast.warning('金额要填一个大于 0 的数')
    return
  }
  saving.value = true
  try {
    await api.post('/ledger', {
      person_id: personId.value,
      direction: ledgerForm.direction,
      kind: ledgerForm.kind,
      amount: amount.toFixed(2),
      occurred_at: ledgerForm.occurred_at,
      note: ledgerForm.note.trim() || null,
    })
    ledgerSheetOpen.value = false
    ledgerForm.amount = ''
    ledgerForm.note = ''
    ptab.value = 'ledger'
    toast.success('已记一笔')
    await refreshLedgerAndDetail()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没记上')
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

async function exportJson() {
  try {
    const data = await api.get<Record<string, unknown>>(`/persons/${personId.value}/export`, undefined, {
      timeoutMs: 120_000,
    })
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${detail.value?.nickname ?? 'person'}-${personId.value}.json`
    link.click()
    URL.revokeObjectURL(url)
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
  if (key === 'ingest_for_person') goIngestForPerson()
  if (key === 'toggle_circle') void toggleCircle()
  if (key === 'export') void exportJson()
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
    tempOpen.value = false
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
          <KButton variant="text" size="sm" @click="goIngestForPerson">给 TA 投喂</KButton>
          <KButton variant="line" size="sm" @click="openEditSheet">编辑</KButton>
          <KButton variant="text" size="sm" @click="exportJson">导出 JSON</KButton>
          <KMenu :items="moreMenuItems" @select="onMoreSelect">
            <KIconButton label="更多" size="sm">
              <KIcon name="more" :size="17" />
            </KIconButton>
          </KMenu>
        </div>
      </div>

      <div v-if="loading" class="flex items-center gap-2 py-10 text-[14px] text-ink-3">
        <KSpinner size="sm" />
        <span>加载中…</span>
      </div>

      <div
        v-else-if="detail"
        class="flex flex-col @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_296px] @[900px]/app:items-start @[900px]/app:gap-[52px]"
      >
        <!-- 主列 -->
        <div class="contents @[900px]/app:block">
          <!-- 头部 + 标签 -->
          <header class="order-1 pt-2 pb-[18px] @[900px]/app:pt-4 @[900px]/app:pb-[22px]">
            <h1 class="font-serif text-[36px] font-bold leading-[1.15] text-ink">
              {{ detail.nickname }}
            </h1>
            <p v-if="detail.aliases.length" class="mt-1 text-[13px] text-ink-3">
              又称：{{ detail.aliases.join(' · ') }}
            </p>
            <div class="mt-2 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-[13.5px] text-ink-2">
              <span>{{ subjectLabel }}</span>
              <template v-if="rolesText">
                <span class="h-[3px] w-[3px] rounded-full bg-ink-3" />
                <span>{{ rolesText }}</span>
              </template>
              <span class="h-[3px] w-[3px] rounded-full bg-ink-3" />
              <span>
                {{ stageLabel }}<span v-if="stageIsManual" class="ml-1 text-[12px] text-ink-3">· 手动</span>
              </span>
              <span class="h-[3px] w-[3px] rounded-full bg-ink-3" />
              <span>{{ isPool ? '泛客池' : '核心圈' }}</span>
              <template v-if="lastContactText">
                <span class="h-[3px] w-[3px] rounded-full bg-ink-3" />
                <span class="num">最近联系 {{ lastContactText }}</span>
              </template>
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
                  class="relative ml-0.5 text-ink-3 hover:text-ink before:absolute before:-inset-3 before:content-[''] sm:before:hidden"
                  @click="removeTag(tag)"
                >
                  <KIcon name="x" :size="11" />
                </button>
              </KTag>
              <button
                type="button"
                class="relative inline-flex h-[26px] items-center gap-1 rounded-[6px] border border-line-2 px-2.5 text-[12.5px] text-ink-2 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-y-2 before:-inset-x-1 before:content-[''] sm:before:hidden"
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
                <span v-if="detail.summary_stale" class="font-medium tracking-normal text-ochre">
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

          <!-- 可推荐产品 / 礼赠灵感（软建议独立附注区：空库自动隐藏；严禁提供「转事实」按钮） -->
          <section
            v-if="showRecommendationSection"
            class="order-3 mt-6 border-t border-line pt-4"
            data-testid="person-recommendations"
          >
            <!-- 泛客池：默认折叠为一行轻量按钮，点一下才临时算一次 -->
            <template v-if="isPool && !poolMatchTriggered && inferredPrefs.length === 0">
              <div class="flex items-center justify-between gap-3">
                <span class="text-[12.5px] text-ink-3">泛客池默认不自动推品</span>
                <KButton
                  variant="line"
                  size="sm"
                  :loading="matchingPrefs"
                  data-testid="pool-temp-match"
                  @click="refreshRecommendations(true)"
                >
                  按 TA 的记录临时匹配产品
                </KButton>
              </div>
            </template>

            <template v-else>
              <div class="mb-2.5 flex items-center justify-between gap-2">
                <div class="flex items-center gap-2 text-[12.5px] font-semibold tracking-[0.04em] text-ink-3">
                  <span>{{ recommendationHeading }}</span>
                  <span class="font-normal tracking-normal">软建议 · 仅供参考</span>
                </div>
                <KButton
                  variant="text"
                  size="sm"
                  :loading="matchingPrefs"
                  data-testid="refresh-recommendations"
                  @click="refreshRecommendations(isPool)"
                >
                  重新匹配
                </KButton>
              </div>

              <div v-if="inferredPrefs.length" class="divide-y divide-line border-t border-b border-line">
                <article
                  v-for="pref in inferredPrefs"
                  :key="pref.id"
                  class="py-3"
                  data-testid="recommendation-item"
                >
                  <div class="flex flex-wrap items-baseline justify-between gap-2">
                    <div class="flex flex-wrap items-baseline gap-2">
                      <span class="text-[15px] font-medium text-ink">{{ pref.label }}</span>
                      <span v-if="pref.price_label" class="num text-[13px] text-ink-2">
                        {{ pref.price_label }}
                      </span>
                      <KBadge v-if="pref.is_seasonal" tone="seal">季节限定</KBadge>
                      <KBadge v-else-if="pref.kind === 'gift'" tone="mute">礼赠灵感</KBadge>
                    </div>
                    <div class="flex shrink-0 items-center gap-1">
                      <KButton
                        v-if="pref.kind === 'product'"
                        variant="text"
                        size="sm"
                        @click="openProductCatalogItem(pref.label)"
                      >
                        查看产品
                      </KButton>
                      <KButton
                        variant="text"
                        size="sm"
                        data-testid="dismiss-recommendation"
                        @click="dismissRecommendation(pref)"
                      >
                        不感兴趣
                      </KButton>
                    </div>
                  </div>
                  <p class="mt-1 text-[13.5px] leading-[1.6] text-ink-2">{{ pref.reason }}</p>
                  <div
                    v-if="pref.evidence_fact_ids.length"
                    class="mt-1.5 flex flex-wrap items-center gap-1.5 text-[12px] text-ink-3"
                  >
                    <span>依据</span>
                    <button
                      v-for="fid in pref.evidence_fact_ids"
                      :key="fid"
                      type="button"
                      class="rounded-[4px] border border-line px-1.5 py-0.5 text-ink-2 transition-colors hover:border-ink-3 hover:text-ink"
                      @click="locateEvidenceFact(fid)"
                    >
                      {{ factById.get(fid)?.content?.slice(0, 18) || `事实 #${fid}` }}
                    </button>
                  </div>
                </article>
              </div>

              <p
                v-else-if="preferenceFactCount < 3"
                class="text-[13px] text-ink-3"
              >
                多记录几条 TA 的偏好后，将自动为你匹配合适产品。
              </p>
              <p v-else class="text-[13px] text-ink-3">
                当前暂无高匹配且无禁忌冲突的在售商品，可点右上角「重新匹配」刷新。
              </p>
            </template>
          </section>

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
                            <div class="flex shrink-0 items-center gap-1" @click.stop>
                              <KButton variant="text" size="sm" @click="startEditFact(fact)">
                                改
                              </KButton>
                              <KButton
                                variant="text"
                                size="sm"
                                class="!text-seal"
                                @click="deleteFact(fact)"
                              >
                                删
                              </KButton>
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
                  <span class="text-ink-3">他给我</span>
                  <span class="num font-semibold text-ink">
                    ¥{{ formatMoney(detail.relationship.total_in) }}
                  </span>
                </div>
                <div class="flex justify-between py-3 text-[14px]">
                  <span class="text-ink-3">我给他</span>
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
                  @click="ledgerSheetOpen = true"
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
          <!-- 关系温度 -->
          <!-- 关系温度（泛客池隐藏，Batch M1） -->
          <div v-if="temperature && !isPool" class="order-2 mb-5">
            <div class="rounded-[16px] border border-line bg-surface px-[18px] py-4">
              <div class="flex items-center justify-between text-[12.5px] font-semibold tracking-[0.04em] text-ink-3">
                <span>关系温度</span>
                <span v-if="temperature.insufficient">数据不足</span>
                <span v-else class="num">
                  <span v-if="temperature.trend !== null && temperature.trend > 0" class="text-moss">
                    ↑ {{ temperature.trend }}
                  </span>
                  <span v-else-if="temperature.trend !== null && temperature.trend < 0" class="text-ochre">
                    ↓ {{ -temperature.trend }}
                  </span>
                  <span v-else>{{ temperature.trend === null ? '首次' : '持平' }}</span>
                </span>
              </div>

              <p v-if="temperature.insufficient" class="mt-2 text-[12px] leading-relaxed text-ink-3">
                互动还不到 2 次，先不评分——编一个分数不如不给。
              </p>

              <template v-else>
                <div class="mt-1.5 flex items-baseline gap-2">
                  <span class="num text-[46px] font-light leading-none tracking-[-0.03em] text-ink">
                    {{ temperature.score }}
                  </span>
                  <span class="text-[13px] text-ink-3">/ 100</span>
                  <KBadge
                    :tone="tempTone"
                    class="ml-auto self-center"
                    data-testid="temperature-quadrant"
                  >
                    {{ temperature.quadrant_label }}
                  </KBadge>
                </div>

                <!-- 手机折叠，桌面常展开 -->
                <div :class="tempOpen ? 'block' : 'hidden @[900px]/app:block'">
                  <svg
                    v-if="sparkData"
                    class="mt-3 mb-1 block h-11 w-full"
                    :viewBox="`0 0 ${sparkData.w} ${sparkData.ht}`"
                    preserveAspectRatio="none"
                    aria-label="近 30 天温度"
                  >
                    <path :d="sparkData.area" fill="var(--color-line)" opacity="0.7" />
                    <path
                      :d="sparkData.line"
                      fill="none"
                      stroke="var(--color-ink)"
                      stroke-width="1.5"
                      vector-effect="non-scaling-stroke"
                    />
                    <circle
                      :cx="sparkData.lastX"
                      :cy="sparkData.lastY"
                      r="3"
                      fill="var(--color-ink)"
                    />
                  </svg>

                  <div class="mt-2.5 space-y-1">
                    <div
                      v-for="(factor, key) in temperature.factors"
                      :key="key"
                      class="grid grid-cols-[44px_1fr_28px_36px] items-center gap-2 py-0.5 text-[12px]"
                    >
                      <span class="text-ink-2">{{ factor.label }}</span>
                      <span class="h-1 overflow-hidden rounded-full bg-bg-2">
                        <i
                          class="block h-full rounded-full bg-ink"
                          :style="{ width: `${Math.round(factor.normalized * 100)}%` }"
                        />
                      </span>
                      <span class="num text-right text-ink-2">
                        {{ Math.round(factor.normalized * 100) }}
                      </span>
                      <span class="num text-right text-ink-3">
                        ×{{ Math.round(factor.weight * 100) }}%
                      </span>
                    </div>
                  </div>

                  <p v-if="temperature.alert_allowed" class="mt-2.5 text-[12.5px] leading-relaxed text-ochre">
                    可能只是忙——最近有 {{ temperature.declining_factors }} 个维度同时在降，降幅超过 20 分。
                  </p>
                  <p class="mt-2.5 border-t border-line pt-2.5 text-[12px] leading-relaxed text-ink-3">
                    温度是算出来的，不是 AI 说的。只用于排序和提示，不会自动发消息。
                  </p>
                </div>

                <button
                  type="button"
                  class="mt-2 inline-flex items-center gap-0.5 text-[12.5px] text-ink-2 hover:text-ink @[900px]/app:hidden"
                  @click="tempOpen = !tempOpen"
                >
                  <span>{{ tempOpen ? '收起' : '怎么算的' }}</span>
                  <KIcon :name="tempOpen ? 'down' : 'chev'" :size="13" />
                </button>
              </template>
            </div>
          </div>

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
                <div class="num text-ink">他给我 ¥{{ formatMoney(detail.relationship.total_in) }}</div>
                <div class="num text-[12px] text-ink-3">
                  我给他 ¥{{ formatMoney(detail.relationship.total_out) }}
                </div>
                <button
                  type="button"
                  class="mt-1 text-[12.5px] font-medium text-ink-2 underline decoration-line-2 underline-offset-4 hover:text-ink"
                  @click="ledgerSheetOpen = true"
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
                v-if="profileForm[field.key] !== undefined && profileForm[field.key] !== '' && profileForm[field.key] !== null"
                class="flex items-baseline justify-between gap-3 py-3 text-[14px]"
              >
                <span class="text-[13px] text-ink-3">{{ field.label }}</span>
                <span class="text-right text-ink">
                  {{
                    Array.isArray(profileForm[field.key])
                      ? (profileForm[field.key] as string[]).join('、')
                      : typeof profileForm[field.key] === 'boolean'
                        ? profileForm[field.key]
                          ? '是'
                          : '否'
                        : String(profileForm[field.key])
                  }}
                </span>
              </div>
            </template>
          </section>
        </aside>
      </div>

      <KEmpty v-else title="找不到这个人" />
    </div>

    <!-- 编辑档案抽屉 -->
    <KSheet v-model:open="editSheetOpen" title="编辑档案">
      <div class="space-y-4">
        <KInput v-model="editForm.nickname" label="称呼" maxlength="50" />

        <KInput
          v-model="editForm.aliases"
          label="别名 / 微信备注（用顿号或逗号分开）"
          placeholder="比如：老王、王总、David"
        />

        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">主体</div>
          <KSegmented
            :model-value="editForm.subject_type"
            :options="SUBJECT_OPTIONS"
            full-width
            @update:model-value="(v) => { editForm.subject_type = v }"
          />
        </div>

        <div data-testid="roles-select">
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">
            角色（可多选，可自定义，最多 5 个）
          </div>
          <div class="flex flex-wrap gap-2">
            <KChip
              v-for="r in ROLE_OPTIONS"
              :key="r.value"
              :active="editForm.roles.includes(r.value)"
              @click="toggleRole(r.value)"
            >
              {{ r.label }}
            </KChip>
            <KChip
              v-for="custom in editForm.roles.filter((x) => !(x in ROLE_LABELS))"
              :key="custom"
              :active="true"
              @click="toggleRole(custom)"
            >
              {{ custom }} ×
            </KChip>
          </div>
          <div class="mt-2 flex gap-2">
            <div class="flex-1">
              <KInput
                v-model="customRoleInput"
                placeholder="输入自定义角色后回车"
                maxlength="20"
                @keydown.enter.prevent="addCustomRole"
              />
            </div>
            <KButton variant="line" size="sm" class="h-11" @click="addCustomRole">加角色</KButton>
          </div>
        </div>

        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">阶段</div>
          <KSegmented
            :model-value="editForm.stage"
            :options="STAGES"
            full-width
            @update:model-value="(v) => { editForm.stage = v }"
          />
        </div>

        <div class="grid grid-cols-2 gap-2.5">
          <KInput
            v-model="editForm.budget_min"
            label="送礼预算 · 下限"
            inputmode="decimal"
            tabular
            placeholder="可空"
          />
          <KInput
            v-model="editForm.budget_max"
            label="上限"
            inputmode="decimal"
            tabular
            placeholder="可空"
          />
        </div>

        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">生日</div>
          <KSegmented
            :model-value="editForm.birthday_type"
            :options="BIRTHDAY_TYPE_OPTIONS"
            full-width
            @update:model-value="(v) => { editForm.birthday_type = (v as 'none' | 'solar' | 'lunar') }"
          />
          <div v-if="editForm.birthday_type === 'solar'" class="mt-2.5">
            <KInput
              v-model="editForm.birthday_solar"
              label="公历日期"
              type="date"
              tabular
            />
          </div>
          <div v-else-if="editForm.birthday_type === 'lunar'" class="mt-2.5 space-y-2">
            <div class="grid grid-cols-2 gap-2.5">
              <KInput
                v-model="editForm.birthday_lunar_month"
                label="农历月（1-12）"
                inputmode="numeric"
                tabular
                placeholder="如 8"
              />
              <KInput
                v-model="editForm.birthday_lunar_day"
                label="农历日（1-30）"
                inputmode="numeric"
                tabular
                placeholder="如 15"
              />
            </div>
            <label class="flex items-center gap-2 text-[13px] text-ink-2">
              <KCheck v-model="editForm.birthday_lunar_leap" />
              <span>闰月</span>
            </label>
          </div>
        </div>

        <KInput
          v-model="editForm.taboo"
          label="禁忌（用顿号或逗号分开）"
          placeholder="比如：别提体重、不吃辣"
        />

        <KTextarea
          v-model="editForm.note"
          label="备注"
          :rows="2"
          maxlength="2000"
          placeholder="怎么认识的、该注意什么"
        />

        <!-- 自定义字段 -->
        <div class="pt-2">
          <SectionHeader title="自定义字段" :count="profileFields.length" />
          <div v-if="profileFields.length" class="mt-3 space-y-3">
            <div v-for="field in profileFields" :key="field.id">
              <KSelect
                v-if="field.type === 'select'"
                :label="`${field.label}（${LAYER_LABELS[field.layer] ?? field.layer}）`"
                :model-value="profileText(field.key)"
                :options="[{ label: '未填', value: '' }, ...fieldOptions(field)]"
                @update:model-value="(v) => setProfileText(field.key, String(v ?? ''))"
              />
              <div v-else-if="field.type === 'bool'" class="flex items-center justify-between py-1">
                <span class="text-[13px] text-ink-2">{{ field.label }}</span>
                <KCheck
                  :model-value="Boolean(profileForm[field.key])"
                  @update:model-value="(checked) => { profileForm[field.key] = checked }"
                />
              </div>
              <KInput
                v-else
                :label="`${field.label}（${LAYER_LABELS[field.layer] ?? field.layer}）`"
                :model-value="profileText(field.key)"
                :type="field.type === 'date' ? 'date' : 'text'"
                :placeholder="field.label"
                @update:model-value="(v) => setProfileText(field.key, v)"
              />
            </div>
          </div>

          <div class="mt-4 space-y-2 border-t border-line pt-3">
            <div class="text-[12px] text-ink-3">新增自定义字段</div>
            <KInput v-model="newField.label" placeholder="如：决策链角色" />
            <div class="grid grid-cols-2 gap-2">
              <KSelect
                :model-value="newField.type"
                :options="FIELD_TYPES"
                @update:model-value="(v) => { newField.type = String(v ?? 'text') }"
              />
              <KSelect
                :model-value="newField.layer"
                :options="FIELD_LAYERS"
                @update:model-value="(v) => { newField.layer = String(v ?? 'meta') }"
              />
            </div>
            <KButton
              variant="line"
              size="sm"
              :loading="addingField"
              @click="addProfileField"
            >
              添加字段
            </KButton>
          </div>
        </div>
      </div>

      <template #footer>
        <KButton variant="line" class="flex-1" @click="editSheetOpen = false">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          data-testid="info-save"
          :loading="saving"
          @click="saveArchive"
        >
          保存
        </KButton>
      </template>
    </KSheet>

    <!-- 记一笔往来抽屉 -->
    <KSheet v-model:open="ledgerSheetOpen" title="记一笔">
      <form id="person-ledger-form" class="space-y-4" @submit.prevent="addLedger">
        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">方向</div>
          <KSegmented
            :model-value="ledgerForm.direction"
            :options="DIRECTIONS"
            full-width
            @update:model-value="(v) => { ledgerForm.direction = v as 'in' | 'out' }"
          />
        </div>
        <div>
          <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">类型</div>
          <div class="flex flex-wrap gap-2">
            <KChip
              v-for="k in KINDS"
              :key="k.value"
              :active="ledgerForm.kind === k.value"
              @click="ledgerForm.kind = k.value"
            >
              {{ k.label }}
            </KChip>
          </div>
        </div>
        <KInput
          v-model="ledgerForm.amount"
          label="金额"
          inputmode="decimal"
          tabular
          placeholder="金额"
        />
        <KInput v-model="ledgerForm.occurred_at" label="发生日期" type="date" tabular />
        <KInput
          v-model="ledgerForm.note"
          label="备注"
          placeholder="备注（可空）"
          maxlength="2000"
        />
      </form>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="ledgerSheetOpen = false">取消</KButton>
        <KButton
          variant="primary"
          type="submit"
          form="person-ledger-form"
          class="flex-1"
          data-testid="ledger-submit"
          :loading="saving"
        >
          保存
        </KButton>
      </template>
    </KSheet>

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
      v-model:show="factLightboxOpen"
      v-model:index="factLightboxIndex"
      :images="factLightboxImages"
    />
  </div>
</template>
