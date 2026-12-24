<script setup lang="ts">
/**
 * 既有系统运维管理面板（概览 / 账号 / 运营配额 / 邀请码 / 系统健康 / 全量审计）。
 * 作为 /admin 内的轻量抽屉/子入口保留，避免稀释四大核心中台主导航，同时零功能丢失。
 */
import { computed, onMounted, ref } from 'vue'

import {
  createAdminInvites,
  createAdminUser,
  fetchAdminAuditLogs,
  fetchAdminCommercialMetrics,
  fetchAdminHealth,
  fetchAdminInvites,
  fetchAdminOverview,
  fetchAdminSystemHealth,
  fetchAdminUsers,
  retryAdminFailedJobs,
  revokeAdminInvite,
  updateAdminUser,
  updateAdminUserQuota,
} from '@/api/adminHub'
import type {
  AdminAuditLog,
  AdminCommercialMetrics,
  AdminCommercialUser,
  AdminOverview,
  AdminSystemHealth,
  AdminUserOut,
  InviteCodeOut,
} from '@/api/types'
import {
  auditActionLabel,
  formatCurrencyCny,
  formatNumber,
  formatPercentRaw,
  formatRelative,
  isEmptyAccount,
  roleLabel,
  statusLabel,
} from '@/lib/adminFormat'
import { KBadge, KButton, KInput, KSelect, KSheet, KSpinner, useConfirm, useToast } from '@/ui'

const emit = defineEmits<{
  'users-loaded': [users: AdminUserOut[]]
}>()

const toast = useToast()
const confirm = useConfirm()

type OpsTab = 'overview' | 'accounts' | 'commercial' | 'invites' | 'system' | 'audit'
const tab = ref<OpsTab>('overview')

const TABS: Array<{ key: OpsTab; label: string }> = [
  { key: 'overview', label: '概览' },
  { key: 'accounts', label: '账号' },
  { key: 'commercial', label: '配额与成本' },
  { key: 'invites', label: '邀请码' },
  { key: 'system', label: '系统健康' },
  { key: 'audit', label: '全量审计' },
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
const INVITE_TIER_OPTIONS = TIER_OPTIONS.slice(0, 3)
const INVITE_STATUS_LABELS: Record<string, string> = {
  active: '可用',
  used: '已核销',
  expired: '已过期',
  revoked: '已作废',
}

const loading = ref(true)
const error = ref('')
const overview = ref<AdminOverview | null>(null)
const systemHealth = ref<AdminSystemHealth | null>(null)
const users = ref<AdminUserOut[]>([])
const health = ref('unknown')

const commercial = ref<AdminCommercialMetrics | null>(null)
const commercialLoading = ref(false)
const invites = ref<InviteCodeOut[]>([])
const invitesLoading = ref(false)
const creatingInvites = ref(false)
const inviteForm = ref({ count: '1', plan_tier: 'standard', expires_in_days: '30', note: '' })

const audits = ref<AdminAuditLog[]>([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditLoading = ref(false)

const createOpen = ref(false)
const userForm = ref({ username: '', displayName: '', password: '', role: 'member' })
const creatingUser = ref(false)
const busyId = ref<number | null>(null)
const resetTarget = ref<AdminUserOut | null>(null)
const newPassword = ref('')
const retryingJobs = ref(false)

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

const emptyAccounts = computed(() =>
  (overview.value?.users ?? []).filter((row) =>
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

async function loadBase() {
  loading.value = true
  error.value = ''
  try {
    const [ov, list, h, sh] = await Promise.all([
      fetchAdminOverview(),
      fetchAdminUsers(),
      fetchAdminHealth(),
      fetchAdminSystemHealth(),
    ])
    overview.value = ov
    users.value = list
    health.value = h.status ?? 'unknown'
    systemHealth.value = sh
    emit('users-loaded', list)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '运维数据加载失败'
  } finally {
    loading.value = false
  }
}

async function loadCommercial() {
  commercialLoading.value = true
  try {
    commercial.value = await fetchAdminCommercialMetrics()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '配额指标加载失败')
  } finally {
    commercialLoading.value = false
  }
}

async function loadInvites() {
  invitesLoading.value = true
  try {
    invites.value = await fetchAdminInvites()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '邀请码列表加载失败')
  } finally {
    invitesLoading.value = false
  }
}

async function loadAudits() {
  auditLoading.value = true
  try {
    const res = await fetchAdminAuditLogs({ page: auditPage.value, size: 20 })
    audits.value = res.data ?? []
    auditTotal.value = res.meta?.total ?? 0
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '审计日志加载失败')
  } finally {
    auditLoading.value = false
  }
}

function switchTab(next: OpsTab) {
  tab.value = next
  if (next === 'commercial' && !commercial.value) void loadCommercial()
  if (next === 'invites' && !invites.value.length) void loadInvites()
  if (next === 'audit' && !audits.value.length) void loadAudits()
}

async function retryFailedJobs() {
  retryingJobs.value = true
  try {
    const res = await retryAdminFailedJobs()
    toast.success(res.requeued > 0 ? `已重排 ${res.requeued} 条失败任务` : '当前没有失败任务')
    systemHealth.value = await fetchAdminSystemHealth()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '重试失败任务出错')
  } finally {
    retryingJobs.value = false
  }
}

async function submitCreateUser() {
  if (creatingUser.value) return
  if (!userForm.value.username.trim() || userForm.value.password.length < 8) {
    toast.error('登录名必填，初始密码至少 8 位')
    return
  }
  creatingUser.value = true
  try {
    await createAdminUser({
      username: userForm.value.username.trim(),
      display_name: userForm.value.displayName.trim() || null,
      password: userForm.value.password,
      role: userForm.value.role,
    })
    userForm.value = { username: '', displayName: '', password: '', role: 'member' }
    createOpen.value = false
    toast.success('账号已创建')
    await loadBase()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '建号失败')
  } finally {
    creatingUser.value = false
  }
}

