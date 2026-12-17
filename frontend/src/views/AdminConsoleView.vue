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
  AdminOverview,
  AdminSystemHealth,
  AdminUserOut,
  AdminUserStats,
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

type Tab = 'overview' | 'accounts' | 'behavior' | 'system' | 'audit'
const tab = ref<Tab>('overview')

const TAB_ITEMS: TabItem[] = [
  { key: 'overview', label: '概览' },
  { key: 'accounts', label: '账号' },
  { key: 'behavior', label: '行为' },
  { key: 'system', label: '系统' },
  { key: 'audit', label: '审计' },
]

const ROLE_OPTIONS = [
  { label: '成员', value: 'member' },
  { label: '管理员', value: 'owner' },
]

const AUDIT_ACTIONS: Record<string, string> = {
  create_user: '建号',
  disable_user: '停用',
  enable_user: '启用',
  reset_password: '重置密码',
  update_role: '改角色',
  update_user: '改资料',
  retry_failed_jobs: '重试失败任务',
}

const overview = ref<AdminOverview | null>(null)
const systemHealth = ref<AdminSystemHealth | null>(null)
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

function onTabChange(next: string) {
  tab.value = next as Tab
  if (tab.value === 'audit' && !audits.value.length) void loadAudits()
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
