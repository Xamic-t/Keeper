<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NInput,
  NRadioButton,
  NRadioGroup,
  NSwitch,
  NTag,
} from 'naive-ui'

import { api } from '@/api/client'
import type { SettingsOut, TodoTemplateOut } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import { inputTestId } from '@/lib/testid'
import { demoEnabled, disableDemo } from '@/demo/flag'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const auth = useAuthStore()
const demoMode = demoEnabled()
const settings = ref<SettingsOut | null>(null)
const channelKind = ref<'wecom' | 'pushplus'>('wecom')
const channelName = ref('')
const channelSecret = ref('')
const error = ref('')
const message = ref('')

/**
 * 统一收口：每个会调接口的动作都过一遍。
 * 以前这里没有 catch，接口一错页面就静默白屏（评审 P3-1），
 * 用户只会看到"什么都没变"，不知道该干嘛。
 */
async function guard<T>(action: () => Promise<T>, fallback: string): Promise<T | null> {
  error.value = ''
  try {
    return await action()
  } catch (err) {
    error.value = err instanceof Error ? err.message : fallback
    return null
  }
}

async function load() {
  const data = await guard(() => api.get<SettingsOut>('/settings'), '设置没取到，刷新试试')
  if (data) settings.value = data
}

// ── 每日待办模板（docs/50 B2）─────────────────────────────
// 原来是硬编码 3 条，现在存表：能改、能停用。停用不删除，
// 所以「全关掉」之后不会再被种回默认 3 条。
const templates = ref<TodoTemplateOut[]>([])
const newTemplateTitle = ref('')

async function loadTemplates() {
  const items = await guard(
    () => api.get<TodoTemplateOut[]>('/todo-templates'),
    '模板没取到',
  )
  if (items) templates.value = items
}

async function addTemplate() {
  const title = newTemplateTitle.value.trim()
  if (!title) {
    error.value = '模板标题不能空着'
    return
  }
  const created = await guard(
    () => api.post('/todo-templates', { title }),
    '模板没加上',
  )
  if (created === null) return
  newTemplateTitle.value = ''
  await loadTemplates()
}

async function setTemplateActive(item: TodoTemplateOut, value: boolean) {
  const done = await guard(
    () => api.patch(`/todo-templates/${item.id}`, { is_active: value }),
    '没改成功',
  )
  if (done !== null) await loadTemplates()
}

/** DELETE 是停用不是真删（后端语义），按钮文案写「停用」免得用户以为没了。 */
async function deactivateTemplate(id: number) {
  const done = await guard(() => api.delete(`/todo-templates/${id}`), '停用失败')
  if (done !== null) await loadTemplates()
}

async function toggleKeepOriginal(value: boolean) {
  const data = await guard(
    () => api.patch<SettingsOut>('/settings', { keep_original_images: value }),
    '开关没保存成功',
  )
  if (data) settings.value = data
}

async function addChannel() {
  const name = channelName.value.trim()
  const secret = channelSecret.value.trim()
  if (!name || !secret) {
    error.value = channelKind.value === 'wecom' ? '要填 webhook 地址' : '要填 PushPlus token'
    return
  }

  const created = await guard(
    () =>
      api.post('/notification-channels', {
        kind: channelKind.value,
        name,
        ...(channelKind.value === 'wecom' ? { webhook: secret } : { token: secret }),
      }),
    '通道没添加成功',
  )
  if (created === null) return

  channelName.value = ''
  channelSecret.value = ''
  message.value = '通道已添加，点「测试」验一下能不能收到'
  await load()
}

async function testChannel(id: number) {
  message.value = ''
  const result = await guard(
    () => api.post<{ ok: boolean; channel: string }>(`/notification-channels/${id}/test`),
    '测试没发出去',
  )
  if (result === null) return
  message.value = result.ok ? '推送成功，去手机上看看' : '推送失败，检查 webhook / token 对不对'
}

async function removeChannel(id: number) {
  const done = await guard(() => api.delete(`/notification-channels/${id}`), '删除失败')
  if (done !== null) await load()
}

