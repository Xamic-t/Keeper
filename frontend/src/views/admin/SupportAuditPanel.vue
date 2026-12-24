<script setup lang="ts">
/**
 * ④ 24h 只读排障与审计面板。
 * 强制红线：零 BYPASSRLS、引擎层 SET TRANSACTION READ ONLY、每次排障查阅强写审计日志。
 */
import { computed, onMounted, ref } from 'vue'

import {
  fetchSupportAuditLogs,
  fetchSupportGrantsWithMeta,
  inspectUserReadonly,
} from '@/api/adminHub'
import type { SupportGrantEntry, SupportInspectResult } from '@/api/adminTypes'
import type { AdminAuditLog, AdminUserOut } from '@/api/types'
import SupportInspectBanner from '@/components/admin/SupportInspectBanner.vue'
import SupportInspectDrawer from '@/components/admin/SupportInspectDrawer.vue'
import {
  auditActionLabel,
  formatDateTime,
  formatRelative,
  formatTtlCountdown,
} from '@/lib/adminFormat'
import { KBadge, KSpinner, useToast } from '@/ui'

defineProps<{
  users?: AdminUserOut[]
}>()

const toast = useToast()

const grants = ref<SupportGrantEntry[]>([])
const grantsLoading = ref(true)
const grantsError = ref('')

