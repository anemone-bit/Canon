/**
 * 把模型回答的 markdown 渲染成 HTML。
 *
 * 文档正文那条路是后端 markdown-it 渲染好再下发的（`DocBody.vue`），这里不能
 * 照抄：回答是**流式**到达的，每来一片都要重渲染一次，只能在前端做。
 *
 * 三条安全线，都不靠库的选项，靠我们自己：
 *
 * 1. **不认原始 HTML。** 模型可以输出任意文本，包括 `<script>`。marked 从 v5 起就
 *    删掉了 sanitize 选项，官方建议外挂 DOMPurify；为一段聊天气泡再拖一个依赖不划算。
 *    这里把 marked 认标签的两条规则关掉（和后端 markdown-it 的 `html: False` 同一口径），
 *    标签就只是普通文字，由它自己转义一次。不能整段先转义再解析：代码、引用、链接里的
 *    `& < >` 会被转两遍。也不能只在输出标签时转义：认得标签的 marked 会把 `<code>`
 *    后面的文字当成「已经转义过」原样放行。
 * 2. **拼进属性的值都转义，连引号一起。** 地址、标题、说明是我们自己拼进 `"…"` 里的，
 *    漏掉双引号就能从属性里跳出去写 `onerror`。
 * 3. **地址白名单。** markdown 的 `[x](javascript:…)` 转义拦不住——它是语法不是标签。
 *    链接只放行 http/https 与站内路径。图片更严，只放行库里的 `/asset/`：`<img>` 一渲染
 *    浏览器就去请求，被注入的回答能把库里的内容拼进外站地址带出去。外链图片换成写明
 *    去向的链接，由人决定点不点。
 */

import { Marked } from 'marked'

const SAFE_URL = /^(https?:\/\/|\/(?!\/)|#)/i

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

/** 放行的地址，连同浏览器会怎么认它；不在白名单里返回 null。 */
function safeUrl(href: string | null | undefined): { href: string; url: URL } | null {
  const text = (href ?? '').trim()
  if (!SAFE_URL.test(text)) return null
  let url: URL
  try {
    url = new URL(text, location.origin)
  } catch {
    return null
  }
  // `/\外站` 看着是站内路径，浏览器却按 `//外站` 走
  if (text.startsWith('/') && url.origin !== location.origin) return null
  return { href: text, url }
}

function anchor(href: string, title: string | null | undefined, inner: string): string {
  const attrs = title ? ` title="${escapeHtml(title)}"` : ''
  const external = /^https?:/i.test(href) ? ' target="_blank" rel="noopener noreferrer"' : ''
  return `<a href="${escapeHtml(href)}"${attrs}${external}>${inner}</a>`
}

/** 正在拼一条链接的文字：里面的外链图片只留说明，`<a>` 不能套 `<a>`。 */
let insideLink = false

const marked = new Marked({
  gfm: true, // 表格、删除线——模型爱用表格，这个必须开
  breaks: true, // 聊天里单个换行就是换行，不是接排
})

marked.use({
  // 返回 undefined 就是「这里没有标签」，那段照普通文字走
  tokenizer: {
    html: () => undefined,
    tag: () => undefined,
  },
  renderer: {
    link({ href, title, tokens }) {
      let text = ''
      insideLink = true
      try {
        text = this.parser.parseInline(tokens)
      } finally {
        insideLink = false
      }
      const to = safeUrl(href)
      // 协议不在白名单里就不给链接，只留文字——不静默丢内容，也不给可点的坑
      return to ? anchor(to.href, title, text) : text
    },
    image({ href, title, text }) {
      const to = safeUrl(href)
      const alt = escapeHtml(text || '')
      if (!to) return alt
      if (to.url.origin === location.origin) {
        if (!to.url.pathname.startsWith('/asset/')) return alt
        const attrs = title ? ` title="${escapeHtml(title)}"` : ''
        return `<img src="${escapeHtml(to.href)}" alt="${alt}"${attrs} loading="lazy">`
      }
      if (insideLink) return alt
      return anchor(to.href, title, `${alt || '图片'}（${escapeHtml(to.url.host)}）`)
    },
  },
})

export function renderMarkdown(text: string): string {
  if (!text) return ''
  return marked.parse(text, { async: false }) as string
}