async function toggleUserActive(user: AdminUserOut) {
  const action = user.is_active ? '停用' : '启用'
  const ok = await confirm({
    title: `${action}账号 ${user.username}`,
    content: user.is_active ? '停用后无法登录，已有数据保留。' : '启用后恢复登录。',
    confirmText: '确认',
    danger: user.is_active,
  })
  if (!ok) return
  busyId.value = user.id
  try {
    await updateAdminUser(user.id, { is_active: !user.is_active })
    toast.success(`已${action} ${user.username}`)
    await loadBase()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '操作失败')
  } finally {
    busyId.value = null
  }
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
    await updateAdminUser(user.id, { password: newPassword.value })
    toast.success(`${user.username} 的密码已重置`)
    resetTarget.value = null
    newPassword.value = ''
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '重置密码失败')
  } finally {
    busyId.value = null
  }
}

async function generateInvites() {
  if (creatingInvites.value) return
  creatingInvites.value = true
  try {
    const count = Math.min(20, Math.max(1, Number.parseInt(inviteForm.value.count, 10) || 1))
    const days = Number.parseInt(inviteForm.value.expires_in_days, 10) || 30
    const created = await createAdminInvites({
      count,
      plan_tier: inviteForm.value.plan_tier,
      expires_in_days: days,
      note: inviteForm.value.note.trim() || null,
    })
    toast.success(`已生成 ${created.length} 个邀请码`)
    inviteForm.value.note = ''
    await loadInvites()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '生成邀请码失败')
  } finally {
    creatingInvites.value = false
  }
}

