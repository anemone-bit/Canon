/**
 * 检索命中高亮。
 *
 * 词表来自后端的 `terms`（jieba 分过、去掉了降级时删掉的词），这里只负责「在一段
 * 文字里把这些词找出来」。**不产出 HTML**：返回分段，由模板逐段 `{{ }}` 插值——
 * 标题和片段里的 `<`、`&` 都按原样当文字显示，库内容与用户输入都不会被当成标签。
 */

export interface Segment {
  text: string
  hit: boolean
}

export interface SnippetPart {
  code: boolean
  segments: Segment[]
}

/** 按字面匹配：把正则的元字符都转义掉（lib/synonyms 换词也用它）。 */
export function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 长词优先：jieba 的 cut_for_search 会同时给出「账户权限」和「账户」，先匹配短的
 * 就会把长词切成两截高亮。大小写不敏感——FTS5 的 unicode61 本来就不分大小写。
 */
export function highlight(text: string, terms: readonly string[]): Segment[] {
  if (!text) return []
  const words = [...new Set(terms.map((t) => t.trim()).filter(Boolean))].sort(
    (a, b) => b.length - a.length,
  )
  if (!words.length) return [{ text, hit: false }]

  const pattern = new RegExp(words.map(escapeRegExp).join('|'), 'gi')
  const out: Segment[] = []
  let last = 0
  for (const m of text.matchAll(pattern)) {
    const at = m.index ?? 0
    if (at > last) out.push({ text: text.slice(last, at), hit: false })
    out.push({ text: m[0], hit: true })
    last = at + m[0].length
  }
  if (last < text.length) out.push({ text: text.slice(last), hit: false })
  return out
}

/**
 * 片段里成对的反引号渲染成行内 code。落单的那个原样留着：片段是后端从
 * 正文里截出来的，截断处可能正好切掉了另一半。
 */
export function snippetParts(snippet: string, terms: readonly string[]): SnippetPart[] {
  const parts: SnippetPart[] = []
  let last = 0
  for (const m of snippet.matchAll(/`([^`\n]+)`/g)) {
    const at = m.index ?? 0
    if (at > last) parts.push({ code: false, segments: highlight(snippet.slice(last, at), terms) })
    parts.push({ code: true, segments: highlight(m[1], terms) })
    last = at + m[0].length
  }
  if (last < snippet.length) {
    parts.push({ code: false, segments: highlight(snippet.slice(last), terms) })
  }
  return parts
}
