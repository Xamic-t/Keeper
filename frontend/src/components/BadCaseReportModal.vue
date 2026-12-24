<script setup lang="ts">
import { ref, watch } from 'vue'

import type { BadCaseFeedbackType, BadCaseSourceChannel } from '@/api/types'
import { v110Api } from '@/api/v110'
import { KButton, KIcon, KSheet, KTextarea, useToast } from '@/ui'

const props = withDefaults(
  defineProps<{
    open: boolean
    sourceChannel?: BadCaseSourceChannel
    rawInput: string
    rawOutput?: string
    promptVersion?: string
    model?: string
    toolTrace?: Record<string, unknown>[]
  }>(),
  {
    sourceChannel: 'assistant',
    rawOutput: '',
    promptVersion: undefined,
    model: undefined,
    toolTrace: undefined,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  submitted: [id: number]
}>()

const toast = useToast()

const REASONS: { value: BadCaseFeedbackType; label: string }[] = [
  { value: 'off_topic', label: '答非所问' },
  { value: 'missed_profile', label: '漏查档案' },
  { value: 'hallucination', label: '幻觉编造' },
  { value: 'taboo_hit', label: '推荐踩禁忌' },
  { value: 'wrong_action', label: '写动作有误' },
  { value: 'other', label: '其他问题' },
]

const selectedReason = ref<BadCaseFeedbackType>('off_topic')
const note = ref('')
const submitting = ref(false)
const errorMsg = ref('')

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      errorMsg.value = ''
      note.value = ''
      selectedReason.value = 'off_topic'
    }
  },
)

async function submit() {
  if (submitting.value) return
  const safeInput = (props.rawInput || '').trim() || '（无原始输入上下文）'
  submitting.value = true
  errorMsg.value = ''
  try {
    const res = await v110Api.submitBadCase({
      source_channel: props.sourceChannel,
      feedback_type: selectedReason.value,
      raw_input: safeInput.slice(0, 4000),
      raw_output: (props.rawOutput || '').slice(0, 4000),
      note: note.value.trim() || undefined,
      tool_trace: props.toolTrace,
      prompt_version: props.promptVersion,
      model: props.model,
    })
    toast.success('已脱敏上报，感谢校准')
    emit('submitted', res.id)
    emit('update:open', false)
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '上报失败，请稍后重试'
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <KSheet
    :open="open"
    title="反馈这一条有误"
    center
    data-testid="bad-case-modal"
    @update:open="(v) => emit('update:open', v)"
  >
    <div class="space-y-4">
      <div
        class="flex items-start gap-2.5 rounded-[var(--radius-md)] bg-[var(--accent-soft)] px-3.5 py-3 text-[13px] leading-relaxed text-[var(--text-primary)]"
      >
        <KIcon name="lock" :size="16" class="mt-0.5 shrink-0 text-[var(--accent)]" />
        <span>
          服务端会自动脱敏人名、电话、微信号与具体金额，仅用于模型质量改进并保留 30 天。
        </span>
      </div>

      <div>
        <div class="mb-2 text-[13px] font-medium text-[var(--text-secondary)]">
          哪里出了问题？
        </div>
        <div class="flex flex-wrap gap-2">
          <button
            v-for="item in REASONS"
            :key="item.value"
            type="button"
            class="min-h-[36px] rounded-full border px-3.5 text-[13px] font-medium transition-colors"
            :class="
              selectedReason === item.value
                ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                : 'border-[var(--border-hairline)] bg-[var(--bg-grouped)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            "
            :data-testid="`bad-case-reason-${item.value}`"
            @click="selectedReason = item.value"
          >
            {{ item.label }}
          </button>
        </div>
      </div>

      <div>
        <KTextarea
          v-model="note"
          label="补充说明（选填）"
          placeholder="简单说一句哪里不对，例如「把吐槽误判成推销了」"
          :rows="3"
          maxlength="300"
          data-testid="bad-case-note"
        />
        <div class="num mt-1 text-right text-[12px] text-[var(--text-tertiary)]">
          {{ note.length }} / 300
        </div>
      </div>

      <div
        v-if="errorMsg"
        role="alert"
        class="rounded-[var(--radius-sm)] bg-[var(--semantic-urgent-soft)] px-3 py-2 text-[13px] text-[var(--semantic-urgent)]"
      >
        {{ errorMsg }}
      </div>
    </div>

    <template #footer>
      <KButton variant="line" class="flex-1" @click="emit('update:open', false)">取消</KButton>
      <KButton
        variant="primary"
        class="flex-1"
        :loading="submitting"
        data-testid="bad-case-submit"
        @click="submit"
      >
        提交脱敏反馈
      </KButton>
    </template>
  </KSheet>
</template>
