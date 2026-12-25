<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { TodoTemplateOut } from '@/api/types'
import RecurrencePicker from '@/components/RecurrencePicker.vue'
import { formatRruleZh } from '@/lib/recurrence'
import { SCENARIO_PACKS, type ScenarioPack } from '@/lib/scenarioPacks'
import { useScheduleStore } from '@/stores/schedule'
import { KButton, KIcon, KInput, KSheet, KSpinner, KSwitch, useToast } from '@/ui'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  changed: []
}>()

const schedule = useScheduleStore()
const toast = useToast()

const templates = computed(() => schedule.templates)
const loading = computed(() => schedule.templatesLoading)
const busyId = ref<number | null>(null)
const importingPack = ref<string | null>(null)

// 新增表单
const newTitle = ref('')
const newDetail = ref('')
const newRrule = ref<string | null>('FREQ=DAILY')
const adding = ref(false)

// 行内编辑状态
const editingId = ref<number | null>(null)
const editTitle = ref('')
const editDetail = ref('')
const editRrule = ref<string | null>('FREQ=DAILY')

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      editingId.value = null
      void schedule.loadTemplates().catch((err) => {
        toast.error(err instanceof Error ? err.message : '固定待办加载失败')
      })
    }
  },
  { immediate: true },
)

async function addTemplate() {
  const title = newTitle.value.trim()
  if (!title || adding.value) return
  adding.value = true
  try {
    await schedule.createTemplate({
      title,
      detail: newDetail.value.trim() || null,
      rrule: newRrule.value || 'FREQ=DAILY',
    })
    newTitle.value = ''
    newDetail.value = ''
    newRrule.value = 'FREQ=DAILY'
    toast.success('已加入常驻固定待办')
    emit('changed')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '添加失败')
  } finally {
    adding.value = false
  }
}

function startEdit(item: TodoTemplateOut) {
  editingId.value = item.id
  editTitle.value = item.title
  editDetail.value = item.detail ?? ''
  editRrule.value = item.rrule || 'FREQ=DAILY'
}

function cancelEdit() {
  editingId.value = null
  editTitle.value = ''
  editDetail.value = ''
  editRrule.value = 'FREQ=DAILY'
}

async function saveEdit(item: TodoTemplateOut) {
  const title = editTitle.value.trim()
  if (!title) {
    toast.warning('标题不能为空')
    return
  }
  busyId.value = item.id
  try {
    await schedule.updateTemplate(item.id, {
      title,
      detail: editDetail.value.trim() || null,
      rrule: editRrule.value || 'FREQ=DAILY',
    })
    cancelEdit()
    toast.success('已保存修改，后续将按新规则生成')
    emit('changed')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '保存失败')
  } finally {
    busyId.value = null
  }
}

async function toggleActive(item: TodoTemplateOut, active: boolean) {
  busyId.value = item.id
  try {
    await schedule.updateTemplate(item.id, { is_active: active })
    toast.success(active ? '已启用该固定待办' : '已停用（后续不再自动生成）')
    emit('changed')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '更新状态失败')
  } finally {
    busyId.value = null
  }
}

async function importPack(pack: ScenarioPack) {
  if (importingPack.value) return
  importingPack.value = pack.key
  try {
    const res = await schedule.applyScenarioPack(pack)
    if (res.added > 0) {
      toast.success(`已套用「${pack.name}」${res.added} 条固定待办，可随时编辑或停用`)
      emit('changed')
    } else {
      toast.info(`「${pack.name}」里的条目都已经在列表中了`)
    }
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '导入场景包失败')
  } finally {
    importingPack.value = null
  }
}
</script>

