<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NCheckbox,
  NDatePicker,
  NInput,
  NSelect,
  NSlider,
  NSpin,
  NTag,
  NTimeline,
  NTimelineItem,
  useDialog,
} from 'naive-ui'

import { api } from '@/api/client'
import type {
  FactOut,
  LedgerOut,
  PersonDetail,
  PersonEventOut,
  PersonTagOut,
  ProfileFieldOut,
  TemperatureOut,
} from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'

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
const dialog = useDialog()

const personId = computed(() => Number(route.params.id))
const detail = ref<PersonDetail | null>(null)
const facts = ref<FactOut[]>([])
// 自定义字段（D-29）：定义来自 /profile-fields，值存在 persons.profile
const profileFields = ref<ProfileFieldOut[]>([])
const profileForm = reactive<Record<string, unknown>>({})
const editingProfile = ref(false)
const savingProfile = ref(false)
const addingField = ref(false)
const newField = reactive({ label: '', type: 'text', layer: 'meta' })
const ledger = ref<LedgerOut[]>([])
const events = ref<PersonEventOut[]>([])
// 关系温度与需求感知（v3.9）：只读展示，**不改提醒行为**
const temperature = ref<TemperatureOut | null>(null)
const timeline = ref<TimelineItem[]>([])
// 人设标签（v3.8）：人工维护，可增删改 / 置顶；派生标签只读
const newTag = reactive({ label: '', category: 'custom' as PersonTagOut['category'] })
const tagBusy = ref(false)
const loading = ref(true)
const rewriting = ref(false)
const message = ref('')

// ── 编辑状态 ────────────────────────────────────────────
// 每个区块单独一个开关：一次只改一处，出错时用户知道是哪一块没保存
const editingInfo = ref(false)
const editingRelation = ref(false)
const editingFactId = ref<number | null>(null)
const showLedgerForm = ref(false)
const saving = ref(false)

const infoForm = reactive({ nickname: '', note: '', subject_type: 'personal' })
const relationForm = reactive({
  stage: '',
  taboo: '',
  birthday_solar: '',
  roles: [] as string[],
  budget_min: '',
  budget_max: '',
})
const factForm = reactive({ content: '', weight: 1 })
const ledgerForm = reactive({
  direction: 'out',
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
  { value: 'out', label: '我给他' },
  { value: 'in', label: '他给我' },
]

/** 角色中文化（docs/50 D1）：未知值原样显示——用户允许自定义角色。 */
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
  personal: '个人关系',
  company: '企业客户',
  end_user: '终端用户',
  decision_team: '决策团队',
}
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
const SUBJECT_OPTIONS = Object.entries(SUBJECT_LABELS).map(([value, label]) => ({ value, label }))
const budgetText = computed(() => {
  const rel = detail.value?.relationship
  if (!rel?.gift_budget_min && !rel?.gift_budget_max) return '没设'
  return `${rel.gift_budget_min ?? '—'} ~ ${rel.gift_budget_max ?? '—'}`
})
const subjectLabel = computed(
  () => SUBJECT_LABELS[detail.value?.subject_type ?? 'personal'] ?? '个人关系',
)
const layerLabel = (layer: string | null | undefined) =>
  layer ? (LAYER_LABELS[layer] ?? layer) : ''

const stageLabel = computed(
  () => STAGES.find((item) => item.value === detail.value?.relationship.stage)?.label ?? '未知',
)
const stageIsManual = computed(() => detail.value?.relationship.stage_source === 'manual')
/** 公历直接显示；农历按库里存的 month/day/is_leap 拼出来，别显示"没记"骗人。 */
const birthdayText = computed(() => {
  const rel = detail.value?.relationship
  if (!rel) return ''
  if (rel.birthday_type === 'lunar' && rel.birthday_lunar) {
    const month = rel.birthday_lunar.month
    const day = rel.birthday_lunar.day
    const leap = rel.birthday_lunar.is_leap ? '闰' : ''
    return month ? `农历${leap}${month}月${day}日` : '没记'
  }
  return rel.birthday_solar ?? '没记'
})

