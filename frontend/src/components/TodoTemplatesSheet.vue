<script setup lang="ts">
import { ref, watch } from 'vue'

import { api } from '@/api/client'
import type { TodoTemplateOut } from '@/api/types'
import { KButton, KIcon, KInput, KSheet, KSpinner, KSwitch, useToast } from '@/ui'

const props = defineProps<{
  open: boolean
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  changed: []
}>()

const toast = useToast()

const templates = ref<TodoTemplateOut[]>([])
const loading = ref(false)
const busyId = ref<number | null>(null)
const importingPack = ref<string | null>(null)

// 新增表单
const newTitle = ref('')
const newDetail = ref('')
const adding = ref(false)

// 行内编辑状态
const editingId = ref<number | null>(null)
const editTitle = ref('')
const editDetail = ref('')

interface ScenarioPack {
  key: string
  name: string
  hint: string
  items: { title: string; detail: string }[]
}

const SCENARIO_PACKS: ScenarioPack[] = [
  {
    key: 'retail',
    name: '私域零售日常包',
    hint: '适合茶酒 / 美妆 / 烘焙 / 高客单私域卖家',
    items: [
      { title: '复盘今日客户跟进', detail: '看一遍今天的重点咨询、意向与成交' },
      { title: '回复未读私信', detail: '把还没回的客户微信清一遍，别过夜' },
      { title: '核对今日订单与售后', detail: '确认发货进度与老客收到货后的反馈' },
      { title: '随手投喂客户新动态', detail: '有新喜好、禁忌或纪念日，随手记下来' },
    ],
  },
  {
    key: 'livestream',
    name: '直播运营日常包',
    hint: '适合带货 / 娱乐主播与 MCN 维护重点客户',
    items: [
      { title: '下播复盘互动与成交', detail: '看一遍今天的互动量、新粉与重点成交' },
      { title: '更新哥姐动态', detail: '记录重点支持者的新近况与偏好，随手投喂' },
      { title: '回复直播间私信', detail: '及时回复私信与售后咨询，不积压' },
      { title: '准备明日主推品与话题', detail: '核对明日主推款卖点与重点客户忌口' },
    ],
  },
  {
    key: 'advisor',
    name: '独立顾问日常包',
    hint: '适合保险 / 理财 / 定制 / 线下门店主理人',
    items: [
      { title: '回访 3 位近期沉默老客', detail: '结合客户近况发一句自然问候，不硬推销' },
      { title: '整理今日拜访与沟通记录', detail: '把聊天要点和约定投喂进档案' },
      { title: '查看未来 7 天生日与纪念日', detail: '提前准备祝福或贴心伴手礼' },
    ],
  },
]

async function load() {
  loading.value = true
  try {
    templates.value = await api.get<TodoTemplateOut[]>('/todo-templates')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '固定待办加载失败')
  } finally {
    loading.value = false
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      editingId.value = null
      void load()
    }
  },
  { immediate: true },
)

async function addTemplate() {
  const title = newTitle.value.trim()
  if (!title || adding.value) return
  adding.value = true
  try {
    const created = await api.post<TodoTemplateOut>('/todo-templates', {
      title,
      detail: newDetail.value.trim() || null,
    })
    templates.value = [created, ...templates.value]
    newTitle.value = ''
    newDetail.value = ''
    toast.success('已加入每日固定待办（明日起自动生成）')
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
}

function cancelEdit() {
  editingId.value = null
  editTitle.value = ''
  editDetail.value = ''
}

async function saveEdit(item: TodoTemplateOut) {
  const title = editTitle.value.trim()
  if (!title) {
    toast.warning('标题不能为空')
    return
  }
  busyId.value = item.id
  try {
    const updated = await api.patch<TodoTemplateOut>(`/todo-templates/${item.id}`, {
      title,
      detail: editDetail.value.trim() || null,
    })
    templates.value = templates.value.map((t) => (t.id === item.id ? updated : t))
    cancelEdit()
    toast.success('已保存修改，后续将按新内容生成')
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
    const updated = await api.patch<TodoTemplateOut>(`/todo-templates/${item.id}`, {
      is_active: active,
    })
    templates.value = templates.value.map((t) => (t.id === item.id ? updated : t))
    toast.success(active ? '已启用该每日待办' : '已停用（明天起不再自动生成）')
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
    const existing = new Set(templates.value.map((t) => t.title.trim()))
    let added = 0
    for (const item of pack.items) {
      if (existing.has(item.title)) continue
      const created = await api.post<TodoTemplateOut>('/todo-templates', {
        title: item.title,
        detail: item.detail,
      })
      templates.value.push(created)
      existing.add(item.title)
      added += 1
    }
    if (added > 0) {
      toast.success(`已导入「${pack.name}」${added} 条固定待办，可随时编辑或停用`)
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
    title="管理每日固定待办"
    description="这里修改的是每天自动生成的模板；停用后明天起不再出现，不影响今天已生成的条目。"
    data-testid="todo-templates-sheet"
    @update:open="emit('update:open', $event)"
  >
    <div class="space-y-6">
      <!-- 现有模板列表 -->
      <div>
        <div class="mb-2 flex items-center justify-between text-[12.5px] font-semibold text-ink-3">
          <span>当前模板（{{ templates.filter((t) => t.is_active).length }} 条启用）</span>
        </div>

        <div v-if="loading" class="flex items-center gap-2 py-6 text-[13px] text-ink-3">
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
                <p v-if="item.detail" class="mt-0.5 text-[12.5px] text-ink-3">
                  {{ item.detail }}
                </p>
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
      <form class="space-y-2.5 rounded-[12px] bg-bg-2 p-3.5" @submit.prevent="addTemplate">
        <div class="text-[12.5px] font-semibold text-ink-2">新增一条每日固定待办</div>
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
        <KButton
          variant="primary"
          size="sm"
          type="submit"
          :loading="adding"
          :disabled="!newTitle.trim() || adding"
          data-testid="todo-template-new-submit"
        >
          <KIcon name="plus" :size="14" />
          <span>添加到每日模板</span>
        </KButton>
      </form>

      <!-- 一键导入场景模板包 -->
      <div>
        <div class="mb-2 text-[12.5px] font-semibold text-ink-3">按场景一键导入日常包（导入后可自由编辑）</div>
        <div class="space-y-2">
          <div
            v-for="pack in SCENARIO_PACKS"
            :key="pack.key"
            class="flex items-center justify-between gap-3 rounded-[10px] border border-line bg-surface px-3.5 py-2.5"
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
              导入
            </KButton>
          </div>
        </div>
      </div>
    </div>
  </KSheet>
</template>
