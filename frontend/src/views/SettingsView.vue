<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type {
  PersonListItem,
  QuotaStatusOut,
  SettingsOut,
  SupportAccessStatusOut,
  SyncDeviceCreatedOut,
  SyncDeviceOut,
} from '@/api/types'
import { v110Api } from '@/api/v110'
import { v111Api } from '@/api/v111'
import { type MonthlySummaryOut, v117Api } from '@/api/v117'
import PageHeader from '@/components/PageHeader.vue'
import TrashSampleSection from '@/components/TrashSampleSection.vue'
import { BRAND_DESCRIPTION, BRAND_FULL_TITLE, BRAND_NAME_ZH } from '@/config/brand'
import { demoEnabled, disableDemo } from '@/demo/flag'
import { SCENARIO_PACKS, type ScenarioPack } from '@/lib/scenarioPacks'
import { useAuthStore } from '@/stores/auth'
import { useScheduleStore } from '@/stores/schedule'
import { useThemeStore, type ThemeMode } from '@/stores/theme'
import {
  KBadge,
  KButton,
  KIcon,
  KInput,
  KSegmented,
  KSheet,
  KSwitch,
  SectionHeader,
  useConfirm,
  useToast,
} from '@/ui'

const TodoTemplatesSheet = defineAsyncComponent(
  () => import('@/components/TodoTemplatesSheet.vue'),
)

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const schedule = useScheduleStore()
const theme = useThemeStore()
const toast = useToast()
const confirm = useConfirm()

const demoMode = demoEnabled()
const templatesSheetOpen = ref(false)
const templatesSheetMounted = ref(false)
const settings = ref<SettingsOut | null>(null)
const quota = ref<QuotaStatusOut | null>(null)
const personsTotal = ref<number | null>(null)
const monthlySummary = ref<MonthlySummaryOut | null>(null)

const channelKind = ref<'wecom' | 'pushplus'>('wecom')
const channelName = ref('')
const channelSecret = ref('')
const error = ref('')
const message = ref('')

// ── 分组折叠状态（默认轻量收起，支持深链接 ?tab= 兼容自动展开） ──
const dataPanelOpen = ref(route.query.tab === 'data')
const remindPanelOpen = ref(route.query.tab === 'remind')
const passwordPanelOpen = ref(route.query.tab === 'account')
const advancedOpen = ref(route.query.tab === 'sync')

watch(
  () => route.query.tab,
  (tab) => {
    if (tab === 'data') dataPanelOpen.value = true
    else if (tab === 'remind') remindPanelOpen.value = true
    else if (tab === 'account') passwordPanelOpen.value = true
    else if (tab === 'sync') advancedOpen.value = true
  },
)

// ── 顶部个人名片与本月关系复盘条 ─────────────────────────────
const isOwner = computed(() => auth.user?.role === 'owner')
const displayName = computed(
  () => auth.user?.display_name?.trim() || auth.user?.username?.trim() || '我的账号',
)
const usernameLabel = computed(() => (auth.user?.username ? `@${auth.user.username}` : ''))
const avatarInitial = computed(() => {
  const ch = displayName.value.trim().charAt(0)
  return ch ? ch.toUpperCase() : '我'
})

const recapPersons = computed(() => {
  if (personsTotal.value !== null) return String(personsTotal.value)
  if (monthlySummary.value) return String(monthlySummary.value.persons_maintained)
  return '—'
})

const recapCompleted = computed(() => {
  if (monthlySummary.value) {
    return String(
      (monthlySummary.value.reminders_acted_on ?? 0) +
        (monthlySummary.value.followups_completed ?? 0),
    )
  }
  return '—'
})

const recapMemories = computed(() => {
  if (monthlySummary.value) return String(monthlySummary.value.facts_recorded)
  if (quota.value) return String(quota.value.extract.monthly.used)
  return '—'
})

// ── 选项常量 ────────────────────────────────────────────────
const SYNC_SCOPE_OPTIONS = [
  { label: '仅核心圈（推荐）', value: 'core_only' },
  { label: '全量客户', value: 'all' },
]

const THEME_OPTIONS = [
  { label: '跟随系统', value: 'system' },
  { label: '浅色', value: 'light' },
  { label: '深色', value: 'dark' },
]

const FONT_OPTIONS = [
  { label: '标准', value: 'base' },
  { label: '大号', value: 'large' },
]

const CHANNEL_KIND_OPTIONS = [
  { label: '企微机器人', value: 'wecom' },
  { label: 'PushPlus', value: 'pushplus' },
]

const EXPORT_FORMAT_OPTIONS = [
  { label: 'JSON 备份', value: 'json' },
  { label: 'Markdown 档案', value: 'md' },
]

const IOS_SHORTCUT_JSON_TEMPLATE = '{"text": "快捷指令输入", "source": "ios_shortcut"}'

const PLAN_LABELS: Record<string, string> = {
  trial: '体验版',
  standard: '标准版',
  pro: '专业版',
  unlimited: '管理员（无上限）',
}

// ── 本地偏好：字号、触感反馈、免打扰时段 ──────────────────────
const FONT_KEY = 'keeper-font-size'
const HAPTICS_KEY = 'akra-haptics-enabled'
const DND_KEY = 'akra-dnd-config'

const fontSize = ref<'base' | 'large'>(
  window.localStorage.getItem(FONT_KEY) === 'large' ? 'large' : 'base',
)
function applyFontSize(value: 'base' | 'large') {
  fontSize.value = value
  window.localStorage.setItem(FONT_KEY, value)
  document.documentElement.style.fontSize = value === 'large' ? '17px' : ''
}

function readStoredHaptics(): boolean {
  const raw = window.localStorage.getItem(HAPTICS_KEY)
  if (raw === null) return true
  return raw !== 'false'
}
const hapticsEnabled = ref<boolean>(readStoredHaptics())
watch(hapticsEnabled, (val) => {
  window.localStorage.setItem(HAPTICS_KEY, String(val))
})

interface DndConfig {
  enabled: boolean
  start: string
  end: string
}

function readStoredDnd(): DndConfig {
  try {
    const raw = window.localStorage.getItem(DND_KEY)
    if (!raw) return { enabled: false, start: '22:30', end: '08:00' }
    const parsed = JSON.parse(raw) as Partial<DndConfig>
    return {
      enabled: Boolean(parsed.enabled),
      start: typeof parsed.start === 'string' && parsed.start ? parsed.start : '22:30',
      end: typeof parsed.end === 'string' && parsed.end ? parsed.end : '08:00',
    }
  } catch {
    return { enabled: false, start: '22:30', end: '08:00' }
  }
}

const dnd = ref<DndConfig>(readStoredDnd())
watch(
  dnd,
  (val) => {
    window.localStorage.setItem(DND_KEY, JSON.stringify(val))
  },
  { deep: true },
)

const dndSummaryLabel = computed(() =>
  dnd.value.enabled
    ? `免打扰已开启 · ${dnd.value.start}–${dnd.value.end}`
    : '免打扰未开启 · 原图留存与日常场景包',
)

