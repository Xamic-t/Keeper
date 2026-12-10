<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { NAlert, NButton, NCard, NInput, NSelect, NSpin, NTag, useMessage } from 'naive-ui'

import { api } from '@/api/client'
import type { ConfirmationGroup, PersonListItem } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import ImageLightbox, { type LightboxImage } from '@/components/ImageLightbox.vue'
import PageHeader from '@/components/PageHeader.vue'

const route = useRoute()
const groups = ref<ConfirmationGroup[]>([])
const persons = ref<PersonListItem[]>([])
const loading = ref(true)
const busy = ref<number | null>(null)
const error = ref('')
const message = useMessage()
const lightboxOpen = ref(false)
const lightboxIndex = ref(0)

const lightboxImages = computed<LightboxImage[]>(() => {
  const seen = new Map<string, LightboxImage>()
  for (const group of groups.value) {
    for (const item of group.items) {
      if (item.thumb_url && !seen.has(item.thumb_url)) {
        seen.set(item.thumb_url, {
          id: item.raw_input_id ?? item.id,
          url: item.thumb_url,
          title: group.nickname ? `${group.nickname} · ${item.content}` : item.content,
        })
      }
    }
  }
  return [...seen.values()]
})

function openLightbox(url: string) {
  const idx = lightboxImages.value.findIndex((img) => img.url === url)
  if (idx >= 0) {
    lightboxIndex.value = idx
    lightboxOpen.value = true
  }
}

function showError(err: unknown, fallback: string) {
  error.value = err instanceof Error ? err.message : fallback
}

/** 投喂页的「查看这批抽出了什么」会带 ?raw_input_id=（docs/50 F2）。 */
const rawInputId = computed(() => {
  const raw = route.query.raw_input_id
  const value = Number(Array.isArray(raw) ? raw[0] : raw)
  return Number.isFinite(value) && value > 0 ? value : null
})

async function load() {
  loading.value = true
  try {
    groups.value = await api.get<ConfirmationGroup[]>(
      '/confirmations',
      rawInputId.value ? { raw_input_id: rawInputId.value } : undefined,
    )
  } catch (err) {
    showError(err, '确认列表没取到，刷新试试')
  } finally {
    loading.value = false
  }
}

async function loadPersons() {
  const payload = await api.raw<{ data: PersonListItem[] }>('/persons?size=100')
  persons.value = payload.data
}

/**
 * 处理完一条后只在本地摘掉它，**不重新拉列表**。
 * 重新拉的话后端顺序一变，用户刚点过的那个人就会跳到别处，
 * 视线跟着跑，连着点几条会点错。
 */
function dropItem(itemId: number) {
  const next: ConfirmationGroup[] = []
  for (const group of groups.value) {
    const items = group.items.filter((item) => item.id !== itemId)
    if (items.length) next.push({ ...group, items })
  }
  groups.value = next
}

/** D-16 / D-11：事件 / 往来 / 新人各有自己的确认接口 */
const KIND_ENDPOINTS: Record<string, string> = {
  event: 'events',
  ledger: 'ledger',
  new_person: 'persons',
}

const KIND_LABELS: Record<string, string> = {
  event: '日程',
  ledger: '往来',
  new_person: '新联系人',
}

const itemKey = (item: { kind: string; id: number }) => `${item.kind}-${item.id}`

function dropTyped(item: { kind: string; id: number }) {
  const next: ConfirmationGroup[] = []
  for (const group of groups.value) {
    const items = group.items.filter((it) => !(it.kind === item.kind && it.id === item.id))
    if (items.length) next.push({ ...group, items })
  }
  groups.value = next
}

async function confirmTyped(item: { kind: string; id: number }) {
  const path = KIND_ENDPOINTS[item.kind]
  if (!path) return
  busy.value = item.id
  error.value = ''
  try {
    await api.post(`/confirmations/${path}/${item.id}/confirm`)
    dropTyped(item)
    message.success('已确认')
  } catch (err) {
    showError(err, '确认失败')
  } finally {
    busy.value = null
  }
}

async function rejectTyped(item: { kind: string; id: number }) {
  const path = KIND_ENDPOINTS[item.kind]
  if (!path) return
  busy.value = item.id
  error.value = ''
  try {
    await api.post(`/confirmations/${path}/${item.id}/reject`)
    dropTyped(item)
    message.success('已驳回')
  } catch (err) {
    showError(err, '驳回失败')
  } finally {
    busy.value = null
  }
}

async function confirmOne(factId: number) {
  busy.value = factId
  error.value = ''
  try {
    await api.post(`/confirmations/${factId}/confirm`)
    dropItem(factId)
    message.success('已确认，进档案了')
  } catch (err) {
    showError(err, '确认失败')
  } finally {
    busy.value = null
  }
}

