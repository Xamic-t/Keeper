import { describe, expect, it } from 'vitest'

import { linkifyPersons, renderMarkdown } from '@/lib/markdown'

describe('renderMarkdown', () => {
  it('加粗、有序列表、表格、代码块都能渲染成标签', () => {
    const html = renderMarkdown(
      ['**结论**：先答应', '', '1. 先确认档期', '2. 再谈价格', '', '| 方案 | 取舍 |', '| --- | --- |', '| A | 稳 |', '', '```js', 'const a = 1', '```'].join('\n'),
    )
    expect(html).toContain('<strong>结论</strong>')
    expect(html).toContain('<ol>')
    expect(html).toContain('<table>')
    expect(html).toContain('<code')
  })

  it('不执行 raw HTML：<script> 被转义，输出里没有可执行标签', () => {
    const html = renderMarkdown('<script>alert(1)</script>')
    expect(html).not.toContain('<script')
    expect(html).toContain('&lt;script&gt;')
  })

  it('不执行 raw HTML：<img onerror> 被转义', () => {
    const html = renderMarkdown('<img src=x onerror="alert(1)">')
    expect(html).not.toContain('<img')
    expect(html).toContain('&lt;img')
  })

  it('外链补 noopener / nofollow，站内链接不加', () => {
    const html = renderMarkdown('[外链](https://example.com) [站内](/persons/3)')
    expect(html).toContain('rel="noopener noreferrer nofollow"')
    expect(html).toContain('target="_blank"')
    expect(html).toContain('href="/persons/3"')
    expect(html).not.toMatch(/href="\/persons\/3"[^>]*target="_blank"/)
  })

  it('空文本返回空串，不抛错', () => {
    expect(renderMarkdown('')).toBe('')
    expect(renderMarkdown('   ')).toBe('')
  })
})

describe('人名链接', () => {
  const persons = [
    { name: '小赵', id: 7 },
    { name: '小赵姐', id: 9 },
    { name: '王姐', id: 12 },
  ]

  it('回答里出现的真名变成档案链接', () => {
    const html = renderMarkdown('小赵最近问过价格。', { persons })
    expect(html).toContain('href="/persons/7"')
    expect(html).toContain('data-person-link="7"')
  })

  it('长名优先：不会把「小赵姐」拆成「小赵」+「姐」', () => {
    const html = renderMarkdown('小赵姐昨天来过。', { persons })
    expect(html).toContain('href="/persons/9"')
    expect(html).not.toContain('href="/persons/7"')
  })

  it('代码块里的人名不链接（那是代码，不是人）', () => {
    const html = renderMarkdown('```\n王姐\n```\n\n王姐说过喜欢白茶。', { persons })
    const code = html.slice(html.indexOf('<code'), html.indexOf('</code>'))
    expect(code).not.toContain('data-person-link')
    expect(html.match(/data-person-link/g)?.length).toBe(1)
  })

  it('已有的链接内部不再套一层链接', () => {
    const html = renderMarkdown('[小赵的档案](/persons/7)', { persons })
    expect(html.match(/<a /g)?.length).toBe(1)
  })

  it('单字名不替换，避免误伤', () => {
    const html = linkifyPersons('<p>赵姐来了</p>', [{ name: '赵', id: 3 }])
    expect(html).not.toContain('data-person-link')
  })

  it('没传人名清单时保持原样', () => {
    const html = renderMarkdown('小赵最近问过价格。')
    expect(html).not.toContain('data-person-link')
  })
})
