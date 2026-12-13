/**
 * 助理回答的 Markdown 渲染（2026-12-09，`docs/50` A2）。
 *
 * 为什么必须有这一层：模型的回答天然带 `**加粗**`、`1. 2. 3.`、表格，
 * 之前直接把 `content` 插值进模板，用户看到的是满屏星号和挤成一坨的编号。
 *
 * 安全是这里的**第一约束**（ARCHITECTURE §7.6.1 落地约束）：
 *  · `html: false` —— 投喂截图里的 OCR 文本、用户原话都可能含 `<script>`，
 *    模型会原样抄进回答。禁止 raw HTML，只允许 Markdown 语法产生的固定标签。
 *  · `linkify: false` —— 不给模型"自动把任意 URL 变成可点链接"的能力。
 *  · 外链统一补 `target="_blank" rel="noopener noreferrer nofollow"`。
 *  · 全项目**只有本文件一个 `v-html` 出口**，别处不许再渲染模型/用户内容。
 *
 * 人名链接（A4）不使用 token 改写，而是在渲染结果上做**标签感知的文本替换**：
 * 只替换标签之外的纯文本，跳过 `code` / `pre` / `a` 内部，既不会改坏属性，
 * 也不会把代码块里的人名变成链接。链接带 `data-person-link`，
 * 由调用方做事件委托走前端路由（`href` 仍在，JS 失效时仍能跳）。
 */

import MarkdownItCtor from 'markdown-it'
import type { MarkdownIt, RendererRule } from 'markdown-it'

/** 一个人名 → 档案 id。只传**真实存在且已确认**的人。 */
export interface PersonRef {
  name: string
  id: number
}

export interface MarkdownRenderOptions {
  /** 用来把回答里出现的人名变成 `/persons/:id` 链接；不传则不替换。 */
  persons?: PersonRef[]
}

const md: MarkdownIt = new MarkdownItCtor({
  html: false,
  linkify: false,
  breaks: true,
  typographer: false,
})

// 外链：新标签打开，且断开 opener 关系（防 tabnabbing）。
const defaultLinkOpen = md.renderer.rules.link_open
md.renderer.rules.link_open = ((tokens, idx, options, env, self) => {
  const token = tokens[idx]
  const href = String(token.attrGet('href') ?? '')
  if (/^https?:\/\//i.test(href)) {
    token.attrSet('target', '_blank')
    token.attrSet('rel', 'noopener noreferrer nofollow')
  }
  return defaultLinkOpen
    ? defaultLinkOpen(tokens, idx, options, env, self)
    : self.renderToken(tokens, idx, options)
}) as RendererRule

// 话术引用块：在 </blockquote> 前附一个只读复制按钮，html:false 安全口径不变。
const defaultBlockquoteClose = md.renderer.rules.blockquote_close
md.renderer.rules.blockquote_close = ((tokens, idx, options, env, self) => {
  const closeTag = defaultBlockquoteClose
    ? defaultBlockquoteClose(tokens, idx, options, env, self)
    : self.renderToken(tokens, idx, options)
  return `<button type="button" class="copy-quote-btn" data-copy-quote>复制</button>${closeTag}`
}) as RendererRule

/** 这些容器内部的文字不做人名替换（代码块里出现的名字是代码，不是人）。 */
const SKIP_TAGS = new Set(['a', 'code', 'pre'])

function escapeHtml(text: string): string {
  return md.utils.escapeHtml(text)
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 把纯文本里出现的人名替换成档案链接，**只在标签之外**动手。
 *
 * 单字名不链接（「赵」「王」这种在句子里太容易误伤）；
 * 名字按长度倒序匹配：同时存在「小赵」和「小赵姐」时先匹配长的，
 * 否则「小赵姐」会被拆成「小赵」+「姐」。
 */
export function linkifyPersons(html: string, persons: PersonRef[]): string {
  const map = new Map<string, number>()
  for (const person of persons) {
    const name = person.name?.trim()
    if (name && name.length >= 2) map.set(name, person.id)
  }
  if (!map.size) return html

  const names = [...map.keys()].sort((a, b) => b.length - a.length)
  const pattern = new RegExp(`(${names.map(escapeRegExp).join('|')})`, 'g')

  let skipDepth = 0
  return html
    .split(/(<[^>]*>)/g)
    .map((chunk) => {
      if (!chunk) return chunk
      if (chunk.startsWith('<')) {
        const tag = /^<\/?\s*([a-zA-Z0-9-]+)/.exec(chunk)
        const name = tag?.[1]?.toLowerCase()
        if (name && SKIP_TAGS.has(name)) {
          skipDepth += chunk.startsWith('</') ? -1 : 1
          if (skipDepth < 0) skipDepth = 0
        }
        return chunk
      }
      if (skipDepth > 0) return chunk
      return chunk.replace(pattern, (match) => {
        const id = map.get(match)
        if (id === undefined) return match
        return (
          `<a href="/persons/${id}" data-person-link="${id}"` +
          ` class="font-medium text-ink underline decoration-line-2 underline-offset-4 hover:decoration-ink">${escapeHtml(match)}</a>`
        )
      })
    })
    .join('')
}

/** 渲染一段 Markdown。任何异常都退回纯文本，绝不让气泡白屏。 */
export function renderMarkdown(text: string, options: MarkdownRenderOptions = {}): string {
  const source = text ?? ''
  if (!source.trim()) return ''

  let html: string
  try {
    html = md.render(source)
  } catch {
    return `<p class="whitespace-pre-wrap">${escapeHtml(source)}</p>`
  }

  const persons = options.persons ?? []
  if (!persons.length) return html
  try {
    return linkifyPersons(html, persons)
  } catch {
    return html
  }
}
