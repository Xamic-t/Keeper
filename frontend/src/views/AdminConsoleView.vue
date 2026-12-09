<script setup lang="ts">
/**
 * 管理后台（仅 owner）。2026-11-03 重做。
 *
 * 之前的问题（用户原话）：「账号管理不该和设置混在一起，应该是一个管理员后台」。
 * 所以这次不是给旧页面加几个数字，而是**换形态**：
 *   · 独立页面 /admin，有自己的侧边栏，不再挂在业务菜单里（业务菜单里那个「账号」已删）
 *   · 同一个登录页进来，是 owner 就有入口；不是 owner 直接踢回业务首页
 *   · 四个页签：概览 / 账号 / 行为 / 系统
 *   · 「行为」是新增能力：每个账号用了多少（人数/事实/待办/往来/提醒/投喂/对话）
 *
 * 刻意的边界：后台只显示**数量**，不显示任何人的内容。
 * 想看内容得登录那个账号——管理员的权力止于"知道有没有在用"。
 */

import { computed, h, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NDataTable,
  NInput,
  NSelect,
  NSpin,
  NTabPane,
  NTabs,
  type DataTableColumns,
} from 'naive-ui'

import { api } from '@/api/client'
import type { AdminAuditLog, AdminOverview, AdminUserOut, AdminUserStats } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import {
  formatNumber,
  formatRelative,
  isEmptyAccount,
  roleLabel,
  statusLabel,
} from '@/lib/adminFormat'

const router = useRouter()
const auth = useAuthStore()

type Tab = 'overview' | 'accounts' | 'behavior' | 'system' | 'audit'
const tab = ref<Tab>('overview')

const TABS: { key: Tab; label: string; hint: string }[] = [
  { key: 'overview', label: '概览', hint: '系统与总量' },
  { key: 'accounts', label: '账号', hint: '建号 / 停用 / 重置密码' },
  { key: 'behavior', label: '行为', hint: '每个账号用了多少' },
  { key: 'system', label: '系统', hint: '版本与环境' },
  { key: 'audit', label: '审计', hint: '谁在什么时候改了什么' },
]

const ROLE_OPTIONS = [
  { label: '成员', value: 'member' },
  { label: '管理员', value: 'owner' },
]

const overview = ref<AdminOverview | null>(null)
const users = ref<AdminUserOut[]>([])
const loading = ref(true)
const error = ref('')
const message = ref('')
const health = ref<string>('')