<template>
  <KSheet
    :open="open"
    title="管理常驻固定待办"
    description="按重复规则自动加入「今日」清单；停用后不再新生成，不影响今天已有条目。"
    data-testid="todo-templates-sheet"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-6">
      <!-- 现有模板列表 -->
      <div>
        <div class="mb-2 flex items-center justify-between text-[12.5px] font-semibold text-ink-3">
          <span>当前模板（{{ templates.filter((t) => t.is_active).length }} 条启用）</span>
        </div>

        <div v-if="loading && !templates.length" class="flex items-center gap-2 py-6 text-[13px] text-ink-3">
          <KSpinner size="sm" />
          <span>加载中…</span>
        </div>

        <div v-else-if="templates.length" class="divide-y divide-line border-t border-b border-line">
          <div
            v-for="item in templates"
            :key="item.id"
            class="py-3"
            data-testid="todo-template-item"
          >
            <!-- 编辑态 -->
            <form
              v-if="editingId === item.id"
              class="space-y-2.5"
              @submit.prevent="saveEdit(item)"
            >
              <KInput
                v-model="editTitle"
                placeholder="固定待办标题"
                maxlength="200"
                data-testid="todo-template-edit-title"
              />
              <KInput
                v-model="editDetail"
                placeholder="补充说明（选填）"
                maxlength="2000"
                data-testid="todo-template-edit-detail"
              />
              <RecurrencePicker
                v-model:rrule="editRrule"
                :allow-lunar="false"
                :allow-none="false"
                :encode-until-in-rrule="true"
              />
              <div class="flex items-center gap-2">
                <KButton
                  variant="primary"
                  size="sm"
                  type="submit"
                  :loading="busyId === item.id"
                  data-testid="todo-template-save"
                >
                  保存
                </KButton>
                <KButton variant="text" size="sm" @click="cancelEdit">取消</KButton>
              </div>
            </form>

            <!-- 展示态 -->
            <div v-else class="flex items-start justify-between gap-3">
              <div class="min-w-0 flex-1">
                <div
                  class="text-[14.5px] font-medium"
                  :class="item.is_active ? 'text-ink' : 'text-ink-3 line-through'"
                >
                  {{ item.title }}
                </div>
                <div class="mt-0.5 flex flex-wrap items-center gap-x-2 text-[12px] text-ink-3">
                  <span>{{ formatRruleZh(item.rrule || 'FREQ=DAILY') }}</span>
                  <span v-if="item.detail">· {{ item.detail }}</span>
                </div>
              </div>
              <div class="flex shrink-0 items-center gap-2">
                <KButton
                  variant="text"
                  size="sm"
                  data-testid="todo-template-edit-btn"
                  @click="startEdit(item)"
                >
                  编辑
                </KButton>
                <KSwitch
                  :model-value="item.is_active"
                  :disabled="busyId === item.id"
                  :aria-label="`启用固定待办：${item.title}`"
                  @update:model-value="toggleActive(item, $event)"
                />
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 新增自定义模板 -->
      <form class="space-y-2.5 rounded-[10px] border border-line bg-bg-2/60 p-3.5" @submit.prevent="addTemplate">
        <div class="text-[12.5px] font-semibold text-ink-2">新增一条常驻固定待办</div>
        <KInput
          v-model="newTitle"
          placeholder="例如：回访 3 位老客户 / 核对今日售后"
          maxlength="200"
          data-testid="todo-template-new-title"
        />
        <KInput
          v-model="newDetail"
          placeholder="备注说明（选填）"
          maxlength="2000"
          data-testid="todo-template-new-detail"
        />
        <RecurrencePicker
          v-model:rrule="newRrule"
          :allow-lunar="false"
          :allow-none="false"
          :encode-until-in-rrule="true"
        />
        <KButton
          variant="primary"
          size="sm"
          type="submit"
          :loading="adding"
          :disabled="!newTitle.trim() || adding"
          data-testid="todo-template-new-submit"
        >
          <KIcon name="plus" :size="14" />
          <span>添加到常驻模板</span>
        </KButton>
      </form>

      <!-- 一键导入场景模板包 -->
      <div>
        <div class="mb-2 text-[12.5px] font-semibold text-ink-3">按场景一键套用日常包（套用后可自由编辑）</div>
        <div class="divide-y divide-line border-t border-b border-line">
          <div
            v-for="pack in SCENARIO_PACKS"
            :key="pack.key"
            class="flex items-center justify-between gap-3 py-3"
          >
            <div class="min-w-0">
              <div class="text-[13.5px] font-medium text-ink">{{ pack.name }}</div>
              <div class="mt-0.5 text-[12px] text-ink-3">{{ pack.hint }}</div>
            </div>
            <KButton
              variant="line"
              size="sm"
              class="shrink-0"
              :loading="importingPack === pack.key"
              :disabled="importingPack !== null"
              :data-testid="`import-pack-${pack.key}`"
              @click="importPack(pack)"
            >
              套用
            </KButton>
          </div>
        </div>
      </div>
    </div>
  </KSheet>
</template>
