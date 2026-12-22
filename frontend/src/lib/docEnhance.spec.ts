import { describe, expect, it } from 'vitest'

import { codeFor, codeLanguage, enhanceDocBody, isNumericCell, numericColumns } from './docEnhance'

function host(html: string): HTMLElement {
  const el = document.createElement('div')
  el.innerHTML = html
  return el
}

describe('代码块后加工', () => {
  it('围栏代码块包一层外壳，顶上是语言标签与复制按钮', () => {
    const el = host('<pre><code class="language-sql">select 1;</code></pre>')
    enhanceDocBody(el)
    expect(el.querySelector('.codeblock > .codebar > .codelang')?.textContent).toBe('sql')
    const button = el.querySelector('.codeblock > .codebar > button.code-copy')
    expect(button?.getAttribute('type')).toBe('button')
    // 不再写死 aria-label：可见文字「复制」本身就是可访问名，这样已复制/复制失败
    // 才能传到读屏。
    expect(button?.getAttribute('aria-label')).toBeNull()
    expect(button?.textContent).toBe('复制')
    expect(el.querySelector('.codeblock > pre > code')?.textContent).toBe('select 1;')
  })

  it('没写语言也给复制按钮，语言标签留空', () => {
    const el = host('<pre><code>plain</code></pre>')
    enhanceDocBody(el)
    expect(el.querySelector('.codelang')?.textContent).toBe('')
    expect(el.querySelector('.code-copy')).not.toBeNull()
  })

  it('mermaid 块不动——它马上要被换成图', () => {
    const el = host('<pre class="mermaid">graph TD; A--&gt;B</pre>')
    enhanceDocBody(el)
    expect(el.querySelector('.codeblock')).toBeNull()
  })

  it('同一份 DOM 跑两遍，不会包两层、长出两颗按钮', () => {
    const el = host('<pre><code class="language-js">a()</code></pre>')
    enhanceDocBody(el)
    enhanceDocBody(el)
    expect(el.querySelectorAll('.codeblock')).toHaveLength(1)
    expect(el.querySelectorAll('.code-copy')).toHaveLength(1)
  })

  it('复制的是代码原文，不带语言标签和按钮上的字', () => {
    const el = host('<pre><code class="language-python">print("hi")\n</code></pre>')
    enhanceDocBody(el)
    expect(codeFor(el.querySelector('.code-copy')!)).toBe('print("hi")\n')
  })

  it('codeLanguage 只认 language- 前缀', () => {
    const code = document.createElement('code')
    code.className = 'hljs language-csharp'
    expect(codeLanguage(code)).toBe('csharp')
    code.className = 'language-'
    expect(codeLanguage(code)).toBeNull()
  })
})

describe('表格数字列', () => {
  const TABLE = `<table>
    <thead><tr><th>表名</th><th>行数</th><th>备注</th><th>空</th></tr></thead>
    <tbody>
      <tr><td>account</td><td>1,204</td><td>12</td><td></td></tr>
      <tr><td>order</td><td>98.5%</td><td>—</td><td></td></tr>
      <tr><td>user</td><td></td><td>见下文</td><td>—</td></tr>
    </tbody></table>`

  it('整列都是数才算数字列：空格与「—」不算反例，全空的列不算', () => {
    const el = host(TABLE)
    expect(numericColumns(el.querySelector('table')!)).toEqual([1])
  })

  it('数字列连表头一起加 num，别的列不动', () => {
    const el = host(TABLE)
    enhanceDocBody(el)
    const rows = Array.from(el.querySelector('table')!.rows)
    expect(rows.map((r) => r.cells[1].classList.contains('num'))).toEqual([true, true, true, true])
    expect(rows[1].cells[0].classList.contains('num')).toBe(false)
    expect(rows[1].cells[2].classList.contains('num')).toBe(false)
  })

  it('认整数、小数、千分位、百分比、正负号；不认版本号与带字母的', () => {
    for (const t of ['12', '-3.5', '1,204', '98.5%', '+7', ' 42 ']) expect(isNumericCell(t)).toBe(true)
    for (const t of ['v2', '1.2.3', '12a', '', '1,2', '0x1f']) expect(isNumericCell(t)).toBe(false)
  })
})