function todayInput() {
  // 日期输入框只认 YYYY-MM-DD，用本地时间拼，别用 toISOString（会差一天）
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

async function load() {
  loading.value = true
  try {
    const [person, factList, ledgerList, timelineList, eventList, temperatureData] =
      await Promise.all([
      api.get<PersonDetail>(`/persons/${personId.value}`),
      api.get<FactOut[]>(`/persons/${personId.value}/facts`),
      api.get<LedgerOut[]>(`/persons/${personId.value}/ledger`),
      api.get<TimelineItem[]>(`/persons/${personId.value}/timeline`),
      // 事件区是增强信息：拿不到不影响档案主体
      api.get<PersonEventOut[]>(`/persons/${personId.value}/events`).catch(() => []),
      api.get<TemperatureOut>(`/persons/${personId.value}/temperature`).catch(() => null),
    ])
    detail.value = person
    temperature.value = temperatureData
    for (const key of Object.keys(profileForm)) delete profileForm[key]
    Object.assign(profileForm, (person.profile as Record<string, unknown>) ?? {})
    // 字段定义是增强信息：拿不到不影响档案主体
    try {
      profileFields.value = await api.get<ProfileFieldOut[]>('/profile-fields')
    } catch {
      profileFields.value = []
    }
    facts.value = factList
    ledger.value = ledgerList
    timeline.value = timelineList
    events.value = eventList
  } catch (err) {
    message.value = err instanceof Error ? err.message : '加载失败'
  } finally {
    loading.value = false
  }
}

// ── 人设标签（v3.8，docs/50 D4/D6/D9）──────────────────────
const personaTags = computed<PersonTagOut[]>(() => detail.value?.person_tags ?? [])
const derivedTags = computed<string[]>(() => detail.value?.derived_tags ?? [])

async function addTag() {
  const label = newTag.label.trim()
  if (!label || tagBusy.value) return
  tagBusy.value = true
  try {
    await api.post(`/persons/${personId.value}/tags`, { label, category: newTag.category })
    newTag.label = ''
    message.value = '标签已加'
    await load()
  } catch (err) {
    fail(err, '标签没加上')
  } finally {
    tagBusy.value = false
  }
}

async function togglePin(tag: PersonTagOut) {
  if (tagBusy.value) return
  tagBusy.value = true
  try {
    await api.patch(`/persons/${personId.value}/tags/${tag.id}`, { is_pinned: !tag.is_pinned })
    await load()
  } catch (err) {
    fail(err, '置顶没改成功')
  } finally {
    tagBusy.value = false
  }
}

async function removeTag(tag: PersonTagOut) {
  if (tagBusy.value) return
  tagBusy.value = true
  try {
    await api.delete(`/persons/${personId.value}/tags/${tag.id}`)
    message.value = '标签已删'
    await load()
  } catch (err) {
    fail(err, '标签删不掉')
  } finally {
    tagBusy.value = false
  }
}

/** 事件「设为标签」：把这条事件标题写进人设标签（docs/50 D9）。 */
async function tagFromEvent(item: PersonEventOut) {
  if (tagBusy.value) return
  tagBusy.value = true
  try {
    await api.post(`/persons/${personId.value}/tags`, { label: item.title.slice(0, 30), category: 'custom' })
    message.value = `已把「${item.title}」设为标签`
    await load()
  } catch (err) {
    fail(err, '设为标签失败')
  } finally {
    tagBusy.value = false
  }
}

/** 有上一页就退回去；直接输网址进来的（没有历史）就回人列表 */
function goBack() {
  const canGoBack = Boolean(window.history.state?.back)
  if (canGoBack) router.back()
  else router.push({ name: 'persons' })
}

function pad(n: number) {
  return String(n).padStart(2, '0')
}

/** NDatePicker 用时间戳受控，桥接回 YYYY-MM-DD 字符串（本地时间，不用 toISOString）。 */
function localDay(value: number) {
  const at = new Date(value)
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}`
}

/** 关系生日 / 往来日期：值格式 YYYY-MM-DD 不变，只把 NDatePicker 的时间戳桥接回来。 */
const birthdaySolarModel = computed<number | null>({
  get: () =>
    relationForm.birthday_solar
      ? new Date(`${relationForm.birthday_solar}T00:00:00`).getTime()
      : null,
  set: (value) => {
    relationForm.birthday_solar = value === null ? '' : localDay(value)
  },
})
const occurredAtModel = computed<number | null>({
  get: () =>
    ledgerForm.occurred_at ? new Date(`${ledgerForm.occurred_at}T00:00:00`).getTime() : null,
  set: (value) => {
    ledgerForm.occurred_at = value === null ? '' : localDay(value)
  },
})

/** 时间线上的一格：能到分钟就显示分钟，只有日期的就只显示日期 */
function formatAt(item: TimelineItem) {
  const at = new Date(item.at)
  if (Number.isNaN(at.getTime())) return ''
  const now = new Date()
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  const dayDiff = Math.round(
    (startOfToday.getTime() - new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime()) /
      86400000,
  )

  if (item.precision === 'day') {
    return at.getFullYear() === now.getFullYear()
      ? `${at.getMonth() + 1}月${at.getDate()}日`
      : `${at.getFullYear()}年${at.getMonth() + 1}月${at.getDate()}日`
  }

  const clock = `${pad(at.getHours())}:${pad(at.getMinutes())}`
  if (dayDiff === 0) return `今天 ${clock}`
  if (dayDiff === 1) return `昨天 ${clock}`
  if (at.getFullYear() === now.getFullYear()) {
    return `${at.getMonth() + 1}月${at.getDate()}日 ${clock}`
  }
  return `${at.getFullYear()}年${at.getMonth() + 1}月${at.getDate()}日 ${clock}`
}

function kindLabel(kind: string) {
  if (kind === 'ledger') return '往来'
  if (kind === 'event') return '事件'
  return '事实'
}

function fail(err: unknown, fallback: string) {
  message.value = err instanceof Error ? err.message : fallback
}

/** NSlider 的 update:value 是 number | [number, number]，单值滑块只取 number。 */
function onWeightChange(value: number | [number, number]) {
  if (typeof value === 'number') factForm.weight = value
}

// ── 改基本信息 ──────────────────────────────────────────
function startEditInfo() {
  if (!detail.value) return
  infoForm.nickname = detail.value.nickname
  infoForm.note = detail.value.note ?? ''
  infoForm.subject_type = detail.value.subject_type ?? 'personal'
  editingInfo.value = true
  message.value = ''
}

async function saveInfo() {
  if (!infoForm.nickname.trim()) {
    message.value = '昵称不能为空'
    return
  }
  saving.value = true
  try {
    await api.patch(`/persons/${personId.value}`, {
      nickname: infoForm.nickname.trim(),
      // 备注允许清空：传空串时后端存空字符串，比 null 更符合"我确实写了个空"
      note: infoForm.note.trim(),
      subject_type: infoForm.subject_type,
    })
    editingInfo.value = false
    message.value = '已保存'
    await load()
  } catch (err) {
    fail(err, '没保存成功')
  } finally {
    saving.value = false
  }
}

// ── 改关系状态 ──────────────────────────────────────────
function startEditRelation() {
  const rel = detail.value?.relationship
  if (!rel) return
  relationForm.stage = rel.stage
  relationForm.taboo = rel.taboo.join('、')
  relationForm.birthday_solar = rel.birthday_solar ?? ''
  relationForm.roles = [...(rel.roles ?? [])]
  relationForm.budget_min = rel.gift_budget_min ?? ''
  relationForm.budget_max = rel.gift_budget_max ?? ''
  editingRelation.value = true
  message.value = ''
}

async function saveRelation() {
  saving.value = true
  try {
    const body: Record<string, unknown> = {
      stage: relationForm.stage,
      roles: relationForm.roles,
      // 预算传空串表示清空；后端是 Decimal，空串会 422，所以只在有值时带
      ...(relationForm.budget_min.trim()
        ? { gift_budget_min: relationForm.budget_min.trim() }
        : { gift_budget_min: null }),
      ...(relationForm.budget_max.trim()
        ? { gift_budget_max: relationForm.budget_max.trim() }
        : { gift_budget_max: null }),
      // 中文顿号、逗号、空格都当分隔符：用户不会记得该用哪个
      taboo: relationForm.taboo
        .split(/[、,，\s]+/)
        .map((item) => item.trim())
        .filter(Boolean),
    }
    // 生日只在「改了」时才发，但清空也必须发。
    // 原来写的是 `if (relationForm.birthday_solar)`：用户点叉清空后这段被整段跳过，
    // 后端收不到任何东西，界面却提示「关系状态已更新」——刷新后生日还在，假成功
    // （2026-12-07，R4-01）。
    const originalBirthday = detail.value?.relationship.birthday_solar ?? ''
    if (relationForm.birthday_solar !== originalBirthday) {
      if (relationForm.birthday_solar) {
        // 类型和值必须配套，后端有校验
        body.birthday_type = 'solar'
        body.birthday_solar = relationForm.birthday_solar
      } else {
        // 清空：三个字段一起清，别留下「类型没了但阴历生日还在」的半截状态
        body.birthday_type = null
        body.birthday_solar = null
        body.birthday_lunar = null
      }
    }
    await api.patch(`/persons/${personId.value}/relationship`, body)
    editingRelation.value = false
    message.value = '关系状态已更新'
    await load()
  } catch (err) {
    fail(err, '没保存成功')
  } finally {
    saving.value = false
  }
}

// ── 事实增删改 ──────────────────────────────────────────
function startEditFact(fact: FactOut) {
  editingFactId.value = fact.id
  factForm.content = fact.content
  factForm.weight = fact.weight
  message.value = ''
}

async function saveFact(id: number) {
  if (!factForm.content.trim()) {
    message.value = '内容不能为空'
    return
  }
  saving.value = true
  try {
    await api.patch(`/facts/${id}`, {
      content: factForm.content.trim(),
      weight: factForm.weight,
    })
    editingFactId.value = null
    message.value = '事实已更新'
    await load()
  } catch (err) {
    fail(err, '没保存成功')
  } finally {
    saving.value = false
  }
}

function deleteFact(fact: FactOut) {
  dialog.warning({
    title: '删除事实',
    content: `删掉这条事实？\n\n${fact.content}`,
    positiveText: '确认',
    negativeText: '取消',
    onPositiveClick: async () => {
      saving.value = true
      try {
        await api.delete(`/facts/${fact.id}`)
        message.value = '已删除'
        await load()
      } catch (err) {
        fail(err, '没删掉')
      } finally {
        saving.value = false
      }
    },
  })
}

// ── 往来 ────────────────────────────────────────────────
async function addLedger() {
  const amount = Number(ledgerForm.amount)
  if (!Number.isFinite(amount) || amount <= 0) {
    message.value = '金额要填一个大于 0 的数'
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
    showLedgerForm.value = false
    ledgerForm.amount = ''
    ledgerForm.note = ''
    message.value = '已记一笔'
    await load()
  } catch (err) {
    fail(err, '没记上')
  } finally {
    saving.value = false
  }
}

function deleteLedger(item: LedgerOut) {
  dialog.warning({
    title: '删除往来',
    content: `删掉这笔往来？${item.direction === 'in' ? '+' : '-'}${item.amount}`,
    positiveText: '确认',
    negativeText: '取消',
    onPositiveClick: async () => {
      saving.value = true
      try {
        await api.delete(`/ledger/${item.id}`)
        message.value = '已删除'
        await load()
      } catch (err) {
        fail(err, '没删掉')
      } finally {
        saving.value = false
      }
    },
  })
}

// ── 其它 ────────────────────────────────────────────────
async function rewriteSummary() {
  rewriting.value = true
  message.value = ''
  try {
    // 重写综述要调模型，30 秒不够
    await api.post(`/persons/${personId.value}/summary/rewrite`, undefined, { timeoutMs: 90_000 })
    message.value = '综述已重新生成'
    await load()
  } catch (err) {
    message.value = err instanceof Error ? err.message : '生成失败（可能还没配模型 Key）'
  } finally {
    rewriting.value = false
  }
}

/** 导出成 JSON 下载。手机上也能存到「文件」里。 */
async function exportJson() {
  try {
    const data = await api.get<Record<string, unknown>>(`/persons/${personId.value}/export`, undefined, {
      // 导出要跨表取数并组装，大账号会超过 30 秒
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
    fail(err, '导出失败')
  }
}

function removePerson() {
  dialog.warning({
    title: '删除这个人',
    content: '删掉这个人？相关数据会全部清除，且不可恢复。',
    positiveText: '确认',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await api.delete(`/persons/${personId.value}`)
        router.push({ name: 'persons' })
      } catch (err) {
        fail(err, '没删掉')
      }
    },
  })
}

async function saveProfile() {
  if (savingProfile.value) return
  savingProfile.value = true
  message.value = ''
  try {
    const payload: Record<string, unknown> = {}
    for (const field of profileFields.value) {
      const value = profileForm[field.key]
      if (value === undefined || value === null || value === '') continue
      payload[field.key] = value
    }
    await api.patch(`/persons/${personId.value}`, { profile: payload })
    if (detail.value) detail.value.profile = payload
    editingProfile.value = false
    message.value = '画像已保存'
  } catch (err) {
    message.value = err instanceof Error ? err.message : '保存失败'
  } finally {
    savingProfile.value = false
  }
}

async function addProfileField() {
  if (addingField.value) return
  if (!newField.label.trim()) {
    message.value = '字段名不能为空'
    return
  }
  addingField.value = true
  try {
    // key 内部用，用户只看到 label；加时间戳避免重复
    const key = `f_${Date.now().toString(36)}`
    await api.post('/profile-fields', {
      key,
      label: newField.label.trim(),
      type: newField.type,
      layer: newField.layer,
    })
    profileFields.value = await api.get<ProfileFieldOut[]>('/profile-fields')
    newField.label = ''
    message.value = '字段已添加，填完点保存'
  } catch (err) {
    message.value = err instanceof Error ? err.message : '加字段失败'
  } finally {
    addingField.value = false
  }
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

onMounted(load)
// R-10：同路由跨人跳转（/persons/1 → /persons/2）时组件复用不会重新挂载，监听 id 自动重载
watch(personId, (next, prev) => {
  if (next && next !== prev) void load()
})
</script>

<template>
  <div class="mx-auto max-w-3xl">
    <!-- 返回：手机上原本没有任何回上层的入口 -->
    <NButton
      quaternary
      class="mb-2 -ml-1 flex items-center gap-1 rounded-md px-1 py-1 text-sm text-ink-soft transition hover:text-ink"
      @click="goBack"
    >
      <span aria-hidden="true">←</span>
      <span>人</span>
    </NButton>

    <div v-if="loading" class="flex items-center gap-2 text-sm text-ink-soft">
      <NSpin size="small" /> 加载中…
    </div>

    <template v-else-if="detail">
      <div class="flex items-start justify-between gap-3">
        <PageHeader :title="detail.nickname" :subtitle="rolesText" />
        <NButton secondary class="shrink-0" @click="startEditInfo">编辑</NButton>
      </div>

      <NAlert v-if="message" type="info" class="mb-3 rounded-lg bg-bg-alt px-3 py-2 text-sm text-ink-soft">
        {{ message }}
      </NAlert>

      <!-- 改基本信息 -->
      <NCard v-if="editingInfo" class="mb-4 space-y-3 p-4" :content-style="{ padding: 0 }">
        <label class="block text-xs text-ink-soft">
          称呼
          <NInput v-model:value="infoForm.nickname" class="mt-1" maxlength="50" />
        </label>
        <label class="block text-xs text-ink-soft">
          主体
          <NSelect v-model:value="infoForm.subject_type" :options="SUBJECT_OPTIONS" class="mt-1" />
        </label>
        <label class="block text-xs text-ink-soft">
          备注
          <NInput
            v-model:value="infoForm.note"
            type="textarea"
            :autosize="{ minRows: 3, maxRows: 6 }"
            class="mt-1"
            maxlength="2000"
            placeholder="怎么认识的、该注意什么"
          />
        </label>
        <div class="flex gap-2">
          <NButton type="primary" :disabled="saving" data-testid="info-save" @click="saveInfo">
            保存
          </NButton>
          <NButton secondary @click="editingInfo = false">取消</NButton>
        </div>
      </NCard>

      <!-- 标签（v3.8：用户说"核心应是标签"——置顶、置顶优先、可增删改） -->
      <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
        <div class="mb-2 flex items-center justify-between">
          <h2 class="text-sm font-medium text-ink-soft">标签</h2>
          <span class="text-[11px] text-ink-soft">人设标签 {{ personaTags.length }} / 20</span>
        </div>

        <div v-if="personaTags.length" class="mb-2 flex flex-wrap gap-1.5">
          <NTag
            v-for="tag in personaTags"
            :key="tag.id"
            size="small"
            :type="tag.is_pinned ? 'warning' : 'default'"
            closable
            @close="removeTag(tag)"
          >
            <span class="cursor-pointer" :title="tag.is_pinned ? '取消置顶' : '置顶'" @click="togglePin(tag)">
              {{ tag.is_pinned ? '📌 ' : '' }}{{ tag.label }}
            </span>
          </NTag>
        </div>
        <p v-else class="mb-2 text-xs text-ink-soft">
          还没有人设标签。角色 / 职业 / 年龄段 / 财富层级这类"共性"写在这里，会出现在人列表上。
        </p>

        <div v-if="derivedTags.length" class="mb-3">
          <p class="mb-1 text-[11px] text-ink-soft">从事实派生（只读，仅用于检索）</p>
          <div class="flex flex-wrap gap-1">
            <NTag v-for="tag in derivedTags" :key="tag" size="small" :bordered="false" class="opacity-70">
              {{ tag }}
            </NTag>
          </div>
        </div>

        <div class="flex items-center gap-2">
          <NInput
            v-model:value="newTag.label"
            placeholder="加一个标签，如 经销商 / 采购总监 / 40 岁"
            class="min-w-0 flex-1"
            maxlength="30"
            data-testid="tag-input"
            @keydown.enter="addTag"
          />
          <NSelect
            v-model:value="newTag.category"
            :options="TAG_CATEGORIES"
            class="w-28 shrink-0"
            data-testid="tag-category"
          />
          <NButton data-testid="tag-add" :loading="tagBusy" :disabled="tagBusy" @click="addTag">
            添加
          </NButton>
        </div>
      </NCard>

      <!-- 关系温度与需求感知（v3.9，docs/01 §6.2 的 2×2）：只读展示 -->
      <NCard v-if="temperature" class="mb-4 p-4" :content-style="{ padding: 0 }">
        <div class="mb-2 flex items-center justify-between">
          <h2 class="text-sm font-medium text-ink-soft">关系温度</h2>
          <span v-if="temperature.insufficient" class="text-[11px] text-ink-soft">数据不足</span>
          <span v-else class="text-[11px] tabular-nums text-ink-soft">
            {{ temperature.trend === null ? '首次' : temperature.trend > 0 ? `↑ ${temperature.trend}` : temperature.trend < 0 ? `↓ ${-temperature.trend}` : '持平' }}
          </span>
        </div>

        <div v-if="temperature.insufficient" class="text-xs text-ink-soft">
          互动还不到 2 次，先不评分——给一个编出来的分不如不给。
        </div>

        <template v-else>
          <div class="mb-3 flex items-baseline gap-3">
            <span class="text-3xl font-medium tabular-nums">{{ temperature.score }}</span>
            <span class="text-xs text-ink-soft">/ 100</span>
            <span
              class="ml-auto rounded-md px-2 py-1 text-xs"
              :class="temperature.quadrant === 'hold' ? 'bg-bg-alt text-ink' : 'bg-accent-soft/60 text-accent-deep'"
              data-testid="temperature-quadrant"
            >
              {{ temperature.quadrant_label }}
            </span>
          </div>

          <!-- 五维分解：答辩要能讲"78 分怎么来的" -->
          <div class="mb-3 space-y-1.5">
            <div
              v-for="(factor, key) in temperature.factors"
              :key="key"
              class="flex items-center gap-2 text-xs"
            >
              <span class="w-14 shrink-0 text-ink-soft">{{ factor.label }}</span>
              <span class="h-1.5 flex-1 overflow-hidden rounded-full bg-bg-alt">
                <span
                  class="block h-full rounded-full bg-accent"
                  :style="{ width: `${Math.round(factor.normalized * 100)}%` }"
                ></span>
              </span>
              <span class="w-8 shrink-0 text-right tabular-nums text-ink-soft">
                {{ Math.round(factor.normalized * 100) }}
              </span>
              <span class="w-9 shrink-0 text-right tabular-nums text-ink-soft/60">
                ×{{ Math.round(factor.weight * 100) }}%
              </span>
            </div>
          </div>

          <p v-if="temperature.alert_allowed" class="mb-2 text-xs text-warn">
            可能只是忙——最近有 {{ temperature.declining_factors }} 个维度同时在降，降幅超过 20 分。
          </p>
          <p class="text-[11px] text-ink-soft">
            温度只用于排序和提示，不会自动发消息。「别打扰」那一格是有意为之：
            关系在降、对方又正遇上事的时候，先记着比追问更有用。
          </p>
        </template>
      </NCard>

      <!-- 综述 -->
      <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
        <div class="mb-2 flex items-center justify-between">
          <h2 class="text-sm font-medium text-ink-soft">人物综述</h2>
          <NButton
            quaternary
            size="tiny"
            class="text-sm text-accent hover:text-accent-deep"
            :disabled="rewriting"
            @click="rewriteSummary"
          >
            {{ rewriting ? '生成中…' : detail.summary_stale ? '重新生成' : '重写' }}
          </NButton>
        </div>
        <p v-if="detail.summary" class="leading-relaxed">{{ detail.summary }}</p>
        <p v-else class="text-sm text-ink-soft">还没有综述。确认几条事实后就能生成。</p>
      </NCard>

      <!-- 关键信息 -->
      <NCard class="mb-4 divide-y divide-border" :content-style="{ padding: 0 }">
        <div class="flex items-center justify-between px-4 py-3 text-sm">
          <span class="text-ink-soft">阶段</span>
          <span class="flex items-center gap-2">
            {{ stageLabel }}
            <NTag v-if="stageIsManual" size="small">手动</NTag>
            <NButton
              quaternary
              size="tiny"
              class="text-xs text-accent hover:text-accent-deep"
              @click="startEditRelation"
            >
              改
            </NButton>
          </span>
        </div>
        <div class="flex items-center justify-between px-4 py-3 text-sm">
          <span class="text-ink-soft">主体</span>
          <span class="flex items-center gap-2">
            {{ subjectLabel }}
            <NButton
              quaternary
              size="tiny"
              class="text-xs text-accent hover:text-accent-deep"
              @click="startEditInfo"
            >
              改
            </NButton>
          </span>
        </div>
        <div class="flex items-center justify-between px-4 py-3 text-sm">
          <span class="text-ink-soft">生日</span>
          <span>{{ birthdayText }}</span>
        </div>
        <div class="flex items-center justify-between px-4 py-3 text-sm">
          <span class="text-ink-soft">收 / 付</span>
          <span>{{ detail.relationship.total_in }} / {{ detail.relationship.total_out }}</span>
        </div>
        <div class="flex items-center justify-between px-4 py-3 text-sm">
          <span class="text-ink-soft">礼品预算</span>
          <span class="flex items-center gap-2">
            {{ budgetText }}
            <NButton
              quaternary
              size="tiny"
              class="text-xs text-accent hover:text-accent-deep"
              @click="startEditRelation"
            >
              改
            </NButton>
          </span>
        </div>
        <div
          v-if="detail.relationship.taboo.length"
          class="flex items-center justify-between px-4 py-3 text-sm"
        >
          <span class="text-ink-soft">禁忌</span>
          <span class="text-accent-deep">{{ detail.relationship.taboo.join('、') }}</span>
        </div>
        <div class="flex items-center justify-between px-4 py-3 text-sm">
          <span class="text-ink-soft">已记住</span>
          <span>{{ detail.counts.facts }} 条事实 · {{ detail.counts.ledger }} 笔往来</span>
        </div>
      </NCard>

      <!-- 改关系状态 -->
      <NCard v-if="editingRelation" class="mb-4 space-y-3 p-4" :content-style="{ padding: 0 }">
        <label class="block text-xs text-ink-soft">
          角色（可多选，也可直接输入自定义）
          <NSelect
            v-model:value="relationForm.roles"
            :options="ROLE_OPTIONS"
            multiple
            filterable
            tag
            class="mt-1"
            data-testid="roles-select"
          />
        </label>
        <label class="block text-xs text-ink-soft">
          阶段
          <NSelect v-model:value="relationForm.stage" :options="STAGES" class="mt-1" />
        </label>
        <div class="flex gap-2">
          <label class="block flex-1 text-xs text-ink-soft">
            礼品预算下限
            <NInput v-model:value="relationForm.budget_min" inputmode="decimal" placeholder="可空" />
          </label>
          <label class="block flex-1 text-xs text-ink-soft">
            礼品预算上限
            <NInput v-model:value="relationForm.budget_max" inputmode="decimal" placeholder="可空" />
          </label>
        </div>
        <label class="block text-xs text-ink-soft">
          生日（公历，可留空）
          <NDatePicker v-model:value="birthdaySolarModel" type="date" class="mt-1 w-full" />
        </label>
        <label class="block text-xs text-ink-soft">
          禁忌（用顿号或逗号分开）
          <NInput
            v-model:value="relationForm.taboo"
            class="mt-1"
            placeholder="比如：别提体重、不吃辣"
          />
        </label>
        <div class="flex gap-2">
          <NButton type="primary" :disabled="saving" @click="saveRelation">保存</NButton>
          <NButton secondary @click="editingRelation = false">取消</NButton>
        </div>
      </NCard>


      <!-- 自定义字段（D-29） -->
      <section class="mb-6">
        <div class="mb-2 flex items-center justify-between">
          <h2 class="text-sm font-medium text-ink-soft">自定义字段</h2>
          <NButton
            quaternary
            size="tiny"
            class="text-sm text-accent hover:text-accent-deep"
            @click="editingProfile = !editingProfile"
          >
            {{ editingProfile ? '收起' : '编辑画像' }}
          </NButton>
        </div>
        <NCard :content-style="{ padding: 0 }">
          <p v-if="!profileFields.length" class="px-4 py-3 text-xs text-ink-soft">
            还没有自定义字段。点「编辑画像」可以在下面加一个（每账号最多 30 个、必填最多 5 个）。
          </p>
          <div
            v-for="field in profileFields"
            :key="field.id"
            class="flex items-center justify-between gap-3 border-b border-border px-4 py-2.5 text-sm last:border-b-0"
          >
            <div class="min-w-0">
              <div class="truncate">{{ field.label }}</div>
              <div class="text-[11px] text-ink-soft">
                {{ layerLabel(field.layer) }}<span v-if="field.required"> · 必填</span>
              </div>
            </div>
            <div class="w-1/2 shrink-0">
              <NSelect
                v-if="field.type === 'select'"
                :value="profileText(field.key)"
                :options="fieldOptions(field)"
                :disabled="!editingProfile"
                clearable
                @update:value="(value: string | null) => setProfileText(field.key, value ?? '')"
              />
              <NSelect
                v-else-if="field.type === 'multi_select'"
                :value="Array.isArray(profileForm[field.key]) ? (profileForm[field.key] as string[]) : []"
                :options="fieldOptions(field)"
                multiple
                :disabled="!editingProfile"
                @update:value="(value: string[]) => { profileForm[field.key] = value }"
              />
              <NCheckbox
                v-else-if="field.type === 'bool'"
                :checked="Boolean(profileForm[field.key])"
                :disabled="!editingProfile"
                @update:checked="(checked: boolean) => { profileForm[field.key] = checked }"
              />
              <NInput
                v-else
                :value="profileText(field.key)"
                :disabled="!editingProfile"
                :placeholder="field.type === 'date' ? 'YYYY-MM-DD' : field.label"
                @update:value="(value: string) => setProfileText(field.key, value)"
              />
            </div>
          </div>

          <div v-if="editingProfile" class="space-y-2 border-t border-border px-4 py-3">
            <p class="text-xs text-ink-soft">
              加字段：字段名 + 类型 + 归到哪一层（元数据 / 行为 / 态度）
            </p>
            <div class="flex flex-wrap gap-2">
              <NInput v-model:value="newField.label" placeholder="如：决策链角色" class="min-w-0 flex-1" />
              <NSelect v-model:value="newField.type" :options="FIELD_TYPES" class="w-28" />
              <NSelect v-model:value="newField.layer" :options="FIELD_LAYERS" class="w-28" />
            </div>
            <div class="flex justify-end gap-2">
              <NButton size="small" :loading="addingField" :disabled="addingField" @click="addProfileField">
                添加字段
              </NButton>
              <NButton
                size="small"
                type="primary"
                :loading="savingProfile"
                :disabled="savingProfile"
                @click="saveProfile"
              >
                保存画像
              </NButton>
            </div>
          </div>
        </NCard>
      </section>

      <!-- 事件（v3.8 D9：全量、固定高度滚动、可一键设为标签） -->
      <section v-if="events.length" class="mb-6">
        <div class="mb-2 flex items-baseline justify-between">
          <h2 class="text-sm font-medium text-ink-soft">事件</h2>
          <span class="text-[11px] text-ink-soft">{{ events.length }} 条</span>
        </div>
        <NCard :content-style="{ padding: 0 }">
          <div class="max-h-[360px] divide-y divide-border overflow-y-auto">
            <div
              v-for="item in events"
              :key="item.id"
              class="flex items-start justify-between gap-3 px-4 py-3"
              data-testid="event-row"
            >
              <div class="min-w-0">
                <div class="text-[11px] tabular-nums text-ink-soft">{{ item.occurs_on }}</div>
                <div class="mt-0.5 text-sm leading-relaxed">{{ item.title }}</div>
              </div>
              <NButton
                quaternary
                size="tiny"
                class="shrink-0 text-xs text-ink-soft hover:text-accent"
                :disabled="tagBusy"
                @click="tagFromEvent(item)"
              >
                设为标签
              </NButton>
            </div>
          </div>
        </NCard>
      </section>

      <!-- 时间线 -->
      <section class="mb-6">
        <h2 class="mb-2 text-sm font-medium text-ink-soft">时间线</h2>
        <NCard v-if="timeline.length" :content-style="{ padding: 0 }">
          <div class="max-h-[420px] overflow-y-auto p-4">
            <NTimeline>
              <NTimelineItem v-for="(item, index) in timeline" :key="index">
                <div class="flex items-center gap-2">
                  <span class="text-[11px] tabular-nums text-ink-soft">{{ formatAt(item) }}</span>
                  <NTag size="tiny" :bordered="false">{{ kindLabel(item.kind) }}</NTag>
                </div>
                <div class="mt-1 flex items-baseline justify-between gap-3">
                  <span class="text-sm leading-relaxed">{{ item.title }}</span>
                  <span
                    v-if="item.amount"
                    class="shrink-0 text-sm font-medium tabular-nums"
                    :class="item.direction === 'out' ? 'text-ink' : 'text-success'"
                  >
                    {{ item.direction === 'out' ? '-' : '+' }}{{ item.amount }}
                  </span>
                </div>
                <p v-if="item.detail" class="mt-1 text-xs text-ink-soft">{{ item.detail }}</p>
              </NTimelineItem>
            </NTimeline>
          </div>
        </NCard>
        <EmptyState v-else title="时间线还是空的" hint="确认几条事实后，这里按时间排出来" />
      </section>

      <!-- 事实 -->
      <section class="mb-6">
        <h2 class="mb-2 text-sm font-medium text-ink-soft">事实</h2>
        <NCard v-if="facts.length" class="divide-y divide-border" :content-style="{ padding: 0 }">
          <div v-for="fact in facts" :key="fact.id" class="px-4 py-3">
            <template v-if="editingFactId === fact.id">
              <NInput
                v-model:value="factForm.content"
                type="textarea"
                :autosize="{ minRows: 3, maxRows: 6 }"
                maxlength="2000"
              />
              <div class="mt-2 flex items-center gap-3">
                <label class="flex items-center gap-2 text-xs text-ink-soft">
                  权重
                  <NSlider
                    :value="factForm.weight"
                    :min="0"
                    :max="1"
                    :step="0.1"
                    class="w-28"
                    @update:value="onWeightChange"
                  />
                  <span class="tabular-nums">{{ factForm.weight.toFixed(1) }}</span>
                </label>
                <div class="ml-auto flex gap-2">
                  <NButton type="primary" :disabled="saving" @click="saveFact(fact.id)">
                    保存
                  </NButton>
                  <NButton secondary @click="editingFactId = null">取消</NButton>
                </div>
              </div>
            </template>
            <template v-else>
              <div class="flex items-start justify-between gap-2">
                <div class="min-w-0 flex-1 text-sm">{{ fact.content }}</div>
                <div class="flex shrink-0 gap-2 text-xs">
                  <NButton
                    quaternary
                    size="tiny"
                    class="text-ink-soft hover:text-accent"
                    @click="startEditFact(fact)"
                  >
                    改
                  </NButton>
                  <NButton
                    quaternary
                    size="tiny"
                    class="text-ink-soft hover:text-danger"
                    @click="deleteFact(fact)"
                  >
                    删
                  </NButton>
                </div>
              </div>
              <div class="mt-1 flex flex-wrap items-center gap-2 text-xs text-ink-soft">
                <NTag size="small">{{ fact.category }}</NTag>
                <NTag v-if="fact.layer" size="small" type="info">{{ layerLabel(fact.layer) }}</NTag>
                <span>权重 {{ fact.weight.toFixed(2) }}</span>
                <span v-if="fact.evidence" class="truncate">出处：{{ fact.evidence }}</span>
              </div>
            </template>
          </div>
        </NCard>
        <EmptyState v-else title="还没有确认的事实" hint="投喂截图后，去「确认」里过一遍" />
      </section>

      <!-- 往来 -->
      <section class="mb-6">
        <div class="mb-2 flex items-center justify-between">
          <h2 class="text-sm font-medium text-ink-soft">往来</h2>
          <NButton
            quaternary
            size="tiny"
            class="text-sm text-accent hover:text-accent-deep"
            @click="showLedgerForm = !showLedgerForm"
          >
            {{ showLedgerForm ? '收起' : '记一笔' }}
          </NButton>
        </div>

        <NCard v-if="showLedgerForm" class="mb-3" :content-style="{ padding: 0 }">
          <form class="space-y-3 p-4" @submit.prevent="addLedger">
            <div class="flex gap-2">
              <NSelect v-model:value="ledgerForm.direction" :options="DIRECTIONS" />
              <NSelect v-model:value="ledgerForm.kind" :options="KINDS" />
            </div>
            <div class="flex gap-2">
              <NInput v-model:value="ledgerForm.amount" inputmode="decimal" placeholder="金额" />
              <NDatePicker v-model:value="occurredAtModel" type="date" class="w-full" />
            </div>
            <NInput v-model:value="ledgerForm.note" placeholder="备注（可空）" maxlength="2000" />
            <NButton type="primary" attr-type="submit" :disabled="saving" data-testid="ledger-submit">
              保存
            </NButton>
          </form>
        </NCard>

        <NCard v-if="ledger.length" class="divide-y divide-border" :content-style="{ padding: 0 }">
          <div
            v-for="item in ledger"
            :key="item.id"
            class="flex items-center justify-between px-4 py-3 text-sm"
            data-testid="ledger-row"
          >
            <span>{{ item.occurred_at }} · {{ KIND_LABELS[item.kind] ?? item.kind }}</span>
            <span class="flex items-center gap-3">
              <span :class="item.direction === 'in' ? 'text-success' : 'text-ink'">
                {{ item.direction === 'in' ? '+' : '-' }}{{ item.amount }}
              </span>
              <NButton
                quaternary
                size="tiny"
                class="text-xs text-ink-soft hover:text-danger"
                data-testid="ledger-delete"
                @click="deleteLedger(item)"
              >
                删
              </NButton>
            </span>
          </div>
        </NCard>
        <EmptyState v-else title="还没有往来记录" />
      </section>

      <div class="flex justify-between">
        <NButton secondary @click="exportJson">导出 JSON</NButton>
        <NButton secondary class="text-accent-deep" @click="removePerson">删除这个人</NButton>
      </div>
    </template>

    <div v-else class="text-sm text-ink-soft">找不到这个人。</div>
  </div>
</template>
