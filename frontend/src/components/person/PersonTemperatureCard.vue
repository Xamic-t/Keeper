<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { TemperatureOut } from '@/api/types'
import { KBadge, KIcon } from '@/ui'

const props = defineProps<{
  temperature: TemperatureOut
  resetKey?: number
}>()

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
  const ht = 44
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
  <div class="order-2 mb-5">
    <div class="rounded-[16px] border border-line bg-surface px-[18px] py-4">
      <div class="flex items-center justify-between text-[12.5px] font-semibold tracking-[0.04em] text-ink-3">
        <span>关系温度</span>
        <span v-if="temperature.insufficient">数据不足</span>
        <span v-else class="num">
          <span v-if="temperature.trend !== null && temperature.trend > 0" class="text-moss">
            ↑ {{ temperature.trend }}
          </span>
          <span v-else-if="temperature.trend !== null && temperature.trend < 0" class="text-ochre">
            ↓ {{ -temperature.trend }}
          </span>
          <span v-else>{{ temperature.trend === null ? '首次' : '持平' }}</span>
        </span>
      </div>

      <p v-if="temperature.insufficient" class="mt-2 text-[12px] leading-relaxed text-ink-3">
        互动还不到 2 次，先不评分——编一个分数不如不给。
      </p>

      <template v-else>
        <div class="mt-1.5 flex items-baseline gap-2">
          <span class="num text-[46px] font-light leading-none tracking-[-0.03em] text-ink">
            {{ temperature.score }}
          </span>
          <span class="text-[13px] text-ink-3">/ 100</span>
          <KBadge
            :tone="tempTone"
            class="ml-auto self-center"
            data-testid="temperature-quadrant"
          >
            {{ temperature.quadrant_label }}
          </KBadge>
        </div>

        <!-- 手机折叠，桌面常展开 -->
        <div :class="tempOpen ? 'block' : 'hidden @[900px]/app:block'">
          <svg
            v-if="sparkData"
            class="mt-3 mb-1 block h-11 w-full"
            :viewBox="`0 0 ${sparkData.w} ${sparkData.ht}`"
            preserveAspectRatio="none"
            aria-label="近 30 天温度"
          >
            <path :d="sparkData.area" fill="var(--color-line)" opacity="0.7" />
            <path
              :d="sparkData.line"
              fill="none"
              stroke="var(--color-ink)"
              stroke-width="1.5"
              vector-effect="non-scaling-stroke"
            />
            <circle
              :cx="sparkData.lastX"
              :cy="sparkData.lastY"
              r="3"
              fill="var(--color-ink)"
            />
          </svg>

          <div class="mt-2.5 space-y-1">
            <div
              v-for="(factor, key) in temperature.factors"
              :key="key"
              class="grid grid-cols-[44px_1fr_28px_36px] items-center gap-2 py-0.5 text-[12px]"
            >
              <span class="text-ink-2">{{ factor.label }}</span>
              <span class="h-1 overflow-hidden rounded-full bg-bg-2">
                <i
                  class="block h-full rounded-full bg-ink"
                  :style="{ width: `${Math.round(factor.normalized * 100)}%` }"
                />
              </span>
              <span class="num text-right text-ink-2">
                {{ Math.round(factor.normalized * 100) }}
              </span>
              <span class="num text-right text-ink-3">
                ×{{ Math.round(factor.weight * 100) }}%
              </span>
            </div>
          </div>

          <p v-if="temperature.alert_allowed" class="mt-2.5 text-[12.5px] leading-relaxed text-ochre">
            可能只是忙——最近有 {{ temperature.declining_factors }} 个维度同时在降，降幅超过 20 分。
          </p>
          <p class="mt-2.5 border-t border-line pt-2.5 text-[12px] leading-relaxed text-ink-3">
            温度是算出来的，不是 AI 说的。只用于排序和提示，不会自动发消息。
          </p>
        </div>

        <button
          type="button"
          class="mt-2 inline-flex items-center gap-0.5 text-[12.5px] text-ink-2 hover:text-ink @[900px]/app:hidden"
          @click="tempOpen = !tempOpen"
        >
          <span>{{ tempOpen ? '收起' : '怎么算的' }}</span>
          <KIcon :name="tempOpen ? 'down' : 'chev'" :size="13" />
        </button>
      </template>
    </div>
  </div>
</template>
