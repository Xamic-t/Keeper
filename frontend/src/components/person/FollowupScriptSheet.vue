<script setup lang="ts">
/**
 * 双风格跟进话术抽屉（v1.1.6）：
 * - 温和寒暄（warm） / 自然推品（recommend）一键切换
 * - 遵循档案视觉语言（.impeccable.md）：克制、衬线话术区、印章红仅用于「忌」字避雷提示
 * - 可同时挂载在 PersonDetailView.vue 与 TodayView.vue
 */
import { computed, reactive, ref, watch } from 'vue'

import {
  v116Api,
  type FollowupScriptResponse,
  type FollowupScriptStyle,
  type FollowupScriptVariant,
} from '@/api/v116'
import {
  KButton,
  KIcon,
  KSegmented,
  KSheet,
  KSpinner,
  KTag,
  SealMark,
  useToast,
} from '@/ui'

const props = withDefaults(
  defineProps<{
    open: boolean
    personId: number
    personName?: string
    initialStyle?: FollowupScriptStyle
    contextHint?: string
  }>(),
  {
    personName: '',
    initialStyle: 'warm',
    contextHint: '',
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  adopted: [payload: { personId: number; style: FollowupScriptStyle; action: 'copy' | 'adopt' }]
}>()

const toast = useToast()

const STYLE_OPTIONS = [
  { value: 'warm', label: '温和寒暄' },
  { value: 'recommend', label: '自然推品' },
]

const activeStyle = ref<FollowupScriptStyle>(props.initialStyle)
const loading = ref(false)
const adopting = ref(false)
const error = ref('')
const result = ref<FollowupScriptResponse | null>(null)
const copiedStyle = ref<FollowupScriptStyle | null>(null)
const adoptedStyle = ref<FollowupScriptStyle | null>(null)
let requestSeq = 0

const draftText = reactive<Record<FollowupScriptStyle, string>>({
  warm: '',
  recommend: '',
})

const currentVariant = computed<FollowupScriptVariant | null>(() => {
  if (!result.value) return null
  return result.value.scripts[activeStyle.value] ?? null
})

const currentText = computed({
  get: () => draftText[activeStyle.value],
  set: (val: string) => {
    const style = activeStyle.value
    if (draftText[style] === val) return
    draftText[style] = val
    if (copiedStyle.value === style) copiedStyle.value = null
    if (adoptedStyle.value === style) adoptedStyle.value = null
  },
})

const isEdited = computed(() => {
  const original = currentVariant.value?.text ?? ''
  return draftText[activeStyle.value].trim() !== original.trim()
})

const sheetTitle = computed(() => {
  const name = result.value?.nickname || props.personName
  return name ? `跟进话术 · ${name}` : '跟进话术'
})

async function copyToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // 回落到 execCommand
    }
  }
  if (typeof document !== 'undefined') {
    const el = document.createElement('textarea')
    el.value = text
    el.setAttribute('readonly', '')
    el.style.position = 'fixed'
    el.style.opacity = '0'
    document.body.appendChild(el)
    el.select()
    try {
      return document.execCommand('copy')
    } catch {
      return false
    } finally {
      el.remove()
    }
  }
  return false
}

function resetStateForPerson() {
  requestSeq += 1
  loading.value = false
  error.value = ''
  result.value = null
  draftText.warm = ''
  draftText.recommend = ''
  copiedStyle.value = null
  adoptedStyle.value = null
}

async function loadScripts() {
  if (!props.personId) return
  const reqId = ++requestSeq
  const targetPersonId = props.personId
  loading.value = true
  error.value = ''
  copiedStyle.value = null
  adoptedStyle.value = null
  try {
    const data = await v116Api.generateFollowupScript(targetPersonId, {
      style: 'both',
      context_hint: props.contextHint || null,
    })
    if (reqId !== requestSeq || targetPersonId !== props.personId) return
    result.value = data
    draftText.warm = data.scripts.warm.text
    draftText.recommend = data.scripts.recommend.text
  } catch (err) {
    if (reqId !== requestSeq || targetPersonId !== props.personId) return
    error.value = err instanceof Error ? err.message : '话术生成失败，请稍后重试'
  } finally {
    if (reqId === requestSeq) {
      loading.value = false
    }
  }
}

