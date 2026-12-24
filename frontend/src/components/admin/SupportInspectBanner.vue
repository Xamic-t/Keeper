<script setup lang="ts">
/**
 * 24h 只读排障会话提示条：醒目细条提示当前处于数据库引擎 READ ONLY 事务且受审计留痕。
 */
import { KIcon } from '@/ui'

defineProps<{
  targetLabel?: string
  remainingLabel?: string
  showClose?: boolean
}>()

const emit = defineEmits<{
  close: []
}>()
</script>

<template>
  <div class="inspect-banner" role="status" data-testid="support-inspect-banner">
    <div class="inspect-left">
      <KIcon name="shield" :size="15" />
      <span>
        <strong>只读模式</strong> · 正在受审计查看目标租户脱敏上下文<template v-if="targetLabel">（{{ targetLabel }}）</template><template v-if="remainingLabel"> · {{ remainingLabel }}</template>
      </span>
    </div>
    <button v-if="showClose" type="button" class="inspect-close" @click="emit('close')">
      结束查看
    </button>
  </div>
</template>

<style scoped>
.inspect-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--radius-md, 12px);
  background: var(--semantic-warning-soft, rgba(255, 149, 0, 0.12));
  border: 0.5px solid var(--semantic-warning, #b25e09);
  color: var(--semantic-warning, #b25e09);
  font-size: 13px;
  line-height: 1.4;
}

.inspect-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.inspect-close {
  min-height: 32px;
  padding: 0 10px;
  border-radius: var(--radius-xs, 6px);
  border: 0.5px solid var(--semantic-warning, #b25e09);
  background: transparent;
  color: var(--semantic-warning, #b25e09);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
</style>
