<script setup lang="ts">
/**
 * 24h 只读排障诊断抽屉。
 * 强制红线：顶部固定挂载 SupportInspectBanner，零编辑/删除/确认按钮。
 */
import { ref } from 'vue'

import type { SupportInspectResult } from '@/api/adminTypes'
import { formatDateTime, formatMs, formatNumber } from '@/lib/adminFormat'
import { KBadge, KSheet } from '@/ui'
import SupportInspectBanner from './SupportInspectBanner.vue'

defineProps<{
  open: boolean
  result: SupportInspectResult | null
  remainingLabel?: string
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()

type SubTab = 'runs' | 'extracts' | 'inputs' | 'perceptions'
const subTab = ref<SubTab>('runs')
</script>

<template>
  <KSheet
    :open="open"
    :title="result ? `只读诊断 · ${result.display_name || result.username}` : '只读诊断'"
    :description="result ? `租户 #${result.target_user_id} · READ ONLY 事务 · ${formatDateTime(result.inspected_at)}` : ''"
    @update:open="(v) => emit('update:open', v)"
  >
    <div v-if="result" class="drawer-body">
      <SupportInspectBanner
        :target-label="`${result.username} (#${result.target_user_id})`"
        :remaining-label="remainingLabel"
        :show-close="true"
        @close="emit('update:open', false)"
      />

      <div class="sub-tabs" role="tablist">
        <button type="button" class="sub-tab" :class="{ active: subTab === 'runs' }" @click="subTab = 'runs'">
          Agent 轨迹 ({{ result.agent_runs.length }})
        </button>
        <button type="button" class="sub-tab" :class="{ active: subTab === 'extracts' }" @click="subTab = 'extracts'">
          抽取日志 ({{ result.extraction_logs.length }})
        </button>
        <button type="button" class="sub-tab" :class="{ active: subTab === 'inputs' }" @click="subTab = 'inputs'">
          投喂状态 ({{ result.raw_inputs.length }})
        </button>
        <button type="button" class="sub-tab" :class="{ active: subTab === 'perceptions' }" @click="subTab = 'perceptions'">
          感知状态 ({{ result.perception_states.length }})
        </button>
      </div>

      <!-- agent_runs -->
      <div v-if="subTab === 'runs'" class="item-list">
        <div v-if="!result.agent_runs.length" class="empty-note">暂无近期 Agent 运行记录</div>
        <div v-for="r in result.agent_runs" :key="r.run_id" class="diag-card">
          <div class="diag-head">
            <span class="mono diag-title">{{ r.channel }} · {{ r.model || '—' }}</span>
            <KBadge :tone="r.status === 'ok' ? 'moss' : r.status === 'failed' ? 'seal' : 'ochre'">
              {{ r.status }}
            </KBadge>
          </div>
          <div class="diag-meta num">
            Prompt {{ r.prompt_version || '—' }} · {{ r.tool_count }} 工具 · {{ formatMs(r.latency_ms) }}
            <template v-if="r.llm_steps !== null"> · {{ r.llm_steps }} 步</template>
            <template v-if="r.cache_read_tokens !== null"> · Cache {{ formatNumber(r.cache_read_tokens) }}</template>
          </div>
          <div v-if="r.error" class="diag-error">{{ r.error }}</div>
          <div class="diag-time num">{{ formatDateTime(r.started_at) }}</div>
        </div>
      </div>

      <!-- extraction_logs -->
      <div v-else-if="subTab === 'extracts'" class="item-list">
        <div v-if="!result.extraction_logs.length" class="empty-note">暂无近期抽取日志</div>
        <div v-for="e in result.extraction_logs" :key="e.id" class="diag-card">
          <div class="diag-head">
            <span class="mono diag-title">#{{ e.id }} · {{ e.model_name || '—' }}</span>
            <KBadge tone="mute">{{ e.user_action || '—' }}</KBadge>
          </div>
          <div class="diag-meta num">
            Prompt {{ e.prompt_version || '—' }} · 耗时 {{ formatMs(e.latency_ms) }}
            <template v-if="e.confidence_avg !== null"> · 置信度 {{ e.confidence_avg.toFixed(2) }}</template>
          </div>
          <div v-if="e.user_edits_counts" class="diag-meta num">
            纠偏计数：采纳 {{ (e.user_edits_counts.accepted ?? 0) + (e.user_edits_counts.confirmed ?? 0) }} · 编辑 {{ (e.user_edits_counts.edited ?? 0) + (e.user_edits_counts.edit ?? 0) }} · 驳回 {{ (e.user_edits_counts.rejected ?? 0) + (e.user_edits_counts.reject ?? 0) }} · 撤销 {{ (e.user_edits_counts.revoked ?? 0) + (e.user_edits_counts.revoke ?? 0) }}
          </div>
          <div class="diag-time num">{{ formatDateTime(e.created_at) }}</div>
        </div>
      </div>

      <!-- raw_inputs -->
      <div v-else-if="subTab === 'inputs'" class="item-list">
        <div v-if="!result.raw_inputs.length" class="empty-note">暂无近期投喂记录</div>
        <div v-for="ri in result.raw_inputs" :key="ri.id" class="diag-card">
          <div class="diag-head">
            <span class="mono diag-title">#{{ ri.id }} · {{ ri.kind }} ({{ ri.source_channel || 'web' }})</span>
            <KBadge :tone="ri.status === 'failed' ? 'seal' : ri.status === 'done' ? 'moss' : 'mute'">
              {{ ri.status }}
            </KBadge>
          </div>
          <div class="diag-meta">降噪状态：{{ ri.denoise_status || '—' }}</div>
          <div v-if="ri.error_msg" class="diag-error">{{ ri.error_msg }}</div>
          <div class="diag-time num">{{ formatDateTime(ri.created_at) }}</div>
        </div>
      </div>

      <!-- perception_states -->
      <div v-else class="item-list">
        <div v-if="!result.perception_states.length" class="empty-note">暂无需求感知状态</div>
        <div v-for="p in result.perception_states" :key="`${p.person_id}-${p.updated_at}`" class="diag-card">
          <div class="diag-head">
            <span class="mono diag-title">person_id #{{ p.person_id }}</span>
            <KBadge tone="mute">{{ p.state }}</KBadge>
          </div>
          <div class="diag-meta num">
            原因码：{{ p.reason_code || '—' }} · 连忽略：{{ p.ignore_streak }}
            <template v-if="p.recheck_on"> · 重评日 {{ p.recheck_on }}</template>
          </div>
          <div class="diag-time num">{{ formatDateTime(p.updated_at) }}</div>
        </div>
      </div>
    </div>
  </KSheet>
</template>

<style scoped>
.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.sub-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.sub-tab {
  min-height: 36px;
  padding: 0 11px;
  border-radius: var(--radius-pill, 9999px);
  border: 0.5px solid var(--border-hairline, rgba(60, 60, 67, 0.12));
  background: var(--bg-surface, #ffffff);
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
}

.sub-tab.active {
  background: var(--accent-soft, rgba(0, 122, 255, 0.1));
  border-color: var(--accent, #007aff);
  color: var(--accent, #007aff);
  font-weight: 600;
}

.item-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.diag-card {
  border-radius: var(--radius-md, 12px);
  background: var(--bg-grouped, #efeff4);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.diag-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.diag-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary, #1d1d1f);
}

.diag-meta {
  font-size: 12px;
  color: var(--text-secondary, rgba(29, 29, 31, 0.68));
}

.diag-error {
  font-size: 12px;
  color: var(--semantic-urgent, #b3322a);
  background: var(--semantic-urgent-soft, rgba(179, 50, 42, 0.09));
  padding: 4px 8px;
  border-radius: var(--radius-xs, 6px);
}

.diag-time {
  font-size: 11px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.empty-note {
  padding: 24px 0;
  text-align: center;
  font-size: 13px;
  color: var(--text-tertiary, rgba(29, 29, 31, 0.5));
}

.mono {
  font-family: var(--font-mono, ui-monospace, monospace);
}
</style>
