<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/client'
import { BRAND_NAME_EN, BRAND_NAME_ZH, BRAND_SLOGAN } from '@/config/brand'
import { enableDemo } from '@/demo/flag'
import { useAuthStore } from '@/stores/auth'
import { KButton, KInput, KSegmented } from '@/ui'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

type Mode = 'login' | 'register'
const mode = ref<Mode>('login')
const MODE_OPTIONS = [
  { label: '账号登录', value: 'login' },
  { label: '凭邀请码注册', value: 'register' },
]

const username = ref('')
const password = ref('')
const inviteCode = ref('')
const displayName = ref('')
const error = ref('')
const busy = ref(false)

function switchMode(next: string | number) {
  mode.value = next === 'register' ? 'register' : 'login'
  error.value = ''
}

async function submit() {
  if (busy.value) return
  if (!username.value.trim() || !password.value) return
  if (mode.value === 'register' && !inviteCode.value.trim()) {
    error.value = '请先输入一次性邀请码'
    return
  }
  if (mode.value === 'register' && password.value.length < 8) {
    error.value = '密码至少 8 位'
    return
  }
  busy.value = true
  error.value = ''
  try {
    if (mode.value === 'register') {
      await auth.registerWithInvite({
        invite_code: inviteCode.value.trim(),
        username: username.value.trim(),
        password: password.value,
        display_name: displayName.value.trim() || undefined,
      })
      void router.push({ name: 'assistant' })
      return
    }
    await auth.login(username.value, password.value)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
    if (redirect) void router.push(redirect)
    else void router.push(auth.user?.role === 'owner' ? { name: 'admin' } : { name: 'assistant' })
  } catch (err) {
    error.value =
      err instanceof ApiError
        ? err.message
        : mode.value === 'register'
          ? '注册失败，请核对邀请码或稍后再试'
          : '登录失败，请稍后再试'
  } finally {
    busy.value = false
  }
}

function startDemo() {
  enableDemo()
  void router.push({ name: 'assistant', query: { demo: '1' } })
}
</script>

<template>
  <div class="akra-safe-top akra-safe-bottom flex min-h-dvh items-center justify-center bg-[var(--bg-canvas)] px-5 py-10 text-[var(--text-primary)]">
    <div class="w-full max-w-[380px]">
      <header class="mb-7 text-center">
        <div class="inline-flex items-baseline gap-2">
          <h1 class="type-large-title text-[var(--text-primary)]">
            {{ BRAND_NAME_ZH }}
          </h1>
          <span class="text-[14px] font-medium tracking-wide text-[var(--text-tertiary)]">
            {{ BRAND_NAME_EN }}
          </span>
        </div>
        <p class="type-subhead mt-2 text-[var(--text-secondary)]">
          {{ BRAND_SLOGAN }}
        </p>
      </header>

      <div class="mb-5 flex justify-center" data-testid="login-mode-switch">
        <KSegmented
          :model-value="mode"
          :options="MODE_OPTIONS"
          @update:model-value="switchMode"
        />
      </div>

      <form
        class="space-y-4 rounded-[var(--radius-lg)] bg-[var(--bg-surface)] p-6 shadow-[var(--shadow-card)]"
        @submit.prevent="submit"
      >
        <KInput
          v-if="mode === 'register'"
          id="invite-code"
          v-model="inviteCode"
          label="邀请码"
          autocomplete="off"
          placeholder="例如 AKR-XXXX-XXXX"
          data-testid="invite-code-input"
        />

        <KInput
          id="username"
          v-model="username"
          label="账号"
          autocomplete="username"
          placeholder="用户名 / 手机号 / 邮箱"
        />

        <KInput
          v-if="mode === 'register'"
          id="display-name"
          v-model="displayName"
          label="称呼（选填）"
          autocomplete="nickname"
          placeholder="显示在界面上的称呼"
          data-testid="register-display-name"
        />

        <KInput
          id="password"
          v-model="password"
          label="密码"
          type="password"
          :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
          :placeholder="mode === 'register' ? '请设置至少 8 位密码' : '请输入密码'"
        />

        <div
          v-if="error"
          role="alert"
          class="rounded-[10px] bg-seal-soft px-3.5 py-2.5 text-[13.5px] text-seal"
        >
          {{ error }}
        </div>

        <KButton
          variant="primary"
          type="submit"
          block
          :loading="busy"
          :disabled="busy"
          class="mt-2"
          data-testid="login-submit"
        >
          {{
            busy
              ? mode === 'register'
                ? '注册中…'
                : '登录中…'
              : mode === 'register'
                ? '凭邀请码注册并进入'
                : '登录'
          }}
        </KButton>
      </form>

      <p class="mt-4 text-center text-[12px] text-ink-3">
        {{
          mode === 'register'
            ? '一次性邀请码核销后即失效，注册成功自动激活对应套餐配额。'
            : '账号由管理员发放，或切换上方凭邀请码自助开通。'
        }}
      </p>

      <div class="mt-7">
        <KButton variant="line" block data-testid="demo-start-btn" @click="startDemo">
          先逛逛演示体验
        </KButton>
        <p class="mt-2 text-center text-[12px] text-ink-3">
          使用预置样板数据体验界面，不会影响你的正式账号。
        </p>
      </div>
    </div>
  </div>
</template>