async function handleRevokeInvite(item: InviteCodeOut) {
  const ok = await confirm({
    title: `作废邀请码 ${item.code}`,
    content: '作废后无法再用于注册。',
    confirmText: '作废',
    danger: true,
  })
  if (!ok) return
  try {
    await revokeAdminInvite(item.id)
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
    await updateAdminUserQuota(target.id, {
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
    toast.error(err instanceof Error ? err.message : '保存配额失败')
  } finally {
    savingQuota.value = false
  }
}

function formatDetail(detail: Record<string, unknown> | undefined): string {
  const entries = Object.entries(detail ?? {})
  if (!entries.length) return '—'
  return entries.map(([k, v]) => `${k}=${String(v)}`).join(' · ')
}

onMounted(() => {
  void loadBase()
})
</script>

<template>
  <div class="ops-wrap" data-testid="legacy-ops-panel">
    <div class="ops-pills" role="tablist" aria-label="系统运维子视图">
      <button
        v-for="t in TABS"
        :key="t.key"
        type="button"
        class="ops-pill"
        :class="{ active: tab === t.key }"
        @click="switchTab(t.key)"
      >
        {{ t.label }}
      </button>
    </div>

    <div v-if="error" class="ops-error">{{ error }}</div>
    <div v-if="loading" class="ops-loading"><KSpinner size="sm" /> <span>加载运维数据…</span></div>

    <template v-else-if="overview">
      <!-- 概览 -->
      <div v-if="tab === 'overview'" class="ops-section">
        <div class="ops-kv-grid">
          <div class="ops-kv">
            <span>账号总数</span>
            <strong class="num">{{ formatNumber(overview.accounts.total) }}</strong>
            <small class="num">管理员 {{ overview.accounts.owners }} · 停用 {{ overview.accounts.disabled }}</small>
          </div>
          <div class="ops-kv">
            <span>联系人</span>
            <strong class="num">{{ formatNumber(overview.totals.persons) }}</strong>
          </div>
          <div class="ops-kv">
            <span>已确认事实</span>
            <strong class="num">{{ formatNumber(overview.totals.facts) }}</strong>
          </div>
          <div class="ops-kv">
            <span>未完成待办</span>
            <strong class="num">{{ formatNumber(overview.totals.todos_open) }}</strong>
          </div>
        </div>
        <p v-if="emptyAccounts.length" class="ops-note">
          空账号（{{ emptyAccounts.length }}）：{{ emptyAccounts.map((a) => a.username).join('、') }}
        </p>
      </div>

      <!-- 账号 -->
      <div v-else-if="tab === 'accounts'" class="ops-section">
        <div class="ops-head-row">
          <span class="ops-note">共 {{ users.length }} 个账号</span>
          <KButton variant="primary" size="sm" @click="createOpen = true">新建账号</KButton>
        </div>
        <div class="ops-table-wrap">
          <table class="ops-table">
            <thead>
              <tr>
                <th>账号</th>
                <th>角色</th>
                <th>状态</th>
                <th>最后登录</th>
                <th class="text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="u in users" :key="u.id">
                <td>
                  <div class="font-medium">{{ u.display_name || u.username }}</div>
                  <div class="ops-sub num">#{{ u.id }} · {{ u.username }}</div>
                </td>
                <td>{{ roleLabel(u.role) }}</td>
                <td><KBadge :tone="u.is_active ? 'moss' : 'mute'">{{ statusLabel(u.is_active) }}</KBadge></td>
                <td class="num ops-sub">{{ formatRelative(u.last_login_at) }}</td>
                <td class="text-right">
                  <button type="button" class="ops-link" @click="resetTarget = u; newPassword = ''">重置密码</button>
                  <button type="button" class="ops-link" :class="u.is_active ? 'is-danger' : ''" :disabled="busyId === u.id" @click="toggleUserActive(u)">
                    {{ u.is_active ? '停用' : '启用' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 配额与成本 -->
      <div v-else-if="tab === 'commercial'" class="ops-section">
        <div v-if="commercialLoading" class="ops-loading"><KSpinner size="sm" /> <span>加载商业配额…</span></div>
        <template v-else-if="commercial">
          <div class="ops-kv-grid">
            <div class="ops-kv"><span>7d/30d 活跃</span><strong class="num">{{ commercial.totals.active_users_7d }} / {{ commercial.totals.active_users_30d }}</strong></div>
            <div class="ops-kv"><span>30d 估算成本</span><strong class="num">{{ formatCurrencyCny(commercial.totals.total_estimated_cost_cny) }}</strong></div>
            <div class="ops-kv"><span>抽取采纳率</span><strong class="num">{{ formatPercentRaw(commercial.totals.avg_acceptance_rate_pct) }}</strong></div>
            <div class="ops-kv"><span>邀请码</span><strong class="num">{{ commercial.totals.active_invites }} / {{ commercial.totals.used_invites }}</strong></div>
          </div>
          <div class="ops-table-wrap">
            <table class="ops-table">
              <thead>
                <tr><th>账号</th><th>套餐</th><th>30d 抽/聊/语</th><th>估算成本</th><th class="text-right">配额</th></tr>
              </thead>
              <tbody>
                <tr v-for="u in commercial.users" :key="u.id">
                  <td>{{ u.username }}</td>
                  <td><KBadge>{{ u.plan_tier }}</KBadge></td>
                  <td class="num">{{ u.extract_30d }} / {{ u.chat_30d }} / {{ u.asr_minutes_30d }}m</td>
                  <td class="num">{{ formatCurrencyCny(u.estimated_cost_cny) }}</td>
                  <td class="text-right"><button type="button" class="ops-link" @click="openQuotaEditor(u)">调配额</button></td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>

      <!-- 邀请码 -->
      <div v-else-if="tab === 'invites'" class="ops-section">
        <div class="ops-invite-form">
          <KSelect v-model="inviteForm.plan_tier" label="套餐" :options="INVITE_TIER_OPTIONS" @update:model-value="(v) => { if (typeof v === 'string') inviteForm.plan_tier = v }" />
          <KInput v-model="inviteForm.count" label="数量" type="number" />
          <KInput v-model="inviteForm.expires_in_days" label="有效天数" type="number" />
          <KInput v-model="inviteForm.note" label="备注" placeholder="选填" />
          <KButton variant="primary" size="sm" :loading="creatingInvites" @click="generateInvites">生成</KButton>
        </div>
        <div v-if="invitesLoading" class="ops-loading"><KSpinner size="sm" /> <span>加载邀请码…</span></div>
        <div v-else class="ops-table-wrap">
          <table class="ops-table">
            <thead>
              <tr><th>邀请码</th><th>套餐</th><th>状态</th><th>备注</th><th class="text-right">操作</th></tr>
            </thead>
            <tbody>
              <tr v-for="inv in invites" :key="inv.id">
                <td class="mono">{{ inv.code }}</td>
                <td><KBadge>{{ inv.plan_tier }}</KBadge></td>
                <td><KBadge :tone="inv.status === 'active' ? 'moss' : inv.status === 'revoked' ? 'seal' : 'mute'">{{ INVITE_STATUS_LABELS[inv.status] ?? inv.status }}</KBadge></td>
                <td class="ops-sub">{{ inv.note || '—' }}</td>
                <td class="text-right">
                  <button type="button" class="ops-link" @click="copyCode(inv.code)">复制</button>
                  <button v-if="inv.status === 'active'" type="button" class="ops-link is-danger" @click="handleRevokeInvite(inv)">作废</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 系统健康 -->
      <div v-else-if="tab === 'system'" class="ops-section">
        <dl class="ops-dl">
          <div><dt>环境 / 版本</dt><dd class="num">{{ overview.system.app_env }} / {{ overview.system.app_version }}</dd></div>
          <div><dt>迁移版本</dt><dd class="mono">{{ overview.system.migration || '未知' }}</dd></div>
          <div><dt>数据库状态</dt><dd class="mono">{{ health }}</dd></div>
          <template v-if="systemHealth">
            <div><dt>任务队列（待/跑/败/僵）</dt><dd class="num">{{ systemHealth.jobs.pending }} / {{ systemHealth.jobs.running }} / {{ systemHealth.jobs.failed }} / {{ systemHealth.jobs.stale_running }}</dd></div>
            <div><dt>RAG 向量覆盖</dt><dd class="num">{{ systemHealth.rag.coverage_pct.toFixed(1) }}%（{{ systemHealth.rag.embedded_chunks }}/{{ systemHealth.rag.total_chunks }}）</dd></div>
          </template>
        </dl>
        <div v-if="systemHealth">
          <KButton variant="line" size="sm" :loading="retryingJobs" :disabled="systemHealth.jobs.failed === 0" @click="retryFailedJobs">
            重试失败任务
          </KButton>
        </div>
      </div>

      <!-- 全量审计 -->
      <div v-else-if="tab === 'audit'" class="ops-section">
        <div v-if="auditLoading" class="ops-loading"><KSpinner size="sm" /> <span>加载审计…</span></div>
        <div v-else class="ops-table-wrap">
          <table class="ops-table">
            <thead>
              <tr><th>时间</th><th>动作</th><th>操作人</th><th>对象</th><th>摘要</th></tr>
            </thead>
            <tbody>
              <tr v-for="a in audits" :key="a.id">
                <td class="num ops-sub">{{ formatRelative(a.created_at) }}</td>
                <td>{{ auditActionLabel(a.action) }}</td>
                <td class="num">#{{ a.actor_id }}</td>
                <td class="num">{{ a.target_id ? `#${a.target_id}` : '—' }}</td>
                <td class="mono ops-sub">{{ formatDetail(a.detail) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-if="auditTotal > 20" class="ops-pager">
          <span class="num ops-sub">共 {{ auditTotal }} 条</span>
          <div class="ops-pager-btns">
            <KButton variant="line" size="sm" :disabled="auditPage <= 1" @click="auditPage -= 1; loadAudits()">上一页</KButton>
            <KButton variant="line" size="sm" :disabled="auditPage * 20 >= auditTotal" @click="auditPage += 1; loadAudits()">下一页</KButton>
          </div>
        </div>
      </div>
    </template>

    <!-- 新建账号 -->
    <KSheet v-model:open="createOpen" title="新建账号">
      <div class="space-y-3">
        <KInput v-model="userForm.username" label="登录名" />
        <KInput v-model="userForm.displayName" label="显示名（选填）" />
        <KInput v-model="userForm.password" label="初始密码" type="password" placeholder="至少 8 位" />
        <KSelect v-model="userForm.role" label="角色" :options="ROLE_OPTIONS" @update:model-value="(v) => { if (typeof v === 'string') userForm.role = v }" />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="createOpen = false">取消</KButton>
        <KButton variant="primary" class="flex-1" :loading="creatingUser" @click="submitCreateUser">创建</KButton>
      </template>
    </KSheet>

    <!-- 重置密码 -->
    <KSheet :open="Boolean(resetTarget)" :title="`重置密码 · ${resetTarget?.username ?? ''}`" @update:open="(v) => { if (!v) resetTarget = null }">
      <KInput v-model="newPassword" label="新密码" type="password" placeholder="至少 8 位" />
      <template #footer>
        <KButton variant="line" class="flex-1" @click="resetTarget = null">取消</KButton>
        <KButton variant="primary" class="flex-1" @click="submitResetPassword">保存</KButton>
      </template>
    </KSheet>

    <!-- 调整配额 -->
    <KSheet :open="Boolean(quotaTarget)" :title="`调整配额 · ${quotaTarget?.username ?? ''}`" @update:open="(v) => { if (!v) quotaTarget = null }">
      <div class="space-y-3">
        <KSelect v-model="quotaForm.plan_tier" label="套餐" :options="TIER_OPTIONS" @update:model-value="(v) => { if (typeof v === 'string') quotaForm.plan_tier = v }" />
        <div class="grid grid-cols-2 gap-3">
          <KInput v-model="quotaForm.daily_extract_limit" label="日抽取上限" type="number" />
          <KInput v-model="quotaForm.monthly_extract_limit" label="月抽取上限" type="number" />
          <KInput v-model="quotaForm.daily_chat_limit" label="日对话上限" type="number" />
          <KInput v-model="quotaForm.monthly_chat_limit" label="月对话上限" type="number" />
        </div>
        <KInput v-model="quotaForm.monthly_asr_minutes_limit" label="月语音上限（分）" type="number" />
      </div>
      <template #footer>
        <KButton variant="line" class="flex-1" @click="quotaTarget = null">取消</KButton>
        <KButton variant="primary" class="flex-1" :loading="savingQuota" @click="saveQuota">保存</KButton>
      </template>
    </KSheet>
  </div>
</template>

<style scoped>
.ops-wrap {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.ops-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.ops-pill {
  min-height: 34px;
  padding: 0 11px;
  border-radius: var(--radius-pill, 9999px);
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-grouped, #efeff4);
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}

.ops-pill.active {
  background: var(--accent-soft, rgba(0, 122, 255, 0.12));
  border-color: var(--accent, #007aff);
  color: var(--accent, #007aff);
  font-weight: 600;
}

.ops-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.ops-head-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.ops-kv-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.ops-kv {
  padding: 12px;
  border-radius: var(--radius-sm, 10px);
  background: var(--bg-grouped, #efeff4);
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.ops-kv strong {
  font-size: 18px;
  color: var(--text-primary, #1d1d1f);
}

.ops-note,
.ops-sub {
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.ops-error {
  padding: 10px 12px;
  border-radius: var(--radius-sm, 10px);
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  color: var(--semantic-urgent, #b3322a);
  font-size: 13px;
}

.ops-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 16px 0;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  font-size: 13px;
}

.ops-table-wrap {
  overflow-x: auto;
}

.ops-table {
  width: 100%;
  min-width: 420px;
  border-collapse: collapse;
  font-size: 12.5px;
}

.ops-table th {
  padding: 8px;
  text-align: left;
  font-size: 11px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
}

.ops-table td {
  padding: 9px 8px;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  color: var(--text-primary, #1d1d1f);
}

.ops-link {
  background: none;
  border: none;
  color: var(--accent, #007aff);
  font-size: 12.5px;
  cursor: pointer;
  margin-left: 8px;
}

.ops-link.is-danger {
  color: var(--semantic-urgent, #b3322a);
}

.ops-invite-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  align-items: end;
}

.ops-dl {
  margin: 0;
  display: flex;
  flex-direction: column;
}

.ops-dl > div {
  display: flex;
  justify-content: space-between;
  padding: 9px 0;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  font-size: 13px;
}

.ops-dl dt {
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.ops-dl dd {
  margin: 0;
  color: var(--text-primary, #1d1d1f);
}

.ops-pager {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.ops-pager-btns {
  display: flex;
  gap: 6px;
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 11.5px;
}
</style>
