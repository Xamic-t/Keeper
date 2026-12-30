<script setup lang="ts">
import PersonsListPane from '@/components/PersonsListPane.vue'
import { KEmpty, KIcon } from '@/ui'

const HIGH_VALUE_ROLE_HINTS = [
  '老板',
  '领导',
  '贵人',
  '大客户',
  '合作伙伴',
  '决策人',
] as const
</script>

<template>
  <div
    class="mx-auto max-w-[1040px] @[900px]/app:-mx-14 @[900px]/app:grid @[900px]/app:min-h-full @[900px]/app:max-w-none @[900px]/app:grid-cols-[300px_minmax(0,1fr)]"
  >
    <div
      class="@[900px]/app:sticky @[900px]/app:top-0 @[900px]/app:max-h-[calc(100dvh-0px)] @[900px]/app:overflow-y-auto @[900px]/app:border-r @[900px]/app:border-[var(--border-hairline)] @[900px]/app:px-5 @[900px]/app:pb-10"
    >
      <PersonsListPane />
    </div>

    <div class="hidden place-items-center px-14 @[900px]/app:grid">
      <div class="max-w-[380px] text-center">
        <KEmpty
          title="选择一位客户或关键人"
          description="从左侧打开一份人物档案，见面前 30 秒看懂忌讳、偏好与近况，或点击「新建」添加客户。"
        >
          <template #icon>
            <div
              class="mx-auto mb-3 grid h-11 w-11 place-items-center rounded-full bg-[var(--bg-grouped)] text-[var(--text-tertiary)]"
            >
              <KIcon name="persons" :size="20" />
            </div>
          </template>
        </KEmpty>
        <div
          class="mt-4 flex flex-wrap items-center justify-center gap-1.5"
          aria-label="常见关键角色"
        >
          <span
            v-for="role in HIGH_VALUE_ROLE_HINTS"
            :key="role"
            class="rounded-full bg-[var(--semantic-neutral-fill)] px-2.5 py-0.5 text-[12px] text-[var(--text-secondary)]"
          >
            {{ role }}
          </span>
        </div>
      </div>
    </div>
  </div>
</template>
