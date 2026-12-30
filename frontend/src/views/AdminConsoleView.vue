<script setup lang="ts">
/**
 * Keeper v1.1.0 · 管理后台（仅 Owner）。
 * Apple HIG 极简 4 大中台控制台：
 *   ① 数据中台（零隐私聚合 / 成本 & Cache / Prompt 只读真源）
 *   ② 评测中台（多维组件 Diff / 四象限 / HITL 签核 / MD·CSV·JSON 导出）
 *   ③ Bad Case 脱敏池（30d TTL / 升格回归集 / 忽略）
 *   ④ 24h 只读排障与审计（READ ONLY + 强审计）
 * 既有系统运维（概览/账号/配额/邀请码/系统/全量审计）收敛至右上角「运维管理」抽屉，零功能丢失。
 */
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { fetchAdminUsers } from '@/api/adminHub'
import type { AdminUserOut } from '@/api/types'
import { BRAND_NAME_ZH } from '@/config/brand'
import { useAuthStore } from '@/stores/auth'
import { useThemeStore } from '@/stores/theme'
import { KIcon, KSegmented, KSheet, type SegmentedOption } from '@/ui'
import BadCasePoolPanel from '@/views/admin/BadCasePoolPanel.vue'
import DataHubPanel from '@/views/admin/DataHubPanel.vue'
import EvalHubPanel from '@/views/admin/EvalHubPanel.vue'
import LegacyOpsPanel from '@/views/admin/LegacyOpsPanel.vue'
import MeteringQuotaPanel from '@/views/admin/MeteringQuotaPanel.vue'
import SloHealthPanel from '@/views/admin/SloHealthPanel.vue'
import SupportAuditPanel from '@/views/admin/SupportAuditPanel.vue'

const router = useRouter()
const auth = useAuthStore()
const theme = useThemeStore()

type HubKey = 'data-hub' | 'eval-hub' | 'bad-cases' | 'support-audit' | 'slo' | 'metering'
const activeHub = ref<HubKey>('data-hub')

const HUB_OPTIONS: SegmentedOption[] = [
  { label: '数据中台', value: 'data-hub' },
  { label: '评测中台', value: 'eval-hub' },
  { label: 'Bad Case 池', value: 'bad-cases' },
  { label: '排障与审计', value: 'support-audit' },
  { label: 'SLO 健康', value: 'slo' },
  { label: '用量与配额', value: 'metering' },
]

const HUB_META: Record<HubKey, { title: string; subtitle: string }> = {
  'data-hub': {
    title: '数据中台',
    subtitle: '零隐私跨租户聚合 · 成本与 Prompt Cache · Git 只读真源',
  },
  'eval-hub': {
    title: '评测中台',
    subtitle: '7 大黄金套件 · 多维组件矩阵 Diff · HITL 签核与导出',
  },
  'bad-cases': {
    title: 'Bad Case 脱敏池',
    subtitle: '服务端确定性脱敏 · 30 天 TTL · 一键升格回归集',
  },
  'support-audit': {
    title: '排障与审计',
    subtitle: '24 小时用户授权窗口 · READ ONLY 事务 · 不可篡改审计',
  },
  slo: {
    title: 'SLO 健康',
    subtitle: 'API / LLM 分位延迟 · 队列深度 · PostgreSQL 表索引健康',
  },
  metering: {
    title: '用量与配额',
    subtitle: '滑动窗实时计量 · Prompt Cache 命中率 · 软预警与硬熔断阈值热配置',
  },
}

const opsDrawerOpen = ref(false)
const usersCache = ref<AdminUserOut[]>([])

const currentMeta = computed(() => HUB_META[activeHub.value])
const isDark = computed(() => theme.resolvedTheme === 'dark')

function toggleTheme() {
  theme.setMode(isDark.value ? 'light' : 'dark')
}

function onHubChange(val: string) {
  if (
    val === 'data-hub' ||
    val === 'eval-hub' ||
    val === 'bad-cases' ||
    val === 'support-audit' ||
    val === 'slo' ||
    val === 'metering'
  ) {
    activeHub.value = val
  }
}

function backToApp() {
  void router.push({ name: 'assistant' })
}

async function signOut() {
  await auth.logout()
  void router.push({ name: 'login' })
}

onMounted(async () => {
  try {
    usersCache.value = await fetchAdminUsers()
  } catch {
    usersCache.value = []
  }
})
</script>

