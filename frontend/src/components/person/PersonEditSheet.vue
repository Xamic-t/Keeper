<script setup lang="ts">
import { reactive, ref, watch } from 'vue'

import { api } from '@/api/client'
import type { PersonDetail, ProfileFieldOut } from '@/api/types'
import {
  KButton,
  KCheck,
  KChip,
  KInput,
  KSegmented,
  KSelect,
  KSheet,
  KTextarea,
  SectionHeader,
  useToast,
} from '@/ui'

const props = defineProps<{
  open: boolean
  personId: number
  detail: PersonDetail
  profileFields: ProfileFieldOut[]
}>()

const emit = defineEmits<{
  'update:open': [value: boolean]
  saved: []
  fieldsUpdated: [fields: ProfileFieldOut[]]
}>()

const toast = useToast()

const saving = ref(false)
const addingField = ref(false)
const customRoleInput = ref('')
const profileForm = reactive<Record<string, unknown>>({})
const newField = reactive({ label: '', type: 'text', layer: 'meta' })

const editForm = reactive({
  nickname: '',
  aliases: '',
  note: '',
  subject_type: 'personal',
  stage: 'familiar',
  roles: [] as string[],
  budget_min: '',
  budget_max: '',
  birthday_type: 'none' as 'none' | 'solar' | 'lunar',
  birthday_solar: '',
  birthday_lunar_month: '',
  birthday_lunar_day: '',
  birthday_lunar_leap: false,
  taboo: '',
})

const BIRTHDAY_TYPE_OPTIONS = [
  { value: 'none', label: '未填' },
  { value: 'solar', label: '公历' },
  { value: 'lunar', label: '农历' },
]

const STAGES = [
  { value: 'new', label: '新识' },
  { value: 'familiar', label: '熟悉' },
  { value: 'core', label: '核心' },
  { value: 'cold', label: '冷淡' },
]

const ROLE_LABELS: Record<string, string> = {
  老板: '老板',
  领导: '领导',
  贵人: '贵人',
  大客户: '大客户',
  合作伙伴: '合作伙伴',
  decision_maker: '决策人',
  customer: '客户',
  supplier: '供应商',
  dealer: '渠道伙伴',
  end_user: '终端用户',
  ge_jie: '核心贵人',
}
const ROLE_OPTIONS = Object.entries(ROLE_LABELS)
  .filter(([value]) => value !== 'ge_jie')
  .map(([value, label]) => ({ value, label }))

const SUBJECT_OPTIONS = [
  { value: 'personal', label: '个人' },
  { value: 'company', label: '企业客户' },
  { value: 'end_user', label: '终端用户' },
  { value: 'decision_team', label: '决策团队' },
]

const FIELD_TYPES = [
  { label: '文本', value: 'text' },
  { label: '数字', value: 'number' },
  { label: '日期', value: 'date' },
  { label: '单选', value: 'select' },
  { label: '多选', value: 'multi_select' },
  { label: '是/否', value: 'bool' },
]

const FIELD_LAYERS = [
  { label: '元数据', value: 'meta' },
  { label: '行为', value: 'behavior' },
  { label: '态度', value: 'attitude' },
]

const LAYER_LABELS: Record<string, string> = {
  meta: '元数据',
  behavior: '行为',
  attitude: '态度',
}