// ── 通用请求守卫与初始拉取 ───────────────────────────────────
async function guard<T>(action: () => Promise<T>, fallback: string): Promise<T | null> {
  error.value = ''
  try {
    return await action()
  } catch (err) {
    error.value = err instanceof Error ? err.message : fallback
    return null
  }
}

async function load() {
  const data = await guard(() => api.get<SettingsOut>('/settings'), '设置没取到，刷新试试')
  if (data) settings.value = data
}

async function loadPersonsCount() {
  try {
    const payload = await api.raw<{
      data: PersonListItem[]
      meta?: { total?: number }
    }>('/persons', { size: 1 })
    if (payload && typeof payload.meta?.total === 'number') {
      personsTotal.value = payload.meta.total
    } else if (Array.isArray(payload?.data)) {
      personsTotal.value = payload.data.length
    }
  } catch {
    // 非核心统计，静默降级为 —
  }
}

async function loadMonthlySummary() {
  if (demoMode) return
  try {
    monthlySummary.value = await v117Api.getMonthlySummary()
  } catch {
    // 非核心统计，静默降级
  }
}

async function loadQuota() {
  if (demoMode) return
  try {
    quota.value = await api.get<QuotaStatusOut>('/settings/quota')
  } catch {
    // 非核心展示，不阻断页面
  }
}

// ── 清空对话记录 ─────────────────────────────────────────────
const clearingChat = ref(false)
async function clearChat() {
  if (clearingChat.value) return
  const ok = await confirm({
    title: '清空对话记录？',
    content: '清空后对话页历史就没了，客户档案不受影响。',
    confirmText: '确认',
    danger: true,
  })
  if (!ok) return
  clearingChat.value = true
  const done = await guard(() => api.delete('/conversation/messages'), '清空失败')
  clearingChat.value = false
  if (done !== null) {
    message.value = '对话记录已清空'
    toast.success('对话记录已清空')
  }
}