async function signOut() {
  await auth.logout()
  router.push({ name: 'login' })
}

function exitDemo() {
  disableDemo()
  // 重新加载，清掉 demo 期间内存里的状态
  window.location.href = '/login'
}

// ── 改密码 ──────────────────────────────────────────────
// 后端 /api/auth/password 一直存在，但前端从没调用过：
// 改了初始密码这件事只能靠命令行去做。
const passwordForm = ref({ old: '', next: '', again: '' })
const changingPassword = ref(false)

async function changePassword() {
  message.value = ''
  // :loading 不会让按钮 disabled，也不会阻止原生 form submit；不守卫的话连点两下
  // 会发两个 POST /auth/password，第二次因旧密码已改而报错，把成功结果盖掉
  // （2026-12-07，R4-03）。
  if (changingPassword.value) return
  if (passwordForm.value.next.length < 8) {
    error.value = '新密码至少 8 位'
    return
  }
  if (passwordForm.value.next !== passwordForm.value.again) {
    error.value = '两次输入的新密码不一致'
    return
  }
  changingPassword.value = true
  const done = await guard(
    () =>
      api.post('/auth/password', {
        old_password: passwordForm.value.old,
        new_password: passwordForm.value.next,
      }),
    '密码没改成',
  )
  changingPassword.value = false
  if (done === null) return
  passwordForm.value = { old: '', next: '', again: '' }
  message.value = '密码已修改，下次登录用新密码'
}

onMounted(() => {
  void load()
  void loadTemplates()
})

// NSwitch 是受控组件：读 settings、把切换直接转发给原来的 PATCH 函数，
// 保证「每次切换即保存」与服务端回填的时机都不变。
const keepOriginal = computed({
  get: () => settings.value?.keep_original_images ?? true,
  set: (value: boolean) => { void toggleKeepOriginal(value) },
})
</script>

