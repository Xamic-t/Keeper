<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { v110Api } from '@/api/v110'
import { KButton, KIcon, KInput, KSheet, useToast } from '@/ui'

const props = defineProps<{
  personId: number
  modelValue: string[]
}>()

const emit = defineEmits<{
  'update:modelValue': [value: string[]]
}>()

const toast = useToast()

const ROLE_PRESETS = [
  '老板',
  '直属领导',
  '核心决策人',
  '贵人',
  '大客户',
  '合作伙伴',
  '资源方',
  '同行',
  '长辈',
] as const

const STYLE_PRESETS = [
  '实用派',
  '品质党',
  '低调派',
  '注重细节',
  '讲究效率',
  '养生控',
] as const

const sheetOpen = ref(false)
const remotePresets = ref<string[]>([])
const customInput = ref('')
const busy = ref(false)

const currentTags = computed(() => props.modelValue ?? [])

const extraRemotePresets = computed(() => {
  const known = new Set<string>([...ROLE_PRESETS, ...STYLE_PRESETS])
  return remotePresets.value.filter((tag) => tag && !known.has(tag))
})

async function loadPresets() {
  try {
    const data = await v110Api.getPersonaTagPresets()
    if (Array.isArray(data) && data.length > 0) {
      remotePresets.value = data
    }
  } catch {
    // 预设加载失败保留默认本地预设，不阻断操作
  }
}

async function persistTags(next: string[], prev: string[], successMsg?: string) {
  emit('update:modelValue', next)
  busy.value = true
  try {
    const updated = await v110Api.setPersonaTags(props.personId, next)
    emit('update:modelValue', updated.persona_tags ?? next)
    if (successMsg) toast.success(successMsg)
  } catch (err) {
    emit('update:modelValue', prev)
    toast.error(err instanceof Error ? err.message : '身份标签保存失败')
  } finally {
    busy.value = false
  }
}

function toggleTag(tag: string) {
  const clean = tag.trim()
  if (!clean || busy.value) return
  const prev = [...currentTags.value]
  if (prev.includes(clean)) {
    void persistTags(
      prev.filter((t) => t !== clean),
      prev,
    )
    return
  }
  if (prev.length >= 20) {
    toast.info('最多添加 20 个身份标签')
    return
  }
  void persistTags([...prev, clean], prev)
}

function removeTag(tag: string) {
  if (busy.value) return
  const prev = [...currentTags.value]
  void persistTags(
    prev.filter((t) => t !== tag),
    prev,
  )
}

function addCustomTag() {
  const clean = customInput.value.trim().slice(0, 20)
  if (!clean) return
  customInput.value = ''
  if (currentTags.value.includes(clean)) {
    toast.info('这个身份标签已经有了')
    return
  }
  const prev = [...currentTags.value]
  void persistTags([...prev, clean], prev, `已添加「${clean}」`)
}

onMounted(() => {
  void loadPresets()
})
</script>

<template>
  <div class="flex flex-wrap items-center gap-1.5" data-testid="persona-tag-pills">
    <span
      v-for="tag in currentTags"
      :key="tag"
      class="inline-flex h-[28px] items-center gap-1 rounded-full bg-[var(--semantic-neutral-fill)] pr-1 pl-2.5 text-[12px] font-medium text-[var(--text-primary)]"
    >
      <span>{{ tag }}</span>
      <button
        type="button"
        class="inline-flex h-[22px] w-[22px] items-center justify-center rounded-full text-[var(--text-tertiary)] transition-colors hover:bg-[var(--border-hairline)] hover:text-[var(--text-primary)]"
        :aria-label="`移除身份标签：${tag}`"
        :disabled="busy"
        @click="removeTag(tag)"
      >
        <KIcon name="x" :size="11" :stroke-width="2.2" />
      </button>
    </span>

    <button
      type="button"
      data-testid="persona-tag-add-btn"
      class="inline-flex h-[28px] items-center gap-1 rounded-full border border-dashed border-[var(--border-strong)] px-2.5 text-[12px] font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--accent)] hover:text-[var(--accent)]"
      @click="sheetOpen = true"
    >
      <KIcon name="plus" :size="12" :stroke-width="2" />
      <span>身份</span>
    </button>

    <KSheet v-model:open="sheetOpen" title="编辑身份与风格标签" center>
      <div class="space-y-5">
        <p class="text-[13px] leading-relaxed text-[var(--text-secondary)]">
          标记 TA 的关键角色与沟通风格。系统会在 30 秒速览、话术与送礼建议时结合特征温和加权，并透明展示依据。
        </p>

        <div>
          <div class="mb-2 text-[12px] font-medium text-[var(--text-tertiary)]">
            向上管理与高价值角色
          </div>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="tag in ROLE_PRESETS"
              :key="tag"
              type="button"
              class="min-h-[38px] rounded-full border px-3.5 text-[13px] font-medium transition-colors"
              :class="
                currentTags.includes(tag)
                  ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                  : 'border-[var(--border-hairline)] bg-[var(--bg-grouped)] text-[var(--text-primary)] hover:border-[var(--border-strong)]'
              "
              :disabled="busy"
              @click="toggleTag(tag)"
            >
              {{ tag }}
            </button>
          </div>
        </div>

        <div>
          <div class="mb-2 text-[12px] font-medium text-[var(--text-tertiary)]">
            沟通与风格偏好
          </div>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="tag in STYLE_PRESETS"
              :key="tag"
              type="button"
              class="min-h-[38px] rounded-full border px-3.5 text-[13px] font-medium transition-colors"
              :class="
                currentTags.includes(tag)
                  ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                  : 'border-[var(--border-hairline)] bg-[var(--bg-grouped)] text-[var(--text-primary)] hover:border-[var(--border-strong)]'
              "
              :disabled="busy"
              @click="toggleTag(tag)"
            >
              {{ tag }}
            </button>
          </div>
        </div>

        <div v-if="extraRemotePresets.length">
          <div class="mb-2 text-[12px] font-medium text-[var(--text-tertiary)]">更多预设</div>
          <div class="flex flex-wrap gap-2">
            <button
              v-for="tag in extraRemotePresets"
              :key="tag"
              type="button"
              class="min-h-[38px] rounded-full border px-3.5 text-[13px] font-medium transition-colors"
              :class="
                currentTags.includes(tag)
                  ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                  : 'border-[var(--border-hairline)] bg-[var(--bg-grouped)] text-[var(--text-primary)] hover:border-[var(--border-strong)]'
              "
              :disabled="busy"
              @click="toggleTag(tag)"
            >
              {{ tag }}
            </button>
          </div>
        </div>

        <form class="flex items-end gap-2" @submit.prevent="addCustomTag">
          <div class="min-w-0 flex-1">
            <KInput
              v-model="customInput"
              label="自定义身份标签"
              placeholder="例如：投委会委员、茶道爱好者"
              maxlength="20"
              data-testid="persona-tag-custom-input"
            />
          </div>
          <KButton
            variant="primary"
            type="submit"
            :disabled="!customInput.trim() || busy"
            class="h-[44px] shrink-0"
            data-testid="persona-tag-custom-submit"
          >
            添加
          </KButton>
        </form>
      </div>

      <template #footer>
        <KButton variant="primary" block @click="sheetOpen = false">完成</KButton>
      </template>
    </KSheet>
  </div>
</template>
