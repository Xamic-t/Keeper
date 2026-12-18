<script setup lang="ts">
/**
 * 管理后台（仅 owner）。独立裸布局，最大宽 1280px。
 * 后台只显示数量，不显示任何人的内容。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { api } from '@/api/client'
import type {
  AdminAuditLog,
  AdminCommercialMetrics,
  AdminCommercialUser,
  AdminOverview,
  AdminSystemHealth,
  AdminUserOut,
  AdminUserStats,
  InviteCodeOut,
} from '@/api/types'
import {
  formatNumber,
  formatRelative,
  isEmptyAccount,
  roleLabel,
  statusLabel,
} from '@/lib/adminFormat'
import { useAuthStore } from '@/stores/auth'
import {
  KBadge,
  KButton,
  KIcon,
  KInput,
  KSelect,
  KSheet,
  KSpinner,
  KTabs,
  SectionHeader,
  useConfirm,
  useToast,
  type TabItem,
} from '@/ui'

const router = useRouter()
const auth = useAuthStore()
const toast = useToast()
const confirm = useConfirm()

type Tab = 'overview' | 'commercial' | 'invites' | 'accounts' | 'behavior' | 'system' | 'audit'
const tab = ref<Tab>('overview')

const TAB_ITEMS: TabItem[] = [
  { key: 'overview', label: '概览' },
  { key: 'commercial', label: '运营与成本', testId: 'admin-tab-commercial' },
  { key: 'invites', label: '邀请码', testId: 'admin-tab-invites' },
  { key: 'accounts', label: '账号' },
  { key: 'behavior', label: '行为' },
  { key: 'system', label: '系统' },
  { key: 'audit', label: '审计' },
]

const ROLE_OPTIONS = [
  { label: '成员', value: 'member' },
  { label: '管理员', value: 'owner' },
]

const TIER_OPTIONS = [
  { label: '体验版 (trial)', value: 'trial' },
  { label: '标准版 (standard)', value: 'standard' },
  { label: '专业版 (pro)', value: 'pro' },
  { label: '无上限 (unlimited)', value: 'unlimited' },
]

const INVITE_TIER_OPTIONS = [
  { label: '体验版 (trial)', value: 'trial' },
  { label: '标准版 (standard)', value: 'standard' },
  { label: '专业版 (pro)', value: 'pro' },
]

const AUDIT_ACTIONS: Record<string, string> = {
  create_user: '建号',
  disable_user: '停用',
  enable_user: '启用',
  reset_password: '重置密码',
  update_role: '改角色',
  update_user: '改资料',
  retry_failed_jobs: '重试失败任务',
  create_invite: '生成邀请码',
  revoke_invite: '作废邀请码',
  update_quota: '调整配额',
}

const overview = ref<AdminOverview | null>(null)
const systemHealth = ref<AdminSystemHealth | null>(null)
const commercial = ref<AdminCommercialMetrics | null>(null)
const commercialLoading = ref(false)
const invites = ref<InviteCodeOut[]>([])
const invitesLoading = ref(false)
const creatingInvites = ref(false)
const inviteForm = ref({ count: '1', plan_tier: 'standard', expires_in_days: '30', note: '' })
const quotaTarget = ref<AdminCommercialUser | null>(null)
const quotaForm = ref({
  plan_tier: 'standard',
  daily_extract_limit: '100',
  monthly_extract_limit: '1500',
  daily_chat_limit: '150',
  monthly_chat_limit: '3000',
  monthly_asr_minutes_limit: '120',
})
const savingQuota = ref(false)
const retryingJobs = ref(false)
const users = ref<AdminUserOut[]>([])
const loading = ref(true)
const error = ref('')
const health = ref<string>('')

const audits = ref<AdminAuditLog[]>([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditLoading = ref(false)

const createOpen = ref(false)
const form = ref({ username: '', displayName: '', password: '', role: 'member' })
const creating = ref(false)

const busyId = ref<number | null>(null)
const resetTarget = ref<AdminUserOut | null>(null)
const newPassword = ref('')

const behaviorRows = computed<AdminUserStats[]>(() => {
  const rows = overview.value?.users ?? []
  return [...rows].sort((a, b) => {
    if (!a.last_active_at && !b.last_active_at) return 0
    if (!a.last_active_at) return 1
    if (!b.last_active_at) return -1
    return a.last_active_at < b.last_active_at ? 1 : -1
  })
})

const emptyAccounts = computed(() =>
  behaviorRows.value.filter((row) =>
    isEmptyAccount({
      persons: row.persons,
      facts: row.facts,
      todos_open: row.todos_open,
      ledger: row.ledger,
      raw_inputs: row.raw_inputs,
      chat_messages: row.chat_messages,
    }),
  ),
)

async function guard<T>(action: () => Promise<T>, fallback: string): Promise<T | null> {
  error.value = ''
  try {
    return await action()
  } catch (err) {
    error.value = err instanceof Error ? err.message : fallback
    return null
  }
}

async function loadAll() {
  loading.value = true
  const data = await guard(() => api.get<AdminOverview>('/admin/overview'), '后台数据没取到')
  if (data) overview.value = data
  const list = await guard(() => api.get<AdminUserOut[]>('/admin/users'), '账号列表没取到')
  if (list) users.value = list
  const info = await guard(() => api.get<{ status: string }>('/health'), '健康检查没返回')
  health.value = info?.status ?? 'unknown'
  const sysHealth = await guard(
    () => api.get<AdminSystemHealth>('/admin/system-health'),
    '系统队列状态没取到',
  )
  if (sysHealth) systemHealth.value = sysHealth
  loading.value = false
}

async function retryFailedJobs() {
  retryingJobs.value = true
  try {
    const res = await api.post<{ requeued: number }>('/admin/jobs/retry-failed')
    toast.success(res.requeued > 0 ? `已重新入队 ${res.requeued} 条失败任务` : '当前没有失败任务')
    const sysHealth = await api.get<AdminSystemHealth>('/admin/system-health')
    systemHealth.value = sysHealth
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '重试失败任务出错')
  } finally {
    retryingJobs.value = false
  }
}

async function loadAudits() {
  auditLoading.value = true
  const raw = await guard(
    () =>
      api.raw<{ data: AdminAuditLog[]; meta?: { total?: number } }>('/admin/audit-logs', {
        page: auditPage.value,
        size: 20,
      }),
    '审计记录没取到',
  )
  if (raw) {
    audits.value = raw.data ?? []
    auditTotal.value = raw.meta?.total ?? 0
  }
  auditLoading.value = false
}

async function loadCommercial() {
  commercialLoading.value = true
  const data = await guard(
    () => api.get<AdminCommercialMetrics>('/admin/commercial-metrics'),
    '商业运营指标没取到',
  )
  if (data) commercial.value = data
  commercialLoading.value = false
}

async function loadInvites() {
  invitesLoading.value = true
  const data = await guard(() => api.get<InviteCodeOut[]>('/admin/invites'), '邀请码列表没取到')
  if (data) invites.value = data
  invitesLoading.value = false
}

async function generateInvites() {
  if (creatingInvites.value) return
  const count = Math.min(20, Math.max(1, Number.parseInt(inviteForm.value.count, 10) || 1))
  const days = Number.parseInt(inviteForm.value.expires_in_days, 10) || 30
  creatingInvites.value = true
  try {
    const created = await api.post<InviteCodeOut[]>('/admin/invites', {
      count,
      plan_tier: inviteForm.value.plan_tier,
      expires_in_days: days,
      note: inviteForm.value.note.trim() || null,
    })
    toast.success(`已生成 ${created.length} 个一次性邀请码`)
    inviteForm.value.note = ''
    await loadInvites()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '生成邀请码失败')
  } finally {
    creatingInvites.value = false
  }
}

async function revokeInvite(item: InviteCodeOut) {
  const ok = await confirm({
    title: `作废邀请码 ${item.code}`,
    content: '作废后该码将无法再用于新账号注册。',
    confirmText: '作废',
    danger: true,
  })
  if (!ok) return
  try {
    await api.post(`/admin/invites/${item.id}/revoke`)
    toast.success(`已作废 ${item.code}`)
    await loadInvites()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '作废失败')
  }
}

async function copyCode(code: string) {
  try {
    await navigator.clipboard.writeText(code)
    toast.success(`已复制 ${code}`)
  } catch {
    toast.info(code)
  }
}

function openQuotaEditor(u: AdminCommercialUser) {
  quotaTarget.value = u
  quotaForm.value = {
    plan_tier: u.plan_tier,
    daily_extract_limit: String(u.daily_extract_limit),
    monthly_extract_limit: String(u.monthly_extract_limit),
    daily_chat_limit: String(u.daily_chat_limit),
    monthly_chat_limit: String(u.monthly_chat_limit),
    monthly_asr_minutes_limit: String(u.monthly_asr_minutes_limit),
  }
}

async function saveQuota() {
  const target = quotaTarget.value
  if (!target || savingQuota.value) return
  savingQuota.value = true
  try {
    await api.patch(`/admin/users/${target.id}/quota`, {
      plan_tier: quotaForm.value.plan_tier,
      daily_extract_limit: Number.parseInt(quotaForm.value.daily_extract_limit, 10) || 0,
      monthly_extract_limit: Number.parseInt(quotaForm.value.monthly_extract_limit, 10) || 0,
      daily_chat_limit: Number.parseInt(quotaForm.value.daily_chat_limit, 10) || 0,
      monthly_chat_limit: Number.parseInt(quotaForm.value.monthly_chat_limit, 10) || 0,
      monthly_asr_minutes_limit: Number.parseInt(quotaForm.value.monthly_asr_minutes_limit, 10) || 0,
    })
    toast.success(`已更新 ${target.username} 的配额`)
    quotaTarget.value = null
    await loadCommercial()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '更新配额失败')
  } finally {
    savingQuota.value = false
  }
}

const INVITE_STATUS_LABELS: Record<string, string> = {
  active: '可用',
  used: '已核销',
  expired: '已过期',
  revoked: '已作废',
}

function onTabChange(next: string) {
  tab.value = next as Tab
  if (tab.value === 'audit' && !audits.value.length) void loadAudits()
  if (tab.value === 'commercial' && !commercial.value) void loadCommercial()
  if (tab.value === 'invites' && !invites.value.length) void loadInvites()
}

async function createUser() {
  if (creating.value) return
  if (!form.value.username.trim() || form.value.password.length < 8) {
    toast.error('登录名必填，初始密码至少 8 位')
    return
  }
  creating.value = true
  try {
    await api.post('/admin/users', {
      username: form.value.username.trim(),
      display_name: form.value.displayName.trim() || null,
      password: form.value.password,
      role: form.value.role,
    })
    form.value = { username: '', displayName: '', password: '', role: 'member' }
    createOpen.value = false
    toast.success('账号已创建')
    await loadAll()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '建号失败')
  } finally {
    creating.value = false
  }
}

async function toggleActive(user: AdminUserOut) {
  const actionLabel = user.is_active ? '停用' : '启用'
  const ok = await confirm({
    title: `${actionLabel}账号 ${user.username}`,
    content: user.is_active
      ? '停用后该账号无法登录，已有数据会保留。'
      : '启用后该账号恢复正常登录。',
    confirmText: '确认',
    danger: user.is_active,
  })
  if (!ok) return

  busyId.value = user.id
  try {
    await api.patch(`/admin/users/${user.id}`, { is_active: !user.is_active })
    toast.success(`已${actionLabel} ${user.username}`)
    await loadAll()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '改状态失败')
  } finally {
    busyId.value = null
  }
}

function openReset(user: AdminUserOut) {
  resetTarget.value = user
  newPassword.value = ''
}

async function submitResetPassword() {
  const user = resetTarget.value
  if (!user) return
  if (newPassword.value.length < 8) {
    toast.error('新密码至少 8 位')
    return
  }
  busyId.value = user.id
  try {
    await api.patch(`/admin/users/${user.id}`, { password: newPassword.value })
    toast.success(`${user.username} 的密码已重置`)
    resetTarget.value = null
    newPassword.value = ''
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '重置失败')
  } finally {
    busyId.value = null
  }
}

function formatDetail(detail: Record<string, unknown> | undefined): string {
  const entries = Object.entries(detail ?? {})
  if (!entries.length) return '—'
  return entries.map(([k, v]) => `${k}=${String(v)}`).join(' · ')
}

function backToApp() {
  void router.push({ name: 'assistant' })
}

async function signOut() {
  await auth.logout()
  void router.push({ name: 'login' })
}

onMounted(loadAll)
</script>

<template>
  <div class="min-h-dvh bg-bg text-ink">
    <!-- 顶部管理员身份条（docs/36 D7） -->
    <div class="border-b border-line bg-bg-2">
      <div
        class="mx-auto flex max-w-[1280px] flex-wrap items-center justify-between gap-2 px-5 py-2.5 text-[13px] lg:px-10"
      >
        <div class="flex items-center gap-2 text-ink-2">
          <KIcon name="shield" :size="15" class="text-ink" />
          <span>你正在以管理员身份使用 Keeper 后台</span>
          <span class="hidden text-ink-3 sm:inline">
            · {{ auth.user?.display_name || auth.user?.username }}
          </span>
        </div>
        <div class="flex items-center gap-1">
          <KButton variant="text" size="sm" @click="backToApp">
            ← 返回应用
          </KButton>
          <KButton variant="text" size="sm" @click="signOut">
            退出登录
          </KButton>
        </div>
      </div>
    </div>

    <div class="mx-auto max-w-[1280px] px-5 pt-7 pb-16 lg:px-10 lg:pt-10">
      <header class="mb-6 flex flex-wrap items-end justify-between gap-4">
        <div>
          <div class="text-[12px] tracking-[0.08em] text-ink-3">KEEPER · ADMIN</div>
          <h1 class="mt-1 font-serif text-[32px] font-bold leading-tight text-ink lg:text-[36px]">
            管理后台
          </h1>
          <p class="mt-1.5 text-[13.5px] text-ink-2">
            只看数量，不看任何人的内容。
          </p>
        </div>
        <KButton v-if="tab === 'accounts'" variant="primary" @click="createOpen = true">
          <KIcon name="plus" :size="16" :stroke-width="2" />
          <span>新建账号</span>
        </KButton>
      </header>

      <div
        v-if="error"
        role="alert"
        class="mb-4 rounded-[10px] bg-seal-soft px-4 py-3 text-[13.5px] text-seal"
      >
        {{ error }}
      </div>

      <KTabs :model-value="tab" :items="TAB_ITEMS" @update:model-value="onTabChange" />

      <div v-if="loading" class="flex items-center gap-2.5 py-12 text-[14px] text-ink-3">
        <KSpinner size="sm" />
        <span>正在读数据…</span>
      </div>

      <div v-else-if="overview" class="pt-6">
        <!-- 概览 -->
        <section v-if="tab === 'overview'" class="space-y-8">
          <div class="grid grid-cols-2 border-t border-b border-line lg:grid-cols-4">
            <div class="border-b border-line py-4 pr-4 lg:border-b-0">
              <div class="text-[12px] text-ink-3">账号</div>
              <div class="num mt-1 text-[28px] font-light tracking-tight text-ink">
                {{ formatNumber(overview.accounts.total) }}
              </div>
              <div class="num mt-1 text-[12px] text-ink-3">
                管理员 {{ overview.accounts.owners }} · 停用 {{ overview.accounts.disabled }}
              </div>
            </div>
            <div class="border-b border-l border-line py-4 pl-4 lg:border-b-0 lg:px-5">
              <div class="text-[12px] text-ink-3">联系人</div>
              <div class="num mt-1 text-[28px] font-light tracking-tight text-ink">
                {{ formatNumber(overview.totals.persons) }}
              </div>
              <div class="mt-1 text-[12px] text-ink-3">全站合计</div>
            </div>
            <div class="py-4 pr-4 lg:border-l lg:border-line lg:px-5">
              <div class="text-[12px] text-ink-3">已确认事实</div>
              <div class="num mt-1 text-[28px] font-light tracking-tight text-ink">
                {{ formatNumber(overview.totals.facts) }}
              </div>
              <div class="num mt-1 text-[12px] text-ink-3">
                待确认 {{ formatNumber(overview.totals.pending_confirmations) }}
              </div>
            </div>
            <div class="border-l border-line py-4 pl-4 lg:px-5">
              <div class="text-[12px] text-ink-3">未完成待办</div>
              <div class="num mt-1 text-[28px] font-light tracking-tight text-ink">
                {{ formatNumber(overview.totals.todos_open) }}
              </div>
              <div class="num mt-1 text-[12px] text-ink-3">
                投喂 {{ formatNumber(overview.totals.raw_inputs) }}
              </div>
            </div>
          </div>

          <div>
            <SectionHeader title="谁在用" :count="behaviorRows.length" />
            <p v-if="emptyAccounts.length" class="mt-3 text-[13px] text-ink-3">
              有 {{ emptyAccounts.length }} 个账号建了但一条数据都没有：
              {{ emptyAccounts.map((item) => item.username).join('、') }}
            </p>
            <div class="divide-y divide-line">
              <div
                v-for="row in behaviorRows.slice(0, 8)"
                :key="row.id ?? row.username"
                class="flex items-center justify-between py-3 text-[14px]"
              >
                <div class="flex items-center gap-2">
                  <span class="font-medium text-ink">{{ row.username }}</span>
                  <KBadge tone="mute">{{ roleLabel(row.role) }}</KBadge>
                </div>
                <span class="num text-[12.5px] text-ink-3">
                  {{ formatRelative(row.last_active_at) }}
                </span>
              </div>
            </div>
          </div>
        </section>

        <!-- 账号 -->
        <section v-else-if="tab === 'accounts'" class="space-y-4">
          <p class="text-[13px] text-ink-3">
            系统是邀请制，没有注册入口。初始密码必须由你指定，仓库里不留默认口令。
          </p>
          <div class="overflow-x-auto">
            <table class="w-full min-w-[680px] border-collapse text-[14px]">
              <thead>
                <tr class="border-b border-line text-left text-[12px] font-semibold tracking-[0.04em] text-ink-3">
                  <th class="py-2.5 pr-4">账号</th>
                  <th class="py-2.5 px-3">角色</th>
                  <th class="py-2.5 px-3">状态</th>
                  <th class="py-2.5 px-3">最后登录</th>
                  <th class="py-2.5 px-3">创建</th>
                  <th class="py-2.5 pl-3 text-right">操作</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-line">
                <tr v-for="u in users" :key="u.id" class="hover:bg-line/50">
                  <td class="py-3 pr-4">
                    <div class="font-medium text-ink">{{ u.display_name || u.username }}</div>
                    <div class="text-[12px] text-ink-3">{{ u.username }}</div>
                  </td>
                  <td class="py-3 px-3 text-ink-2">{{ roleLabel(u.role) }}</td>
                  <td class="py-3 px-3">
                    <KBadge :tone="u.is_active ? 'moss' : 'mute'">
                      {{ statusLabel(u.is_active) }}
                    </KBadge>
                  </td>
                  <td class="num py-3 px-3 text-[13px] text-ink-3">
                    {{ formatRelative(u.last_login_at) }}
                  </td>
                  <td class="num py-3 px-3 text-[13px] text-ink-3">
                    {{ formatRelative(u.created_at) }}
                  </td>
                  <td class="py-3 pl-3 text-right">
                    <div class="inline-flex items-center gap-1">
                      <KButton variant="text" size="sm" @click="openReset(u)">
                        重置密码
                      </KButton>
                      <KButton
                        variant="text"
                        size="sm"
                        :disabled="busyId === u.id"
                        :class="u.is_active ? 'text-seal' : ''"
                        @click="toggleActive(u)"
                      >
                        {{ u.is_active ? '停用' : '启用' }}
                      </KButton>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 行为 -->
        <section v-else-if="tab === 'behavior'" class="space-y-4">
          <p class="text-[13px] text-ink-3">
            只有数量，没有内容——想看某人记了什么，用他的账号登录。后台的边界到此为止。
          </p>
          <div class="overflow-x-auto">
            <table class="w-full min-w-[820px] border-collapse text-[14px]">
              <thead>
                <tr class="border-b border-line text-[12px] font-semibold tracking-[0.04em] text-ink-3">
                  <th class="py-2.5 pr-4 text-left">账号</th>
                  <th class="py-2.5 px-2.5 text-right">联系人</th>
                  <th class="py-2.5 px-2.5 text-right">事实</th>
                  <th class="py-2.5 px-2.5 text-right">待确认</th>
                  <th class="py-2.5 px-2.5 text-right">待办</th>
                  <th class="py-2.5 px-2.5 text-right">往来</th>
                  <th class="py-2.5 px-2.5 text-right">提醒已发</th>
                  <th class="py-2.5 px-2.5 text-right">投喂</th>
                  <th class="py-2.5 px-2.5 text-right">对话</th>
                  <th class="py-2.5 pl-3 text-right">最近活跃</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-line">
                <tr v-for="row in behaviorRows" :key="row.id ?? row.username" class="hover:bg-line/50">
                  <td class="py-3 pr-4 font-medium text-ink">
                    {{ row.username }}
                    <span v-if="!row.is_active" class="ml-1 text-[12px] text-ink-3">（停用）</span>
                  </td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.persons) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.facts) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.pending_confirmations) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.todos_open) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.ledger) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.reminders_sent) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.raw_inputs) }}</td>
                  <td class="num py-3 px-2.5 text-right">{{ formatNumber(row.chat_messages) }}</td>
                  <td class="num py-3 pl-3 text-right text-[12.5px] text-ink-3">
                    {{ formatRelative(row.last_active_at) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 系统 -->
        <section v-else-if="tab === 'system'" class="grid gap-10 lg:grid-cols-2">
          <div>
            <SectionHeader title="运行环境" />
            <dl class="divide-y divide-line text-[14px]">
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">环境</dt>
                <dd class="num text-ink">{{ overview.system.app_env }}</dd>
              </div>
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">版本</dt>
                <dd class="num text-ink">{{ overview.system.app_version }}</dd>
              </div>
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">业务日期</dt>
                <dd class="num text-ink">{{ overview.system.today }}</dd>
              </div>
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">数据库</dt>
                <dd class="num text-ink">{{ health }}</dd>
              </div>
            </dl>
          </div>
          <div>
            <SectionHeader title="数据库迁移" />
            <div class="border-b border-line py-3 text-[14px]">
              <div class="flex justify-between">
                <span class="text-ink-3">当前版本</span>
                <span class="num font-mono text-ink">{{ overview.system.migration || '未知' }}</span>
              </div>
            </div>
            <p class="mt-3 text-[12.5px] leading-relaxed text-ink-3">
              部署或升级后先看这里：和代码里的迁移不一致，说明升级没跑完。
            </p>
          </div>

          <div v-if="systemHealth" data-testid="admin-job-queue-panel">
            <SectionHeader title="持久化任务队列">
              <template #action>
                <KButton
                  variant="line"
                  size="sm"
                  :loading="retryingJobs"
                  :disabled="retryingJobs || systemHealth.jobs.failed === 0"
                  data-testid="admin-retry-jobs-btn"
                  @click="retryFailedJobs"
                >
                  重试失败任务
                </KButton>
              </template>
            </SectionHeader>
            <dl class="divide-y divide-line text-[14px]">
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">待执行 / 运行中</dt>
                <dd class="num text-ink">
                  {{ systemHealth.jobs.pending }} / {{ systemHealth.jobs.running }}
                </dd>
              </div>
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">失败 / 卡死(&gt;5m)</dt>
                <dd
                  class="num"
                  :class="
                    systemHealth.jobs.failed > 0 || systemHealth.jobs.stale_running > 0
                      ? 'font-semibold text-seal'
                      : 'text-ink'
                  "
                >
                  {{ systemHealth.jobs.failed }} / {{ systemHealth.jobs.stale_running }}
                </dd>
              </div>
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">投喂材料（待抽 / 处理中 / 失败）</dt>
                <dd class="num text-ink">
                  {{ systemHealth.raw_inputs.pending }} / {{ systemHealth.raw_inputs.processing }} /
                  {{ systemHealth.raw_inputs.failed }}
                </dd>
              </div>
            </dl>
          </div>

          <div v-if="systemHealth" data-testid="admin-rag-health-panel">
            <SectionHeader title="RAG 向量与知识库" />
            <dl class="divide-y divide-line text-[14px]">
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">向量覆盖率</dt>
                <dd class="num text-ink">
                  {{ systemHealth.rag.coverage_pct.toFixed(1) }}%（{{ systemHealth.rag.embedded_chunks }} /
                  {{ systemHealth.rag.total_chunks }}）
                </dd>
              </div>
              <div class="flex justify-between py-3">
                <dt class="text-ink-3">礼赠知识卡（catalog_chunks）</dt>
                <dd class="num text-ink">{{ systemHealth.rag.catalog_chunks }} 条</dd>
              </div>
            </dl>
          </div>
        </section>

        <!-- 运营与成本 -->
        <section
          v-else-if="tab === 'commercial'"
          class="space-y-8"
          data-testid="admin-commercial-panel"
        >
          <div v-if="commercialLoading" class="flex items-center gap-2 py-8 text-[13.5px] text-ink-3">
            <KSpinner size="sm" />
            <span>正在聚合商业运营与成本数据…</span>
          </div>
          <template v-else-if="commercial">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <p class="text-[13px] text-ink-3">
                全部为脱敏聚合计数与预估 API 成本（近 30 日），不含任何客户原文隐私。
              </p>
              <div class="flex items-center gap-2">
                <KButton variant="line" size="sm" @click="loadCommercial">刷新</KButton>
                <a
                  href="/api/admin/commercial-metrics/export"
                  download="keeper-commercial-metrics.csv"
                  data-testid="admin-export-csv"
                  class="inline-flex h-8 items-center rounded-[8px] border border-line px-3 text-[13px] font-medium text-ink transition-colors hover:bg-bg-2"
                >
                  导出脱敏 CSV
                </a>
              </div>
            </div>

            <div class="grid grid-cols-2 gap-4 border-t border-b border-line py-5 sm:grid-cols-4">
              <div>
                <div class="text-[12px] text-ink-3">7d / 30d 活跃租户</div>
                <div class="num mt-1 font-serif text-[26px] font-bold text-ink">
                  {{ commercial.totals.active_users_7d }} / {{ commercial.totals.active_users_30d }}
                </div>
              </div>
              <div>
                <div class="text-[12px] text-ink-3">30d 预估总 API 成本</div>
                <div class="num mt-1 font-serif text-[26px] font-bold text-ink">
                  ¥{{ commercial.totals.total_estimated_cost_cny.toFixed(2) }}
                </div>
              </div>
              <div>
                <div class="text-[12px] text-ink-3">平均抽取采纳率</div>
                <div class="num mt-1 font-serif text-[26px] font-bold text-ink">
                  {{
                    commercial.totals.avg_acceptance_rate_pct !== null
                      ? `${commercial.totals.avg_acceptance_rate_pct.toFixed(1)}%`
                      : '—'
                  }}
                </div>
              </div>
              <div>
                <div class="text-[12px] text-ink-3">邀请码（可用 / 已核销）</div>
                <div class="num mt-1 font-serif text-[26px] font-bold text-ink">
                  {{ commercial.totals.active_invites }} / {{ commercial.totals.used_invites }}
                </div>
              </div>
            </div>

            <div>
              <SectionHeader title="运行时与模型健康（近 30 日）" />
              <dl class="mt-2 divide-y divide-line border-b border-line text-[13.5px]">
                <div class="flex justify-between py-2.5">
                  <dt class="text-ink-3">Harness 命中 vs 原生降级</dt>
                  <dd class="num text-ink">
                    {{ commercial.runtime.harness_ratio_pct.toFixed(1) }}%（Harness
                    {{ commercial.runtime.harness_runs }} · 原生 {{ commercial.runtime.native_runs }} · 降级
                    {{ commercial.runtime.degraded_runs }}）
                  </dd>
                </div>
                <div class="flex justify-between py-2.5">
                  <dt class="text-ink-3">模型主备切换率 / 抽取失败率</dt>
                  <dd class="num text-ink">
                    备模型 {{ commercial.runtime.fallback_rate_pct.toFixed(1) }}%（{{ commercial.runtime.extraction_fallback }}/{{ commercial.runtime.extraction_total }}）·
                    失败 {{ commercial.runtime.failure_rate_pct.toFixed(1) }}%
                  </dd>
                </div>
                <div class="flex justify-between py-2.5">
                  <dt class="text-ink-3">Scheduler 每日巡检状态</dt>
                  <dd class="num text-ink">
                    {{ commercial.runtime.scheduler_status }} · 最近温度快照
                    {{ commercial.runtime.last_temperature_snapshot_day ?? '尚无' }}
                  </dd>
                </div>
              </dl>
            </div>

            <div>
              <SectionHeader title="租户用量与成本明细" :count="commercial.users.length" />
              <div class="mt-3 overflow-x-auto">
                <table class="w-full min-w-[780px] border-collapse text-[13.5px]">
                  <thead>
                    <tr class="border-b border-line text-left text-[12px] font-semibold tracking-[0.04em] text-ink-3">
                      <th class="py-2.5 pr-3">账号</th>
                      <th class="py-2.5 px-2">套餐</th>
                      <th class="py-2.5 px-2">活跃 (7d/30d)</th>
                      <th class="py-2.5 px-2">30d 抽/聊/语音分</th>
                      <th class="py-2.5 px-2">采纳率</th>
                      <th class="py-2.5 px-2">30d 估算成本</th>
                      <th class="py-2.5 pl-2 text-right">配额</th>
                    </tr>
                  </thead>
                  <tbody class="divide-y divide-line">
                    <tr v-for="u in commercial.users" :key="u.id" class="hover:bg-line/40">
                      <td class="py-3 pr-3 font-medium text-ink">
                        {{ u.username }}
                        <span v-if="u.display_name" class="ml-1 text-[12px] text-ink-3">
                          ({{ u.display_name }})
                        </span>
                      </td>
                      <td class="py-3 px-2">
                        <KBadge>{{ u.plan_tier }}</KBadge>
                      </td>
                      <td class="py-3 px-2 text-ink-2">
                        {{ u.active_7d ? '7d活跃' : u.active_30d ? '30d活跃' : '沉睡' }}
                      </td>
                      <td class="num py-3 px-2 text-ink">
                        {{ u.extract_30d }} / {{ u.chat_30d }} / {{ u.asr_minutes_30d }}m
                      </td>
                      <td class="num py-3 px-2 text-ink-2">
                        {{ u.acceptance_rate_pct !== null ? `${u.acceptance_rate_pct.toFixed(1)}%` : '—' }}
                      </td>
                      <td class="num py-3 px-2 font-medium text-ink">
                        ¥{{ u.estimated_cost_cny.toFixed(2) }}
                      </td>
                      <td class="py-3 pl-2 text-right">
                        <KButton variant="line" size="sm" @click="openQuotaEditor(u)">
                          调配额
                        </KButton>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>
          </template>
        </section>

        <!-- 邀请码 -->
        <section
          v-else-if="tab === 'invites'"
          class="space-y-6"
          data-testid="admin-invites-panel"
        >
          <div class="rounded-[12px] border border-line bg-surface p-4">
            <SectionHeader title="批量生成一次性邀请码" />
            <div class="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-4">
              <KSelect
                v-model="inviteForm.plan_tier"
                label="套餐档位"
                :options="INVITE_TIER_OPTIONS"
                @update:model-value="(v) => { if (typeof v === 'string') inviteForm.plan_tier = v }"
              />
              <KInput v-model="inviteForm.count" label="数量（1-20）" type="number" />
              <KInput v-model="inviteForm.expires_in_days" label="有效天数" type="number" />
              <KInput v-model="inviteForm.note" label="发放备注（选填）" placeholder="如：小红书首批" />
            </div>
            <div class="mt-3 flex justify-end">
              <KButton
                variant="primary"
                size="sm"
                :loading="creatingInvites"
                data-testid="admin-create-invite-btn"
                @click="generateInvites"
              >
                生成邀请码
              </KButton>
            </div>
          </div>

          <div v-if="invitesLoading" class="flex items-center gap-2 py-8 text-[13.5px] text-ink-3">
            <KSpinner size="sm" />
            <span>正在读取邀请码…</span>
          </div>
          <div v-else class="overflow-x-auto">
            <table class="w-full min-w-[700px] border-collapse text-[13.5px]">
              <thead>
                <tr class="border-b border-line text-left text-[12px] font-semibold tracking-[0.04em] text-ink-3">
                  <th class="py-2.5 pr-3">邀请码</th>
                  <th class="py-2.5 px-2">套餐</th>
                  <th class="py-2.5 px-2">状态</th>
                  <th class="py-2.5 px-2">备注</th>
                  <th class="py-2.5 px-2">核销账号</th>
                  <th class="py-2.5 pl-2 text-right">操作</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-line">
                <tr v-for="inv in invites" :key="inv.id" class="hover:bg-line/40">
                  <td class="py-3 pr-3 font-mono text-[13px] font-semibold text-ink">
                    {{ inv.code }}
                  </td>
                  <td class="py-3 px-2"><KBadge>{{ inv.plan_tier }}</KBadge></td>
                  <td class="py-3 px-2">
                    <KBadge :tone="inv.status === 'active' ? 'moss' : inv.status === 'revoked' ? 'seal' : 'mute'">
                      {{ INVITE_STATUS_LABELS[inv.status] ?? inv.status }}
                    </KBadge>
                  </td>
                  <td class="py-3 px-2 text-ink-2">{{ inv.note || '—' }}</td>
                  <td class="py-3 px-2 text-ink-2">{{ inv.used_by_username || '—' }}</td>
                  <td class="py-3 pl-2 text-right">
                    <div class="inline-flex items-center gap-1.5">
                      <KButton variant="text" size="sm" @click="copyCode(inv.code)">复制</KButton>
                      <KButton
                        v-if="inv.status === 'active'"
                        variant="text"
                        size="sm"
                        class="!text-seal"
                        @click="revokeInvite(inv)"
                      >
                        作废
                      </KButton>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 审计 -->
        <section v-else-if="tab === 'audit'" class="space-y-4">
          <p class="text-[13px] text-ink-3">
            谁在什么时候对谁做了什么（只记摘要，不记密码）
          </p>
          <div v-if="auditLoading" class="flex items-center gap-2 py-8 text-[13.5px] text-ink-3">
            <KSpinner size="sm" />
            <span>正在读取审计记录…</span>
          </div>
          <div v-else class="overflow-x-auto">
            <table class="w-full min-w-[680px] border-collapse text-[14px]">
              <thead>
                <tr class="border-b border-line text-left text-[12px] font-semibold tracking-[0.04em] text-ink-3">
                  <th class="py-2.5 pr-4">时间</th>
                  <th class="py-2.5 px-3">动作</th>
                  <th class="py-2.5 px-3">操作人</th>
                  <th class="py-2.5 px-3">对象</th>
                  <th class="py-2.5 pl-3">摘要</th>
                </tr>
              </thead>
              <tbody class="divide-y divide-line">
                <tr v-for="a in audits" :key="a.id" class="hover:bg-line/50">
                  <td class="num py-3 pr-4 text-[13px] text-ink-3">
                    {{ formatRelative(a.created_at) }}
                  </td>
                  <td class="py-3 px-3 text-ink">
                    {{ AUDIT_ACTIONS[a.action] ?? a.action }}
                  </td>
                  <td class="num py-3 px-3 text-ink-2">#{{ a.actor_id }}</td>
                  <td class="num py-3 px-3 text-ink-3">
                    {{ a.target_id ? `#${a.target_id}` : '—' }}
                  </td>
                  <td class="py-3 pl-3 font-mono text-[12px] text-ink-3">
                    {{ formatDetail(a.detail) }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="flex items-center justify-between pt-2 text-[12.5px] text-ink-3">
            <span class="num">共 {{ auditTotal }} 条</span>
            <div class="flex gap-2">
              <KButton
                variant="line"
                size="sm"
                :disabled="auditPage <= 1 || auditLoading"
                @click="auditPage -= 1; loadAudits()"
              >
                上一页
              </KButton>
              <KButton
                variant="line"
                size="sm"
                :disabled="auditPage * 20 >= auditTotal || auditLoading"
                @click="auditPage += 1; loadAudits()"
              >
                下一页
              </KButton>
            </div>
          </div>
        </section>
      </div>
    </div>

    <!-- 新建账号抽屉 -->
    <KSheet v-model:open="createOpen" title="新建账号">
      <div class="space-y-4">
        <KInput v-model="form.username" label="登录名" placeholder="英文或拼音，创建后不可改" />
        <KInput v-model="form.displayName" label="显示名（可空）" placeholder="比如：小王" />
        <KInput
          v-model="form.password"
          label="初始密码"
          type="password"
          placeholder="至少 8 位"
        />
        <KSelect
          v-model="form.role"
          label="角色"
          :options="ROLE_OPTIONS"
          @update:model-value="(v) => { if (typeof v === 'string') form.role = v }"
        />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="createOpen = false">取消</KButton>
        <KButton variant="primary" class="flex-1" :loading="creating" @click="createUser">
          创建
        </KButton>
      </template>
    </KSheet>

    <!-- 调整配额抽屉 -->
    <KSheet
      :open="Boolean(quotaTarget)"
      :title="`调整 AI 配额 · ${quotaTarget?.username ?? ''}`"
      @update:open="(v) => { if (!v) quotaTarget = null }"
    >
      <div class="space-y-3.5">
        <KSelect
          v-model="quotaForm.plan_tier"
          label="套餐档位"
          :options="TIER_OPTIONS"
          @update:model-value="(v) => { if (typeof v === 'string') quotaForm.plan_tier = v }"
        />
        <div class="grid grid-cols-2 gap-3">
          <KInput v-model="quotaForm.daily_extract_limit" label="每日抽取上限" type="number" />
          <KInput v-model="quotaForm.monthly_extract_limit" label="每月抽取上限" type="number" />
          <KInput v-model="quotaForm.daily_chat_limit" label="每日对话上限" type="number" />
          <KInput v-model="quotaForm.monthly_chat_limit" label="每月对话上限" type="number" />
        </div>
        <KInput v-model="quotaForm.monthly_asr_minutes_limit" label="每月语音时长上限（分钟）" type="number" />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="quotaTarget = null">取消</KButton>
        <KButton variant="primary" class="flex-1" :loading="savingQuota" @click="saveQuota">
          保存配额
        </KButton>
      </template>
    </KSheet>

    <!-- 重置密码抽屉 -->
    <KSheet
      :open="Boolean(resetTarget)"
      :title="`重置密码 · ${resetTarget?.username ?? ''}`"
      @update:open="(v) => { if (!v) resetTarget = null }"
    >
      <div class="space-y-4">
        <p class="text-[13px] text-ink-3">
          新密码不会在审计日志里明文记录，请通过安全渠道告知本人。
        </p>
        <KInput
          v-model="newPassword"
          label="新密码"
          type="password"
          placeholder="至少 8 位"
        />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="resetTarget = null">取消</KButton>
        <KButton
          variant="primary"
          class="flex-1"
          :loading="busyId === resetTarget?.id"
          @click="submitResetPassword"
        >
          保存新密码
        </KButton>
      </template>
    </KSheet>
  </div>
</template>
