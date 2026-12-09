<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NButton, NCard, NInput } from 'naive-ui'

import { ApiError } from '@/api/client'
import { enableDemo } from '@/demo/flag'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const username = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)

async function submit() {
  if (!username.value || !password.value) return
  // NButton 的 :loading 不会让按钮 disabled，也不会阻止原生 form submit，
  // 所以手快连点两下会发出两个 POST /auth/login（2026-12-07，R4-03）。
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await auth.login(username.value, password.value)
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : ''
    // G2（docs/50）：owner 登录默认直达管理后台，业务功能用另一个业务账号（真分离）。
    // 后台左上角有「进入业务应用」可以显式切回来。
    if (redirect) router.push(redirect)
    else router.push(auth.user?.role === 'owner' ? { name: 'admin' } : { name: 'assistant' })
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
  <div class="flex min-h-full items-center justify-center bg-bg px-5">
    <div class="w-full max-w-sm">
      <div class="mb-8 text-center">
        <div class="text-2xl font-semibold tracking-wide">Keeper</div>
        <p class="mt-1 text-sm text-ink-soft">投喂、记住、判断、提醒</p>
      </div>

      <NCard class="p-6" :content-style="{ padding: 0 }">
        <form class="space-y-4" @submit.prevent="submit">
          <div>
            <label class="mb-1 block text-sm text-ink-soft" for="username">账号</label>
            <NInput
              v-model:value="username"
              class="w-full"
              :input-props="{ id: 'username', autocomplete: 'username' }"
              placeholder="用户名 / 手机号 / 邮箱"
            />
          </div>
          <div>
            <label class="mb-1 block text-sm text-ink-soft" for="password">密码</label>
            <NInput
              v-model:value="password"
              type="password"
              class="w-full"
              :input-props="{ id: 'password', autocomplete: 'current-password' }"
              placeholder="••••••"
            />
          </div>

          <NAlert v-if="error" type="error" class="rounded-lg bg-accent-soft px-3 py-2 text-sm text-accent-deep">
            {{ error }}
          </NAlert>

          <NButton type="primary" attr-type="submit" class="w-full" :loading="busy" :disabled="busy">
            {{ busy ? '登录中…' : '登录' }}
          </NButton>
        </form>
      </NCard>

      <p class="mt-4 text-center text-xs text-ink-soft">账号由管理员发放，忘记密码请联系管理员。</p>
      <NButton secondary class="mt-6 w-full" @click="startDemo">
        离线演示（不连后端）
      </NButton>
      <p class="mt-2 text-center text-xs text-ink-soft">
        演示数据是预录的，不会写入你的账号。
      </p>
    </div>
  </div>
</template>
