<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { BUSINESS_NAV } from '@/nav'
import { useAuthStore } from '@/stores/auth'
import { useTodayStore } from '@/stores/today'
import { useTodayBadgeStore } from '@/stores/todayBadge'
import { KButton, KIcon, KSheet, type IconName } from '@/ui'

const IngestPanel = defineAsyncComponent(() => import('@/components/IngestPanel.vue'))
const SearchSheet = defineAsyncComponent(() => import('@/components/SearchSheet.vue'))

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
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
  return `${m}·${day} ${weekdays[d.getDay()]}`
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
  <div class="@container/app relative flex h-dvh w-full overflow-hidden bg-bg text-ink">
    <!-- 桌面：左侧栏 248px -->
    <aside
      class="hidden w-[248px] shrink-0 flex-col border-r border-line bg-bg-2 px-3.5 pt-[22px] pb-4 @[900px]/app:flex"
    >
      <div class="flex items-baseline justify-between px-2.5 pb-[18px]">
        <RouterLink
          :to="{ name: 'assistant' }"
          class="font-serif text-[21px] font-bold tracking-[0.02em] text-ink"
        >
          Keeper
        </RouterLink>
        <span class="num text-[12px] text-ink-3">{{ todayShort }}</span>
      </div>

      <div class="mb-[18px] space-y-2">
        <KButton
          variant="primary"
          class="w-full !justify-between"
          @click="openIngest"
        >
          <span class="flex items-center gap-2">
            <KIcon name="plus" :size="16" :stroke-width="2" />
            <span>投喂</span>
          </span>
          <kbd class="rounded-[4px] border border-current/40 px-1.5 font-mono text-[11px] opacity-65">
            N
          </kbd>
        </KButton>
        <button
          type="button"
          data-testid="global-search-trigger"
          class="flex h-[36px] w-full items-center justify-between rounded-[9px] border border-line bg-surface px-3 text-[13px] text-ink-3 transition-colors hover:border-line-2 hover:text-ink"
          @click="openSearch"
        >
          <span class="flex items-center gap-2">
            <KIcon name="search" :size="15" />
            <span>全局检索…</span>
          </span>
          <kbd class="rounded-[4px] border border-line px-1 font-mono text-[10.5px]">⌘K</kbd>
        </button>
        <RouterLink
          :to="{ name: 'confirm' }"
          data-testid="sidebar-confirm-link"
          class="flex h-[36px] w-full items-center justify-between rounded-[9px] border px-3 text-[13px] transition-colors"
          :class="
            route.name === 'confirm'
              ? 'border-line-2 bg-surface font-semibold text-ink'
              : todayBadge.pendingCount > 0
                ? 'border-seal/30 bg-seal-soft/70 font-medium text-ink hover:bg-seal-soft'
                : 'border-line bg-surface/60 text-ink-3 hover:border-line-2 hover:text-ink'
          "
        >
          <span class="flex items-center gap-2">
            <KIcon name="check" :size="15" />
            <span>待确认</span>
          </span>
          <span
            class="num rounded-full px-1.5 py-0.5 text-[11px] font-semibold leading-none"
            :class="
              todayBadge.pendingCount > 0
                ? 'bg-seal text-white'
                : 'bg-bg-2 text-ink-3'
            "
          >
            {{ todayBadge.pendingCount }}
          </span>
        </RouterLink>
      </div>

      <nav aria-label="主导航" class="flex flex-col gap-0.5">
        <RouterLink
          v-for="item in navItems"
          :key="item.name"
          :to="{ name: item.name }"
          :aria-current="activeNav === item.name ? 'page' : undefined"
          class="relative flex h-[38px] items-center gap-3 rounded-[8px] px-2.5 text-[14.5px] transition-colors"
          :class="
            activeNav === item.name
              ? 'bg-surface font-semibold text-ink shadow-[0_0_0_1px_var(--color-line)]'
              : 'text-ink-2 hover:bg-line hover:text-ink'
          "
        >
          <KIcon :name="item.icon as IconName" :size="19" :stroke-width="activeNav === item.name ? 1.9 : 1.6" />
          <span>{{ item.label }}</span>
          <span
            v-if="item.name === 'today' && todayBadge.hasDueToday"
            class="ml-auto h-1.5 w-1.5 rounded-full bg-seal"
            title="今天有到期"
          />
        </RouterLink>
      </nav>

      <div class="mt-auto border-t border-line pt-3">
        <div class="flex items-center gap-2.5 px-2.5 py-1.5">
          <span
            class="grid h-[30px] w-[30px] shrink-0 place-items-center rounded-full bg-ink text-[13px] font-semibold text-bg"
          >
            {{ avatarLetter }}
          </span>
          <div class="min-w-0">
            <div class="truncate text-[13.5px] font-semibold leading-tight text-ink">
              {{ displayName }}
            </div>
            <div class="text-[11.5px] text-ink-3">{{ roleText }}</div>
          </div>
        </div>
        <div class="mt-1 flex flex-wrap gap-0.5 px-1">
          <RouterLink
            :to="{ name: 'settings' }"
            class="rounded-[6px] px-2 py-1 text-[12.5px] text-ink-3 transition-colors hover:bg-line hover:text-ink"
          >
            设置
          </RouterLink>
          <RouterLink
            v-if="isOwner"
            :to="{ name: 'admin' }"
            class="rounded-[6px] px-2 py-1 text-[12.5px] text-ink-3 transition-colors hover:bg-line hover:text-ink"
          >
            管理后台
          </RouterLink>
          <button
            type="button"
            class="rounded-[6px] px-2 py-1 text-[12.5px] text-ink-3 transition-colors hover:bg-line hover:text-ink"
            @click="signOut"
          >
            退出
          </button>
        </div>
      </div>
    </aside>

    <!-- 主内容区 -->
    <div class="relative flex min-w-0 flex-1 flex-col">
      <!-- 手机精简顶栏（仅非对话/非详情页，提供设置入口） -->
      <header
        v-if="!hideMobileTopBar"
        class="flex h-12 shrink-0 items-center justify-between px-5 @[900px]/app:hidden"
      >
        <RouterLink :to="{ name: 'assistant' }" class="font-serif text-[19px] font-bold text-ink">
          Keeper
        </RouterLink>
        <div class="flex items-center gap-1">
          <button
            type="button"
            aria-label="全局检索"
            title="全局检索"
            class="relative inline-flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-[9px] text-ink-2 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-1.5 before:content-[''] @[900px]/app:before:hidden"
            @click="openSearch"
          >
            <KIcon name="search" :size="18" />
          </button>
          <RouterLink
            v-if="isOwner"
            :to="{ name: 'admin' }"
            class="rounded-[8px] px-2 py-1 text-[12.5px] text-ink-3 hover:bg-line hover:text-ink"
          >
            管理后台
          </RouterLink>
          <RouterLink
            :to="{ name: 'settings' }"
            aria-label="设置"
            title="设置"
            class="relative inline-flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-[9px] text-ink-2 transition-colors hover:bg-line hover:text-ink before:absolute before:-inset-1.5 before:content-[''] @[900px]/app:before:hidden"
          >
            <KIcon name="gear" :size="18" />
          </RouterLink>
        </div>
      </header>

      <main
        class="no-scrollbar min-h-0 flex-1"
        :class="
          isFullHeightPage
            ? 'flex flex-col overflow-hidden'
            : 'overflow-y-auto px-5 pb-[148px] @[900px]/app:px-14 @[900px]/app:pb-20'
        "
      >
        <slot />
      </main>
    </div>

    <!-- 手机右下悬浮「＋ 投喂」药丸按钮（在 / 与 /confirm 隐藏） -->
    <button
      v-if="!hideFab"
      type="button"
      aria-label="投喂"
      class="fixed right-[18px] bottom-[calc(76px+env(safe-area-inset-bottom))] z-30 flex h-[48px] items-center gap-2 rounded-full bg-ink pr-5 pl-4 text-[15px] font-semibold text-bg shadow-[0_8px_24px_rgb(0_0_0/0.20),0_1px_3px_rgb(0_0_0/0.12)] transition-transform active:scale-95 @[900px]/app:hidden"
      @click="openIngest"
    >
      <KIcon name="plus" :size="19" :stroke-width="2.2" />
      <span>投喂</span>
    </button>

    <!-- 快捷投喂面板（按需懒载，与 /ingest 共享 IngestPanel） -->
    <KSheet v-model:open="ingestOpen" title="投喂" center>
      <IngestPanel v-if="ingestMounted" @navigate-confirm="ingestOpen = false" />
    </KSheet>

    <!-- 全局分层检索面板（⌘K / Ctrl+K，按需懒载） -->
    <SearchSheet v-if="searchMounted" v-model:open="searchOpen" />

    <!-- 手机底部 5 tab 导航 -->
    <nav
      aria-label="主导航"
      class="fixed inset-x-0 bottom-0 z-20 flex border-t border-line bg-bg/85 px-1.5 pt-1.5 pb-[max(0.5rem,env(safe-area-inset-bottom))] backdrop-blur-xl @[900px]/app:hidden"
    >
      <RouterLink
        v-for="item in navItems"
        :key="item.name"
        :to="{ name: item.name }"
        :aria-current="activeNav === item.name ? 'page' : undefined"
        class="relative flex min-h-[48px] flex-1 flex-col items-center justify-center gap-0.5 text-[10.5px] font-medium transition-colors"
        :class="activeNav === item.name ? 'text-ink' : 'text-ink-3'"
      >
        <KIcon
          :name="item.icon as IconName"
          :size="22"
          :stroke-width="activeNav === item.name ? 2 : 1.6"
        />
        <span>{{ item.label }}</span>
        <span
          v-if="item.name === 'today' && todayBadge.hasDueToday"
          class="absolute top-1 left-[calc(50%+9px)] h-1.5 w-1.5 rounded-full bg-seal ring-2 ring-bg"
        />
      </RouterLink>
    </nav>
  </div>
</template>
