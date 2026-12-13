<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError } from '@/api/client'
import { enableDemo } from '@/demo/flag'
import { useAuthStore } from '@/stores/auth'
import { KButton, KInput } from '@/ui'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const username = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)

async function submit() {
  if (!username.value || !password.value) return
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await auth.login(username.value, password.value)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
    if (redirect) void router.push(redirect)
    else void router.push(auth.user?.role === 'owner' ? { name: 'admin' } : { name: 'assistant' })
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '登录失败，请稍后再试'
  } finally {
    busy.value = false
  }
}

function startDemo() {
  enableDemo()
  void router.push({ name: 'today', query: { demo: '1' } })
}
</script>

<template>
  <div class="flex min-h-dvh items-center justify-center bg-bg px-5 py-10 text-ink">
    <div class="w-full max-w-[360px]">
      <header class="mb-10 text-center">
        <h1 class="font-serif text-[40px] font-bold leading-none tracking-[0.02em] text-ink">
          Keeper
        </h1>
        <p class="mt-3 text-[14px] text-ink-2">人只做两件事：投喂，和查看</p>
      </header>

      <form class="space-y-4 border-t border-b border-line py-7" @submit.prevent="submit">
        <KInput
          id="username"
          v-model="username"
          label="账号"
          autocomplete="username"
          placeholder="用户名 / 手机号 / 邮箱"
        />

        <KInput
          id="password"
          v-model="password"
          label="密码"
          type="password"
          autocomplete="current-password"
          placeholder="请输入密码"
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
        >
          {{ busy ? '登录中…' : '登录' }}
        </KButton>
      </form>

      <p class="mt-4 text-center text-[12px] text-ink-3">
        账号由管理员发放，忘记密码请联系管理员。
      </p>

      <div class="mt-7">
        <KButton variant="line" block @click="startDemo">
          离线演示（不连后端）
        </KButton>
        <p class="mt-2 text-center text-[12px] text-ink-3">
          演示数据是预录的，不会写入你的账号。
        </p>
      </div>
    </div>
  </div>
</template>
