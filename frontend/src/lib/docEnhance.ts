/**
 * 文档正文渲染完之后的「后加工」。
 *
 * 正文 HTML 是后端 markdown-it 出的（`DocBody.vue` 用 v-html 插进来），有几样东西后端
 * 给不了、只能在浏览器里补：
 *
 * 1. 代码块顶上一条：语言标签 + 复制按钮。按钮的点击由 DocBody 在根节点上统一接
 *    （事件委托），这里只造按钮、不挂监听——v-html 一换内容，挂在旧节点上的监听也就
 *    跟着没了，委托不怕这个。
 * 2. 表格里「整列都是数」的列右对齐。markdown 的对齐语法（`---:`）库里几乎没人写，
 *    看内容判断比指望作者靠谱。
 *
 * 3. 表格外面套一层能横着滚的壳，宽表不把整页撑出横向滚动条。
 *
 * 几样都能重复跑：同一份 DOM 跑第二遍什么都不改。
 */

export const COPY_LABEL = '复制'
export const COPIED_LABEL = '已复制'
export const COPY_FAILED_LABEL = '复制失败'

const LANG_PREFIX = 'language-'

/** markdown-it 给围栏代码块的 class 是 `language-xxx`。 */
export function codeLanguage(code: Element): string | null {
  for (const cls of Array.from(code.classList)) {
    if (cls.startsWith(LANG_PREFIX) && cls.length > LANG_PREFIX.length) {
      return cls.slice(LANG_PREFIX.length)
    }
  }
  return null
}

const NUMERIC = /^[-+]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?\s*%?$/
/** 空单元格和占位的「—」「-」既不算数，也不算反例。 */
const BLANK = /^(|—|–|-)$/

export function isNumericCell(text: string): boolean {
  return NUMERIC.test(text.trim())
}

/** 表体里每个非空单元格都是数、且至少有一个数的列。表头不参与判断。 */
export function numericColumns(table: HTMLTableElement): number[] {
  const rows = Array.from(table.tBodies).flatMap((body) => Array.from(body.rows))
  if (!rows.length) return []
  const width = Math.max(...rows.map((r) => r.cells.length))
  const out: number[] = []
  for (let col = 0; col < width; col += 1) {
    let numbers = 0
    let ok = true
    for (const row of rows) {
      const text = row.cells[col]?.textContent?.trim() ?? ''
      if (BLANK.test(text)) continue
      if (!isNumericCell(text)) {
        ok = false
        break
      }
      numbers += 1
    }
    if (ok && numbers > 0) out.push(col)
  }
  return out
}

function wrapCode(pre: HTMLElement, code: Element): void {
  const doc = pre.ownerDocument
  const box = doc.createElement('div')
  box.className = 'codeblock'
  const bar = doc.createElement('div')
  bar.className = 'codebar'
  const lang = doc.createElement('span')
  lang.className = 'codelang'
  lang.textContent = codeLanguage(code) ?? ''
  const copy = doc.createElement('button')
  copy.type = 'button'
  copy.className = 'code-copy'
  // 不写死 aria-label：按钮的可访问名就该跟着可见文字走（复制/已复制/复制失败），
  // 否则读屏用户永远只听到「复制代码」，听不出点击后到底成没成功。
  copy.textContent = COPY_LABEL
  bar.append(lang, copy)
  pre.replaceWith(box)
  box.append(bar, pre)
}

export function enhanceDocBody(host: HTMLElement): void {
  for (const pre of Array.from(host.querySelectorAll<HTMLElement>('pre'))) {
    const code = pre.firstElementChild
    // 只认 `<pre><code>`：mermaid 块是裸 `<pre class="mermaid">`，马上会被换成图。
    if (!code || code.tagName !== 'CODE') continue
    if (pre.parentElement?.classList.contains('codeblock')) continue
    wrapCode(pre, code)
  }
  for (const table of Array.from(host.querySelectorAll('table'))) {
    const cols = numericColumns(table)
    for (const row of Array.from(table.rows)) {
      for (const col of cols) row.cells[col]?.classList.add('num')
    }
    if (table.parentElement?.classList.contains('tablescroll')) continue
    const box = table.ownerDocument.createElement('div')
    box.className = 'tablescroll'
    table.replaceWith(box)
    box.append(table)
  }
}

/** 复制按钮所在代码块里的代码原文——不带语言标签、不带按钮上的字。 */
export function codeFor(button: Element): string | null {
  return button.closest('.codeblock')?.querySelector('pre > code')?.textContent ?? null
}
