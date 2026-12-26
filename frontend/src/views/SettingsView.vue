<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '@/api/client'
import type {
  QuotaStatusOut,
  SettingsOut,
  SupportAccessStatusOut,
  SyncDeviceCreatedOut,
  SyncDeviceOut,
} from '@/api/types'
import { v110Api } from '@/api/v110'
import { v111Api } from '@/api/v111'
import PageHeader from '@/components/PageHeader.vue'
import TrashSampleSection from '@/components/TrashSampleSection.vue'
import { demoEnabled, disableDemo } from '@/demo/flag'
import { SCENARIO_PACKS, type ScenarioPack } from '@/lib/scenarioPacks'
import { useAuthStore } from '@/stores/auth'
import { useScheduleStore } from '@/stores/schedule'
import { useThemeStore, type ThemeMode } from '@/stores/theme'
import {
  KBadge,
  KButton,
  KInput,
  KSegmented,
  KSheet,
  KSwitch,
  KTabs,
  SectionHeader,
  useConfirm,
  useToast,
  type TabItem,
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
const channelKind = ref<'wecom' | 'pushplus'>('wecom')
const channelName = ref('')
const channelSecret = ref('')
const error = ref('')
const message = ref('')

type Group = 'look' | 'remind' | 'data' | 'sync' | 'account'
const VALID_GROUPS = new Set<Group>(['look', 'remind', 'data', 'sync', 'account'])
const initialTab =
  typeof route.query.tab === 'string' && VALID_GROUPS.has(route.query.tab as Group)
    ? (route.query.tab as Group)
    : 'look'
const group = ref<Group>(initialTab)

const GROUP_TABS: TabItem[] = [
  { key: 'look', label: '外观与排版', testId: 'settings-tab-look' },
  { key: 'remind', label: '提醒与推送', testId: 'settings-tab-remind' },
  { key: 'data', label: '隐私与协助', testId: 'settings-tab-data' },
  { key: 'sync', label: '集成与同步', testId: 'settings-tab-sync' },
  { key: 'account', label: '账号与安全', testId: 'settings-tab-account' },
]

const SYNC_SCOPE_OPTIONS = [
  { label: '仅核心圈（推荐）', value: 'core_only' },
  { label: '全量联系人', value: 'all' },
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

const FONT_KEY = 'keeper-font-size'
const fontSize = ref<'base' | 'large'>(
  window.localStorage.getItem(FONT_KEY) === 'large' ? 'large' : 'base',
)
function applyFontSize(value: 'base' | 'large') {
  fontSize.value = value
  window.localStorage.setItem(FONT_KEY, value)
  document.documentElement.style.fontSize = value === 'large' ? '17px' : ''
}

const clearingChat = ref(false)
async function clearChat() {
  if (clearingChat.value) return
  const ok = await confirm({
    title: '清空对话记录？',
    content: '清空后对话页历史就没了，档案不受影响。',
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

async function loadQuota() {
  if (demoMode) return
  try {
    quota.value = await api.get<QuotaStatusOut>('/settings/quota')
  } catch {
    // 非核心展示，不阻断设置页
  }
}

const PLAN_LABELS: Record<string, string> = {
  trial: '体验版',
  standard: '标准版',
  pro: '专业版',
  unlimited: '管理员（无上限）',
}

// ── 行业日常场景包（一键套用；完整常驻待办管理已整合进今日/日历新建流） ──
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

// ── 电脑同步助手设备配对（Batch M5） ──────────────────────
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

// ── 一键导出个人数据（v1.1.1：JSON / Markdown + 脱敏开关） ──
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
    if (!name) error.value = '请先填设备备注名，如「店里 Windows 电脑」'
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

async function signOut() {
  await auth.logout()
  void router.push({ name: 'login' })
}

function exitDemo() {
  disableDemo()
  window.location.href = '/login'
}

// ── 改密码 ──────────────────────────────────────────────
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

// ── 24h 只读协助排障授权（v1.1.0 模块 6） ──────────────────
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
  <div class="mx-auto max-w-[1040px]">
    <PageHeader title="设置" subtitle="账号、提醒、数据、外观与版本信息" />

    <div
      v-if="demoMode"
      class="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-[12px] bg-seal-soft px-4 py-3.5"
    >
      <div>
        <div class="text-[14.5px] font-semibold text-ink">当前是离线演示</div>
        <p class="mt-0.5 text-[12.5px] text-ink-2">
          所有数据来自预录 fixture，不会写库，也不调模型。关掉标签页也会自动退出。
        </p>
      </div>
      <KButton variant="line" size="sm" @click="exitDemo">退出演示</KButton>
    </div>

    <div class="space-y-6 @[900px]/app:grid @[900px]/app:grid-cols-[200px_minmax(0,1fr)] @[900px]/app:items-start @[900px]/app:gap-12 @[900px]/app:space-y-0">
      <!-- 分组导航（单一实例，手机横滑 / 桌面竖排，避免重复 data-testid） -->
      <div>
        <KTabs
          :model-value="group"
          :items="GROUP_TABS"
          responsive-vertical
          @update:model-value="(v) => { group = v as Group; error = ''; message = '' }"
        />
      </div>

      <!-- 右侧内容区 -->
      <div class="min-w-0 max-w-[600px]">
        <div
          v-if="error"
          role="alert"
          class="mb-4 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
        >
          {{ error }}
        </div>

        <div
          v-if="message"
          role="status"
          class="mb-4 rounded-[10px] bg-bg-2 px-3.5 py-2.5 text-[13.5px] text-ink-2"
        >
          {{ message }}
        </div>

        <!-- 账号与安全 -->
        <section v-if="group === 'account'" class="space-y-8">
          <div v-if="quota" data-testid="settings-quota-panel">
            <SectionHeader title="AI 额度与用量">
              <template #action>
                <KBadge data-testid="settings-quota-tier">
                  {{ PLAN_LABELS[quota.plan_tier] ?? quota.plan_tier }}
                </KBadge>
              </template>
            </SectionHeader>
            <div
              v-if="quota.warnings.length"
              class="mt-3 rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13px] text-seal"
              data-testid="settings-quota-warnings"
            >
              <p v-for="w in quota.warnings" :key="w">{{ w }}</p>
            </div>
            <div class="mt-3 divide-y divide-line border-t border-b border-line text-[13.5px]">
              <div class="flex items-center justify-between py-2.5">
                <span class="text-ink-2">AI 抽取（今日 / 本月）</span>
                <span class="font-mono text-ink">
                  {{ quota.extract.daily.used }}/{{ quota.extract.daily.limit }} ·
                  {{ quota.extract.monthly.used }}/{{ quota.extract.monthly.limit }}
                </span>
              </div>
              <div class="flex items-center justify-between py-2.5">
                <span class="text-ink-2">助理对话（今日 / 本月）</span>
                <span class="font-mono text-ink">
                  {{ quota.chat.daily.used }}/{{ quota.chat.daily.limit }} ·
                  {{ quota.chat.monthly.used }}/{{ quota.chat.monthly.limit }}
                </span>
              </div>
              <div class="flex items-center justify-between py-2.5">
                <span class="text-ink-2">语音转写（今日 / 本月 / 时长）</span>
                <span class="font-mono text-ink">
                  {{ quota.asr.daily.used }}/{{ quota.asr.daily.limit }} ·
                  {{ quota.asr.monthly.used }}/{{ quota.asr.monthly.limit }} ·
                  {{ quota.asr.monthly_minutes.used }}/{{ quota.asr.monthly_minutes.limit }} 分
                </span>
              </div>
            </div>
          </div>

          <div>
            <SectionHeader title="改密码" />
            <form class="mt-4 space-y-3.5" @submit.prevent="changePassword">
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

          <details class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] px-5 py-3.5 shadow-[var(--shadow-card)]">
            <summary class="cursor-pointer select-none text-[13.5px] font-medium text-[var(--text-secondary)]">
              关于 Keeper 与运行版本信息
            </summary>
            <p class="mt-2.5 text-[13px] leading-relaxed text-[var(--text-secondary)]">
              面向私域关系维护的 AI 私人助理：随手投喂聊天截图或一句话，自动整理档案、避开禁忌、主动提醒。
            </p>
            <dl class="mt-3 divide-y divide-[var(--border-subtle)] text-[13px]">
              <div class="flex justify-between py-2">
                <dt class="text-[var(--text-tertiary)]">主通道</dt>
                <dd class="font-mono text-[12px] text-[var(--text-primary)]">{{ settings?.models?.vision ?? '—' }}</dd>
              </div>
              <div class="flex justify-between py-2">
                <dt class="text-[var(--text-tertiary)]">备用通道</dt>
                <dd class="font-mono text-[12px] text-[var(--text-primary)]">{{ settings?.models?.fallback ?? '—' }}</dd>
              </div>
              <div
                v-for="row in promptRows"
                :key="row.label"
                class="flex justify-between py-2"
              >
                <dt class="text-[var(--text-tertiary)]">{{ row.label }}</dt>
                <dd class="num font-mono text-[12px] text-[var(--text-primary)]">{{ row.version }}</dd>
              </div>
            </dl>
          </details>

          <div class="border-t border-[var(--border-hairline)] pt-5">
            <KButton variant="line" class="!text-[var(--semantic-urgent)]" @click="signOut">
              退出登录
            </KButton>
          </div>
        </section>

        <!-- 提醒与推送 -->
        <section v-else-if="group === 'remind'" class="space-y-9">
          <div data-testid="settings-scenario-packs">
            <SectionHeader title="行业日常场景包">
              <template #action>
                <div class="flex items-center gap-1">
                  <KButton
                    variant="text"
                    size="sm"
                    data-testid="settings-open-templates-sheet"
                    @click="() => { templatesSheetMounted = true; templatesSheetOpen = true }"
                  >
                    管理常驻待办
                  </KButton>
                </div>
              </template>
            </SectionHeader>
            <p class="mt-2 text-[13px] leading-relaxed text-ink-3">
              单条常驻待办可直接在「今日」或「日历」新建时勾选开启；这里提供按行业一键套用的常用组合。
            </p>
            <div class="mt-3 divide-y divide-line border-t border-b border-line">
              <div
                v-for="pack in SCENARIO_PACKS"
                :key="pack.key"
                class="flex items-center justify-between gap-3 py-3"
              >
                <div class="min-w-0">
                  <div class="text-[14px] font-medium text-ink">{{ pack.name }}</div>
                  <div class="mt-0.5 text-[12px] text-ink-3">
                    {{ pack.hint }} · {{ pack.items.length }} 条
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

          <div>
            <SectionHeader title="手机提醒推送" :count="settings?.channels.length ?? 0" />
            <p class="mt-2.5 text-[13px] text-ink-3">
              配置手机通道后，每日待联系提醒会自动发到手机；未配置时提醒仍会在「今日」页完整展示。
            </p>

            <div v-if="settings?.channels.length" class="mt-3 divide-y divide-line">
              <div
                v-for="channel in settings.channels"
                :key="channel.id"
                class="flex items-center justify-between gap-3 py-3 text-[14.5px]"
              >
                <div class="flex items-center gap-2">
                  <span class="text-ink">{{ channel.name }}</span>
                  <KBadge tone="mute">{{ channel.kind === 'wecom' ? '企微机器人' : 'PushPlus' }}</KBadge>
                </div>
                <div class="flex items-center gap-1">
                  <KButton variant="text" size="sm" @click="testChannel(channel.id)">测试</KButton>
                  <KButton
                    variant="text"
                    size="sm"
                    class="!text-seal"
                    @click="removeChannel(channel.id)"
                  >
                    删除
                  </KButton>
                </div>
              </div>
            </div>
            <p v-else class="mt-3 rounded-[10px] bg-bg-2 px-3.5 py-2.5 text-[13px] text-ink-2">
              当前仅在软件内「今日」页展示提醒。如需推送到手机，可展开下方高级通道绑定。
            </p>

            <details class="mt-4 rounded-[12px] border border-line bg-surface px-4 py-3">
              <summary class="cursor-pointer select-none text-[13.5px] font-medium text-ink">
                配置高级手机推送通道（企微机器人 / PushPlus）
              </summary>
              <div class="mt-3.5 space-y-3">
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
                      ? '粘贴企业微信群机器人地址'
                      : '粘贴 PushPlus 个人推送令牌'
                  "
                />
                <KButton variant="line" @click="addChannel">添加通道</KButton>
                <p class="text-[12px] leading-relaxed text-ink-3">
                  企微：群设置 → 群机器人 → 添加后复制地址。PushPlus：微信登录 pushplus.plus → 一对一推送 → 复制令牌。
                </p>
              </div>
            </details>
          </div>
        </section>

        <!-- 集成与同步（Batch M5：电脑同步助手） -->
        <section v-else-if="group === 'sync'" class="space-y-8" data-testid="settings-sync-section">
          <div>
            <SectionHeader title="电脑同步助手" :count="syncDevices.filter((d) => !d.revoked_at).length" />
            <p class="mt-2.5 text-[13px] leading-relaxed text-ink-3">
              供独立桌面只读小助手（Win / Mac）配对使用。小助手只读单聊纯文本并推送降噪，绝不代发消息；配对令牌仅限白名单拉取与单聊推送，无权读取档案事实或往来账。
            </p>

            <!-- v1.1.8：桌面端安装包一键下载入口（GitHub Releases） -->
            <div
              class="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-md)] border border-line bg-surface px-4 py-3"
              data-testid="desktop-sync-download-card"
            >
              <div class="min-w-0">
                <div class="text-[14px] font-medium text-ink">
                  下载电脑同步小助手（Win / Mac）
                </div>
                <p class="mt-0.5 text-[12px] leading-relaxed text-ink-3">
                  提供 macOS（.app.zip）与 Windows（.exe）预编译版本，由官方 CI 自动构建发布。
                </p>
              </div>
              <a
                href="https://github.com/Xamic-t/Keeper/releases/latest"
                target="_blank"
                rel="noopener noreferrer"
                class="k-tactile inline-flex h-[34px] shrink-0 items-center gap-1.5 rounded-[var(--radius-sm)] border border-line bg-bg-2 px-3 text-[13px] font-medium text-ink hover:text-[var(--accent)]"
                data-testid="desktop-sync-download-link"
              >
                前往下载最新版本
              </a>
            </div>

            <div class="mt-4 space-y-3 border-b border-line pb-5">
              <KInput
                v-model="newDeviceName"
                placeholder="设备备注名，例如「店里 Windows 电脑」「我的 Mac」"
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
                class="flex items-center justify-between gap-4 py-1"
              >
                <div>
                  <div class="text-[14px] font-medium text-ink">自动发现高价值新客户</div>
                  <p class="text-[12px] text-ink-3">
                    仅对未建档且非水话的高价值意向对话生成泛客池待确认新人。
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

            <div v-if="syncDevices.length" class="mt-2 divide-y divide-line">
              <div
                v-for="dev in syncDevices"
                :key="dev.id"
                class="flex flex-wrap items-center justify-between gap-3 py-3.5"
                data-testid="sync-device-row"
              >
                <div class="min-w-0 space-y-1">
                  <div class="flex flex-wrap items-center gap-2">
                    <span class="text-[15px] font-medium text-ink">{{ dev.name }}</span>
                    <KBadge :tone="dev.revoked_at ? 'mute' : 'moss'">
                      {{ dev.revoked_at ? '已吊销' : '生效中' }}
                    </KBadge>
                    <KBadge tone="mute">
                      {{ dev.sync_scope === 'core_only' ? '仅核心圈' : '全量' }}
                    </KBadge>
                  </div>
                  <div class="num flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] text-ink-3">
                    <span class="font-mono">{{ dev.token_prefix }}…</span>
                    <span v-if="dev.last_sync_at">
                      最近同步 {{ new Date(dev.last_sync_at).toLocaleString('zh-CN') }}
                    </span>
                    <span v-else>尚未同步</span>
                    <span v-if="dev.last_stats">
                      累计扫描 {{ dev.last_stats.scanned ?? 0 }} · 过滤水话 {{ dev.last_stats.denoised ?? 0 }} · 待确认 {{ dev.last_stats.pending_created ?? 0 }}
                    </span>
                  </div>
                </div>
                <KButton
                  v-if="!dev.revoked_at"
                  variant="text"
                  size="sm"
                  class="!text-seal"
                  data-testid="sync-device-revoke"
                  @click="revokeSyncDevice(dev)"
                >
                  解绑 / 吊销
                </KButton>
              </div>
            </div>
            <p v-else class="mt-4 text-[13px] text-ink-3">
              还没有配对的电脑设备。手机截图与语音投喂随时可用。
            </p>
          </div>

          <!-- v1.1.1：iOS 快捷指令 3 步一键向导 -->
          <div class="border-t border-line pt-7" data-testid="ios-shortcut-wizard">
            <SectionHeader title="iOS 快捷指令 3 步一键向导" />
            <p class="mt-2.5 text-[13px] leading-relaxed text-ink-3">
              在 iPhone 微信里复制聊天记录或截图后，从系统共享菜单点「存入 Keeper」即可直达抽取，无需切回网页。
            </p>

            <ol class="mt-4 divide-y divide-line border-t border-b border-line text-[13.5px]">
              <li class="space-y-2 py-3.5">
                <div class="flex items-center justify-between gap-2">
                  <span class="font-medium text-ink">
                    <span class="num mr-1.5 text-seal">01</span>生成 iPhone 专属令牌（X-Sync-Token）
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
                <p class="text-[12.5px] leading-relaxed text-ink-3">
                  令牌仅显示一次，请复制备用；后续随时可在上方设备列表远程吊销，无权读取你的历史档案。
                </p>
              </li>

              <li class="space-y-1.5 py-3.5">
                <div class="font-medium text-ink">
                  <span class="num mr-1.5 text-seal">02</span>开启共享菜单接收
                </div>
                <p class="text-[12.5px] leading-relaxed text-ink-3">
                  打开 iPhone「快捷指令」App → 新建快捷指令 → 点底部信息按钮打开「在共享表单中显示」，接收类型勾选「文本」和「图像」。
                </p>
              </li>

              <li class="space-y-2.5 py-3.5">
                <div class="font-medium text-ink">
                  <span class="num mr-1.5 text-seal">03</span>添加「获取 URL 内容」动作并填入下方参数
                </div>

                <div class="space-y-1">
                  <div class="text-[12px] text-ink-3">接收地址（POST）</div>
                  <div class="flex items-center gap-2 rounded-[8px] border border-line bg-bg-2 px-3 py-2">
                    <code
                      class="min-w-0 flex-1 truncate font-mono text-[12.5px] text-ink"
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
                  <div class="text-[12px] text-ink-3">请求头（Headers）</div>
                  <div class="flex items-center gap-2 rounded-[8px] border border-line bg-bg-2 px-3 py-2">
                    <code class="min-w-0 flex-1 truncate font-mono text-[12.5px] text-ink">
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
                  <div class="text-[12px] text-ink-3">
                    请求体（JSON 文本；传截图时可切换为表单字段 <code class="font-mono">image</code>）
                  </div>
                  <div class="flex items-center gap-2 rounded-[8px] border border-line bg-bg-2 px-3 py-2">
                    <code class="min-w-0 flex-1 truncate font-mono text-[12.5px] text-ink">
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
        </section>

        <!-- 隐私与协助 -->
        <section v-else-if="group === 'data'" class="space-y-6">
          <!-- v1.1.0: 24 小时管理员只读协助排障开关 -->
          <div
            class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
            data-testid="settings-support-access-card"
          >
            <div class="flex items-start justify-between gap-4">
              <div class="min-w-0">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="type-headline text-[var(--text-primary)]">
                    24 小时管理员只读协助排查
                  </span>
                  <KBadge v-if="supportAccessEnabled" tone="ochre">授权中</KBadge>
                  <KBadge v-else tone="mute">已关闭</KBadge>
                </div>
                <p class="mt-1.5 text-[13px] leading-relaxed text-[var(--text-secondary)]">
                  默认关闭。开启后 24 小时内管理员仅可只读查看运行轨迹与报错日志，不可修改档案或替你发消息，且每次查阅都会留痕。
                </p>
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
              class="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-[var(--radius-sm)] bg-[var(--semantic-warning-soft)] px-3.5 py-2.5 text-[13px] text-[var(--semantic-warning)]"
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

            <div
              v-if="supportAccess?.recent_grants?.length"
              class="mt-4 border-t border-[var(--border-subtle)] pt-3"
            >
              <div class="mb-2 text-[12px] font-medium text-[var(--text-tertiary)]">
                最近授权与查阅留痕
              </div>
              <ul class="space-y-1.5 text-[12.5px] text-[var(--text-secondary)]">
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
            </div>
          </div>

          <div class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] px-5 py-4 shadow-[var(--shadow-card)]">
            <div class="flex items-center justify-between gap-4">
              <div>
                <div class="text-[15px] font-medium text-[var(--text-primary)]">保留聊天原图</div>
                <p class="mt-0.5 text-[12.5px] text-[var(--text-tertiary)]">
                  关掉后，识别完就把图片从磁盘删掉，只留文字。
                </p>
              </div>
              <KSwitch v-model="keepOriginal" aria-label="保留聊天原图" />
            </div>
          </div>

          <div
            class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] px-5 py-4 shadow-[var(--shadow-card)]"
            data-testid="settings-export-panel"
          >
            <div class="type-headline text-[var(--text-primary)]">一键导出个人数据</div>
            <p class="mt-1 text-[13px] leading-relaxed text-[var(--text-tertiary)]">
              你的数据归你所有。支持导出完整结构化 JSON 备份或易读 Markdown 档案，可随时离线留档或迁移。
            </p>

            <div class="mt-4 space-y-4">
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

              <div class="flex items-center justify-between gap-4 border-t border-[var(--border-subtle)] pt-3.5">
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
          </div>
          <div
            class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
            data-testid="settings-trash-sample-card"
          >
            <TrashSampleSection :demo-mode="demoMode" />
          </div>
        </section>

        <!-- 外观与排版 -->
        <section v-else-if="group === 'look'" class="space-y-5">
          <div class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
            <SectionHeader title="外观主题" />
            <p class="mt-1.5 text-[13px] text-[var(--text-secondary)]">
              浅色采用中性浅灰画布，深色采用 OLED 纯黑底色，夜间暗光护眼更舒适。
            </p>
            <div class="mt-4">
              <KSegmented
                :model-value="theme.mode"
                :options="THEME_OPTIONS"
                data-testid="settings-theme-segment"
                @update:model-value="(v) => theme.setMode(v as ThemeMode)"
              />
            </div>
          </div>

          <div class="rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
            <SectionHeader title="字号" />
            <p class="mt-1.5 text-[13px] text-[var(--text-secondary)]">
              光线暗或者手机字号偏小时，用大号更省眼。
            </p>
            <div class="mt-4">
              <KSegmented
                :model-value="fontSize"
                :options="FONT_OPTIONS"
                @update:model-value="(v) => applyFontSize(v as 'base' | 'large')"
              />
            </div>
          </div>
        </section>
      </div>
    </div>

    <!-- 一次性同步令牌弹窗 -->
    <KSheet
      :open="Boolean(createdTokenModal)"
      title="配对令牌已生成（仅显示一次）"
      @update:open="(v) => { if (!v) createdTokenModal = null }"
    >
      <div v-if="createdTokenModal" class="space-y-4">
        <p class="text-[13px] leading-relaxed text-seal">
          关闭后将无法再查看明文令牌；请现在复制到电脑同步小助手中。如不慎泄露，可随时点击「解绑 / 吊销」立即作废。
        </p>
        <div class="space-y-2">
          <div class="text-[12px] font-medium text-ink-3">服务器地址</div>
          <div class="flex items-center gap-2 rounded-[8px] border border-line bg-bg-2 px-3 py-2">
            <code class="min-w-0 flex-1 truncate font-mono text-[13px] text-ink">{{ serverOrigin }}</code>
            <KButton variant="text" size="sm" @click="copyText(serverOrigin, '服务器地址')">复制</KButton>
          </div>
        </div>
        <div class="space-y-2">
          <div class="text-[12px] font-medium text-ink-3">配对令牌（X-Sync-Token）</div>
          <div class="flex items-center gap-2 rounded-[8px] border border-line bg-bg-2 px-3 py-2">
            <code class="min-w-0 flex-1 break-all font-mono text-[12.5px] text-ink" data-testid="sync-token-once">
              {{ createdTokenModal.token }}
            </code>
            <KButton variant="text" size="sm" @click="copyText(createdTokenModal.token, '配对令牌')">复制</KButton>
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