<template>
  <div class="admin-shell">
    <!-- 磨砂顶栏（Apple HIG Chrome） -->
    <header class="admin-chrome">
      <div class="admin-chrome-inner">
        <div class="brand-row">
          <KIcon name="shield" :size="16" class="brand-icon" />
          <span class="brand-name">{{ BRAND_NAME_ZH }} 中台</span>
          <span class="brand-owner hidden sm:inline">
            · {{ auth.user?.display_name || auth.user?.username }}
          </span>
        </div>

        <div class="chrome-actions">
          <button
            type="button"
            class="chrome-btn"
            data-testid="admin-open-ops-btn"
            @click="opsDrawerOpen = true"
          >
            <KIcon name="gear" :size="15" />
            <span class="hidden sm:inline">运维管理</span>
          </button>

          <button
            type="button"
            class="chrome-icon-btn"
            :aria-label="isDark ? '切换到浅色模式' : '切换到深色模式'"
            :title="isDark ? '切换到浅色模式' : '切换到深色模式'"
            data-testid="admin-theme-toggle"
            @click="toggleTheme"
          >
            <!-- 太阳 / 月亮极简线性图标 -->
            <svg v-if="isDark" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="4.5" />
              <path d="M12 2.5v2.2M12 19.3v2.2M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.9 19.1l1.6-1.6M17.5 6.5l1.6-1.6" />
            </svg>
            <svg v-else width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5a8.5 8.5 0 1 0 11 11z" />
            </svg>
          </button>

          <button type="button" class="chrome-btn" @click="backToApp">
            ← 返回应用
          </button>

          <button type="button" class="chrome-btn chrome-mute hidden sm:inline-flex" @click="signOut">
            退出
          </button>
        </div>
      </div>
    </header>

    <!-- 主内容区 -->
    <main class="admin-main">
      <div class="hero-row">
        <div>
          <h1 class="hero-title">{{ currentMeta.title }}</h1>
          <p class="hero-sub">{{ currentMeta.subtitle }}</p>
        </div>
        <div class="seg-scroll">
          <KSegmented
            :model-value="activeHub"
            :options="HUB_OPTIONS"
            data-testid="admin-hub-segmented"
            @update:model-value="onHubChange"
          />
        </div>
      </div>

      <DataHubPanel v-if="activeHub === 'data-hub'" />
      <EvalHubPanel v-else-if="activeHub === 'eval-hub'" />
      <BadCasePoolPanel v-else-if="activeHub === 'bad-cases'" />
      <SloHealthPanel v-else-if="activeHub === 'slo'" />
      <MeteringQuotaPanel v-else-if="activeHub === 'metering'" />
      <SupportAuditPanel v-else :users="usersCache" />
    </main>

    <!-- 既有系统运维管理抽屉（概览/账号/配额/邀请码/系统健康/全量审计） -->
    <KSheet
      v-model:open="opsDrawerOpen"
      title="系统运维管理"
      description="账号、商业配额、邀请码、队列健康与全量操作审计"
    >
      <LegacyOpsPanel @users-loaded="(list) => { usersCache = list }" />
    </KSheet>
  </div>
</template>

<style scoped>
.admin-shell {
  min-height: 100dvh;
  background: var(--bg-canvas, #f5f5f7);
  color: var(--text-primary, #1d1d1f);
}

.admin-chrome {
  position: sticky;
  top: 0;
  z-index: 30;
  background: var(--bg-chrome, rgba(245, 245, 247, 0.78));
  backdrop-filter: var(--blur-chrome, saturate(180%) blur(20px));
  -webkit-backdrop-filter: var(--blur-chrome, saturate(180%) blur(20px));
  border-bottom: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
}

.admin-chrome-inner {
  max-width: 1240px;
  margin: 0 auto;
  padding: 6px 16px;
  min-height: 52px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.brand-row {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.brand-icon {
  color: var(--accent, #007aff);
  flex-shrink: 0;
}

.brand-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
  white-space: nowrap;
}

.brand-owner {
  font-size: 13px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chrome-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}

.chrome-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 44px;
  padding: 0 10px;
  border: none;
  border-radius: var(--radius-sm, 10px);
  background: transparent;
  color: var(--text-primary, #1d1d1f);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}

.chrome-btn:hover,
.chrome-icon-btn:hover {
  background: var(--semantic-neutral-fill, rgba(120, 120, 128, 0.12));
}

.chrome-mute {
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.chrome-icon-btn {
  width: 44px;
  height: 44px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: var(--radius-sm, 10px);
  background: transparent;
  color: var(--text-primary, #1d1d1f);
  cursor: pointer;
}

.admin-main {
  max-width: 1240px;
  margin: 0 auto;
  padding: 20px 16px 56px;
}

@media (min-width: 768px) {
  .admin-chrome-inner,
  .admin-main {
    padding-left: 28px;
    padding-right: 28px;
  }

  .admin-main {
    padding-top: 28px;
  }
}

.hero-row {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-bottom: 20px;
}

@media (min-width: 900px) {
  .hero-row {
    flex-direction: row;
    align-items: flex-end;
    justify-content: space-between;
  }
}

.hero-title {
  margin: 0;
  font-size: 28px;
  font-weight: 700;
  line-height: 1.15;
  letter-spacing: -0.025em;
  color: var(--text-primary, #1d1d1f);
}

@media (min-width: 768px) {
  .hero-title {
    font-size: 32px;
  }
}

.hero-sub {
  margin: 6px 0 0;
  font-size: 13.5px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.seg-scroll {
  overflow-x: auto;
  -webkit-overflow-scrolling: touch;
  padding-bottom: 2px;
}
</style>