async function handleCopy() {
  const text = currentText.value.trim()
  if (!text || adopting.value) return
  const copied = await copyToClipboard(text)
  copiedStyle.value = activeStyle.value
  toast.success(copied ? '已复制到剪贴板' : '已选中话术内容')
  try {
    await v116Api.adoptFollowupScript(props.personId, {
      style: activeStyle.value,
      action: 'copy',
      product_id: currentVariant.value?.recommended_product?.id ?? null,
      edited: isEdited.value,
    })
    emit('adopted', { personId: props.personId, style: activeStyle.value, action: 'copy' })
  } catch {
    // 遥测反馈失败不打断用户复制
  }
}

async function handleAdopt() {
  const text = currentText.value.trim()
  if (!text || adopting.value) return
  adopting.value = true
  try {
    if (copiedStyle.value !== activeStyle.value) {
      await copyToClipboard(text)
      copiedStyle.value = activeStyle.value
    }
    await v116Api.adoptFollowupScript(props.personId, {
      style: activeStyle.value,
      action: 'adopt',
      product_id: currentVariant.value?.recommended_product?.id ?? null,
      edited: isEdited.value,
    })
    adoptedStyle.value = activeStyle.value
    toast.success('已复制并记下采纳反馈')
    emit('adopted', { personId: props.personId, style: activeStyle.value, action: 'adopt' })
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '采纳反馈记录失败')
  } finally {
    adopting.value = false
  }
}

function onStyleChange(val: string) {
  activeStyle.value = val === 'recommend' ? 'recommend' : 'warm'
}

watch(
  () => [props.open, props.personId] as const,
  ([isOpen, pid], prev) => {
    const prevPid = prev?.[1]
    if (prevPid !== undefined && pid !== prevPid) {
      resetStateForPerson()
      activeStyle.value = props.initialStyle
    }
    if (isOpen) {
      if (!result.value || result.value.person_id !== pid || pid !== prevPid) {
        activeStyle.value = props.initialStyle
        void loadScripts()
      }
    }
  },
  { immediate: true },
)
</script>