function hydrateFromDetail() {
  const d = props.detail
  const rel = d.relationship
  editForm.nickname = d.nickname
  editForm.aliases = (d.aliases ?? []).join('、')
  editForm.note = d.note ?? ''
  editForm.subject_type = d.subject_type ?? 'personal'
  editForm.stage = rel.stage
  editForm.roles = [...(rel.roles ?? [])]
  editForm.budget_min = rel.gift_budget_min ?? ''
  editForm.budget_max = rel.gift_budget_max ?? ''
  editForm.birthday_type =
    rel.birthday_type === 'lunar' ? 'lunar' : rel.birthday_type === 'solar' ? 'solar' : 'none'
  editForm.birthday_solar = rel.birthday_solar ?? ''
  editForm.birthday_lunar_month = rel.birthday_lunar?.month ? String(rel.birthday_lunar.month) : ''
  editForm.birthday_lunar_day = rel.birthday_lunar?.day ? String(rel.birthday_lunar.day) : ''
  editForm.birthday_lunar_leap = Boolean(rel.birthday_lunar?.is_leap)
  editForm.taboo = rel.taboo.join('、')
  customRoleInput.value = ''

  for (const key of Object.keys(profileForm)) delete profileForm[key]
  Object.assign(profileForm, (d.profile as Record<string, unknown>) ?? {})
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) hydrateFromDetail()
  },
  { immediate: true },
)

function fieldOptions(field: ProfileFieldOut): { label: string; value: string }[] {
  return field.options.map((item) => {
    if (typeof item === 'string') return { label: item, value: item }
    const record = item as { label?: string; value?: unknown }
    return { label: record.label ?? String(record.value ?? ''), value: String(record.value ?? '') }
  })
}

const profileText = (key: string): string => {
  const value = profileForm[key]
  return value === undefined || value === null ? '' : String(value)
}

const setProfileText = (key: string, value: string) => {
  profileForm[key] = value
}

function toggleRole(val: string) {
  if (editForm.roles.includes(val)) {
    editForm.roles = editForm.roles.filter((r) => r !== val)
  } else if (editForm.roles.length < 5) {
    editForm.roles = [...editForm.roles, val]
  }
}

function addCustomRole() {
  const val = customRoleInput.value.trim()
  if (!val) return
  if (!editForm.roles.includes(val) && editForm.roles.length < 5) {
    editForm.roles = [...editForm.roles, val]
  }
  customRoleInput.value = ''
}

async function saveArchive() {
  if (saving.value) return
  if (!editForm.nickname.trim()) {
    toast.warning('称呼不能为空')
    return
  }
  if (editForm.birthday_type === 'solar' && !editForm.birthday_solar) {
    toast.warning('选了公历生日，请填具体日期')
    return
  }
  if (editForm.birthday_type === 'lunar') {
    const m = Number(editForm.birthday_lunar_month)
    const d = Number(editForm.birthday_lunar_day)
    if (!Number.isInteger(m) || m < 1 || m > 12 || !Number.isInteger(d) || d < 1 || d > 30) {
      toast.warning('农历生日请填合法的月（1-12）和日（1-30）')
      return
    }
  }
  saving.value = true
  try {
    // B-09：以已有 profile 为底合并，保留被停用自定义字段的历史值不丢失
    const profilePayload: Record<string, unknown> = {
      ...((props.detail.profile as Record<string, unknown>) ?? {}),
    }
    for (const field of props.profileFields) {
      const value = profileForm[field.key]
      if (value === undefined || value === null || value === '') {
        delete profilePayload[field.key]
      } else {
        profilePayload[field.key] = value
      }
    }

    const aliases = editForm.aliases
      .split(/[、,，\n]+/)
      .map((item) => item.trim())
      .filter((item, idx, arr) => Boolean(item) && arr.indexOf(item) === idx)

    await api.patch(`/persons/${props.personId}`, {
      nickname: editForm.nickname.trim(),
      aliases,
      note: editForm.note.trim(),
      subject_type: editForm.subject_type,
      profile: profilePayload,
    })

    const relBody: Record<string, unknown> = {
      stage: editForm.stage,
      roles: editForm.roles,
      gift_budget_min: editForm.budget_min.trim() || null,
      gift_budget_max: editForm.budget_max.trim() || null,
      taboo: editForm.taboo
        .split(/[、,，\s]+/)
        .map((item) => item.trim())
        .filter(Boolean),
    }

    if (editForm.birthday_type === 'solar') {
      relBody.birthday_type = 'solar'
      relBody.birthday_solar = editForm.birthday_solar
      relBody.birthday_lunar = null
    } else if (editForm.birthday_type === 'lunar') {
      relBody.birthday_type = 'lunar'
      relBody.birthday_solar = null
      relBody.birthday_lunar = {
        month: Number(editForm.birthday_lunar_month),
        day: Number(editForm.birthday_lunar_day),
        is_leap: editForm.birthday_lunar_leap,
      }
    } else {
      relBody.birthday_type = null
      relBody.birthday_solar = null
      relBody.birthday_lunar = null
    }

    await api.patch(`/persons/${props.personId}/relationship`, relBody)
    emit('update:open', false)
    toast.success('已保存')
    emit('saved')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '没保存成功')
  } finally {
    saving.value = false
  }
}