<template>
  <div class="mx-auto max-w-2xl">
    <PageHeader title="设置" />

    <NCard v-if="demoMode" class="mb-4 border-accent/40 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-1 text-sm font-medium">当前是离线演示</h2>
      <p class="mb-3 text-xs text-ink-soft">
        所有数据来自预录 fixture，不会写库，也不调模型。关掉浏览器标签页也会自动退出。
      </p>
      <NButton secondary @click="exitDemo">退出演示</NButton>
    </NCard>

    <NAlert v-if="error" type="error" class="mb-4 rounded-lg bg-danger-soft px-3 py-2 text-sm text-danger">
      {{ error }}
    </NAlert>

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <label class="flex items-center justify-between">
        <span>
          <span class="block text-sm font-medium">保留聊天原图</span>
          <span class="block text-xs text-ink-soft">
            关掉后，识别完就把图片从磁盘删掉，只留文字（已经打开的缩略图会失效）
          </span>
        </span>
        <NSwitch v-model:value="keepOriginal" aria-label="保留聊天原图" />
      </label>
    </NCard>

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-1 text-sm font-medium">每日待办模板</h2>
      <p class="mb-3 text-xs text-ink-soft">
        每天自动加到「今日」清单里的固定动作。关掉就不再生成；停用不会删除，改天可以再打开。
      </p>

      <div v-if="templates.length" class="mb-3 space-y-2">
        <div
          v-for="item in templates"
          :key="item.id"
          class="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-sm"
        >
          <span :class="item.is_active ? '' : 'text-ink-soft line-through'">{{ item.title }}</span>
          <span class="flex items-center gap-3">
            <NSwitch
              :value="item.is_active"
              size="small"
              :aria-label="`启用模板：${item.title}`"
              @update:value="setTemplateActive(item, $event)"
            />
            <NButton
              v-if="item.is_active"
              quaternary
              size="tiny"
              class="text-ink-soft"
              @click="deactivateTemplate(item.id)"
            >
              停用
            </NButton>
          </span>
        </div>
      </div>

      <div class="flex gap-2">
        <NInput
          v-model:value="newTemplateTitle"
          placeholder="加一条每天固定要做的事"
          :input-props="inputTestId('template-title')"
          maxlength="200"
          @keydown.enter="addTemplate"
        />
        <NButton data-testid="template-add" @click="addTemplate">添加</NButton>
      </div>
    </NCard>

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-1 text-sm font-medium">推送通道</h2>
      <p class="mb-3 text-xs text-ink-soft">
        按优先级从上往下试，前一个失败自动降级到下一个。至少配一个，否则每日提醒只落库、不推送。
      </p>

      <div v-if="settings?.channels.length" class="mb-3 space-y-2">
        <div
          v-for="channel in settings.channels"
          :key="channel.id"
          class="flex items-center justify-between rounded-lg border border-border px-3 py-2 text-sm"
        >
          <span>{{ channel.name }} <NTag size="small" class="ml-1">{{ channel.kind }}</NTag></span>
          <span class="flex gap-3 text-xs">
            <NButton quaternary size="tiny" class="text-accent" @click="testChannel(channel.id)">测试</NButton>
            <NButton
              quaternary
              size="tiny"
              class="text-ink-soft hover:text-accent-deep"
              @click="removeChannel(channel.id)"
            >
              删除
            </NButton>
          </span>
        </div>
      </div>
      <NAlert v-else type="warning" class="mb-3 rounded-lg bg-warn-soft px-3 py-2 text-xs text-warn">
        还没有通道。现在提醒只会存进今日页，手机上收不到。
      </NAlert>

      <div class="space-y-2">
        <NRadioGroup v-model:value="channelKind" class="flex w-full gap-2">
          <NRadioButton value="wecom" label="企微机器人" class="flex-1" />
          <NRadioButton value="pushplus" label="PushPlus" class="flex-1" />
        </NRadioGroup>

        <NInput v-model:value="channelName" class="w-full" placeholder="通道名称，比如「客户群」" />
        <NInput
          v-model:value="channelSecret"
          class="w-full"
          :placeholder="
            channelKind === 'wecom' ? '企微群机器人 webhook 地址' : 'PushPlus token（pushplus.plus 登录后拿）'
          "
        />
        <NButton secondary class="w-full" @click="addChannel">添加通道</NButton>
      </div>

      <p class="mt-2 text-xs text-ink-soft">
        企微：群设置 → 群机器人 → 添加 → 复制 webhook。PushPlus：微信登录 pushplus.plus → 一对一推送 → 复制 token。
      </p>
      <NAlert v-if="message" type="info" class="mt-2 text-xs text-accent-deep">{{ message }}</NAlert>
    </NCard>

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-2 text-sm font-medium">改密码</h2>
      <form class="space-y-2" @submit.prevent="changePassword">
        <NInput
          v-model:value="passwordForm.old"
          type="password"
          class="w-full"
          :input-props="inputTestId('settings-password-old', { autocomplete: 'current-password' })"
          placeholder="当前密码"
        />
        <NInput
          v-model:value="passwordForm.next"
          type="password"
          class="w-full"
          :input-props="inputTestId('settings-password-next', { autocomplete: 'new-password' })"
          placeholder="新密码（至少 8 位）"
        />
        <NInput
          v-model:value="passwordForm.again"
          type="password"
          class="w-full"
          :input-props="inputTestId('settings-password-again', { autocomplete: 'new-password' })"
          placeholder="再输一次新密码"
        />
        <NButton
          secondary
          attr-type="submit"
          class="w-full"
          :loading="changingPassword"
          :disabled="changingPassword"
        >
          {{ changingPassword ? '保存中…' : '保存新密码' }}
        </NButton>
      </form>
    </NCard>

    <NCard class="mb-4 p-4" :content-style="{ padding: 0 }">
      <h2 class="mb-2 text-sm font-medium">数据</h2>
      <p class="mb-3 text-xs text-ink-soft">导出会打包成 ZIP，里面是你全部人的档案。</p>
      <NButton tag="a" href="/api/export" download secondary>导出全部数据</NButton>
    </NCard>

    <NButton secondary class="w-full" @click="signOut">退出登录</NButton>
  </div>
</template>
