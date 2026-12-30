<script setup lang="ts">
/**
 * 高情商多风格跟进话术抽屉（v1.3.0 / v2_followup）：
 * - 场景快选（破冰联络 / 汇报请示 / 反馈致谢 / 约见吃饭 / 送礼推品）+ 自由补充本次联系目的
 * - 三风格切换：克制直接（direct） / 借事升温（warm） / 带礼推品（recommend）
 * - 展示真实切入思路（strategy）、真实引用依据（evidence_used）与禁忌零穿透护栏，
 *   按稳定枚举原因诚实提示兜底状态；移动端触控热区 >= 44px 且输入框 >= 16px 防 iOS 自动放大。
 */
import { computed, reactive, ref, watch } from 'vue'

import {
  v116Api,
  type FollowupFallbackReason,
  type FollowupScriptResponse,
  type FollowupScriptScene,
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
    initialStyle: 'direct',
    contextHint: '',
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
  adopted: [payload: { personId: number; style: FollowupScriptStyle; action: 'copy' | 'adopt' }]
}>()

const toast = useToast()

const SCENE_OPTIONS: Array<{ value: FollowupScriptScene; label: string }> = [
  { value: 'icebreak', label: '自然破冰' },
  { value: 'report', label: '汇报请示' },
  { value: 'thanks', label: '反馈致谢' },
  { value: 'meet', label: '约见吃饭' },
  { value: 'gift', label: '送礼 / 推品' },
]

const STYLE_OPTIONS = [
  { value: 'direct', label: '克制直接' },
  { value: 'warm', label: '借事升温' },
  { value: 'recommend', label: '带礼 / 推品' },
]

const activeStyle = ref<FollowupScriptStyle>(props.initialStyle)
const selectedScene = ref<FollowupScriptScene | null>(null)
const customHint = ref(props.contextHint || '')
const loading = ref(false)
const adopting = ref(false)
const error = ref('')
const result = ref<FollowupScriptResponse | null>(null)
const copiedStyle = ref<FollowupScriptStyle | null>(null)
const adoptedStyle = ref<FollowupScriptStyle | null>(null)
let requestSeq = 0
let lastLoadedHint = ''

const draftText = reactive<Record<FollowupScriptStyle, string>>({
  direct: '',
  warm: '',
  recommend: '',
})

