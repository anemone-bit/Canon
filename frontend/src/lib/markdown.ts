/**
 * 把模型回答的 markdown 渲染成 HTML。
 *
 * 文档正文那条路是后端 markdown-it 渲染好再下发的（`DocBody.vue`），这里不能
 * 照抄：回答是**流式**到达的，每来一片都要重渲染一次，只能在前端做。
 *
 * 两条安全线，都不靠库的选项，靠我们自己：
 *
 * 1. **先转义再解析。** 模型可以输出任意文本，包括 `<script>`。转义之后 marked
 *    看到的是实体，只会当普通文字排版——原始标签一个都活不下来。marked 从 v5
 *    起就删掉了 sanitize 选项，官方建议外挂 DOMPurify；为一段聊天气泡再拖一个
 *    依赖不划算，而「先转义」在这里是等价且更简单的做法。
 * 2. **链接白名单。** markdown 的 `[x](javascript:…)` 转义拦不住——它是语法不是
 *    标签。所以 renderer 里把协议卡死在 http/https 与站内相对路径上。
 */

import { Marked } from 'marked'

const SAFE_URL = /^(https?:\/\/|\/(?!\/)|#)/i

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

function safeHref(href: string | null | undefined): string | null {
  const url = (href ?? '').trim()
  return SAFE_URL.test(url) ? url : null
}

const marked = new Marked({
  gfm: true, // 表格、删除线——模型爱用表格，这个必须开
  breaks: true, // 聊天里单个换行就是换行，不是接排
})

marked.use({
  renderer: {
    link({ href, title, tokens }) {
      const text = this.parser.parseInline(tokens)
      const url = safeHref(href)
      // 协议不在白名单里就不给链接，只留文字——不静默丢内容，也不给可点的坑
      if (!url) return text
      const attrs = title ? ` title="${escapeHtml(title)}"` : ''
      const external = /^https?:/i.test(url) ? ' target="_blank" rel="noopener noreferrer"' : ''
      return `<a href="${escapeHtml(url)}"${attrs}${external}>${text}</a>`
    },
    image({ href, title, text }) {
      const url = safeHref(href)
      if (!url) return escapeHtml(text || '')
      const attrs = title ? ` title="${escapeHtml(title)}"` : ''
      return `<img src="${escapeHtml(url)}" alt="${escapeHtml(text || '')}"${attrs} loading="lazy">`
    },
  },
})

export function renderMarkdown(text: string): string {
  if (!text) return ''
  return marked.parse(escapeHtml(text), { async: false }) as string
}
