<script setup lang="ts">
withDefaults(
  defineProps<{
    lines?: number
    variant?: 'lines' | 'today' | 'list' | 'detail' | 'products'
  }>(),
  {
    lines: 3,
    variant: 'lines',
  },
)
</script>

<template>
  <!-- 纸/夜档案美学骨架屏：细分隔线 + 凹面微光扫掠占位条，零卡片堆砌，全量尊重 prefers-reduced-motion -->
  <div
    role="status"
    aria-busy="true"
    aria-label="正在加载"
    data-testid="k-skeleton"
    :data-variant="variant"
    class="k-skeleton-shimmer"
  >
    <!-- 今日页 2 列骨架 -->
    <div
      v-if="variant === 'today'"
      class="flex flex-col @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_300px] @[900px]/app:items-start @[900px]/app:gap-14"
    >
      <div class="space-y-6">
        <div>
          <div class="k-skeleton-bar mb-3 h-3 w-20" />
          <div class="divide-y divide-line border-t border-line">
            <div
              v-for="i in 3"
              :key="`t-${i}`"
              class="flex items-start gap-3 py-3.5"
              :style="{ '--shimmer-delay': `${(i - 1) * 90}ms` }"
            >
              <div class="k-skeleton-bar mt-0.5 h-5 w-5 shrink-0 rounded-[4px]" />
              <div class="min-w-0 flex-1 space-y-2">
                <div class="k-skeleton-bar h-4" :class="i === 2 ? 'w-3/5' : 'w-4/5'" />
                <div class="k-skeleton-bar h-3 w-1/3" />
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="mt-6 space-y-6 @[900px]/app:mt-0">
        <div class="border-y border-line py-4">
          <div class="flex items-center gap-3">
            <div class="k-skeleton-bar h-9 w-9 shrink-0 rounded-[4px]" />
            <div class="flex-1 space-y-2">
              <div class="k-skeleton-bar h-4 w-28" />
              <div class="k-skeleton-bar h-3 w-44" />
            </div>
          </div>
        </div>
        <div>
          <div class="k-skeleton-bar mb-3 h-3 w-16" />
          <div class="grid grid-cols-7 gap-1.5">
            <div v-for="d in 7" :key="`w-${d}`" class="k-skeleton-bar h-12 rounded-[6px]" />
          </div>
        </div>
      </div>
    </div>

    <!-- 人列表骨架 -->
    <div v-else-if="variant === 'list'" class="mt-1 divide-y divide-line">
      <div
        v-for="i in 5"
        :key="`l-${i}`"
        class="py-3.5"
        :style="{ '--shimmer-delay': `${(i - 1) * 75}ms` }"
      >
        <div class="flex items-baseline justify-between gap-2">
          <div class="k-skeleton-bar h-4 w-24" />
          <div class="k-skeleton-bar h-3 w-12" />
        </div>
        <div class="mt-2 flex items-center gap-2">
          <div class="k-skeleton-bar h-3 w-14" />
          <div class="k-skeleton-bar h-3" :class="i % 2 === 0 ? 'w-28' : 'w-20'" />
        </div>
      </div>
    </div>

    <!-- 人物档案详情骨架 -->
    <div
      v-else-if="variant === 'detail'"
      class="flex flex-col pt-3 @[900px]/app:grid @[900px]/app:grid-cols-[minmax(0,1fr)_296px] @[900px]/app:items-start @[900px]/app:gap-[52px]"
    >
      <div class="space-y-6">
        <div class="space-y-2.5 pb-2">
          <div class="k-skeleton-bar h-9 w-36" />
          <div class="k-skeleton-bar h-3.5 w-52" />
          <div class="flex gap-1.5 pt-1">
            <div class="k-skeleton-bar h-6 w-16 rounded-[5px]" />
            <div class="k-skeleton-bar h-6 w-20 rounded-[5px]" />
          </div>
        </div>

        <div class="border-l-2 border-line-2 pl-4 space-y-2">
          <div class="k-skeleton-bar h-4 w-full" />
          <div class="k-skeleton-bar h-4 w-5/6" />
          <div class="k-skeleton-bar h-4 w-2/3" />
        </div>

        <div class="border-t border-line pt-4">
          <div class="flex gap-6 border-b border-line pb-3">
            <div v-for="t in 4" :key="`tab-${t}`" class="k-skeleton-bar h-4 w-12" />
          </div>
          <div class="divide-y divide-line pt-2">
            <div v-for="r in 3" :key="`row-${r}`" class="py-3.5 space-y-2">
              <div class="k-skeleton-bar h-4" :class="r === 3 ? 'w-3/5' : 'w-4/5'" />
              <div class="k-skeleton-bar h-3 w-1/3" />
            </div>
          </div>
        </div>
      </div>

      <div class="mt-6 space-y-4 @[900px]/app:mt-8">
        <div class="rounded-[16px] border border-line bg-surface px-[18px] py-4 space-y-3">
          <div class="flex justify-between">
            <div class="k-skeleton-bar h-3 w-16" />
            <div class="k-skeleton-bar h-3 w-10" />
          </div>
          <div class="k-skeleton-bar h-10 w-24" />
          <div class="space-y-2 pt-1">
            <div v-for="f in 3" :key="`f-${f}`" class="k-skeleton-bar h-2.5 w-full" />
          </div>
        </div>
        <div class="divide-y divide-line">
          <div v-for="k in 3" :key="`k-${k}`" class="flex justify-between py-3">
            <div class="k-skeleton-bar h-3.5 w-14" />
            <div class="k-skeleton-bar h-3.5 w-24" />
          </div>
        </div>
      </div>
    </div>

    <!-- 产品列表骨架 -->
    <div v-else-if="variant === 'products'" class="divide-y divide-line border-y border-line">
      <div v-for="i in 4" :key="`p-${i}`" class="py-4 space-y-2.5">
        <div class="flex items-center justify-between gap-3">
          <div class="flex items-center gap-2">
            <div class="k-skeleton-bar h-5 w-32" />
            <div class="k-skeleton-bar h-4 w-12" />
            <div class="k-skeleton-bar h-4 w-16" />
          </div>
          <div class="k-skeleton-bar h-8 w-20 rounded-[6px]" />
        </div>
        <div class="k-skeleton-bar h-3.5" :class="i % 2 === 0 ? 'w-3/4' : 'w-5/6'" />
      </div>
    </div>

    <!-- 默认多行骨架 -->
    <div v-else class="space-y-3 py-4">
      <div
        v-for="i in lines"
        :key="i"
        class="k-skeleton-bar h-4"
        :class="i === lines ? 'w-2/3' : 'w-full'"
        :style="{ '--shimmer-delay': `${(i - 1) * 80}ms` }"
      />
    </div>
  </div>
</template>