// ── 日常场景包 ──────────────────────────────────────────────
const applyingPack = ref<string | null>(null)
async function applyScenarioPack(pack: ScenarioPack) {
  if (demoMode || applyingPack.value) return
  applyingPack.value = pack.key
  error.value = ''
  try {
    const res = await schedule.applyScenarioPack(pack)
    if (res.added > 0) {
      toast.success(`已套用「${pack.name}」${res.added} 条常驻待办`)
    } else {
      toast.info(`「${pack.name}」的条目已全部在列表中`)
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : '套用场景包失败'
    error.value = msg
    toast.error(msg)
  } finally {
    applyingPack.value = null
  }
}

// ── 电脑同步助手设备配对 & iOS 快捷指令 ──────────────────────
const syncDevices = ref<SyncDeviceOut[]>([])
const newDeviceName = ref('')
const newDeviceScope = ref<'core_only' | 'all'>('core_only')
const newDeviceAutoDiscover = ref(false)
const creatingDevice = ref(false)
const createdTokenModal = ref<SyncDeviceCreatedOut | null>(null)
const serverOrigin = computed(() => window.location.origin)
const iosQuickIngestEndpoint = computed(() => `${serverOrigin.value}/api/sync/ingest-quick`)

async function createIphoneSyncDevice() {
  if (creatingDevice.value) return
  newDeviceName.value = newDeviceName.value.trim() || '我的 iPhone'
  await createSyncDevice()
}

// ── 一键导出个人数据（JSON / Markdown + 脱敏开关） ────────────
const exportFormat = ref<'json' | 'md'>('json')
const exportRedact = ref(false)
const exportingData = ref(false)

async function runPersonalDataExport() {
  if (exportingData.value) return
  exportingData.value = true
  error.value = ''
  try {
    const res = await v111Api.exportPersonalData({
      format: exportFormat.value,
      redact: exportRedact.value,
    })
    toast.success(`已开始下载 ${res.filename}`)
  } catch (err) {
    const msg = err instanceof Error ? err.message : '导出失败，请稍后重试'
    error.value = msg
    toast.error(msg)
  } finally {
    exportingData.value = false
  }
}

async function loadSyncDevices() {
  if (demoMode) {
    syncDevices.value = []
    return
  }
  const items = await guard(() => api.get<SyncDeviceOut[]>('/sync/devices'), '同步设备列表没取到')
  if (items) syncDevices.value = items
}

async function createSyncDevice() {
  const name = newDeviceName.value.trim()
  if (!name || creatingDevice.value) {
    if (!name) error.value = '请先填设备备注名，如「办公室电脑」'
    return
  }
  creatingDevice.value = true
  const created = await guard(
    () =>
      api.post<SyncDeviceCreatedOut>('/sync/devices', {
        name,
        sync_scope: newDeviceScope.value,
        auto_discover_new: newDeviceScope.value === 'all' ? newDeviceAutoDiscover.value : false,
      }),
    '生成配对令牌失败',
  )
  creatingDevice.value = false
  if (!created) return
  newDeviceName.value = ''
  createdTokenModal.value = created
  syncDevices.value = [created, ...syncDevices.value]
  toast.success('配对令牌已生成，请立即复制保存')
}

async function revokeSyncDevice(dev: SyncDeviceOut) {
  const ok = await confirm({
    title: `解绑并吊销「${dev.name}」？`,
    content: '吊销后该设备上的同步令牌将立即失效，已同步入库的历史记录不受影响。',
    confirmText: '确认吊销',
    danger: true,
  })
  if (!ok) return
  const updated = await guard(
    () => api.delete<SyncDeviceOut>(`/sync/devices/${dev.id}`),
    '吊销失败',
  )
  if (!updated) return
  syncDevices.value = syncDevices.value.map((d) => (d.id === dev.id ? updated : d))
  toast.success('已远程吊销该设备')
}

async function copyText(val: string, label: string) {
  try {
    await navigator.clipboard.writeText(val)
    toast.success(`已复制${label}`)
  } catch {
    toast.info(`请手动选中复制${label}`)
  }
}

async function toggleKeepOriginal(value: boolean) {
  const data = await guard(
    () => api.patch<SettingsOut>('/settings', { keep_original_images: value }),
    '开关没保存成功',
  )
  if (data) settings.value = data
}

// ── 外部推送通道（企微 / PushPlus） ──────────────────────────
async function addChannel() {
  const name = channelName.value.trim()
  const secret = channelSecret.value.trim()
  if (!name || !secret) {
    error.value = channelKind.value === 'wecom' ? '要填 webhook 地址' : '要填 PushPlus token'
    return
  }

  const created = await guard(
    () =>
      api.post('/notification-channels', {
        kind: channelKind.value,
        name,
        ...(channelKind.value === 'wecom' ? { webhook: secret } : { token: secret }),
      }),
    '通道没添加成功',
  )
  if (created === null) return

  channelName.value = ''
  channelSecret.value = ''
  message.value = '通道已添加，点「测试」验一下能不能收到'
  toast.success('通道已添加')
  await load()
}

async function testChannel(id: number) {
  message.value = ''
  const result = await guard(
    () => api.post<{ ok: boolean; channel: string }>(`/notification-channels/${id}/test`),
    '测试没发出去',
  )
  if (result === null) return
  message.value = result.ok ? '推送成功，去手机上看看' : '推送失败，检查 webhook / token 对不对'
}

async function removeChannel(id: number) {
  const done = await guard(() => api.delete(`/notification-channels/${id}`), '删除失败')
  if (done !== null) await load()
}

// ── 账号：登出、退出演示、修改密码 ───────────────────────────
async function signOut() {
  await auth.logout()
  void router.push({ name: 'login' })
}

function exitDemo() {
  disableDemo()
  window.location.href = '/login'
}

const passwordForm = ref({ old: '', next: '', again: '' })
const changingPassword = ref(false)

async function changePassword() {
  message.value = ''
  error.value = ''
  if (changingPassword.value) return
  if (passwordForm.value.next.length < 8) {
    error.value = '新密码至少 8 位'
    return
  }
  if (passwordForm.value.next !== passwordForm.value.again) {
    error.value = '两次输入的新密码不一致'
    return
  }
  changingPassword.value = true
  const done = await guard(
    () =>
      api.post('/auth/password', {
        old_password: passwordForm.value.old,
        new_password: passwordForm.value.next,
      }),
    '密码没改成',
  )
  changingPassword.value = false
  if (done === null) return
  passwordForm.value = { old: '', next: '', again: '' }
  message.value = '密码已修改，下次登录用新密码'
  toast.success('密码已修改')
}

// ── 24 小时管理员只读协助排查授权 ────────────────────────────
const supportAccess = ref<SupportAccessStatusOut | null>(null)
const supportBusy = ref(false)

async function loadSupportAccess() {
  if (demoMode) return
  try {
    supportAccess.value = await v110Api.getSupportAccess()
  } catch {
    // 非阻断
  }
}

const supportRemainingLabel = computed(() => {
  const exp = supportAccess.value?.active_grant?.expires_at
  if (!exp) return ''
  const ms = new Date(exp).getTime() - Date.now()
  if (ms <= 0) return '已过期'
  const totalMin = Math.floor(ms / 60000)
  const hrs = Math.floor(totalMin / 60)
  const mins = totalMin % 60
  return `剩余 ${hrs} 小时 ${mins} 分`
})

async function toggleSupportAccess(enabled: boolean) {
  if (supportBusy.value) return
  supportBusy.value = true
  try {
    if (enabled) {
      supportAccess.value = await v110Api.enableSupportAccess(24)
      toast.success('已开启 24 小时只读协助排查')
    } else {
      supportAccess.value = await v110Api.revokeSupportAccess()
      toast.success('已立即撤回管理员排障授权')
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败，请稍后重试')
  } finally {
    supportBusy.value = false
  }
}

const supportAccessEnabled = computed({
  get: () => Boolean(supportAccess.value?.active_grant?.is_active),
  set: (val: boolean) => {
    void toggleSupportAccess(val)
  },
})

onMounted(() => {
  void load()
  void loadPersonsCount()
  void loadMonthlySummary()
  void loadQuota()
  void loadSyncDevices()
  void loadSupportAccess()
  applyFontSize(fontSize.value)
})

const promptRows = computed(() => {
  const versions = settings.value?.prompt_versions
  return [
    { label: '抽取 prompt', version: versions?.extract ?? '—' },
    { label: '助理 prompt', version: versions?.assistant ?? '—' },
    { label: '助理编排 prompt', version: versions?.harness_task ?? '—' },
    { label: '提醒 prompt', version: versions?.reminder ?? '—' },
    { label: '综述 prompt', version: versions?.summary ?? '—' },
    { label: '偏好推断 prompt', version: versions?.infer_preference ?? '—' },
  ]
})

const keepOriginal = computed({
  get: () => settings.value?.keep_original_images ?? true,
  set: (value: boolean) => {
    void toggleKeepOriginal(value)
  },
})
</script>

<template>
  <div class="akra-safe-top mx-auto max-w-[680px] space-y-6 pb-10 @[900px]/app:pt-0">
    <PageHeader title="我的" :overline="BRAND_FULL_TITLE" />

    <div
      v-if="demoMode"
      class="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-lg)] bg-[var(--semantic-urgent-soft)] px-5 py-3.5"
    >
      <div class="min-w-0">
        <div class="text-[14.5px] font-semibold text-[var(--text-primary)]">当前是离线演示</div>
        <p class="mt-0.5 text-[12.5px] text-[var(--text-secondary)]">
          所有数据来自预录 fixture，不会写库，也不调模型。关闭标签页也会自动退出。
        </p>
      </div>
      <KButton variant="line" size="sm" @click="exitDemo">退出演示</KButton>
    </div>

    <div
      v-if="error"
      role="alert"
      class="rounded-[var(--radius-md)] bg-[var(--semantic-urgent-soft)] px-4 py-3 text-[13.5px] text-[var(--semantic-urgent)]"
    >
      {{ error }}
    </div>

    <div
      v-if="message"
      role="status"
      class="rounded-[var(--radius-md)] bg-[var(--bg-grouped)] px-4 py-3 text-[13.5px] text-[var(--text-secondary)]"
    >
      {{ message }}
    </div>

    <!-- Section 1 · 顶部个人名片 + 本月关系复盘条 -->
    <section
      class="overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
      data-testid="my-profile-card"
    >
      <div class="flex items-center gap-3.5 px-5 py-4">
        <div
          class="grid h-12 w-12 shrink-0 place-items-center rounded-full bg-[var(--bg-grouped)] text-[18px] font-semibold text-[var(--text-primary)]"
          aria-hidden="true"
        >
          {{ avatarInitial }}
        </div>
        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-2">
            <span class="truncate text-[17px] font-semibold text-[var(--text-primary)]">
              {{ displayName }}
            </span>
            <KBadge :tone="isOwner ? 'ochre' : 'mute'">
              {{ isOwner ? '所有者' : '成员' }}
            </KBadge>
          </div>
          <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
            <template v-if="usernameLabel">{{ usernameLabel }} · </template>
            {{ BRAND_FULL_TITLE }}
          </p>
        </div>
      </div>

      <div
        class="grid grid-cols-3 divide-x divide-[var(--border-hairline)] border-t border-[var(--border-hairline)]"
        data-testid="my-recap-strip"
      >
        <div class="px-2 py-3.5 text-center" data-testid="my-recap-persons">
          <div class="num text-[20px] font-semibold leading-tight text-[var(--text-primary)]">
            {{ recapPersons }}
          </div>
          <div class="mt-1 text-[12px] text-[var(--text-tertiary)]">维护中人物</div>
        </div>
        <div class="px-2 py-3.5 text-center" data-testid="my-recap-completed">
          <div class="num text-[20px] font-semibold leading-tight text-[var(--text-primary)]">
            {{ recapCompleted }}
          </div>
          <div class="mt-1 text-[12px] text-[var(--text-tertiary)]">本月完成提醒</div>
        </div>
        <div class="px-2 py-3.5 text-center" data-testid="my-recap-memories">
          <div class="num text-[20px] font-semibold leading-tight text-[var(--text-primary)]">
            {{ recapMemories }}
          </div>
          <div class="mt-1 text-[12px] text-[var(--text-tertiary)]">本月活跃记忆</div>
        </div>
      </div>
    </section>

    <!-- Section 2 · 我的资产 -->
    <section class="space-y-2">
      <h2 class="px-1 text-[12px] font-medium tracking-wide text-[var(--text-tertiary)]">
        我的资产
      </h2>
      <div
        class="overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)] divide-y divide-[var(--border-hairline)]"
      >
        <button
          type="button"
          class="flex min-h-[60px] w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors hover:bg-[var(--bg-grouped)]/50"
          data-testid="my-products-entry"
          @click="router.push({ name: 'products' })"
        >
          <div class="flex min-w-0 items-center gap-3">
            <span
              class="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-primary)]"
            >
              <KIcon name="products" :size="18" />
            </span>
            <div class="min-w-0">
              <div class="text-[15px] font-medium text-[var(--text-primary)]">
                我的产品与资料库
              </div>
              <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
                商品目录与私有知识库，供档案推品与 AI 问答引用
              </p>
            </div>
          </div>
          <KIcon name="chev" :size="16" class="shrink-0 text-[var(--text-tertiary)]" />
        </button>

        <div>
          <button
            type="button"
            class="flex min-h-[60px] w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors hover:bg-[var(--bg-grouped)]/50"
            :aria-expanded="dataPanelOpen"
            data-testid="my-data-entry"
            @click="dataPanelOpen = !dataPanelOpen"
          >
            <div class="flex min-w-0 items-center gap-3">
              <span
                class="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-primary)]"
              >
                <KIcon name="trash" :size="18" />
              </span>
              <div class="min-w-0">
                <div class="text-[15px] font-medium text-[var(--text-primary)]">
                  回收站与数据导出
                </div>
                <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
                  30 天软删除还原、一键 JSON/Markdown 脱敏导出、样板数据
                </p>
              </div>
            </div>
            <KIcon
              name="down"
              :size="16"
              class="shrink-0 text-[var(--text-tertiary)] transition-transform duration-200"
              :class="dataPanelOpen ? 'rotate-180' : ''"
            />
          </button>

          <div
            v-if="dataPanelOpen"
            class="space-y-6 border-t border-[var(--border-hairline)] bg-[var(--bg-grouped)]/25 px-5 py-5"
          >
            <!-- 一键导出个人数据 -->
            <div class="space-y-4" data-testid="settings-export-panel">
              <div>
                <div class="text-[15px] font-semibold text-[var(--text-primary)]">
                  一键导出个人数据
                </div>
                <p class="mt-1 text-[13px] leading-relaxed text-[var(--text-tertiary)]">
                  你的数据归你所有。支持导出完整结构化 JSON 备份或易读 Markdown 档案，随时离线留档或迁移。
                </p>
              </div>

              <div class="space-y-1.5">
                <div class="text-[12.5px] text-[var(--text-secondary)]">导出格式</div>
                <KSegmented
                  :model-value="exportFormat"
                  :options="EXPORT_FORMAT_OPTIONS"
                  full-width
                  data-testid="settings-export-format"
                  @update:model-value="(v) => { exportFormat = v as 'json' | 'md' }"
                />
              </div>

              <div class="flex min-h-[44px] items-center justify-between gap-4 border-t border-[var(--border-subtle)] pt-3.5">
                <div>
                  <div class="text-[14.5px] font-medium text-[var(--text-primary)]">脱敏保护</div>
                  <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
                    开启后自动隐藏真实姓名、手机号、微信号与证件号，适合外发或公共备份。
                  </p>
                </div>
                <KSwitch
                  v-model="exportRedact"
                  aria-label="脱敏保护"
                  data-testid="settings-export-redact"
                />
              </div>

              <div class="flex flex-wrap items-center justify-between gap-2.5 border-t border-[var(--border-subtle)] pt-3.5">
                <KButton
                  variant="primary"
                  :loading="exportingData"
                  :disabled="exportingData || demoMode"
                  data-testid="settings-export-btn"
                  @click="runPersonalDataExport"
                >
                  {{ exportingData ? '正在打包…' : '一键导出个人数据' }}
                </KButton>
                <KButton
                  variant="text"
                  class="!text-[var(--semantic-urgent)]"
                  :loading="clearingChat"
                  :disabled="clearingChat"
                  @click="clearChat"
                >
                  清空对话记录
                </KButton>
              </div>
            </div>

            <!-- 30 天回收站与样板数据 -->
            <div
              class="border-t border-[var(--border-hairline)] pt-5"
              data-testid="settings-trash-sample-card"
            >
              <TrashSampleSection :demo-mode="demoMode" />
            </div>
          </div>
        </div>
      </div>
    </section>

    <!-- Section 3 · 偏好设置 -->
    <section class="space-y-4">
      <h2 class="px-1 text-[12px] font-medium tracking-wide text-[var(--text-tertiary)]">
        偏好设置
      </h2>

      <!-- 3.1 提醒与免打扰 -->
      <div
        class="overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
      >
        <button
          type="button"
          class="flex min-h-[56px] w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors hover:bg-[var(--bg-grouped)]/50"
          :aria-expanded="remindPanelOpen"
          data-testid="my-remind-entry"
          @click="remindPanelOpen = !remindPanelOpen"
        >
          <div class="flex min-w-0 items-center gap-3">
            <span
              class="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-primary)]"
            >
              <KIcon name="bell" :size="18" />
            </span>
            <div class="min-w-0">
              <div class="text-[15px] font-medium text-[var(--text-primary)]">提醒与免打扰</div>
              <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
                {{ dndSummaryLabel }}
              </p>
            </div>
          </div>
          <KIcon
            name="down"
            :size="16"
            class="shrink-0 text-[var(--text-tertiary)] transition-transform duration-200"
            :class="remindPanelOpen ? 'rotate-180' : ''"
          />
        </button>

        <div
          v-if="remindPanelOpen"
          class="divide-y divide-[var(--border-subtle)] border-t border-[var(--border-hairline)] px-5"
        >
          <!-- 免打扰时段 -->
          <div class="space-y-3 py-4">
            <div class="flex min-h-[44px] items-center justify-between gap-4">
              <div>
                <div class="text-[14.5px] font-medium text-[var(--text-primary)]">免打扰时段</div>
                <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
                  作为本地与手机推送的静音时段偏好保存，不影响次日「今日」清单展示。
                </p>
              </div>
              <KSwitch
                v-model="dnd.enabled"
                aria-label="免打扰时段"
                data-testid="settings-dnd-switch"
              />
            </div>

            <div
              v-if="dnd.enabled"
              class="grid grid-cols-2 gap-3 pt-1"
              data-testid="settings-dnd-times"
            >
              <label class="block space-y-1">
                <span class="text-[12px] text-[var(--text-tertiary)]">开始时间</span>
                <input
                  v-model="dnd.start"
                  type="time"
                  class="num min-h-[44px] w-full rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 text-[14px] text-[var(--text-primary)] outline-none focus:border-[var(--accent)]"
                  data-testid="settings-dnd-start"
                />
              </label>
              <label class="block space-y-1">
                <span class="text-[12px] text-[var(--text-tertiary)]">结束时间</span>
                <input
                  v-model="dnd.end"
                  type="time"
                  class="num min-h-[44px] w-full rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 text-[14px] text-[var(--text-primary)] outline-none focus:border-[var(--accent)]"
                  data-testid="settings-dnd-end"
                />
              </label>
            </div>
          </div>

          <!-- 保留聊天原图 -->
          <div class="flex min-h-[56px] items-center justify-between gap-4 py-4">
            <div>
              <div class="text-[14.5px] font-medium text-[var(--text-primary)]">保留聊天原图</div>
              <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
                关掉后，识别完成即从磁盘删除原图，仅保留整理后的文字档案。
              </p>
            </div>
            <KSwitch v-model="keepOriginal" aria-label="保留聊天原图" />
          </div>

          <!-- 日常场景包与常驻待办 -->
          <div class="py-4" data-testid="settings-scenario-packs">
            <div class="flex items-center justify-between gap-2">
              <div class="text-[14.5px] font-medium text-[var(--text-primary)]">日常场景包</div>
              <KButton
                variant="text"
                size="sm"
                data-testid="settings-open-templates-sheet"
                @click="() => { templatesSheetMounted = true; templatesSheetOpen = true }"
              >
                管理常驻待办
              </KButton>
            </div>
            <p class="mt-1 text-[12.5px] leading-relaxed text-[var(--text-tertiary)]">
              按职场向上管理或客户维系习惯，一键套用常用固定待办。
            </p>
            <div class="mt-3 divide-y divide-[var(--border-subtle)] border-t border-[var(--border-subtle)]">
              <div
                v-for="pack in SCENARIO_PACKS"
                :key="pack.key"
                class="flex min-h-[52px] items-center justify-between gap-3 py-3"
              >
                <div class="min-w-0">
                  <div class="text-[14px] font-medium text-[var(--text-primary)]">{{ pack.name }}</div>
                  <div class="mt-0.5 text-[12px] text-[var(--text-tertiary)]">
                    {{ pack.hint }} · <span class="num">{{ pack.items.length }}</span> 条
                  </div>
                </div>
                <KButton
                  variant="line"
                  size="sm"
                  class="shrink-0"
                  :loading="applyingPack === pack.key"
                  :disabled="applyingPack !== null || demoMode"
                  :data-testid="`settings-apply-pack-${pack.key}`"
                  @click="applyScenarioPack(pack)"
                >
                  一键套用
                </KButton>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 3.2 外观与动效 -->
      <div
        class="divide-y divide-[var(--border-hairline)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
      >
        <div class="space-y-3 px-5 py-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div class="text-[15px] font-medium text-[var(--text-primary)]">外观主题</div>
              <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
                浅色采用中性浅灰画布，深色采用 OLED 纯黑底色，暗光护眼。
              </p>
            </div>
          </div>
          <KSegmented
            :model-value="theme.mode"
            :options="THEME_OPTIONS"
            full-width
            data-testid="settings-theme-segment"
            @update:model-value="(v) => theme.setMode(v as ThemeMode)"
          />
        </div>

        <div class="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
          <div>
            <div class="text-[15px] font-medium text-[var(--text-primary)]">字号</div>
            <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
              暗光环境或小屏手机可选大号字。
            </p>
          </div>
          <div class="w-[164px] shrink-0">
            <KSegmented
              :model-value="fontSize"
              :options="FONT_OPTIONS"
              full-width
              data-testid="settings-font-segment"
              @update:model-value="(v) => applyFontSize(v as 'base' | 'large')"
            />
          </div>
        </div>

        <div class="flex min-h-[56px] items-center justify-between gap-4 px-5 py-4">
          <div>
            <div class="text-[15px] font-medium text-[var(--text-primary)]">触感震动反馈</div>
            <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
              完成待办、保存记录与关键切换时提供轻微触感反馈。
            </p>
          </div>
          <KSwitch
            v-model="hapticsEnabled"
            aria-label="触感震动反馈"
            data-testid="settings-haptics-switch"
          />
        </div>
      </div>

      <!-- 3.3 账号与安全 -->
      <div
        class="divide-y divide-[var(--border-hairline)] overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
      >
        <button
          v-if="isOwner"
          type="button"
          class="flex min-h-[56px] w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors hover:bg-[var(--bg-grouped)]/50"
          data-testid="my-admin-entry"
          @click="router.push({ name: 'admin' })"
        >
          <div class="flex min-w-0 items-center gap-3">
            <span
              class="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-primary)]"
            >
              <KIcon name="shield" :size="18" />
            </span>
            <div class="min-w-0">
              <div class="text-[15px] font-medium text-[var(--text-primary)]">管理后台</div>
              <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
                系统运维、邀请码管理与数据评测中台
              </p>
            </div>
          </div>
          <KIcon name="chev" :size="16" class="shrink-0 text-[var(--text-tertiary)]" />
        </button>

        <!-- 修改密码 -->
        <div>
          <button
            type="button"
            class="flex min-h-[56px] w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors hover:bg-[var(--bg-grouped)]/50"
            :aria-expanded="passwordPanelOpen"
            data-testid="my-password-toggle"
            @click="passwordPanelOpen = !passwordPanelOpen"
          >
            <div class="flex min-w-0 items-center gap-3">
              <span
                class="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-primary)]"
              >
                <KIcon name="lock" :size="18" />
              </span>
              <span class="text-[15px] font-medium text-[var(--text-primary)]">修改密码</span>
            </div>
            <KIcon
              name="down"
              :size="16"
              class="shrink-0 text-[var(--text-tertiary)] transition-transform duration-200"
              :class="passwordPanelOpen ? 'rotate-180' : ''"
            />
          </button>

          <form
            v-if="passwordPanelOpen"
            class="space-y-3 border-t border-[var(--border-subtle)] bg-[var(--bg-grouped)]/25 px-5 py-4"
            @submit.prevent="changePassword"
          >
            <KInput
              v-model="passwordForm.old"
              type="password"
              autocomplete="current-password"
              placeholder="当前密码"
              data-testid="settings-password-old"
            />
            <KInput
              v-model="passwordForm.next"
              type="password"
              autocomplete="new-password"
              placeholder="新密码（至少 8 位）"
              data-testid="settings-password-next"
            />
            <KInput
              v-model="passwordForm.again"
              type="password"
              autocomplete="new-password"
              placeholder="再输一次新密码"
              data-testid="settings-password-again"
            />
            <KButton
              variant="primary"
              type="submit"
              :loading="changingPassword"
              :disabled="changingPassword"
            >
              {{ changingPassword ? '保存中…' : '保存新密码' }}
            </KButton>
          </form>
        </div>

        <!-- 24 小时管理员只读协助排查 -->
        <div class="px-5 py-4" data-testid="settings-support-access-card">
          <div class="flex min-h-[44px] items-start justify-between gap-4">
            <div class="flex min-w-0 items-start gap-3">
              <span
                class="mt-0.5 grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-primary)]"
              >
                <KIcon name="eye" :size="18" />
              </span>
              <div class="min-w-0">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-[15px] font-medium text-[var(--text-primary)]">
                    24 小时管理员只读协助排查
                  </span>
                  <KBadge v-if="supportAccessEnabled" tone="ochre">授权中</KBadge>
                  <KBadge v-else tone="mute">已关闭</KBadge>
                </div>
                <p class="mt-1 text-[12.5px] leading-relaxed text-[var(--text-tertiary)]">
                  默认关闭。开启后 24 小时内管理员仅可只读查看运行轨迹与报错日志，不可修改档案或替你发消息，且每次查阅都会留痕。
                </p>
              </div>
            </div>
            <KSwitch
              v-model="supportAccessEnabled"
              :disabled="supportBusy || demoMode"
              aria-label="24 小时管理员只读协助排查"
              data-testid="support-access-switch"
            />
          </div>

          <div
            v-if="supportAccess?.active_grant"
            class="mt-3.5 flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-sm)] bg-[var(--semantic-warning-soft)] px-3.5 py-2.5 text-[13px] text-[var(--semantic-warning)]"
          >
            <span class="num">
              {{ supportRemainingLabel }} · 到期
              {{ new Date(supportAccess.active_grant.expires_at).toLocaleString('zh-CN') }}
            </span>
            <KButton
              variant="text"
              size="sm"
              class="!text-[var(--semantic-urgent)]"
              :disabled="supportBusy"
              data-testid="support-access-revoke-btn"
              @click="toggleSupportAccess(false)"
            >
              立即撤回
            </KButton>
          </div>

          <details
            v-if="supportAccess?.recent_grants?.length"
            class="mt-3 border-t border-[var(--border-subtle)] pt-3"
          >
            <summary class="cursor-pointer select-none text-[12.5px] font-medium text-[var(--text-tertiary)]">
              最近授权与查阅留痕（<span class="num">{{ supportAccess.recent_grants.length }}</span>）
            </summary>
            <ul class="mt-2 space-y-1.5 text-[12.5px] text-[var(--text-secondary)]">
              <li
                v-for="g in supportAccess.recent_grants.slice(0, 5)"
                :key="g.id"
                class="flex flex-wrap items-center justify-between gap-2"
              >
                <span class="num">
                  {{ new Date(g.created_at).toLocaleString('zh-CN') }}
                  ·
                  {{ g.revoked_at ? '已撤回' : g.is_active ? '生效中' : '已过期' }}
                </span>
                <span class="text-[var(--text-tertiary)]">
                  {{
                    g.last_inspected_at
                      ? `管理员查阅于 ${new Date(g.last_inspected_at).toLocaleString('zh-CN')}`
                      : '暂无查阅记录'
                  }}
                </span>
              </li>
            </ul>
          </details>
        </div>

        <!-- 退出登录 -->
        <button
          type="button"
          class="flex min-h-[52px] w-full items-center justify-center gap-2 px-5 py-3 text-[15px] font-medium text-[var(--semantic-urgent)] transition-colors hover:bg-[var(--semantic-urgent-soft)]/50"
          data-testid="my-signout-btn"
          @click="signOut"
        >
          <KIcon name="logout" :size="17" />
          <span>退出登录</span>
        </button>
      </div>
    </section>

    <!-- Section 4 · 底部折叠抽屉「进阶工具（默认收起）」 -->
    <section
      class="overflow-hidden rounded-[var(--radius-lg)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
      data-testid="my-advanced-tools"
    >
      <button
        type="button"
        class="flex min-h-[56px] w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition-colors hover:bg-[var(--bg-grouped)]/50"
        :aria-expanded="advancedOpen"
        data-testid="my-advanced-tools-toggle"
        @click="advancedOpen = !advancedOpen"
      >
        <div class="flex min-w-0 items-center gap-3">
          <span
            class="grid h-9 w-9 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-grouped)] text-[var(--text-secondary)]"
          >
            <KIcon name="gear" :size="18" />
          </span>
          <div class="min-w-0">
            <div class="text-[15px] font-medium text-[var(--text-primary)]">进阶工具</div>
            <p class="mt-0.5 truncate text-[12.5px] text-[var(--text-tertiary)]">
              电脑同步助手、iOS 快捷指令、外部推送通道、AI 额度与版本诊断
            </p>
          </div>
        </div>
        <KIcon
          name="down"
          :size="16"
          class="shrink-0 text-[var(--text-tertiary)] transition-transform duration-200"
          :class="advancedOpen ? 'rotate-180' : ''"
        />
      </button>

      <div
        v-if="advancedOpen"
        class="divide-y divide-[var(--border-hairline)] border-t border-[var(--border-hairline)] px-5"
      >
        <!-- 4.1 电脑同步助手下载与设备配对 -->
        <div class="space-y-4 py-5" data-testid="settings-sync-section">
          <SectionHeader
            title="电脑同步助手"
            :count="syncDevices.filter((d) => !d.revoked_at).length"
          />
          <p class="text-[13px] leading-relaxed text-[var(--text-tertiary)]">
            供独立桌面只读小助手（Win / Mac）配对使用。只读单聊纯文本并降噪，绝不代发消息；配对令牌无权读取你的历史档案或往来账。
          </p>

          <div
            class="flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-md)] bg-[var(--bg-grouped)] px-4 py-3"
            data-testid="desktop-sync-download-card"
          >
            <div class="min-w-0">
              <div class="text-[14px] font-medium text-[var(--text-primary)]">
                下载电脑同步小助手（Win / Mac）
              </div>
              <p class="mt-0.5 text-[12px] leading-relaxed text-[var(--text-tertiary)]">
                提供 macOS（.app.zip）与 Windows（.exe）预编译版本，由官方 CI 自动构建发布。
              </p>
            </div>
            <a
              href="https://github.com/Xamic-t/Keeper/releases/latest"
              target="_blank"
              rel="noopener noreferrer"
              class="k-tactile inline-flex min-h-[36px] shrink-0 items-center gap-1.5 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 text-[13px] font-medium text-[var(--text-primary)] hover:text-[var(--accent)]"
              data-testid="desktop-sync-download-link"
            >
              前往下载最新版本
            </a>
          </div>

          <div class="space-y-3 border-b border-[var(--border-subtle)] pb-4">
            <KInput
              v-model="newDeviceName"
              placeholder="设备备注名，例如「办公室 Windows 电脑」「我的 Mac」"
              maxlength="60"
              data-testid="sync-device-name"
              @keydown.enter="createSyncDevice"
            />
            <KSegmented
              :model-value="newDeviceScope"
              :options="SYNC_SCOPE_OPTIONS"
              full-width
              @update:model-value="(v) => { newDeviceScope = v as 'core_only' | 'all' }"
            />
            <div
              v-if="newDeviceScope === 'all'"
              class="flex min-h-[44px] items-center justify-between gap-4 py-1"
            >
              <div>
                <div class="text-[14px] font-medium text-[var(--text-primary)]">
                  自动发现高价值新客户
                </div>
                <p class="text-[12px] text-[var(--text-tertiary)]">
                  仅对未建档且非寒暄的高价值意向对话自动沉淀为新客户候选。
                </p>
              </div>
              <KSwitch v-model="newDeviceAutoDiscover" aria-label="自动发现高价值新客户" />
            </div>
            <KButton
              variant="line"
              :loading="creatingDevice"
              data-testid="sync-device-create"
              @click="createSyncDevice"
            >
              添加设备并生成令牌
            </KButton>
          </div>

          <div v-if="syncDevices.length" class="divide-y divide-[var(--border-subtle)]">
            <div
              v-for="dev in syncDevices"
              :key="dev.id"
              class="flex flex-wrap items-center justify-between gap-3 py-3"
              data-testid="sync-device-row"
            >
              <div class="min-w-0 space-y-1">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-[14.5px] font-medium text-[var(--text-primary)]">
                    {{ dev.name }}
                  </span>
                  <KBadge :tone="dev.revoked_at ? 'mute' : 'moss'">
                    {{ dev.revoked_at ? '已吊销' : '生效中' }}
                  </KBadge>
                  <KBadge tone="mute">
                    {{ dev.sync_scope === 'core_only' ? '仅核心圈' : '全量' }}
                  </KBadge>
                </div>
                <div class="num flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] text-[var(--text-tertiary)]">
                  <span class="font-mono">{{ dev.token_prefix }}…</span>
                  <span v-if="dev.last_sync_at">
                    最近同步 {{ new Date(dev.last_sync_at).toLocaleString('zh-CN') }}
                  </span>
                  <span v-else>尚未同步</span>
                  <span v-if="dev.last_stats">
                    累计扫描 {{ dev.last_stats.scanned ?? 0 }} · 过滤寒暄 {{ dev.last_stats.denoised ?? 0 }} · 入档 {{ dev.last_stats.pending_created ?? 0 }}
                  </span>
                </div>
              </div>
              <KButton
                v-if="!dev.revoked_at"
                variant="text"
                size="sm"
                class="!text-[var(--semantic-urgent)]"
                data-testid="sync-device-revoke"
                @click="revokeSyncDevice(dev)"
              >
                解绑 / 吊销
              </KButton>
            </div>
          </div>
          <p v-else class="text-[13px] text-[var(--text-tertiary)]">
            还没有配对的电脑设备。手机语音、截图与文字随手记随时可用。
          </p>
        </div>

        <!-- 4.2 iOS 快捷指令 3 步一键向导 -->
        <div class="space-y-3 py-5" data-testid="ios-shortcut-wizard">
          <SectionHeader title="iOS 快捷指令 3 步一键向导" />
          <p class="text-[13px] leading-relaxed text-[var(--text-tertiary)]">
            在 iPhone 微信里复制聊天记录或截图后，从系统共享菜单点「存入{{ BRAND_NAME_ZH }}」即可直达整理入档，无需切回页面。
          </p>

          <ol class="divide-y divide-[var(--border-subtle)] border-t border-b border-[var(--border-subtle)] text-[13.5px]">
            <li class="space-y-2 py-3.5">
              <div class="flex items-center justify-between gap-2">
                <span class="font-medium text-[var(--text-primary)]">
                  <span class="num mr-1.5 text-[var(--semantic-urgent)]">01</span>生成 iPhone 专属令牌（X-Sync-Token）
                </span>
                <KButton
                  variant="line"
                  size="sm"
                  :loading="creatingDevice"
                  :disabled="creatingDevice || demoMode"
                  data-testid="ios-shortcut-create-token"
                  @click="createIphoneSyncDevice"
                >
                  一键生成令牌
                </KButton>
              </div>
              <p class="text-[12.5px] leading-relaxed text-[var(--text-tertiary)]">
                令牌仅显示一次，请复制备用；后续随时可在上方设备列表远程吊销，无权读取你的历史档案。
              </p>
            </li>

            <li class="space-y-1.5 py-3.5">
              <div class="font-medium text-[var(--text-primary)]">
                <span class="num mr-1.5 text-[var(--semantic-urgent)]">02</span>开启共享菜单接收
              </div>
              <p class="text-[12.5px] leading-relaxed text-[var(--text-tertiary)]">
                打开 iPhone「快捷指令」App → 新建快捷指令 → 点底部信息按钮打开「在共享表单中显示」，接收类型勾选「文本」和「图像」。
              </p>
            </li>

            <li class="space-y-2.5 py-3.5">
              <div class="font-medium text-[var(--text-primary)]">
                <span class="num mr-1.5 text-[var(--semantic-urgent)]">03</span>添加「获取 URL 内容」动作并填入下方参数
              </div>

              <div class="space-y-1">
                <div class="text-[12px] text-[var(--text-tertiary)]">接收地址（POST）</div>
                <div class="flex items-center gap-2 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 py-2">
                  <code
                    class="min-w-0 flex-1 truncate font-mono text-[12.5px] text-[var(--text-primary)]"
                    data-testid="ios-shortcut-endpoint"
                  >
                    {{ iosQuickIngestEndpoint }}
                  </code>
                  <KButton
                    variant="text"
                    size="sm"
                    data-testid="ios-shortcut-copy-endpoint"
                    @click="copyText(iosQuickIngestEndpoint, '快捷指令接口地址')"
                  >
                    复制地址
                  </KButton>
                </div>
              </div>

              <div class="space-y-1">
                <div class="text-[12px] text-[var(--text-tertiary)]">请求头（Headers）</div>
                <div class="flex items-center gap-2 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 py-2">
                  <code class="min-w-0 flex-1 truncate font-mono text-[12.5px] text-[var(--text-primary)]">
                    X-Sync-Token: &lt;粘贴第 1 步生成的令牌&gt;
                  </code>
                  <KButton
                    variant="text"
                    size="sm"
                    @click="copyText('X-Sync-Token', '请求头名称')"
                  >
                    复制键名
                  </KButton>
                </div>
              </div>

              <div class="space-y-1">
                <div class="text-[12px] text-[var(--text-tertiary)]">
                  请求体（JSON 文本；传截图时可切换为表单字段 <code class="font-mono">image</code>）
                </div>
                <div class="flex items-center gap-2 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 py-2">
                  <code class="min-w-0 flex-1 truncate font-mono text-[12.5px] text-[var(--text-primary)]">
                    {{ IOS_SHORTCUT_JSON_TEMPLATE }}
                  </code>
                  <KButton
                    variant="text"
                    size="sm"
                    data-testid="ios-shortcut-copy-body"
                    @click="copyText(IOS_SHORTCUT_JSON_TEMPLATE, '请求体模板')"
                  >
                    复制模板
                  </KButton>
                </div>
              </div>
            </li>
          </ol>
        </div>

        <!-- 4.3 外部推送通道（企微 / PushPlus） -->
        <div class="space-y-3 py-5" data-testid="settings-push-channels">
          <SectionHeader title="外部推送通道" :count="settings?.channels.length ?? 0" />
          <p class="text-[13px] text-[var(--text-tertiary)]">
            绑定企业微信群机器人或 PushPlus 后，每日待联系提醒可同步推送到手机；未绑定时仍在「今日」页完整展示。
          </p>

          <div v-if="settings?.channels.length" class="divide-y divide-[var(--border-subtle)]">
            <div
              v-for="channel in settings.channels"
              :key="channel.id"
              class="flex min-h-[48px] items-center justify-between gap-3 py-2.5 text-[14.5px]"
            >
              <div class="flex items-center gap-2">
                <span class="text-[var(--text-primary)]">{{ channel.name }}</span>
                <KBadge tone="mute">
                  {{ channel.kind === 'wecom' ? '企微机器人' : 'PushPlus' }}
                </KBadge>
              </div>
              <div class="flex items-center gap-1">
                <KButton variant="text" size="sm" @click="testChannel(channel.id)">测试</KButton>
                <KButton
                  variant="text"
                  size="sm"
                  class="!text-[var(--semantic-urgent)]"
                  @click="removeChannel(channel.id)"
                >
                  删除
                </KButton>
              </div>
            </div>
          </div>

          <div class="space-y-3 pt-1">
            <KSegmented
              :model-value="channelKind"
              :options="CHANNEL_KIND_OPTIONS"
              full-width
              @update:model-value="(v) => { channelKind = v as 'wecom' | 'pushplus' }"
            />
            <KInput v-model="channelName" placeholder="通道名称，比如「工作提醒群」" />
            <KInput
              v-model="channelSecret"
              :placeholder="
                channelKind === 'wecom'
                  ? '粘贴企业微信群机器人 Webhook 地址'
                  : '粘贴 PushPlus 个人推送令牌'
              "
            />
            <KButton variant="line" @click="addChannel">添加通道</KButton>
            <p class="text-[12px] leading-relaxed text-[var(--text-tertiary)]">
              企微：群设置 → 群机器人 → 添加后复制地址。PushPlus：微信登录 pushplus.plus → 一对一推送 → 复制令牌。
            </p>
          </div>
        </div>

        <!-- 4.4 AI 额度与用量配额 -->
        <div v-if="quota" class="space-y-3 py-5" data-testid="settings-quota-panel">
          <SectionHeader title="AI 额度与用量配额">
            <template #action>
              <KBadge data-testid="settings-quota-tier">
                {{ PLAN_LABELS[quota.plan_tier] ?? quota.plan_tier }}
              </KBadge>
            </template>
          </SectionHeader>
          <div
            v-if="quota.warnings.length"
            class="rounded-[var(--radius-sm)] bg-[var(--semantic-urgent-soft)] px-3.5 py-2.5 text-[13px] text-[var(--semantic-urgent)]"
            data-testid="settings-quota-warnings"
          >
            <p v-for="w in quota.warnings" :key="w">{{ w }}</p>
          </div>
          <div class="divide-y divide-[var(--border-subtle)] border-t border-b border-[var(--border-subtle)] text-[13.5px]">
            <div class="flex min-h-[44px] items-center justify-between py-2.5">
              <span class="text-[var(--text-secondary)]">AI 整理抽取（今日 / 本月）</span>
              <span class="num font-mono text-[var(--text-primary)]">
                {{ quota.extract.daily.used }}/{{ quota.extract.daily.limit }} ·
                {{ quota.extract.monthly.used }}/{{ quota.extract.monthly.limit }}
              </span>
            </div>
            <div class="flex min-h-[44px] items-center justify-between py-2.5">
              <span class="text-[var(--text-secondary)]">助理对话（今日 / 本月）</span>
              <span class="num font-mono text-[var(--text-primary)]">
                {{ quota.chat.daily.used }}/{{ quota.chat.daily.limit }} ·
                {{ quota.chat.monthly.used }}/{{ quota.chat.monthly.limit }}
              </span>
            </div>
            <div class="flex min-h-[44px] items-center justify-between py-2.5">
              <span class="text-[var(--text-secondary)]">语音转写（今日 / 本月 / 时长）</span>
              <span class="num font-mono text-[var(--text-primary)]">
                {{ quota.asr.daily.used }}/{{ quota.asr.daily.limit }} ·
                {{ quota.asr.monthly.used }}/{{ quota.asr.monthly.limit }} ·
                {{ quota.asr.monthly_minutes.used }}/{{ quota.asr.monthly_minutes.limit }} 分
              </span>
            </div>
          </div>
        </div>

        <!-- 4.5 关于「向上管理 · Akra」与模型 / Prompt 诊断版本 -->
        <div class="space-y-3 py-5" data-testid="settings-about-panel">
          <SectionHeader :title="`关于「${BRAND_FULL_TITLE}」`" />
          <p class="text-[13px] leading-relaxed text-[var(--text-secondary)]">
            {{ BRAND_DESCRIPTION }}
          </p>
          <dl class="divide-y divide-[var(--border-subtle)] border-t border-[var(--border-subtle)] text-[13px]">
            <div class="flex justify-between py-2">
              <dt class="text-[var(--text-tertiary)]">主通道</dt>
              <dd class="font-mono text-[12px] text-[var(--text-primary)]">
                {{ settings?.models?.vision ?? '—' }}
              </dd>
            </div>
            <div class="flex justify-between py-2">
              <dt class="text-[var(--text-tertiary)]">备用通道</dt>
              <dd class="font-mono text-[12px] text-[var(--text-primary)]">
                {{ settings?.models?.fallback ?? '—' }}
              </dd>
            </div>
            <div
              v-for="row in promptRows"
              :key="row.label"
              class="flex justify-between py-2"
            >
              <dt class="text-[var(--text-tertiary)]">{{ row.label }}</dt>
              <dd class="num font-mono text-[12px] text-[var(--text-primary)]">
                {{ row.version }}
              </dd>
            </div>
          </dl>
        </div>
      </div>
    </section>

    <!-- 一次性同步令牌弹窗 -->
    <KSheet
      :open="Boolean(createdTokenModal)"
      title="配对令牌已生成（仅显示一次）"
      @update:open="(v) => { if (!v) createdTokenModal = null }"
    >
      <div v-if="createdTokenModal" class="space-y-4">
        <p class="text-[13px] leading-relaxed text-[var(--semantic-urgent)]">
          关闭后将无法再查看明文令牌；请现在复制到电脑同步小助手或 iPhone 快捷指令中。如不慎泄露，可随时点击「解绑 / 吊销」立即作废。
        </p>
        <div class="space-y-2">
          <div class="text-[12px] font-medium text-[var(--text-tertiary)]">服务器地址</div>
          <div class="flex items-center gap-2 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 py-2">
            <code class="min-w-0 flex-1 truncate font-mono text-[13px] text-[var(--text-primary)]">
              {{ serverOrigin }}
            </code>
            <KButton variant="text" size="sm" @click="copyText(serverOrigin, '服务器地址')">
              复制
            </KButton>
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-[12px] font-medium text-[var(--text-tertiary)]">
            配对令牌（X-Sync-Token）
          </div>
          <div class="flex items-center gap-2 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 py-2">
            <code
              class="min-w-0 flex-1 break-all font-mono text-[12.5px] text-[var(--text-primary)]"
              data-testid="sync-token-once"
            >
              {{ createdTokenModal.token }}
            </code>
            <KButton variant="text" size="sm" @click="copyText(createdTokenModal.token, '配对令牌')">
              复制
            </KButton>
          </div>
        </div>
        <div class="flex justify-end pt-2">
          <KButton variant="primary" @click="createdTokenModal = null">我已保存</KButton>
        </div>
      </div>
    </KSheet>

    <TodoTemplatesSheet
      v-if="templatesSheetMounted"
      v-model:open="templatesSheetOpen"
    />
  </div>
</template>