async function addProfileField() {
  if (addingField.value) return
  if (!newField.label.trim()) {
    toast.warning('字段名不能为空')
    return
  }
  addingField.value = true
  try {
    const key = `f_${Date.now().toString(36)}`
    await api.post('/profile-fields', {
      key,
      label: newField.label.trim(),
      type: newField.type,
      layer: newField.layer,
    })
    const updated = await api.get<ProfileFieldOut[]>('/profile-fields')
    emit('fieldsUpdated', updated)
    newField.label = ''
    toast.success('字段已添加')
  } catch (err) {
    toast.error(err instanceof Error ? err.message : '加字段失败')
  } finally {
    addingField.value = false
  }
}
</script>

<template>
  <KSheet :open="open" title="编辑档案" @update:open="emit('update:open', $event)">
    <div class="space-y-4">
      <KInput v-model="editForm.nickname" label="称呼" maxlength="50" />

      <KInput
        v-model="editForm.aliases"
        label="别名 / 微信备注（用顿号或逗号分开）"
        placeholder="比如：老王、王总、David"
      />

      <div>
        <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">主体</div>
        <KSegmented
          :model-value="editForm.subject_type"
          :options="SUBJECT_OPTIONS"
          full-width
          @update:model-value="(v) => { editForm.subject_type = v }"
        />
      </div>

      <div data-testid="roles-select">
        <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">
          角色（可多选，可自定义，最多 5 个）
        </div>
        <div class="flex flex-wrap gap-2">
          <KChip
            v-for="r in ROLE_OPTIONS"
            :key="r.value"
            :active="editForm.roles.includes(r.value)"
            @click="toggleRole(r.value)"
          >
            {{ r.label }}
          </KChip>
          <KChip
            v-for="custom in editForm.roles.filter((x) => !(x in ROLE_LABELS))"
            :key="custom"
            :active="true"
            @click="toggleRole(custom)"
          >
            {{ custom }} ×
          </KChip>
        </div>
        <div class="mt-2 flex gap-2">
          <div class="flex-1">
            <KInput
              v-model="customRoleInput"
              placeholder="输入自定义角色后回车"
              maxlength="20"
              @keydown.enter.prevent="addCustomRole"
            />
          </div>
          <KButton variant="line" size="sm" class="h-11" @click="addCustomRole">加角色</KButton>
        </div>
      </div>

      <div>
        <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">阶段</div>
        <KSegmented
          :model-value="editForm.stage"
          :options="STAGES"
          full-width
          @update:model-value="(v) => { editForm.stage = v }"
        />
      </div>

      <div class="grid grid-cols-2 gap-2.5">
        <KInput
          v-model="editForm.budget_min"
          label="送礼预算 · 下限"
          inputmode="decimal"
          tabular
          placeholder="可空"
        />
        <KInput
          v-model="editForm.budget_max"
          label="上限"
          inputmode="decimal"
          tabular
          placeholder="可空"
        />
      </div>

      <div>
        <div class="mb-1.5 text-[12.5px] font-medium text-ink-3">生日</div>
        <KSegmented
          :model-value="editForm.birthday_type"
          :options="BIRTHDAY_TYPE_OPTIONS"
          full-width
          @update:model-value="(v) => { editForm.birthday_type = (v as 'none' | 'solar' | 'lunar') }"
        />
        <div v-if="editForm.birthday_type === 'solar'" class="mt-2.5">
          <KInput
            v-model="editForm.birthday_solar"
            label="公历日期"
            type="date"
            tabular
          />
        </div>
        <div v-else-if="editForm.birthday_type === 'lunar'" class="mt-2.5 space-y-2">
          <div class="grid grid-cols-2 gap-2.5">
            <KInput
              v-model="editForm.birthday_lunar_month"
              label="农历月（1-12）"
              inputmode="numeric"
              tabular
              placeholder="如 8"
            />
            <KInput
              v-model="editForm.birthday_lunar_day"
              label="农历日（1-30）"
              inputmode="numeric"
              tabular
              placeholder="如 15"
            />
          </div>
          <label class="flex items-center gap-2 text-[13px] text-ink-2">
            <KCheck v-model="editForm.birthday_lunar_leap" />
            <span>闰月</span>
          </label>
        </div>
      </div>

      <KInput
        v-model="editForm.taboo"
        label="禁忌（用顿号或逗号分开）"
        placeholder="比如：别提体重、不吃辣"
      />

      <KTextarea
        v-model="editForm.note"
        label="备注"
        :rows="2"
        maxlength="2000"
        placeholder="怎么认识的、该注意什么"
      />

      <!-- 自定义字段 -->
      <div class="pt-2">
        <SectionHeader title="自定义字段" :count="profileFields.length" />
        <div v-if="profileFields.length" class="mt-3 space-y-3">
          <div v-for="field in profileFields" :key="field.id">
            <KSelect
              v-if="field.type === 'select'"
              :label="`${field.label}（${LAYER_LABELS[field.layer] ?? field.layer}）`"
              :model-value="profileText(field.key)"
              :options="[{ label: '未填', value: '' }, ...fieldOptions(field)]"
              @update:model-value="(v) => setProfileText(field.key, String(v ?? ''))"
            />
            <div v-else-if="field.type === 'bool'" class="flex items-center justify-between py-1">
              <span class="text-[13px] text-ink-2">{{ field.label }}</span>
              <KCheck
                :model-value="Boolean(profileForm[field.key])"
                @update:model-value="(checked) => { profileForm[field.key] = checked }"
              />
            </div>
            <KInput
              v-else
              :label="`${field.label}（${LAYER_LABELS[field.layer] ?? field.layer}）`"
              :model-value="profileText(field.key)"
              :type="field.type === 'date' ? 'date' : 'text'"
              :placeholder="field.label"
              @update:model-value="(v) => setProfileText(field.key, v)"
            />
          </div>
        </div>

        <div class="mt-4 space-y-2 border-t border-line pt-3">
          <div class="text-[12px] text-ink-3">新增自定义字段</div>
          <KInput v-model="newField.label" placeholder="如：决策链角色" />
          <div class="grid grid-cols-2 gap-2">
            <KSelect
              :model-value="newField.type"
              :options="FIELD_TYPES"
              @update:model-value="(v) => { newField.type = String(v ?? 'text') }"
            />
            <KSelect
              :model-value="newField.layer"
              :options="FIELD_LAYERS"
              @update:model-value="(v) => { newField.layer = String(v ?? 'meta') }"
            />
          </div>
          <KButton
            variant="line"
            size="sm"
            :loading="addingField"
            @click="addProfileField"
          >
            添加字段
          </KButton>
        </div>
      </div>
    </div>

    <template #footer>
      <KButton variant="line" class="flex-1" @click="emit('update:open', false)">取消</KButton>
      <KButton
        variant="primary"
        class="flex-1"
        data-testid="info-save"
        :loading="saving"
        @click="saveArchive"
      >
        保存
      </KButton>
    </template>
  </KSheet>
</template>
