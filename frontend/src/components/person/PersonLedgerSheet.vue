<script setup lang="ts">
import { reactive, ref } from 'vue'

import { api } from '@/api/client'
import { KButton, KChip, KInput, KSegmented, KSheet, useToast } from '@/ui'

const props = defineProps<{
  open: boolean
  personId: number
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: []
}>()

const toast = useToast()
const saving = ref(false)

function todayInput() {
  const now = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`
}

const DIRECTIONS = [
  { value: 'out', label: '我付 TA' },
  { value: 'in', label: 'TA 付我' },
]

// 保持后端 kind 枚举（gift/tip/payment/order/refund）100% 兼容，界面用消费级人情与往来语义
const KINDS = [
  { value: 'gift', label: '送礼' },
  { value: 'tip', label: '请客' },
  { value: 'payment', label: '帮忙' },
  { value: 'order', label: '订单' },
  { value: 'refund', label: '其他' },
]

const ledgerForm = reactive({
  direction: 'out' as 'in' | 'out',
  kind: 'gift',
  amount: '',
  occurred_at: todayInput(),
  note: '',
})

async function addLedger() {
  const amount = Number(ledgerForm.amount)
  if (!Number.isFinite(amount) || amount <= 0) {
    toast.warning('金额要填一个大于 0 的数')
    return
  }
  saving.value = true
  try {
    await api.post('/ledger', {
      person_id: props.personId,
      direction: ledgerForm.direction,
      kind: ledgerForm.kind,
      amount: amount.toFixed(2),
      occurred_at: ledgerForm.occurred_at,
      note: ledgerForm.note.trim() || null,
    })
    emit('update:open', false)
    ledgerForm.amount = ''
    ledgerForm.note = ''
    toast.success('已记一笔人情往来')
    emit('saved')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没记上')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <KSheet :open="open" title="记一笔人情 / 往来" @update:open="emit('update:open', $event)">
    <form id="person-ledger-form" class="space-y-4" @submit.prevent="addLedger">
      <div>
        <div class="mb-1.5 text-[12.5px] font-medium text-[var(--text-tertiary)]">方向</div>
        <KSegmented
          :model-value="ledgerForm.direction"
          :options="DIRECTIONS"
          full-width
          @update:model-value="(v) => { ledgerForm.direction = v as 'in' | 'out' }"
        />
      </div>
      <div>
        <div class="mb-1.5 text-[12.5px] font-medium text-[var(--text-tertiary)]">类型</div>
        <div class="flex flex-wrap gap-2">
          <KChip
            v-for="k in KINDS"
            :key="k.value"
            :active="ledgerForm.kind === k.value"
            @click="ledgerForm.kind = k.value"
          >
            {{ k.label }}
          </KChip>
        </div>
      </div>
      <KInput
        v-model="ledgerForm.amount"
        label="金额"
        inputmode="decimal"
        tabular
        placeholder="输入金额（元）"
      />
      <KInput v-model="ledgerForm.occurred_at" label="发生日期" type="date" tabular />
      <KInput
        v-model="ledgerForm.note"
        label="备注"
        placeholder="比如：中秋伴手礼、午饭请客、项目引荐答谢"
        maxlength="2000"
      />
    </form>
    <template #footer>
      <KButton variant="line" class="flex-1" @click="emit('update:open', false)">取消</KButton>
      <KButton
        variant="primary"
        type="submit"
        form="person-ledger-form"
        class="flex-1"
        data-testid="ledger-submit"
        :loading="saving"
      >
        保存
      </KButton>
    </template>
  </KSheet>
</template>
