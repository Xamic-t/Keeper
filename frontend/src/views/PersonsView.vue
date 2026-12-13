<script setup lang="ts">
import PersonsListPane from '@/components/PersonsListPane.vue'
import { KEmpty, KIcon } from '@/ui'
</script>

<template>
  <div
    class="mx-auto max-w-[1040px] @[900px]/app:-mx-14 @[900px]/app:grid @[900px]/app:min-h-full @[900px]/app:max-w-none @[900px]/app:grid-cols-[300px_minmax(0,1fr)]"
  >
    <div
      class="@[900px]/app:sticky @[900px]/app:top-0 @[900px]/app:max-h-[calc(100dvh-0px)] @[900px]/app:overflow-y-auto @[900px]/app:border-r @[900px]/app:border-line @[900px]/app:px-5 @[900px]/app:pb-10"
    >
      <PersonsListPane />
    </div>

    <div class="hidden place-items-center px-14 @[900px]/app:grid">
      <KEmpty title="选一个人" description="从左侧打开一份私人档案，或点击「新建」添加联系人。">
        <template #icon>
          <div class="mx-auto mb-3 grid h-11 w-11 place-items-center rounded-full bg-bg-2 text-ink-3">
            <KIcon name="persons" :size="20" />
          </div>
        </template>
      </KEmpty>
    </div>
  </div>
</template>
