<script setup lang="ts">
import { useRouter } from 'vue-router'

import IngestPanel from '@/components/IngestPanel.vue'
import PageHeader from '@/components/PageHeader.vue'
import { KButton } from '@/ui'

const router = useRouter()
</script>

<template>
  <div class="mx-auto max-w-[720px]">
    <PageHeader title="投喂" subtitle="截图、语音、一句话或微信长记录都能丢进来，系统抽完再让你核对。">
      <template #action>
        <KButton variant="line" size="sm" @click="router.push({ name: 'assistant' })">
          切换到对话
        </KButton>
      </template>
    </PageHeader>

    <IngestPanel />
  </div>
</template>
