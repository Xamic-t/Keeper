<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import AppShell from '@/components/AppShell.vue'
import { KConfirmHost, KToastHost } from '@/ui'

const route = useRoute()
const isLogin = computed(() => route.name === 'login')
// 管理后台是独立界面：不显示业务侧栏/底部 tab
const isAdminConsole = computed(() => route.meta.layout === 'admin')
</script>

<template>
  <RouterView v-if="isLogin || isAdminConsole" />
  <AppShell v-else>
    <RouterView />
  </AppShell>
  <KToastHost />
  <KConfirmHost />
</template>