async function rejectOne(factId: number) {
  busy.value = factId
  error.value = ''
  try {
    await api.post(`/confirmations/${factId}/reject`)
    dropItem(factId)
    message.success('已驳回')
  } catch (err) {
    showError(err, '驳回失败')
  } finally {
    busy.value = null
  }
}

/** 后端单次上限 200，这里按 50 分片：一批出问题只影响 50 条，也更好看进度。 */
const BATCH_CHUNK = 50

async function confirmAll() {
  busy.value = -1
  error.value = ''
  try {
    const factIds = groups.value
      .flatMap((group) => group.items)
      .filter((item) => item.kind === 'fact')
      .map((item) => item.id)
    if (!factIds.length) return

    // 以前一次把全部 id 发出去，超过后端上限就整个失败，一条都确认不了
    let done = 0
    for (let start = 0; start < factIds.length; start += BATCH_CHUNK) {
      const slice = factIds.slice(start, start + BATCH_CHUNK)
      // 每片 50 条逐条提交 + 建索引，30 秒容易不够
      await api.post('/confirmations/batch', { fact_ids: slice }, { timeoutMs: 90_000 })
      done += slice.length
    }

    // 只清掉 fact 卡片，归属待定的那些还得人工指定
    groups.value = groups.value
      .map((group) => ({ ...group, items: group.items.filter((item) => item.kind !== 'fact') }))
      .filter((group) => group.items.length > 0)
    message.success(`已全部确认 ${done} 条`)
  } catch (err) {
    showError(err, '批量确认失败')
  } finally {
    busy.value = null
  }
}

// 归属待定：每张卡片记一个选中的 person_id，确认后走 assign 接口
const pickedPerson = ref<Record<number, number>>({})

// 已归属事实的"改内容/改归属后确认"。后端契约早就有了，这里把它真正接进界面。
const editingId = ref<number | null>(null)
const editForm = ref({ content: '', category: 'preference', personId: 0 })

const CATEGORIES = [
  { value: 'permanent', label: '永久' },
  { value: 'taboo', label: '禁忌' },
  { value: 'structure', label: '结构' },
  { value: 'preference', label: '偏好' },
  { value: 'situation', label: '近况' },
  { value: 'mood', label: '情绪' },
]

const personOptions = computed(() =>
  persons.value.map((person) => ({ label: person.nickname, value: person.id })),
)

/** 编辑表单里 personId 用 0 表示"没选"，桥接成 null 让 NSelect 显示占位文案。 */
const editPersonId = computed<number | null>({
  get: () => editForm.value.personId || null,
  set: (value) => {
    editForm.value.personId = value ?? 0
  },
})

function startEdit(item: ConfirmationGroup['items'][number], personId: number | null) {
  editingId.value = item.id
  editForm.value = {
    content: item.content,
    category: item.category,
    personId: personId ?? 0,
  }
  error.value = ''
}

async function saveEdit(factId: number) {
  if (!editForm.value.content.trim()) {
    error.value = '内容不能为空'
    return
  }
  if (!editForm.value.personId) {
    error.value = '先选归属人'
    return
  }
  busy.value = factId
  error.value = ''
  try {
    await api.patch(`/confirmations/${factId}`, {
      person_id: editForm.value.personId,
      content: editForm.value.content.trim(),
      category: editForm.value.category,
    })
    editingId.value = null
    dropItem(factId)
    message.success('已修改并确认')
  } catch (err) {
    showError(err, '修改失败')
  } finally {
    busy.value = null
  }
}

async function assignOne(rawInputId: number) {
  const personId = pickedPerson.value[rawInputId]
  if (!personId) {
    error.value = '先选一个人'
    return
  }
  busy.value = rawInputId
  error.value = ''
  try {
    await api.post(`/raw-inputs/${rawInputId}/assign`, { person_id: personId })
    delete pickedPerson.value[rawInputId]
    dropItem(rawInputId)
    message.success('已指派，正在按这个人重新抽取')

    // 指派会触发后台重新抽取，抽出来的新事实应当出现在这个列表里。
    // 以前只弹一句话，界面什么都不变，用户以为没生效。抽取是异步的，
    // 所以过几秒再拉一次（拉早了只能拿到旧结果）。
    window.setTimeout(() => void load(), 3000)
  } catch (err) {
    showError(err, '指派失败')
  } finally {
    busy.value = null
  }
}

const factTotal = computed(() =>
  groups.value.reduce(
    (sum, group) => sum + group.items.filter((item) => item.kind === 'fact').length,
    0,
  ),
)

onMounted(async () => {
  await load()
  // 编辑已归属事实时也要选人，和归属待定一样复用这份列表
  await loadPersons().catch(() => undefined)
})
</script>