const audits = ref<AdminAuditLog[]>([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditLoading = ref(false)

const form = ref({ username: '', displayName: '', password: '', role: 'member' })
const creating = ref(false)
const busyId = ref<number | null>(null)
const resetId = ref<number | null>(null)
const newPassword = ref('')

const behaviorRows = computed<AdminUserStats[]>(() => {
  const rows = overview.value?.users ?? []
  // 活跃的排前面，从没登录过的沉底（后台最该先看到"在用的人"）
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
  loading.value = false
}

const AUDIT_ACTIONS: Record<string, string> = {
  create_user: '建号',
  disable_user: '停用',
  enable_user: '启用',
  reset_password: '重置密码',
  update_role: '改角色',
  update_user: '改资料',
}

/** 审计页签按需拉取：只有点进来才请求，不拖慢概览首屏。 */
async function loadAudits() {
  auditLoading.value = true
  // 分页 total 在 meta 里，所以用 raw 拿整个信封（api.raw 对真实响应也生效）
  const raw = await guard(
    () =>
      api.get<{ data: AdminAuditLog[]; meta?: { total?: number } }>('/admin/audit-logs', {
        page: auditPage.value,
        size: 20,
        raw: true,
      }),
    '审计记录没取到',
  )
  if (raw) {
    audits.value = raw.data ?? []
    auditTotal.value = raw.meta?.total ?? 0
  }
  auditLoading.value = false
}

const auditColumns = computed<DataTableColumns<AdminAuditLog>>(() => [
  {
    title: '时间',
    key: 'created_at',
    width: 160,
    render: (row) => h('span', { class: 'text-ink-soft' }, formatRelative(row.created_at)),
  },
  {
    title: '动作',
    key: 'action',
    width: 110,
    render: (row) => h('span', {}, AUDIT_ACTIONS[row.action] ?? row.action),
  },
  { title: '操作人', key: 'actor_id', width: 90 },
  {
    title: '对象',
    key: 'target_id',
    render: (row) => h('span', { class: 'text-ink-soft' }, row.target_id ? `#${row.target_id}` : '—'),
  },
  {
    title: '摘要',
    key: 'detail',
    render: (row) => {
      // 只展示结构化摘要；后端保证这里不会有密码 / 令牌
      const entries = Object.entries(row.detail ?? {})
      if (!entries.length) return h('span', { class: 'text-ink-soft' }, '—')
      return h(
        'span',
        { class: 'text-xs text-ink-soft' },
        entries.map(([key, value]) => `${key}=${String(value)}`).join(' · '),
      )
    },
  },
])

async function createUser() {
  if (creating.value) return
  error.value = ''
  message.value = ''
  if (!form.value.username.trim() || form.value.password.length < 8) {
    error.value = '登录名必填，初始密码至少 8 位'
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
    message.value = '账号已创建'
    await loadAll()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '建号失败'
  } finally {
    creating.value = false
  }
}

async function toggleActive(user: AdminUserOut) {
  busyId.value = user.id
  error.value = ''
  message.value = ''
  try {
    await api.patch(`/admin/users/${user.id}`, { is_active: !user.is_active })
    message.value = user.is_active ? `已停用 ${user.username}` : `已启用 ${user.username}`
    await loadAll()
  } catch (err) {
    error.value = err instanceof Error ? err.message : '改状态失败'
  } finally {
    busyId.value = null
  }
}

async function resetPassword(user: AdminUserOut) {
  if (newPassword.value.length < 8) {
    error.value = '新密码至少 8 位'
    return
  }
  busyId.value = user.id
  error.value = ''
  try {
    await api.patch(`/admin/users/${user.id}`, { password: newPassword.value })
    message.value = `${user.username} 的密码已重置`
    resetId.value = null
    newPassword.value = ''
  } catch (err) {
    error.value = err instanceof Error ? err.message : '重置失败'
  } finally {
    busyId.value = null
  }
}

function backToApp() {
  // G2（docs/50）：owner 从后台显式切回业务应用，落在首页（对话）而不是今日
  router.push({ name: 'assistant' })
}

async function signOut() {
  await auth.logout()
  router.push({ name: 'login' })
}

/** NTabs 的 value 是 string | number | null，桥接回 tab 的 Tab 联合类型。 */
function onTabChange(value: string | number | null) {
  if (typeof value !== 'string') return
  tab.value = value as Tab
  if (tab.value === 'audit' && !audits.value.length) void loadAudits()
}

/**
 * 账号表列定义。resetId / busyId / newPassword 是行内编辑态：
 * 在 computed getter 里显式读取它们，变化时 columns 引用才会跟着变，
 * NDataTable 才会重渲染操作单元格（含受控的 NInput）。
 */
const accountColumns = computed<DataTableColumns<AdminUserOut>>(() => {
  const editing = resetId.value
  const busy = busyId.value
  const pwd = newPassword.value
  return [
    {
      title: '账号',
      key: 'username',
      render(row) {
        return h('div', {}, [
          h('div', {}, row.display_name || row.username),
          h('div', { class: 'text-xs text-ink-soft' }, row.username),
        ])
      },
    },
    {
      title: '角色',
      key: 'role',
      render: (row) => h('span', { class: 'text-ink-soft' }, roleLabel(row.role)),
    },
    {
      title: '状态',
      key: 'status',
      render: (row) =>
        h('span', { class: row.is_active ? '' : 'text-ink-soft' }, statusLabel(row.is_active)),
    },
    {
      title: '最后登录',
      key: 'last_login_at',
      render: (row) => h('span', { class: 'text-ink-soft' }, formatRelative(row.last_login_at)),
    },
    {
      title: '创建',
      key: 'created_at',
      render: (row) => h('span', { class: 'text-xs text-ink-soft' }, formatRelative(row.created_at)),
    },
    {
      title: '操作',
      key: 'actions',
      align: 'right',
      render(row) {
        if (editing === row.id) {
          return h('div', { class: 'flex items-center justify-end gap-2' }, [
            h(NInput, {
              value: pwd,
              type: 'password',
              placeholder: '新密码 ≥8 位',
              class: 'w-36',
              'onUpdate:value': (value: string) => { newPassword.value = value },
            }),
            h(
              NButton,
              {
                quaternary: true,
                size: 'tiny',
                disabled: busy === row.id,
                onClick: () => resetPassword(row),
              },
              { default: () => '保存' },
            ),
            h(
              NButton,
              {
                quaternary: true,
                size: 'tiny',
                onClick: () => { resetId.value = null },
              },
              { default: () => '取消' },
            ),
          ])
        }
        return h('div', { class: 'flex items-center justify-end gap-2' }, [
          h(
            NButton,
            {
              quaternary: true,
              size: 'tiny',
              onClick: () => { resetId.value = row.id },
            },
            { default: () => '重置密码' },
          ),
          h(
            NButton,
            {
              quaternary: true,
              size: 'tiny',
              disabled: busy === row.id,
              onClick: () => toggleActive(row),
            },
            { default: () => (row.is_active ? '停用' : '启用') },
          ),
        ])
      },
    },
  ]
})

const behaviorColumns: DataTableColumns<AdminUserStats> = [
  {
    title: '账号',
    key: 'username',
    render(row) {
      return h('span', {}, [
        row.username,
        row.is_active ? null : h('span', { class: 'ml-1 text-xs text-ink-soft' }, '（停用）'),
      ])
    },
  },
  { title: '联系人', key: 'persons', align: 'right', render: (row) => formatNumber(row.persons) },
  { title: '事实', key: 'facts', align: 'right', render: (row) => formatNumber(row.facts) },
  {
    title: '待确认',
    key: 'pending_confirmations',
    align: 'right',
    render: (row) => formatNumber(row.pending_confirmations),
  },
  { title: '待办', key: 'todos_open', align: 'right', render: (row) => formatNumber(row.todos_open) },
  { title: '往来', key: 'ledger', align: 'right', render: (row) => formatNumber(row.ledger) },
  {
    title: '提醒已发',
    key: 'reminders_sent',
    align: 'right',
    render: (row) => formatNumber(row.reminders_sent),
  },
  { title: '投喂', key: 'raw_inputs', align: 'right', render: (row) => formatNumber(row.raw_inputs) },
  {
    title: '对话',
    key: 'chat_messages',
    align: 'right',
    render: (row) => formatNumber(row.chat_messages),
  },
  {
    title: '最近活跃',
    key: 'last_active_at',
    render: (row) => h('span', { class: 'text-xs text-ink-soft' }, formatRelative(row.last_active_at)),
  },
]

onMounted(loadAll)
</script>

<template>
  <div class="min-h-screen bg-bg text-ink">
    <div class="flex min-h-screen">
      <!-- 后台自己的侧边栏：和业务菜单彻底分开 -->
      <aside
        class="hidden w-56 shrink-0 flex-col border-r border-border bg-bg-alt/70 px-3 py-6 lg:flex"
      >
        <div class="px-2">
          <div class="text-xs tracking-[0.2em] text-ink-soft">KEEPER</div>
          <div class="mt-1 text-lg font-semibold">管理后台</div>
        </div>

        <nav class="mt-7 flex flex-col gap-1">
          <NButton
            v-for="item in TABS"
            :key="item.key"
            quaternary
            class="h-auto justify-start rounded-xl px-3 py-2 text-left text-sm transition hover:bg-surface"
            :class="tab === item.key ? 'bg-surface font-medium shadow-sm' : 'text-ink-soft'"
            @click="tab = item.key"
          >
            <span class="flex flex-col items-start">
              <span>{{ item.label }}</span>
              <span class="mt-0.5 text-[11px] text-ink-soft">{{ item.hint }}</span>
            </span>
          </NButton>
        </nav>

        <div class="mt-auto space-y-2 px-2 pt-6 text-sm">
          <div class="text-xs text-ink-soft">{{ auth.user?.display_name || auth.user?.username }}</div>
          <NButton quaternary class="block text-ink-soft hover:text-ink" @click="backToApp">
            进入业务应用
          </NButton>
          <NButton quaternary class="block text-ink-soft hover:text-ink" @click="signOut">
            退出登录
          </NButton>
        </div>
      </aside>

      <main class="min-w-0 flex-1 px-4 py-5 lg:px-10 lg:py-8">
        <!-- 手机：顶部标题 + 横向页签 -->
        <header class="mb-4 flex items-center justify-between lg:hidden">
          <div class="text-base font-semibold">管理后台</div>
          <div class="flex gap-3 text-sm">
            <NButton quaternary class="text-ink-soft" @click="backToApp">进入业务应用</NButton>
            <NButton quaternary class="text-ink-soft" @click="signOut">退出</NButton>
          </div>
        </header>
        <div class="mb-4 flex gap-2 overflow-x-auto lg:hidden">
          <NButton
            v-for="item in TABS"
            :key="item.key"
            quaternary
            size="tiny"
            class="shrink-0 rounded-full border border-border px-3 py-1 text-xs"
            :class="tab === item.key ? 'bg-surface font-medium' : 'text-ink-soft'"
            @click="tab = item.key"
          >
            {{ item.label }}
          </NButton>
        </div>

        <NAlert v-if="error" type="error" class="mb-3 rounded-xl bg-surface px-3 py-2 text-sm text-accent">
          {{ error }}
        </NAlert>
        <NAlert v-if="message" type="info" class="mb-3 rounded-xl bg-surface px-3 py-2 text-sm">
          {{ message }}
        </NAlert>
        <div v-if="loading" class="flex items-center gap-2 text-sm text-ink-soft">
          <NSpin size="small" /> 正在读数据…
        </div>

        <NTabs v-else-if="overview" :value="tab" type="line" @update:value="onTabChange">
          <!-- 概览 -->
          <NTabPane name="overview" tab="概览">
            <div class="space-y-5 pt-4">
              <div>
                <h1 class="text-xl font-semibold tracking-tight">概览</h1>
                <p class="text-xs text-ink-soft">系统与总量</p>
              </div>
              <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <div class="rounded-2xl border border-border bg-surface p-4">
                  <div class="text-xs text-ink-soft">账号</div>
                  <div class="mt-1 text-2xl font-semibold">{{ formatNumber(overview.accounts.total) }}</div>
                  <div class="mt-1 text-xs text-ink-soft">
                    管理员 {{ overview.accounts.owners }} · 停用 {{ overview.accounts.disabled }}
                  </div>
                </div>
                <div class="rounded-2xl border border-border bg-surface p-4">
                  <div class="text-xs text-ink-soft">联系人</div>
                  <div class="mt-1 text-2xl font-semibold">{{ formatNumber(overview.totals.persons) }}</div>
                  <div class="mt-1 text-xs text-ink-soft">全站合计</div>
                </div>
                <div class="rounded-2xl border border-border bg-surface p-4">
                  <div class="text-xs text-ink-soft">已确认事实</div>
                  <div class="mt-1 text-2xl font-semibold">{{ formatNumber(overview.totals.facts) }}</div>
                  <div class="mt-1 text-xs text-ink-soft">
                    待确认 {{ formatNumber(overview.totals.pending_confirmations) }}
                  </div>
                </div>
                <div class="rounded-2xl border border-border bg-surface p-4">
                  <div class="text-xs text-ink-soft">未完成待办</div>
                  <div class="mt-1 text-2xl font-semibold">{{ formatNumber(overview.totals.todos_open) }}</div>
                  <div class="mt-1 text-xs text-ink-soft">
                    投喂 {{ formatNumber(overview.totals.raw_inputs) }}
                  </div>
                </div>
              </div>

              <div class="rounded-2xl border border-border bg-surface p-4">
                <div class="text-sm font-medium">谁在用</div>
                <p v-if="emptyAccounts.length" class="mt-1 text-xs text-ink-soft">
                  有 {{ emptyAccounts.length }} 个账号建了但一条数据都没有：
                  {{ emptyAccounts.map((item) => item.username).join('、') }}
                </p>
                <ul class="mt-3 space-y-2">
                  <li
                    v-for="row in behaviorRows.slice(0, 5)"
                    :key="row.id ?? row.username"
                    class="flex items-center justify-between text-sm"
                  >
                    <span>
                      {{ row.username }}
                      <span class="ml-1 text-xs text-ink-soft">{{ roleLabel(row.role) }}</span>
                    </span>
                    <span class="text-xs text-ink-soft">{{ formatRelative(row.last_active_at) }}</span>
                  </li>
                </ul>
              </div>
            </div>
          </NTabPane>

          <!-- 账号 -->
          <NTabPane name="accounts" tab="账号">
            <div class="space-y-5 pt-4">
              <div>
                <h1 class="text-xl font-semibold tracking-tight">账号</h1>
                <p class="text-xs text-ink-soft">建号 / 停用 / 重置密码</p>
              </div>

              <div class="rounded-2xl border border-border bg-surface p-4">
                <div class="text-sm font-medium">新建账号</div>
                <p class="mt-1 text-xs text-ink-soft">
                  系统是邀请制，没有注册入口。初始密码必须由你指定，仓库里不留默认口令。
                </p>
                <div class="mt-3 grid gap-2 lg:grid-cols-4">
                  <NInput v-model:value="form.username" placeholder="登录名" />
                  <NInput v-model:value="form.displayName" placeholder="显示名（可空）" />
                  <NInput v-model:value="form.password" type="password" placeholder="初始密码 ≥8 位" />
                  <NSelect v-model:value="form.role" :options="ROLE_OPTIONS" />
                </div>
                <NButton
                  type="primary"
                  class="mt-3"
                  :disabled="creating"
                  :loading="creating"
                  @click="createUser"
                >
                  {{ creating ? '创建中…' : '创建' }}
                </NButton>
              </div>

              <NDataTable
                :columns="accountColumns"
                :data="users"
                :scroll-x="720"
                class="rounded-2xl"
              />
            </div>
          </NTabPane>

          <!-- 行为 -->
          <NTabPane name="behavior" tab="行为">
            <div class="space-y-4 pt-4">
              <div>
                <h1 class="text-xl font-semibold tracking-tight">用户行为</h1>
                <p class="text-xs text-ink-soft">每个账号用了多少</p>
              </div>
              <p class="text-xs text-ink-soft">
                只有数量，没有内容——想看某人记了什么，用他的账号登录。后台的边界到此为止。
              </p>
              <NDataTable
                :columns="behaviorColumns"
                :data="behaviorRows"
                :scroll-x="860"
                class="rounded-2xl"
              />
            </div>
          </NTabPane>

          <!-- 系统 -->
          <NTabPane name="system" tab="系统">
            <div class="space-y-4 pt-4">
              <div>
                <h1 class="text-xl font-semibold tracking-tight">系统</h1>
                <p class="text-xs text-ink-soft">版本与环境</p>
              </div>
              <div class="grid gap-3 lg:grid-cols-2">
                <div class="rounded-2xl border border-border bg-surface p-4 text-sm">
                  <div class="mb-2 font-medium">运行环境</div>
                  <dl class="space-y-1 text-ink-soft">
                    <div class="flex justify-between"><dt>环境</dt><dd>{{ overview.system.app_env }}</dd></div>
                    <div class="flex justify-between"><dt>版本</dt><dd>{{ overview.system.app_version }}</dd></div>
                    <div class="flex justify-between"><dt>业务日期</dt><dd>{{ overview.system.today }}</dd></div>
                    <div class="flex justify-between"><dt>数据库</dt><dd>{{ health }}</dd></div>
                  </dl>
                </div>
                <div class="rounded-2xl border border-border bg-surface p-4 text-sm">
                  <div class="mb-2 font-medium">数据库迁移</div>
                  <p class="text-ink-soft">
                    当前版本 <span class="text-ink">{{ overview.system.migration || '未知' }}</span>
                  </p>
                  <p class="mt-2 text-xs text-ink-soft">
                    部署或升级后先看这里：和代码里的迁移不一致，说明升级没跑完。
                  </p>
                </div>
              </div>
            </div>
          </NTabPane>

          <!-- 审计（D-8） -->
          <NTabPane name="audit" tab="审计">
            <div class="space-y-4 pt-4">
              <div>
                <h1 class="text-xl font-semibold tracking-tight">审计</h1>
                <p class="text-xs text-ink-soft">谁在什么时候对谁做了什么（只记摘要，不记密码）</p>
              </div>
              <NDataTable
                :columns="auditColumns"
                :data="audits"
                :loading="auditLoading"
                :scroll-x="720"
                class="rounded-2xl"
              />
              <div class="flex items-center justify-between text-xs text-ink-soft">
                <span>共 {{ auditTotal }} 条</span>
                <div class="flex gap-2">
                  <NButton
                    size="tiny"
                    :disabled="auditPage <= 1 || auditLoading"
                    @click="auditPage -= 1; loadAudits()"
                  >
                    上一页
                  </NButton>
                  <NButton
                    size="tiny"
                    :disabled="auditPage * 20 >= auditTotal || auditLoading"
                    @click="auditPage += 1; loadAudits()"
                  >
                    下一页
                  </NButton>
                </div>
              </div>
            </div>
          </NTabPane>
        </NTabs>
      </main>
    </div>
  </div>
</template>
