import { afterEach, describe, expect, it } from 'vitest'
import { createApp, defineComponent, h, nextTick, ref } from 'vue'

import {
  KButton,
  KConfirmHost,
  KInput,
  KSelect,
  KSheet,
  KSkeleton,
  KTextarea,
  useConfirm,
} from '@/ui'

let host: HTMLDivElement | null = null
let activeApp: ReturnType<typeof createApp> | null = null

function mount(component: ReturnType<typeof defineComponent>) {
  host = document.createElement('div')
  document.body.appendChild(host)
  activeApp = createApp(component)
  activeApp.mount(host)
  return host
}

afterEach(() => {
  activeApp?.unmount()
  activeApp = null
  host?.remove()
  host = null
  document.body.innerHTML = ''
})

describe('ui 基础组件', () => {
  it('KButton 支持 loading / disabled 并透传 data-testid', async () => {
    const clicks = ref(0)
    const loading = ref(false)
    const disabled = ref(false)

    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h(
              KButton,
              {
                variant: 'primary',
                loading: loading.value,
                disabled: disabled.value,
                'data-testid': 'save-btn',
                onClick: () => {
                  clicks.value += 1
                },
              },
              () => '保存',
            )
        },
      }),
    )

    const btn = root.querySelector<HTMLButtonElement>('[data-testid="save-btn"]')!
    expect(btn).toBeTruthy()
    expect(btn.disabled).toBe(false)
    btn.click()
    expect(clicks.value).toBe(1)

    loading.value = true
    await nextTick()
    expect(btn.disabled).toBe(true)
    expect(btn.getAttribute('aria-busy')).toBe('true')
    expect(btn.querySelector('[role="status"]')).toBeTruthy()

    loading.value = false
    disabled.value = true
    await nextTick()
    expect(btn.disabled).toBe(true)
  })

  it('KInput / KTextarea 将 data-testid 直接挂到真实输入元素', async () => {
    const val = ref('初始')
    const note = ref('')
    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h('div', [
              h(KInput, {
                label: '称呼',
                modelValue: val.value,
                'data-testid': 'name-input',
                'onUpdate:modelValue': (v: string) => {
                  val.value = v
                },
              }),
              h(KTextarea, {
                label: '备注',
                modelValue: note.value,
                'data-testid': 'note-area',
                'onUpdate:modelValue': (v: string) => {
                  note.value = v
                },
              }),
            ])
        },
      }),
    )

    const input = root.querySelector<HTMLInputElement>('[data-testid="name-input"]')!
    expect(input.tagName).toBe('INPUT')
    input.value = '王姐'
    input.dispatchEvent(new Event('input'))
    await nextTick()
    expect(val.value).toBe('王姐')

    const area = root.querySelector<HTMLTextAreaElement>('[data-testid="note-area"]')!
    expect(area.tagName).toBe('TEXTAREA')
    area.value = '爱喝白茶'
    area.dispatchEvent(new Event('input'))
    await nextTick()
    expect(note.value).toBe('爱喝白茶')
  })

  it('KSheet 打开渲染 role=dialog，Esc 关闭', async () => {
    const open = ref(false)
    mount(
      defineComponent({
        setup() {
          return () =>
            h(
              KSheet,
              {
                open: open.value,
                title: '测试抽屉',
                'data-testid': 'demo-sheet',
                'onUpdate:open': (v: boolean) => {
                  open.value = v
                },
              },
              () => h('p', '内容区'),
            )
        },
      }),
    )

    expect(document.querySelector('[data-testid="demo-sheet"]')).toBeNull()

    open.value = true
    await nextTick()
    await nextTick()
    const dialog = document.querySelector<HTMLElement>('[data-testid="demo-sheet"]')
    expect(dialog).toBeTruthy()
    expect(dialog?.getAttribute('role')).toBe('dialog')
    expect(dialog?.textContent).toContain('测试抽屉')

    // Esc 触发关闭
    dialog?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await nextTick()
    await nextTick()
    expect(open.value).toBe(false)
  })

  it('KSelect 正确处理空串和数字选项并支持更新', async () => {
    const selected = ref<string | number | null>('')
    const root = mount(
      defineComponent({
        setup() {
          return () =>
            h(KSelect, {
              modelValue: selected.value,
              'data-testid': 'tag-select',
              optionTestId: 'tag-opt',
              options: [
                { label: '全部人', value: '' },
                { label: '王姐', value: 1 },
                { label: '张总', value: 2 },
              ],
              'onUpdate:modelValue': (v: string | number | null) => {
                selected.value = v
              },
            })
        },
      }),
    )

    const trigger = root.querySelector<HTMLButtonElement>('[data-testid="tag-select"]')!
    expect(trigger).toBeTruthy()
    expect(trigger.textContent).toContain('全部人')

    selected.value = 2
    await nextTick()
    expect(trigger.textContent).toContain('张总')
  })

  it('useConfirm + KConfirmHost 弹出 role=dialog 并按按钮返回布尔值', async () => {
    const confirm = useConfirm()
    mount(
      defineComponent({
        setup() {
          return () => h(KConfirmHost)
        },
      }),
    )

    const promise = confirm({ title: '确认删除', content: '删掉后无法恢复', danger: true })
    await nextTick()
    await nextTick()

    const dialog = document.querySelector<HTMLElement>('[role="dialog"]')
    expect(dialog).toBeTruthy()
    expect(dialog?.textContent).toContain('确认删除')

    const buttons = Array.from(dialog!.querySelectorAll('button'))
    const okBtn = buttons.find((b) => b.textContent?.trim() === '确认')!
    expect(okBtn).toBeTruthy()
    okBtn.click()

    expect(await promise).toBe(true)
  })

  it('KSkeleton 支持 today / list / detail / products 纸面骨架变体并带无障碍状态', () => {
    for (const variant of ['lines', 'today', 'list', 'detail', 'products'] as const) {
      const root = mount(
        defineComponent({
          setup() {
            return () => h(KSkeleton, { variant })
          },
        }),
      )
      const el = root.querySelector<HTMLElement>('[data-testid="k-skeleton"]')
      expect(el).toBeTruthy()
      expect(el?.getAttribute('data-variant')).toBe(variant)
      expect(el?.getAttribute('role')).toBe('status')
      expect(el?.getAttribute('aria-busy')).toBe('true')
      expect(root.querySelectorAll('.k-skeleton-bar').length).toBeGreaterThanOrEqual(3)
      activeApp?.unmount()
      host?.remove()
    }
  })
})
