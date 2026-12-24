<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { BUSINESS_NAV } from '@/nav'
import { useAuthStore } from '@/stores/auth'
import { useThemeStore } from '@/stores/theme'
import { useTodayStore } from '@/stores/today'
import { useTodayBadgeStore } from '@/stores/todayBadge'
import { KButton, KIcon, KSheet, type IconName } from '@/ui'

const IngestPanel = defineAsyncComponent(() => import('@/components/IngestPanel.vue'))
const SearchSheet = defineAsyncComponent(() => import('@/components/SearchSheet.vue'))

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const theme = useThemeStore()
const todayStore = useTodayStore()
const todayBadge = useTodayBadgeStore()

const navItems = BUSINESS_NAV
const isOwner = computed(() => auth.user?.role === 'owner')

const activeNav = computed(() => {
  const name = String(route.name ?? 'assistant')
  if (name === 'person') return 'persons'
  if (name === 'confirm') return 'today'
  return name
})

const hideFab = computed(() => {
  const name = String(route.name ?? '')
  return name === 'assistant' || name === 'confirm' || name === 'ingest'
})

const hideMobileTopBar = computed(() => {
  const name = String(route.name ?? '')
  return name === 'person' || name === 'confirm' || name === 'assistant'
})

const isFullHeightPage = computed(() => String(route.name ?? '') === 'assistant')

