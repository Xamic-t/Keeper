import { beforeEach, describe, expect, it } from 'vitest'
import { createApp, defineComponent, nextTick, ref } from 'vue'

import { useOfflineDraft } from './offlineDraft'

describe('useOfflineDraft', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  it('restores saved draft on mount and clears storage when emptied', async () => {
    localStorage.setItem('keeper:draft:test', '未发出的草稿内容')
    const state = { text: ref('') }
    const Comp = defineComponent({
      setup() {
        const { isOnline, clearDraft } = useOfflineDraft('keeper:draft:test', state.text)
        return { text: state.text, isOnline, clearDraft }
      },
      template: '<div>{{ text }}</div>',
    })

    const host = document.createElement('div')
    document.body.appendChild(host)
    const app = createApp(Comp)
    app.mount(host)

    expect(state.text.value).toBe('未发出的草稿内容')

    state.text.value = '更新后的草稿'
    await nextTick()
    expect(localStorage.getItem('keeper:draft:test')).toBe('更新后的草稿')

    state.text.value = ''
    await nextTick()
    expect(localStorage.getItem('keeper:draft:test')).toBeNull()

    app.unmount()
    host.remove()
  })
})