<template>
  <KSheet
    :open="open"
    :title="sheetTitle"
    description="结合档案近况与在售品起草，已按禁忌清单做零穿透校验"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-4" data-testid="followup-script-sheet">
      <!-- 双风格切换 -->
      <KSegmented
        :model-value="activeStyle"
        :options="STYLE_OPTIONS"
        full-width
        data-testid="followup-style-switcher"
        @update:model-value="onStyleChange"
      />

      <!-- 禁忌零穿透护栏提示（印章红仅用于「忌」章） -->
      <div
        v-if="result && (result.taboos_guarded.length > 0 || result.blocked_products_count > 0)"
        class="flex items-start gap-2.5 border-y border-line py-2.5 text-[12.5px] text-ink-2"
        data-testid="followup-taboo-guard"
      >
        <SealMark text="忌" size="sm" />
        <div class="min-w-0 flex-1 leading-relaxed">
          <div v-if="result.taboos_guarded.length > 0">
            已自动避开：{{ result.taboos_guarded.join(' · ') }}
          </div>
          <div v-if="result.blocked_products_count > 0" class="text-[12px] text-ink-3">
            已过滤 {{ result.blocked_products_count }} 件触碰禁忌、超预算或近期已购商品
          </div>
        </div>
      </div>

      <!-- 人群标签条 -->
      <div
        v-if="result && result.persona_tags.length > 0"
        class="flex flex-wrap items-center gap-1.5"
      >
        <span class="text-[11.5px] text-ink-3">画像标签</span>
        <KTag v-for="tag in result.persona_tags" :key="tag">{{ tag }}</KTag>
      </div>

      <!-- 加载态 -->
      <div v-if="loading" class="flex items-center gap-2 py-8 text-[13.5px] text-ink-3">
        <KSpinner size="sm" />
        <span>正在结合档案与禁忌起草话术…</span>
      </div>

      <!-- 错误态 -->
      <div
        v-else-if="error"
        role="alert"
        class="border-l-2 border-seal pl-3 text-[13.5px] text-seal"
      >
        <div>{{ error }}</div>
        <button
          type="button"
          class="mt-1.5 text-[12.5px] font-medium text-ink underline underline-offset-4"
          @click="loadScripts"
        >
          重试生成
        </button>
      </div>

      <!-- 话术正文与依据 -->
      <template v-else-if="currentVariant">
        <!-- 推品信息条（仅自然推品且存在合规在售品时展示） -->
        <div
          v-if="activeStyle === 'recommend' && currentVariant.recommended_product"
          class="flex items-baseline justify-between gap-3 border-b border-line pb-2.5"
          data-testid="followup-product-badge"
        >
          <div class="min-w-0">
            <div class="text-[11.5px] text-ink-3">本次带出在售品</div>
            <div class="text-[14px] font-medium text-ink">
              {{ currentVariant.recommended_product.name }}
              <span
                v-if="currentVariant.recommended_product.price_label"
                class="num ml-1.5 text-[12.5px] font-normal text-ink-2"
              >
                {{ currentVariant.recommended_product.price_label }}
              </span>
            </div>
          </div>
          <span class="shrink-0 text-[11.5px] text-ink-3">
            {{ currentVariant.recommended_product.category }}
          </span>
        </div>

        <!-- 衬线话术编辑区 -->
        <div class="space-y-1.5">
          <div class="flex items-center justify-between text-[12px] text-ink-3">
            <span>{{ currentVariant.label }} · 可直接微调</span>
            <span class="num">{{ currentText.length }} 字</span>
          </div>
          <textarea
            v-model="currentText"
            rows="4"
            maxlength="500"
            data-testid="followup-script-textarea"
            class="w-full resize-none rounded-[6px] border border-line-2 bg-bg-2/40 px-3.5 py-3 font-serif text-[15.5px] leading-[1.85] text-ink outline-none transition-colors focus:border-ink"
          />
        </div>

        <!-- 参考依据 -->
        <div
          v-if="currentVariant.evidence_used.length > 0"
          class="space-y-1 border-t border-line pt-2.5 text-[12px] text-ink-3"
        >
          <div class="font-medium text-ink-2">参考依据</div>
          <ul class="space-y-0.5">
            <li v-for="ev in currentVariant.evidence_used" :key="ev">· {{ ev }}</li>
          </ul>
        </div>
      </template>
    </div>

    <template #footer>
      <KButton
        variant="line"
        :disabled="loading || adopting"
        data-testid="followup-regenerate-btn"
        @click="loadScripts"
      >
        <KIcon name="refresh" :size="14" />
        <span>重拟</span>
      </KButton>
      <KButton
        variant="line"
        class="flex-1"
        :disabled="loading || !currentText.trim()"
        data-testid="followup-copy-btn"
        @click="handleCopy"
      >
        <KIcon :name="copiedStyle === activeStyle ? 'check' : 'copy'" :size="14" />
        <span>{{ copiedStyle === activeStyle ? '已复制' : '一键复制' }}</span>
      </KButton>
      <KButton
        variant="primary"
        class="flex-1"
        :loading="adopting"
        :disabled="loading || !currentText.trim()"
        data-testid="followup-adopt-btn"
        @click="handleAdopt"
      >
        <span>{{ adoptedStyle === activeStyle ? '已采纳' : '复制并采纳' }}</span>
      </KButton>
    </template>
  </KSheet>
</template>