<template>
  <div class="mx-auto max-w-3xl">
    <PageHeader
      title="确认"
      subtitle="AI 抽出来的东西，点一遍才进档案"
      :action-label="factTotal > 0 ? '全部确认' : ''"
      @action="confirmAll()"
    />

    <NAlert v-if="rawInputId" type="info" class="mb-3 rounded-md px-3 py-2 text-xs text-ink-soft">
      只显示材料 #{{ rawInputId }} 抽出来的东西。
      <RouterLink :to="{ name: 'confirm' }" class="text-accent hover:underline">看全部</RouterLink>
    </NAlert>

    <NAlert v-if="error" type="warning" class="mb-3 rounded-md bg-warn/10 px-3 py-2 text-sm text-warn">
      {{ error }}
    </NAlert>

    <div v-if="loading" class="flex items-center gap-2 text-sm text-ink-soft">
      <NSpin size="small" /> 加载中…
    </div>

    <template v-else-if="groups.length">
      <section v-for="group in groups" :key="group.person_id ?? 'unknown'" class="mb-6">
        <h2 class="mb-2 text-sm font-medium text-ink-soft">
          {{ group.nickname }}
          <span class="text-xs">（{{ group.items.length }}）</span>
        </h2>

        <div class="space-y-2">
          <NCard v-for="item in group.items" :key="itemKey(item)" class="p-4" :content-style="{ padding: 0 }">
            <div class="mb-1 text-sm">{{ item.content }}</div>
            <div class="mb-3 flex flex-wrap items-center gap-2 text-xs text-ink-soft">
              <NTag size="small">
                {{ KIND_LABELS[item.kind] ?? item.category }}
              </NTag>
              <span v-if="item.kind === 'fact'">置信度 {{ (item.confidence * 100).toFixed(0) }}%</span>
              <button
                v-if="item.thumb_url"
                type="button"
                class="text-accent hover:underline"
                @click="openLightbox(item.thumb_url)"
              >
                看原图
              </button>
            </div>
            <blockquote
              v-if="item.evidence"
              class="mb-3 border-l-2 border-border-strong pl-3 text-xs text-ink-soft"
            >
              {{ item.evidence }}
            </blockquote>

            <!-- 归属待定：选人 → 指派，走 /raw-inputs/{id}/assign -->
            <div v-if="item.kind === 'unassigned'" class="flex gap-2">
              <NSelect
                v-model:value="pickedPerson[item.id]"
                :options="personOptions"
                placeholder="选一个人…"
                class="min-w-0 flex-1"
                :disabled="busy !== null"
              />
              <NButton
                type="primary"
                class="shrink-0"
                :disabled="busy !== null || !pickedPerson[item.id]"
                @click="assignOne(item.id)"
              >
                指派
              </NButton>
            </div>

            <!-- 事件 / 往来 / 新人：走各自的确认接口（D-16 / D-11） -->
            <div v-else-if="KIND_ENDPOINTS[item.kind]" class="flex gap-2">
              <NButton
                type="primary"
                size="small"
                :disabled="busy !== null"
                @click="confirmTyped(item)"
              >
                确认
              </NButton>
              <NButton
                size="small"
                quaternary
                :disabled="busy !== null"
                @click="rejectTyped(item)"
              >
                驳回
              </NButton>
            </div>

            <!-- 已归属事实：确认 / 驳回 / 改正后确认 -->
            <div v-else-if="editingId === item.id" class="space-y-2">
              <NInput
                v-model:value="editForm.content"
                type="textarea"
                :autosize="{ minRows: 3, maxRows: 6 }"
                maxlength="2000"
                class="w-full"
              />
              <div class="flex gap-2">
                <NSelect
                  v-model:value="editPersonId"
                  :options="personOptions"
                  placeholder="归属给谁…"
                  class="min-w-0 flex-1"
                />
                <NSelect
                  v-model:value="editForm.category"
                  :options="CATEGORIES"
                  class="min-w-0 flex-1"
                />
              </div>
              <div class="flex gap-2">
                <NButton type="primary" :disabled="busy !== null" @click="saveEdit(item.id)">
                  保存并确认
                </NButton>
                <NButton secondary :disabled="busy !== null" @click="editingId = null">取消</NButton>
              </div>
            </div>

            <div v-else class="flex gap-2">
              <NButton type="primary" :disabled="busy !== null" @click="confirmOne(item.id)">
                确认
              </NButton>
              <NButton secondary :disabled="busy !== null" @click="rejectOne(item.id)">
                驳回
              </NButton>
              <NButton secondary :disabled="busy !== null" @click="startEdit(item, group.person_id)">
                改
              </NButton>
            </div>
          </NCard>
        </div>
      </section>
    </template>

    <EmptyState v-else title="没有待确认的东西" hint="投喂截图后，AI 抽到的事实会出现在这里" />

    <ImageLightbox
      v-model:show="lightboxOpen"
      v-model:index="lightboxIndex"
      :images="lightboxImages"
    />
  </div>
</template>
