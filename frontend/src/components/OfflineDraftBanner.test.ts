// @vitest-environment happy-dom
import { describe, expect, it } from 'vitest'
import { createApp, h, nextTick, ref } from 'vue'

import OfflineDraftBanner, {
  clearOfflineDrafts,
  enqueueOfflineDraft,
  listOfflineDrafts,
} from './OfflineDraftBanner.vue'

describe('OfflineDraftBanner retryAll concurrency safety', () => {
  it('preserves drafts enqueued while retryAll requests are in flight', async () => {
    clearOfflineDrafts()
    const first = enqueueOfflineDraft({ text: '草稿一' })
    expect(first).not.toBeNull()

    const bannerRef = ref<{ retryAll: (silent?: boolean) => Promise<number> } | null>(null)
    let resolveSubmit!: () => void

    const submitDraft = () =>
      new Promise<void>((resolve) => {
        resolveSubmit = resolve
      })

    const container = document.createElement('div')
    document.body.appendChild(container)
    const app = createApp({
      render: () =>
        h(OfflineDraftBanner, {
          ref: bannerRef,
          autoRetry: false,
          submitDraft,
        }),
    })
    app.mount(container)
    await nextTick()

    const retryPromise = bannerRef.value!.retryAll(true)
    // Simulate a concurrent draft enqueued while the first upload is still awaiting
    const concurrent = enqueueOfflineDraft({ text: '并发新增草稿' })
    expect(concurrent).not.toBeNull()

    resolveSubmit()
    const flushed = await retryPromise
    await nextTick()

    expect(flushed).toBe(1)
    const remaining = listOfflineDrafts()
    expect(remaining.map((d) => d.id)).toEqual([concurrent!.id])

    app.unmount()
    container.remove()
    clearOfflineDrafts()
  })
})
