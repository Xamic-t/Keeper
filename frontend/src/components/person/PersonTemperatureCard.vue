<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { TemperatureOut } from '@/api/types'
import { KBadge, KIcon } from '@/ui'

const props = withDefaults(
  defineProps<{
    temperature: TemperatureOut
    resetKey?: number
    inline?: boolean
  }>(),
  {
    inline: false,
  },
)

const tempOpen = ref(false)

watch(
  () => props.resetKey,
  () => {
    tempOpen.value = false
  },
)

const sparkData = computed(() => {
  const hist = (props.temperature.history ?? [])
    .map((h) => h.score)
    .filter((s): s is number => typeof s === 'number')
  if (hist.length < 2) return null
  const w = 260
  const ht = 40
  const mn = Math.min(...hist) - 4
  const mx = Math.max(...hist) + 4
  const span = Math.max(1, mx - mn)
  const pts = hist.map((v, i) => [
    (i / (hist.length - 1)) * w,
    ht - ((v - mn) / span) * ht,
  ])
  const line = pts
    .map((p, i) => `${i ? 'L' : 'M'}${p[0].toFixed(1)} ${p[1].toFixed(1)}`)
    .join(' ')
  const area = `${line} L${w} ${ht} L0 ${ht}Z`
  const last = pts[pts.length - 1]
  return { w, ht, line, area, lastX: last[0], lastY: last[1] }
})

const tempTone = computed<'seal' | 'ochre' | 'mute'>(() => {
  const q = props.temperature.quadrant
  if (q === 'act') return 'seal'
  if (q === 'care') return 'ochre'
  return 'mute'
})
</script>

<template>
  <div :class="inline ? '' : 'order-2 mb-5'">
    <div
      :class="
        inline
          ? 'rounded-[var(--radius-md)] bg-[var(--bg-grouped)]/60 px-3.5 py-2'
          : 'rounded-[var(--radius-lg)] bg-[var(--bg-surface)] px-4 py-3 shadow-[var(--shadow-card)]'
      "
    >
      <div v-if="temperature.insufficient" class="flex min-h-[36px] items-center justify-between gap-3">
        <span class="type-caption text-[var(--text-tertiary)]">关系温度</span>
        <span class="text-[12.5px] text-[var(--text-tertiary)]">互动不足 2 次，暂不评分</span>
      </div>

      <template v-else>
        <!-- 紧凑单行摘要（默认收起，点开看五维明细与 30 天趋势） -->
        <button
          type="button"
          class="flex min-h-[44px] w-full items-center justify-between gap-3 text-left"
          data-testid="person-temperature-toggle"
          @click="tempOpen = !tempOpen"
        >
          <div class="flex items-baseline gap-2">
            <span class="type-caption text-[var(--text-tertiary)]">关系温度</span>
            <span class="num text-[22px] font-semibold leading-none text-[var(--text-primary)]">
              {{ temperature.score }}
            </span>
            <span
              v-if="temperature.trend !== null && temperature.trend !== 0"
              class="num text-[12.5px] font-medium"
              :class="
                temperature.trend > 0
                  ? 'text-[var(--semantic-success)]'
                  : 'text-[var(--semantic-warning)]'
              "
            >
              {{ temperature.trend > 0 ? `↑ ${temperature.trend}` : `↓ ${-temperature.trend}` }}
            </span>
            <span v-else class="text-[12px] text-[var(--text-tertiary)]">
              {{ temperature.trend === null ? '首次' : '持平' }}
            </span>
          </div>

          <div class="flex items-center gap-2">
            <KBadge :tone="tempTone" data-testid="temperature-quadrant">
              {{ temperature.quadrant_label }}
            </KBadge>
            <KIcon
              :name="tempOpen ? 'down' : 'chev'"
              :size="14"
              class="text-[var(--text-tertiary)]"
            />
          </div>
        </button>

        <div v-if="tempOpen" class="mt-3 border-t border-[var(--border-subtle)] pt-3">
          <svg
            v-if="sparkData"
            class="mb-2 block h-10 w-full"
            :viewBox="`0 0 ${sparkData.w} ${sparkData.ht}`"
            preserveAspectRatio="none"
            aria-label="近 30 天温度"
          >
            <path :d="sparkData.area" fill="var(--accent-soft)" />
            <path
              :d="sparkData.line"
              fill="none"
              stroke="var(--accent)"
              stroke-width="1.6"
              vector-effect="non-scaling-stroke"
            />
            <circle
              :cx="sparkData.lastX"
              :cy="sparkData.lastY"
              r="3"
              fill="var(--accent)"
            />
          </svg>

          <div class="space-y-1.5">
            <div
              v-for="(factor, key) in temperature.factors"
              :key="key"
              class="grid grid-cols-[48px_1fr_30px_38px] items-center gap-2 text-[12px]"
            >
              <span class="text-[var(--text-secondary)]">{{ factor.label }}</span>
              <span class="h-1.5 overflow-hidden rounded-full bg-[var(--bg-grouped)]">
                <i
                  class="block h-full rounded-full bg-[var(--accent)]"
                  :style="{ width: `${Math.round(factor.normalized * 100)}%` }"
                />
              </span>
              <span class="num text-right text-[var(--text-secondary)]">
                {{ Math.round(factor.normalized * 100) }}
              </span>
              <span class="num text-right text-[var(--text-tertiary)]">
                ×{{ Math.round(factor.weight * 100) }}%
              </span>
            </div>
          </div>

          <p
            v-if="temperature.alert_allowed"
            class="mt-3 rounded-[var(--radius-sm)] bg-[var(--semantic-warning-soft)] px-3 py-2 text-[12.5px] leading-relaxed text-[var(--semantic-warning)]"
          >
            可能只是忙——最近有 {{ temperature.declining_factors }} 个维度同时在降，降幅超过 20 分。
          </p>
        </div>
      </template>
    </div>
  </div>
</template>