const todayShort = computed(() => {
  const d = new Date()
  const weekdays = ['周日', '周一', '周二', '周三', '周四', '周五', '周六']
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${m}/${day} ${weekdays[d.getDay()]}`
})

const displayName = computed(() => auth.user?.display_name || auth.user?.username || '用户')
const avatarLetter = computed(() => displayName.value.slice(0, 1).toUpperCase())
const roleText = computed(() => (isOwner.value ? '所有者' : '成员'))
const ingestOpen = ref(false)
const ingestMounted = ref(false)
const searchOpen = ref(false)
const searchMounted = ref(false)

function openIngest() {
  if (route.name === 'ingest') return
  ingestMounted.value = true
  ingestOpen.value = true
}

function openSearch() {
  searchMounted.value = true
  searchOpen.value = true
}

function toggleThemeQuick() {
  const next = theme.resolvedTheme === 'dark' ? 'light' : 'dark'
  theme.setMode(next)
}

async function signOut() {
  await auth.logout()
  void router.push({ name: 'login' })
}

function onGlobalKeydown(event: KeyboardEvent) {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    if (!searchOpen.value) {
      openSearch()
    } else {
      searchOpen.value = false
    }
    return
  }
  if (event.metaKey || event.ctrlKey || event.altKey) return
  if (event.key !== 'n' && event.key !== 'N') return
  const target = event.target as HTMLElement | null
  if (
    target &&
    (target.tagName === 'INPUT' ||
      target.tagName === 'TEXTAREA' ||
      target.tagName === 'SELECT' ||
      target.isContentEditable)
  ) {
    return
  }
  if (window.innerWidth >= 900 && route.name !== 'ingest') {
    event.preventDefault()
    openIngest()
  }
}

onMounted(() => {
  window.addEventListener('keydown', onGlobalKeydown)
  window.addEventListener('keeper:open-search', openSearch)
  if (auth.user && !todayBadge.loaded) {
    void todayStore
      .fetchToday()
      .then((data) => todayBadge.syncFromToday(data))
      .catch(() => undefined)
  }
})

onUnmounted(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  window.removeEventListener('keeper:open-search', openSearch)
})
</script>

<template>
  <div class="@container/app relative flex h-dvh w-full overflow-hidden bg-[var(--bg-canvas)] text-[var(--text-primary)]">
    <!-- 桌面：极简 Apple HIG 左侧栏 240px（无 pending 红标） -->
    <aside
      class="hidden w-[240px] shrink-0 flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-surface)] px-3 pt-5 pb-4 @[900px]/app:flex"
    >
      <div class="flex items-center justify-between px-2.5 pb-4">
        <RouterLink
          :to="{ name: 'assistant' }"
          class="type-title-3 tracking-[-0.02em] text-[var(--text-primary)]"
        >
          Keeper
        </RouterLink>
        <span class="num text-[12px] text-[var(--text-tertiary)]">{{ todayShort }}</span>
      </div>

      <div class="mb-5 space-y-2">
        <KButton
          variant="primary"
          class="w-full !justify-between !rounded-[var(--radius-md)]"
          @click="openIngest"
        >
          <span class="flex items-center gap-2">
            <KIcon name="plus" :size="16" :stroke-width="2.2" />
            <span>投喂</span>
          </span>
          <kbd class="rounded-[5px] bg-white/20 px-1.5 font-mono text-[11px] font-medium">
            N
          </kbd>
        </KButton>
        <button
          type="button"
          data-testid="global-search-trigger"
          class="flex h-[36px] w-full items-center justify-between rounded-[var(--radius-sm)] bg-[var(--bg-grouped)] px-3 text-[13px] text-[var(--text-tertiary)] transition-colors hover:text-[var(--text-primary)]"
          @click="openSearch"
        >
          <span class="flex items-center gap-2">
            <KIcon name="search" :size="14" />
            <span>检索…</span>
          </span>
          <kbd class="rounded-[4px] border border-[var(--border-hairline)] px-1 font-mono text-[10.5px]">⌘K</kbd>
        </button>
      </div>

      <nav aria-label="主导航" class="flex flex-col gap-0.5">
        <RouterLink
          v-for="item in navItems"
          :key="item.name"
          :to="{ name: item.name }"
          :aria-current="activeNav === item.name ? 'page' : undefined"
          class="relative flex h-[38px] items-center gap-2.5 rounded-[var(--radius-sm)] px-2.5 text-[14.5px] transition-colors"
          :class="
            activeNav === item.name
              ? 'bg-[var(--accent-soft)] font-semibold text-[var(--accent)]'
              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]'
          "
        >
          <KIcon :name="item.icon as IconName" :size="18" :stroke-width="activeNav === item.name ? 2 : 1.6" />
          <span>{{ item.label }}</span>
        </RouterLink>
      </nav>

      <div class="mt-auto border-t border-[var(--border-hairline)] pt-3">
        <div class="flex items-center justify-between px-2 py-1.5">
          <div class="flex min-w-0 items-center gap-2.5">
            <span
              class="grid h-[30px] w-[30px] shrink-0 place-items-center rounded-full bg-[var(--bg-grouped)] text-[12.5px] font-semibold text-[var(--text-primary)]"
            >
              {{ avatarLetter }}
            </span>
            <div class="min-w-0">
              <div class="truncate text-[13.5px] font-semibold leading-tight text-[var(--text-primary)]">
                {{ displayName }}
              </div>
              <div class="text-[11.5px] text-[var(--text-tertiary)]">{{ roleText }}</div>
            </div>
          </div>

          <button
            type="button"
            class="inline-flex h-[32px] w-[32px] shrink-0 items-center justify-center rounded-[8px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
            :title="theme.resolvedTheme === 'dark' ? '切换浅色外观' : '切换深色外观'"
            :aria-label="theme.resolvedTheme === 'dark' ? '切换浅色外观' : '切换深色外观'"
            data-testid="sidebar-theme-toggle"
            @click="toggleThemeQuick"
          >
            <KIcon :name="theme.resolvedTheme === 'dark' ? 'sun' : 'moon'" :size="16" />
          </button>
        </div>

        <div class="mt-1 flex flex-wrap gap-0.5 px-1">
          <RouterLink
            :to="{ name: 'settings' }"
            class="rounded-[6px] px-2 py-1 text-[12.5px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
          >
            设置
          </RouterLink>
          <RouterLink
            v-if="isOwner"
            :to="{ name: 'admin' }"
            class="rounded-[6px] px-2 py-1 text-[12.5px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
          >
            管理后台
          </RouterLink>
          <button
            type="button"
            class="rounded-[6px] px-2 py-1 text-[12.5px] text-[var(--text-tertiary)] transition-colors hover:bg-[var(--bg-grouped)] hover:text-[var(--text-primary)]"
            @click="signOut"
          >
            退出
          </button>
        </div>
      </div>
    </aside>

    <!-- 主内容区 -->
    <div class="relative flex min-w-0 flex-1 flex-col">
      <!-- 手机磨砂精简顶栏 -->
      <header
        v-if="!hideMobileTopBar"
        class="hig-chrome flex h-12 shrink-0 items-center justify-between border-b border-[var(--border-subtle)] px-4 @[900px]/app:hidden"
      >
        <RouterLink :to="{ name: 'assistant' }" class="type-title-3 text-[var(--text-primary)]">
          Keeper
        </RouterLink>
        <div class="flex items-center">
          <button
            type="button"
            aria-label="全局检索"
            title="全局检索"
            class="inline-flex h-[44px] w-[44px] items-center justify-center rounded-full text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            @click="openSearch"
          >
            <KIcon name="search" :size="19" />
          </button>
          <RouterLink
            v-if="isOwner"
            :to="{ name: 'admin' }"
            class="inline-flex h-[44px] items-center px-2 text-[13px] font-medium text-[var(--accent)]"
          >
            后台
          </RouterLink>
          <RouterLink
            :to="{ name: 'settings' }"
            aria-label="设置"
            title="设置"
            class="inline-flex h-[44px] w-[44px] items-center justify-center rounded-full text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
          >
            <KIcon name="gear" :size="19" />
          </RouterLink>
        </div>
      </header>

      <main
        class="no-scrollbar min-h-0 flex-1"
        :class="
          isFullHeightPage
            ? 'flex flex-col overflow-hidden'
            : 'overflow-y-auto px-4 pb-[136px] @[900px]/app:px-10 @[900px]/app:pb-16'
        "
      >
        <slot />
      </main>
    </div>

    <!-- 手机右下悬浮「＋ 投喂」药丸按钮 -->
    <button
      v-if="!hideFab"
      type="button"
      aria-label="投喂"
      class="fixed right-4 bottom-[calc(74px+env(safe-area-inset-bottom))] z-30 flex h-[48px] items-center gap-1.5 rounded-full bg-[var(--accent)] pr-5 pl-4 text-[15px] font-semibold text-white shadow-[var(--shadow-popover)] transition-transform active:scale-95 @[900px]/app:hidden"
      @click="openIngest"
    >
      <KIcon name="plus" :size="19" :stroke-width="2.4" />
      <span>投喂</span>
    </button>

    <KSheet v-model:open="ingestOpen" title="投喂" center>
      <IngestPanel v-if="ingestMounted" @navigate-confirm="ingestOpen = false" />
    </KSheet>

    <SearchSheet v-if="searchMounted" v-model:open="searchOpen" />

    <!-- 手机底部 5 tab 磨砂导航（无 pending 红标） -->
    <nav
      aria-label="主导航"
      class="hig-chrome fixed inset-x-0 bottom-0 z-20 flex border-t border-[var(--border-hairline)] px-1 pt-1 pb-[max(0.45rem,env(safe-area-inset-bottom))] @[900px]/app:hidden"
    >
      <RouterLink
        v-for="item in navItems"
        :key="item.name"
        :to="{ name: item.name }"
        :aria-current="activeNav === item.name ? 'page' : undefined"
        class="relative flex min-h-[48px] flex-1 flex-col items-center justify-center gap-0.5 text-[11px] font-medium transition-colors"
        :class="
          activeNav === item.name
            ? 'text-[var(--accent)]'
            : 'text-[var(--text-tertiary)]'
        "
      >
        <KIcon
          :name="item.icon as IconName"
          :size="22"
          :stroke-width="activeNav === item.name ? 2.1 : 1.6"
        />
        <span>{{ item.label }}</span>
      </RouterLink>
    </nav>
  </div>
</template>