const auditLogs = ref<AdminAuditLog[]>([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditLoading = ref(true)

const targetUserIdInput = ref('')
const inspectReason = ref('')
const inspecting = ref(false)
const inspectResult = ref<SupportInspectResult | null>(null)
const inspectRemaining = ref('')
const drawerOpen = ref(false)
const lastConsentMode = ref<boolean | null>(null)

const consentModeLabel = computed(() => {
  if (lastConsentMode.value === true) return '强制用户授权模式（开启）'
  if (lastConsentMode.value === false) return '内测免确认模式（关闭，仍强写审计）'
  return '由服务端 SUPPORT_REQUIRE_USER_CONSENT 控制'
})

async function loadGrants() {
  grantsLoading.value = true
  grantsError.value = ''
  try {
    const res = await fetchSupportGrantsWithMeta()
    grants.value = res.data ?? []
    if (typeof res.meta?.consent_required === 'boolean') {
      lastConsentMode.value = res.meta.consent_required
    } else if (grants.value.length > 0) {
      lastConsentMode.value = grants.value[0].consent_required
    }
  } catch (err) {
    grantsError.value = err instanceof Error ? err.message : '授权列表加载失败'
  } finally {
    grantsLoading.value = false
  }
}

async function loadAudits() {
  auditLoading.value = true
  try {
    const res = await fetchSupportAuditLogs({ page: auditPage.value, size: 20 })
    auditLogs.value = res.data ?? []
    auditTotal.value = res.meta?.total ?? auditLogs.value.length
  } catch {
    auditLogs.value = []
  } finally {
    auditLoading.value = false
  }
}

async function runInspect(targetId: number, remainingText = '') {
  if (inspecting.value || !Number.isFinite(targetId) || targetId <= 0) return
  inspecting.value = true
  try {
    const res = await inspectUserReadonly(targetId, {
      reason: inspectReason.value.trim() || null,
      limit: 20,
    })
    lastConsentMode.value = res.consent_required
    inspectResult.value = res
    inspectRemaining.value = remainingText
    drawerOpen.value = true
    toast.success(`已进入只读排障（${res.username}），本次查阅已写入审计日志`)
    void loadAudits()
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '无法进入只读排障（可能未获用户 24h 授权）')
  } finally {
    inspecting.value = false
  }
}

function submitManualInspect() {
  const parsed = Number.parseInt(targetUserIdInput.value, 10)
  if (!Number.isFinite(parsed) || parsed <= 0) {
    toast.error('请选择或输入有效的目标租户 ID')
    return
  }
  const grant = grants.value.find((g) => g.user_id === parsed)
  const rem = grant ? formatTtlCountdown(grant.grant.expires_at).label : ''
  void runInspect(parsed, rem)
}

function formatDetailSummary(detail: Record<string, unknown> | undefined): string {
  if (!detail) return '—'
  const parts: string[] = []
  if (detail.grant_id) parts.push(`grant#${String(detail.grant_id)}`)
  if (detail.readonly_tx === true) parts.push('READ ONLY')
  if (detail.reason) parts.push(`原因：${String(detail.reason)}`)
  if (Array.isArray(detail.modules)) parts.push(`模块：${detail.modules.join(',')}`)
  return parts.length ? parts.join(' · ') : '—'
}

onMounted(() => {
  void loadGrants()
  void loadAudits()
})
</script>

<template>
  <section class="panel-stack" data-testid="support-audit-panel">
    <SupportInspectBanner />

    <!-- 模式与发起排障 -->
    <div class="surface-card">
      <div class="card-head">
        <div>
          <h2 class="card-title">只读排障控制台</h2>
          <p class="card-sub">
            SUPPORT_REQUIRE_USER_CONSENT：<strong>{{ consentModeLabel }}</strong>
          </p>
        </div>
        <button type="button" class="btn-secondary" :disabled="grantsLoading" @click="loadGrants">
          刷新授权
        </button>
      </div>

      <div class="inspect-form">
        <label class="field-label">
          <span>目标租户 ID</span>
          <input
            v-model="targetUserIdInput"
            list="admin-user-id-list"
            type="number"
            min="1"
            placeholder="输入或从列表中选择 user_id"
            class="hig-input"
          />
          <datalist v-if="users?.length" id="admin-user-id-list">
            <option v-for="u in users" :key="u.id" :value="u.id">
              #{{ u.id }} {{ u.username }} {{ u.display_name ? `(${u.display_name})` : '' }}
            </option>
          </datalist>
        </label>
        <label class="field-label field-reason">
          <span>排障原因（写入审计）</span>
          <input
            v-model="inspectReason"
            type="text"
            maxlength="120"
            placeholder="如：排查某次投喂抽取失败原因"
            class="hig-input"
          />
        </label>
        <button
          type="button"
          class="btn-primary"
          :disabled="inspecting"
          data-testid="support-inspect-submit"
          @click="submitManualInspect"
        >
          {{ inspecting ? '查阅中…' : '只读查看诊断' }}
        </button>
      </div>
    </div>

    <!-- 有效 24h 授权列表 -->
    <div class="surface-card">
      <div class="card-head">
        <div>
          <h2 class="card-title">当前有效 24h 协助授权</h2>
          <p class="card-sub">仅列出用户主动开启且未过期、未撤销的授权窗口</p>
        </div>
        <KBadge :tone="grants.length > 0 ? 'ochre' : 'mute'">{{ grants.length }} 条有效</KBadge>
      </div>

      <div v-if="grantsError" class="error-bar" role="alert">{{ grantsError }}</div>
      <div v-else-if="grantsLoading" class="loading-row">
        <KSpinner size="sm" />
        <span>读取有效授权中…</span>
      </div>
      <div v-else-if="!grants.length" class="empty-inline">
        当前没有租户处于 24h 授权窗口内
      </div>
      <div v-else class="table-scroll">
        <table class="hig-table">
          <thead>
            <tr>
              <th>租户</th>
              <th>授权范围</th>
              <th>剩余时长</th>
              <th>备注</th>
              <th>上次查阅</th>
              <th class="text-right">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="g in grants" :key="g.grant.id">
              <td>
                <div class="cell-primary">{{ g.display_name || g.username }}</div>
                <div class="cell-sub num">#{{ g.user_id }} · {{ g.username }}</div>
              </td>
              <td class="mono">{{ g.grant.scope }}</td>
              <td class="num">
                <KBadge :tone="formatTtlCountdown(g.grant.expires_at).urgent ? 'ochre' : 'moss'">
                  {{ formatTtlCountdown(g.grant.expires_at).label }}
                </KBadge>
              </td>
              <td class="cell-mute">{{ g.grant.note || '—' }}</td>
              <td class="num cell-mute">{{ formatRelative(g.grant.last_inspected_at) }}</td>
              <td class="text-right">
                <button
                  type="button"
                  class="link-btn"
                  :disabled="inspecting"
                  @click="runInspect(g.user_id, formatTtlCountdown(g.grant.expires_at).label)"
                >
                  只读排障 ›
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 不可篡改审计时间线 -->
    <div class="surface-card">
      <div class="card-head">
        <div>
          <h2 class="card-title">排障审计时间线（admin_audit_logs）</h2>
          <p class="card-sub">每次 support_inspect 均强制写入，不可删除或篡改</p>
        </div>
        <button type="button" class="btn-secondary" :disabled="auditLoading" @click="loadAudits">
          刷新审计
        </button>
      </div>

      <div v-if="auditLoading && !auditLogs.length" class="loading-row">
        <KSpinner size="sm" />
        <span>加载审计记录…</span>
      </div>
      <div v-else-if="!auditLogs.length" class="empty-inline">暂无只读排障查阅记录</div>
      <div v-else class="timeline">
        <div v-for="log in auditLogs" :key="log.id" class="timeline-row">
          <div class="timeline-dot" />
          <div class="timeline-content">
            <div class="timeline-head">
              <span class="timeline-action">{{ auditActionLabel(log.action) }}</span>
              <span class="num timeline-ids">操作人 #{{ log.actor_id }} → 租户 #{{ log.target_id ?? '—' }}</span>
              <span class="num timeline-time">{{ formatDateTime(log.created_at) }}</span>
            </div>
            <div class="timeline-detail mono">{{ formatDetailSummary(log.detail) }}</div>
          </div>
        </div>
      </div>

      <div v-if="auditTotal > 20" class="pager">
        <span class="num pager-info">共 {{ auditTotal }} 条</span>
        <div class="pager-btns">
          <button
            type="button"
            class="btn-secondary"
            :disabled="auditPage <= 1 || auditLoading"
            @click="auditPage -= 1; loadAudits()"
          >
            上一页
          </button>
          <button
            type="button"
            class="btn-secondary"
            :disabled="auditPage * 20 >= auditTotal || auditLoading"
            @click="auditPage += 1; loadAudits()"
          >
            下一页
          </button>
        </div>
      </div>
    </div>

    <SupportInspectDrawer
      :open="drawerOpen"
      :result="inspectResult"
      :remaining-label="inspectRemaining"
      @update:open="(v) => { drawerOpen = v }"
    />
  </section>
</template>

<style scoped>
.panel-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.surface-card {
  background: var(--bg-surface, #ffffff);
  border-radius: var(--radius-lg, 16px);
  padding: 16px 18px;
  box-shadow: var(--shadow-card, 0 1px 2px rgba(0, 0, 0, 0.03), 0 0 0 0.5px rgba(60, 60, 67, 0.12));
}

.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 12px;
}

.card-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.card-sub {
  margin: 2px 0 0;
  font-size: 12.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.card-sub strong {
  color: var(--text-primary, #1d1d1f);
  font-weight: 600;
}

.inspect-form {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.field-label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  flex: 0 1 190px;
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.field-reason {
  flex: 1 1 260px;
}

.hig-input {
  min-height: 44px;
  padding: 0 12px;
  border-radius: var(--radius-sm, 10px);
  border: 0.5px solid var(--border-strong, rgba(60, 60, 67, 0.22));
  background: var(--bg-grouped, #efeff4);
  color: var(--text-primary, #1d1d1f);
  font-size: 13.5px;
  outline: none;
}

.hig-input:focus {
  border-color: var(--accent, #007aff);
  background: var(--bg-surface, #ffffff);
}

.btn-primary,
.btn-secondary {
  min-height: 44px;
  padding: 0 16px;
  border-radius: var(--radius-sm, 10px);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.btn-primary {
  border: none;
  background: var(--accent, #007aff);
  color: var(--text-on-accent, #ffffff);
}

.btn-secondary {
  min-height: 36px;
  padding: 0 12px;
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-primary, #1d1d1f);
  font-weight: 500;
}

.btn-primary:disabled,
.btn-secondary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.error-bar {
  padding: 10px 14px;
  border-radius: var(--radius-md, 12px);
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  color: var(--semantic-urgent, #b3322a);
  font-size: 13px;
}

.loading-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 16px 0;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  font-size: 13.5px;
}

.empty-inline {
  padding: 16px 0;
  font-size: 13px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.table-scroll {
  overflow-x: auto;
}

.hig-table {
  width: 100%;
  min-width: 640px;
  border-collapse: collapse;
  font-size: 13px;
}

.hig-table th {
  padding: 9px 10px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  text-align: left;
  white-space: nowrap;
}

.hig-table td {
  padding: 11px 10px;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
  color: var(--text-primary, #1d1d1f);
}

.hig-table tbody tr:last-child td {
  border-bottom: none;
}

.cell-primary {
  font-weight: 600;
}

.cell-sub {
  font-size: 11.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.cell-mute {
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.link-btn {
  min-height: 32px;
  padding: 0 8px;
  border: none;
  background: transparent;
  color: var(--accent, #007aff);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.timeline {
  display: flex;
  flex-direction: column;
}

.timeline-row {
  display: flex;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 0.5px solid var(--border-subtle, rgba(60, 60, 67, 0.08));
}

.timeline-row:last-child {
  border-bottom: none;
}

.timeline-dot {
  width: 8px;
  height: 8px;
  border-radius: 9999px;
  background: var(--semantic-warning, #b25e09);
  margin-top: 6px;
  flex-shrink: 0;
}

.timeline-content {
  flex: 1;
  min-width: 0;
}

.timeline-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.timeline-action {
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.timeline-ids {
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  font-size: 12px;
}

.timeline-time {
  margin-left: auto;
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.timeline-detail {
  margin-top: 3px;
  font-size: 12px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 12px;
}

.pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 12px;
}

.pager-info {
  font-size: 12.5px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.pager-btns {
  display: flex;
  gap: 8px;
}
</style>