const currentVariant = computed<FollowupScriptVariant | null>(() => {
  if (!result.value) return null
  if (activeStyle.value === 'direct') {
    return result.value.scripts.direct ?? result.value.scripts.warm ?? null
  }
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

const fallbackNotice = computed(() => {
  const variant = currentVariant.value
  if (!variant || variant.source !== 'template') return ''
  const reason: FollowupFallbackReason | null =
    variant.fallback_reason ?? result.value?.llm_fallback_reason ?? null
  if (reason === 'taboo_blocked') {
    return 'AI 草稿触发了雷区禁忌拦截，已自动切换为零禁忌安全草稿，可微调或点「重拟」。'
  }
  if (reason === 'no_provider' || reason === 'disabled') {
    return '当前环境未启用模型通道，已提供离线安全草稿供直接微调。'
  }
  if (reason === 'timeout') {
    return '模型响应超时，已先提供离线安全草稿，可稍后点「重拟」。'
  }
  return '本次模型未返回可用草稿，已自动提供离线安全草稿，可补充目的后点「重拟」。'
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
  selectedScene.value = null
  customHint.value = props.contextHint || ''
  lastLoadedHint = ''
  draftText.direct = ''
  draftText.warm = ''
  draftText.recommend = ''
  copiedStyle.value = null
  adoptedStyle.value = null
}

async function loadScripts() {
  if (!props.personId) return
  const reqId = ++requestSeq
  const targetPersonId = props.personId
  const trimmedHint = customHint.value.trim()
  lastLoadedHint = trimmedHint
  loading.value = true
  error.value = ''
  copiedStyle.value = null
  adoptedStyle.value = null
  try {
    const data = await v116Api.generateFollowupScript(targetPersonId, {
      style: 'all',
      ...(selectedScene.value ? { scene: selectedScene.value } : {}),
      context_hint: trimmedHint || null,
    })
    if (reqId !== requestSeq || targetPersonId !== props.personId) return
    result.value = data
    draftText.direct = data.scripts.direct?.text ?? data.scripts.warm.text
    draftText.warm = data.scripts.warm.text
    draftText.recommend = data.scripts.recommend.text
    if (activeStyle.value === 'direct' && !data.scripts.direct) {
      activeStyle.value = 'warm'
    }
  } catch (err) {
    if (reqId !== requestSeq || targetPersonId !== props.personId) return
    error.value = err instanceof Error ? err.message : '话术生成失败，请稍后重试'
  } finally {
    if (reqId === requestSeq) {
      loading.value = false
    }
  }
}

function handleHintSubmit() {
  if (loading.value) return
  void loadScripts()
}

function handleRegenerate() {
  if (loading.value || adopting.value) return
  const snapPersonId = props.personId
  const snapStyle = activeStyle.value
  const snapProductId = currentVariant.value?.recommended_product?.id ?? null
  if (result.value && snapPersonId) {
    void v116Api
      .adoptFollowupScript(snapPersonId, {
        style: snapStyle,
        action: 'regenerate',
        product_id: snapProductId,
        edited: false,
      })
      .catch(() => undefined)
  }
  void loadScripts()
}

function toggleScene(scene: FollowupScriptScene) {
  if (loading.value) return
  selectedScene.value = selectedScene.value === scene ? null : scene
  if (scene === 'gift' && selectedScene.value === 'gift') {
    activeStyle.value = 'recommend'
  } else if (scene === 'report' && selectedScene.value === 'report') {
    activeStyle.value = 'direct'
  } else if ((scene === 'icebreak' || scene === 'thanks') && selectedScene.value) {
    activeStyle.value = 'warm'
  }
  void loadScripts()
}

async function handleCopy() {
  const text = currentText.value.trim()
  if (!text || adopting.value) return
  // 同步快照状态，防 await 期间切换风格或人物串线
  const snapPersonId = props.personId
  const snapStyle = activeStyle.value
  const snapProductId = currentVariant.value?.recommended_product?.id ?? null
  const snapEdited = isEdited.value

  const copied = await copyToClipboard(text)
  if (!copied) {
    toast.info('当前环境不支持自动复制，请长按正文手动复制')
    return
  }
  if (props.personId === snapPersonId) {
    copiedStyle.value = snapStyle
  }
  toast.success('已复制到剪贴板')
  try {
    await v116Api.adoptFollowupScript(snapPersonId, {
      style: snapStyle,
      action: 'copy',
      product_id: snapProductId,
      edited: snapEdited,
    })
    emit('adopted', { personId: snapPersonId, style: snapStyle, action: 'copy' })
  } catch {
    // 遥测反馈失败不打断用户复制
  }
}

async function handleAdopt() {
  const text = currentText.value.trim()
  if (!text || adopting.value) return
  // 同步快照状态，防 await 期间切换风格或人物串线
  const snapPersonId = props.personId
  const snapStyle = activeStyle.value
  const snapProductId = currentVariant.value?.recommended_product?.id ?? null
  const snapEdited = isEdited.value

  adopting.value = true
  try {
    let copied = copiedStyle.value === snapStyle
    if (!copied) {
      copied = await copyToClipboard(text)
      if (copied && props.personId === snapPersonId) {
        copiedStyle.value = snapStyle
      }
    }
    await v116Api.adoptFollowupScript(snapPersonId, {
      style: snapStyle,
      action: 'adopt',
      product_id: snapProductId,
      edited: snapEdited,
    })
    if (props.personId === snapPersonId) {
      adoptedStyle.value = snapStyle
    }
    toast.success(copied ? '已复制并记下采纳反馈' : '已记下采纳反馈（请手动复制正文）')
    emit('adopted', { personId: snapPersonId, style: snapStyle, action: 'adopt' })
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '采纳反馈记录失败')
  } finally {
    adopting.value = false
  }
}

function onStyleChange(val: string) {
  if (val === 'direct' || val === 'recommend' || val === 'warm') {
    activeStyle.value = val
  }
}

watch(
  () => [props.open, props.personId, props.contextHint, props.initialStyle] as const,
  ([isOpen, pid, hint, initStyle], prev) => {
    const prevPid = prev?.[1]
    const prevHint = prev?.[2] ?? ''
    const nextHint = (hint || '').trim()

    if (prevPid !== undefined && pid !== prevPid) {
      resetStateForPerson()
      activeStyle.value = initStyle
    }
    if (isOpen) {
      const hintChanged = nextHint !== prevHint.trim() && nextHint !== lastLoadedHint
      if (hintChanged) {
        customHint.value = nextHint
      }
      const needsFetch =
        !result.value || result.value.person_id !== pid || pid !== prevPid || hintChanged
      if (needsFetch && !loading.value) {
        if (!result.value || result.value.person_id !== pid || pid !== prevPid) {
          activeStyle.value = initStyle
        }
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
    description="结合整人综述、近期动态与人情往来定制，严格避开雷区禁忌"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-4" data-testid="followup-script-sheet">
      <!-- 场景快选 + 补充本次目的 -->
      <div class="space-y-2.5" data-testid="followup-scene-bar">
        <div class="flex flex-wrap gap-2">
          <button
            v-for="opt in SCENE_OPTIONS"
            :key="opt.value"
            type="button"
            :disabled="loading"
            :aria-pressed="selectedScene === opt.value"
            :data-testid="`followup-scene-${opt.value}`"
            class="k-tactile relative inline-flex min-h-[36px] items-center rounded-full border px-3 text-[12.5px] font-medium transition-colors before:absolute before:-inset-y-1.5 before:inset-x-0 before:content-[''] sm:before:hidden"
            :class="
              selectedScene === opt.value
                ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]'
                : 'border-[var(--border-hairline)] bg-[var(--bg-grouped)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            "
            @click="toggleScene(opt.value)"
          >
            {{ opt.label }}
          </button>
        </div>

        <form class="flex items-center gap-2" @submit.prevent="handleHintSubmit">
          <input
            v-model="customHint"
            type="text"
            maxlength="240"
            data-testid="followup-context-input"
            placeholder="补充一句本次联系目的（如：约下周喝茶聊 Q3 方案）"
            class="min-h-[44px] min-w-0 flex-1 rounded-[var(--radius-sm)] border border-[var(--border-hairline)] bg-[var(--bg-grouped)] px-3 text-[16px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] outline-none focus:border-[var(--accent)] sm:text-[13.5px]"
          />
          <KButton
            variant="line"
            size="sm"
            type="submit"
            :disabled="loading"
            data-testid="followup-apply-hint-btn"
            class="min-h-[44px] shrink-0"
          >
            定制
          </KButton>
        </form>
      </div>

      <!-- 三风格切换 -->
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
        class="flex items-start gap-2.5 border-y border-[var(--border-hairline)] py-2.5 text-[12.5px] text-[var(--text-secondary)]"
        data-testid="followup-taboo-guard"
      >
        <SealMark text="忌" size="sm" />
        <div class="min-w-0 flex-1 leading-relaxed">
          <div v-if="result.taboos_guarded.length > 0">
            已自动避开：{{ result.taboos_guarded.join(' · ') }}
          </div>
          <div v-if="result.blocked_products_count > 0" class="text-[12px] text-[var(--text-tertiary)]">
            已过滤 {{ result.blocked_products_count }} 件触碰禁忌、超预算或近期已购商品
          </div>
        </div>
      </div>

      <!-- 人群标签条 -->
      <div
        v-if="result && result.persona_tags.length > 0"
        class="flex flex-wrap items-center gap-1.5"
      >
        <span class="text-[11.5px] text-[var(--text-tertiary)]">画像标签</span>
        <KTag v-for="tag in result.persona_tags" :key="tag">{{ tag }}</KTag>
      </div>

      <!-- 加载态 -->
      <div v-if="loading" class="flex items-center gap-2 py-8 text-[13.5px] text-[var(--text-tertiary)]">
        <KSpinner size="sm" />
        <span>正在结合完整档案与本次场景起草话术…</span>
      </div>

      <!-- 错误态 -->
      <div
        v-else-if="error"
        role="alert"
        class="border-l-2 border-[var(--semantic-urgent)] pl-3 text-[13.5px] text-[var(--semantic-urgent)]"
      >
        <div>{{ error }}</div>
        <button
          type="button"
          class="mt-1 inline-flex min-h-[44px] items-center text-[13px] font-medium text-[var(--text-primary)] underline underline-offset-4"
          @click="loadScripts"
        >
          重试生成
        </button>
      </div>

      <!-- 话术正文与依据 -->
      <template v-else-if="currentVariant">
        <!-- 离线 / 禁忌兜底诚实提示 -->
        <div
          v-if="fallbackNotice"
          data-testid="followup-fallback-notice"
          class="rounded-[var(--radius-sm)] bg-[var(--semantic-warning-soft)] px-3 py-2 text-[12px] leading-relaxed text-[var(--semantic-warning)]"
        >
          {{ fallbackNotice }}
        </div>

        <!-- 推品信息条（仅带礼/推品且存在合规在售品时展示） -->
        <div
          v-if="activeStyle === 'recommend' && currentVariant.recommended_product"
          class="flex items-baseline justify-between gap-3 border-b border-[var(--border-hairline)] pb-2.5"
          data-testid="followup-product-badge"
        >
          <div class="min-w-0">
            <div class="text-[11.5px] text-[var(--text-tertiary)]">本次带出合规品</div>
            <div class="text-[14px] font-medium text-[var(--text-primary)]">
              {{ currentVariant.recommended_product.name }}
              <span
                v-if="currentVariant.recommended_product.price_label"
                class="num ml-1.5 text-[12.5px] font-normal text-[var(--text-secondary)]"
              >
                {{ currentVariant.recommended_product.price_label }}
              </span>
            </div>
          </div>
          <span class="shrink-0 text-[11.5px] text-[var(--text-tertiary)]">
            {{ currentVariant.recommended_product.category }}
          </span>
        </div>

        <!-- 切入思路 -->
        <div
          v-if="currentVariant.strategy"
          data-testid="followup-strategy-note"
          class="rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3 py-2 text-[12.5px] leading-relaxed text-[var(--text-secondary)]"
        >
          <span class="font-medium text-[var(--text-primary)]">切入思路：</span>
          {{ currentVariant.strategy }}
        </div>

        <!-- 衬线话术编辑区（>=16px 防 iOS 自动缩放） -->
        <div class="space-y-1.5">
          <div class="flex items-center justify-between text-[12px] text-[var(--text-tertiary)]">
            <span>{{ currentVariant.label }} · 可直接微调</span>
            <span class="num">{{ currentText.length }} 字</span>
          </div>
          <textarea
            v-model="currentText"
            rows="4"
            maxlength="500"
            data-testid="followup-script-textarea"
            class="w-full resize-none rounded-[var(--radius-sm)] border border-[var(--border-strong)] bg-[var(--bg-grouped)]/60 px-3.5 py-3 font-serif text-[16px] leading-[1.8] text-[var(--text-primary)] outline-none transition-colors focus:border-[var(--accent)]"
          />
        </div>

        <!-- 参考依据 -->
        <div
          v-if="currentVariant.evidence_used.length > 0"
          class="space-y-1 border-t border-[var(--border-hairline)] pt-2.5 text-[12px] text-[var(--text-tertiary)]"
        >
          <div class="font-medium text-[var(--text-secondary)]">本次引用档案依据</div>
          <ul class="space-y-0.5">
            <li v-for="ev in currentVariant.evidence_used" :key="ev">· {{ ev }}</li>
          </ul>
        </div>
      </template>
    </div>

    <template #footer>
      <KButton
        variant="line"
        class="min-w-0 shrink-0 px-3 sm:px-4"
        :disabled="loading || adopting"
        data-testid="followup-regenerate-btn"
        @click="handleRegenerate"
      >
        <KIcon name="refresh" :size="14" />
        <span>重拟</span>
      </KButton>
      <KButton
        variant="line"
        class="min-w-0 flex-1 px-3 sm:px-4"
        :disabled="loading || !currentText.trim()"
        data-testid="followup-copy-btn"
        @click="handleCopy"
      >
        <KIcon :name="copiedStyle === activeStyle ? 'check' : 'copy'" :size="14" />
        <span class="truncate">{{ copiedStyle === activeStyle ? '已复制' : '一键复制' }}</span>
      </KButton>
      <KButton
        variant="primary"
        class="min-w-0 flex-1 px-3 sm:px-4"
        :loading="adopting"
        :disabled="loading || !currentText.trim()"
        data-testid="followup-adopt-btn"
        @click="handleAdopt"
      >
        <span class="truncate">{{ adoptedStyle === activeStyle ? '已采纳' : '复制并采纳' }}</span>
      </KButton>
    </template>
  </KSheet>
</template>
