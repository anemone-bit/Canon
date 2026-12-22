/**
 * 提交补充页全文编辑器的着色（行号、frontmatter 与 wikilink 着色）。
 *
 * 编辑器是「文字透明的 textarea 叠在一层着色镜像上」（SourceEditor.vue），镜像一行一个块，
 * 所以这里按行切：每行切成几段、标上段的种类，由模板逐段 {{ }} 插值——不拼 HTML，
 * 正文里写着 <script> 也只是几个字。每行的段拼回去必须和原行一字不差，否则镜像与输入错位。
 *
 * 只认两样：
 * - frontmatter：文件第一行是 `---`、后面某一行又是 `---` 的那一段；没合上就不算（Obsidian 也这么认）。
 *   分隔线与冒号是 delim，键名是 key。
 * - wikilink：`[[…]]` 与嵌入 `![[…]]`，正文与 frontmatter 的值里都认。
 */

export type PartKind = 'text' | 'delim' | 'key' | 'link'

export interface Part {
  text: string
  kind: PartKind
}

export interface SourceLine {
  text: string
  frontmatter: boolean
  parts: Part[]
}

const FENCE = '---'
const KEY = /^(\s*)([A-Za-z_][\w.-]*)(\s*:)(?=\s|$)/
const WIKILINK = /!?\[\[[^[\]\n]+\]\]/g

/** 一段文字里的 wikilink 切出来，其余是普通文字。空串返回空数组。 */
function withLinks(text: string): Part[] {
  const out: Part[] = []
  let at = 0
  for (const m of text.matchAll(WIKILINK)) {
    const i = m.index ?? 0
    if (i > at) out.push({ text: text.slice(at, i), kind: 'text' })
    out.push({ text: m[0], kind: 'link' })
    at = i + m[0].length
  }
  if (at < text.length) out.push({ text: text.slice(at), kind: 'text' })
  return out
}

/** frontmatter 收尾那条 `---` 在第几行；没有 frontmatter 返回 -1。 */
function frontmatterEnd(lines: string[]): number {
  if (lines[0] !== FENCE) return -1
  for (let i = 1; i < lines.length; i += 1) if (lines[i] === FENCE) return i
  return -1
}

export function highlightSource(source: string): SourceLine[] {
  const lines = source.split(/\r?\n/)
  const end = frontmatterEnd(lines)
  return lines.map((text, i) => {
    const frontmatter = end > 0 && i <= end
    if (!frontmatter) return { text, frontmatter, parts: withLinks(text) }
    if (i === 0 || i === end) return { text, frontmatter, parts: [{ text, kind: 'delim' }] }
    const m = KEY.exec(text)
    if (!m) return { text, frontmatter, parts: withLinks(text) }
    const head: Part[] = []
    if (m[1]) head.push({ text: m[1], kind: 'text' })
    head.push({ text: m[2], kind: 'key' }, { text: m[3], kind: 'delim' })
    return { text, frontmatter, parts: [...head, ...withLinks(text.slice(m[0].length))] }
  })
}
