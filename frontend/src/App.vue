<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import {
  NConfigProvider,
  NDialogProvider,
  NMessageProvider,
} from 'naive-ui'

import AppShell from '@/components/AppShell.vue'
import { themeOverrides } from '@/theme'

const route = useRoute()
const isLogin = computed(() => route.name === 'login')
// 管理后台是独立界面：不显示业务侧栏/底部 tab，避免"后台里还挂着业务菜单"
const isAdminConsole = computed(() => route.meta.layout === 'admin')
</script>

<template>
  <!--
    ARCHITECTURE §7.6.2 落地约束 4：Provider 必须包住全部 RouterView 分支，
    包括登录页与管理后台这两条裸分支，否则 useMessage / useDialog 在那两个界面失效。
    约束 5：这里不传 :theme —— 不传时各组件回退自带的 light 主题，视觉与显式传 lightTheme
    完全等价，但显式传会把全部组件的 light 主题与 cssr 拖进入口 chunk（361 KB → 290 KB）。
    themeOverrides 只在 src/theme.ts 一处定义，把 styles.css 的 @theme 令牌映射过来。
    不挂 NNotificationProvider：全项目零 useNotification 调用（约束 4）。
  -->
  <NConfigProvider :theme-overrides="themeOverrides">
    <NMessageProvider>
      <NDialogProvider>
        <RouterView v-if="isLogin || isAdminConsole" />
        <AppShell v-else>
          <RouterView />
        </AppShell>
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
