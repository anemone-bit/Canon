/**
 * 划词反馈（「划词反馈」、quote / quote_section）：正文里选中的一段
 * → 引文与所在小节。
 *
 * 只认两头都落在正文容器里的选区：从正文拖到右栏、页头，或者在反馈对话框自己里面选，都不算——
 * 引文要能在这篇原文里找到（服务端会核对，对不上就标「引文在当前版本里没找到」）。
 * 小节是「标题路径」：选区起点之前（含起点所在的那个标题）最近的一串标题，按级别收成「API 面 > 登录」。
 * 引文按空白归一后最多 2000 字，按字（码点）数，不把表情、生僻字从中间切开。
 * 小节的标题路径最多 500 字（后端 `contributions.SECTION_MAX`，超了整条 422）：同样按字数，留后面
 * 500 字——离选区最近的标题在路径末尾，最有用。小节被截不必告诉人（它只是定位用的附注），引文被截才说。
 */
export const QUOTE_MAX = 2000
export const SECTION_MAX = 500
export const SECTION_SEP = ' > '

export interface Picked {
  quote: string
  section: string
  /** 超过 2000 字被截断了：对话框里要说一句 */
  truncated: boolean
}

export function normalizeQuote(text: string): { quote: string; truncated: boolean } {
  const flat = text
    .replace(/\r\n?/g, '\n')
    .replace(/[ \t ]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
  const chars = Array.from(flat)
  if (chars.length <= QUOTE_MAX) return { quote: flat, truncated: false }
  return { quote: chars.slice(0, QUOTE_MAX).join(''), truncated: true }
}

/** 文档顺序里的一串标题 → 标题路径：遇到同级或更高一级的，前面那些子标题就收掉。 */
export function sectionPath(headings: readonly { level: number; text: string }[]): string {
  const stack: { level: number; text: string }[] = []
  for (const h of headings) {
    while (stack.length && stack[stack.length - 1].level >= h.level) stack.pop()
    if (h.text) stack.push(h)
  }
  return stack.map((h) => h.text).join(SECTION_SEP)
}

/** 标题路径超过 500 字时留后面 500 字（按码点）。 */
export function clampSection(path: string): string {
  const chars = Array.from(path)
  return chars.length > SECTION_MAX ? chars.slice(-SECTION_MAX).join('') : path
}

/** root 里排在 node 前面（或包着 node）的标题，按文档顺序。 */
export function headingsBefore(root: Element, node: Node): { level: number; text: string }[] {
  const out: { level: number; text: string }[] = []
  for (const h of root.querySelectorAll('h1, h2, h3, h4, h5, h6')) {
    const before = h.contains(node) || (h.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0
    if (before) out.push({ level: Number(h.tagName.slice(1)), text: (h.textContent ?? '').replace(/\s+/g, ' ').trim() })
  }
  return out
}

export function pickFrom(sel: Selection | null, root: Element | null): Picked | null {
  if (!sel || !root || sel.isCollapsed || sel.rangeCount === 0) return null
  const range = sel.getRangeAt(0)
  if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return null
  const { quote, truncated } = normalizeQuote(sel.toString())
  if (!quote) return null
  return { quote, section: clampSection(sectionPath(headingsBefore(root, range.startContainer))), truncated }
}
