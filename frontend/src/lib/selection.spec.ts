import { afterEach, describe, expect, it } from 'vitest'

import { QUOTE_MAX, SECTION_MAX, clampSection, normalizeQuote, pickFrom, sectionPath } from './selection'

function page() {
  document.body.innerHTML = [
    '<div id="root">',
    '<h2>API 面</h2><p>甲</p>',
    '<h3>登录</h3><p id="t">乙丙丁</p>',
    '<h2>库表</h2><p id="u">戊</p><p id="blank">   </p>',
    '</div>',
    '<aside id="out">外面</aside>',
  ].join('')
  return document.getElementById('root')!
}

const text = (id: string) => document.getElementById(id)!.firstChild!

function select(start: Node, startOffset: number, end: Node, endOffset: number): Selection {
  const range = document.createRange()
  range.setStart(start, startOffset)
  range.setEnd(end, endOffset)
  const sel = window.getSelection()!
  sel.removeAllRanges()
  sel.addRange(range)
  return sel
}

afterEach(() => {
  window.getSelection()?.removeAllRanges()
  document.body.innerHTML = ''
})

describe('划词 → 引文与小节', () => {
  it('小节是标题路径：选区起点之前那串标题按级别收起来', () => {
    const root = page()
    expect(pickFrom(select(text('t'), 1, text('t'), 3), root)).toEqual({
      quote: '丙丁',
      section: 'API 面 > 登录',
      truncated: false,
    })
  })

  it('到了下一个同级标题，上一节的子标题就收掉', () => {
    const root = page()
    expect(pickFrom(select(text('u'), 0, text('u'), 1), root)?.section).toBe('库表')
  })

  it('选区从标题里开始：小节算到这个标题为止', () => {
    const root = page()
    const h3 = root.querySelector('h3')!.firstChild!
    expect(pickFrom(select(h3, 0, h3, 2), root)).toEqual({ quote: '登录', section: 'API 面 > 登录', truncated: false })
  })

  it('一头落在正文外面（拖到右栏、页头）：不算——引文要能在这篇原文里找到（Review Focus）', () => {
    const root = page()
    expect(pickFrom(select(text('t'), 0, text('out'), 1), root)).toBeNull()
    expect(pickFrom(select(text('out'), 0, text('out'), 2), root)).toBeNull()
  })

  it('没选中、只选了空白、没有正文容器：都不算', () => {
    const root = page()
    expect(pickFrom(select(text('t'), 1, text('t'), 1), root)).toBeNull()
    expect(pickFrom(select(text('blank'), 0, text('blank'), 3), root)).toBeNull()
    expect(pickFrom(select(text('t'), 0, text('t'), 2), null)).toBeNull()
    expect(pickFrom(null, root)).toBeNull()
  })
})

describe('引文的整理', () => {
  it('选得太长：只留前 2000 字，标出来', () => {
    const got = normalizeQuote('字'.repeat(QUOTE_MAX + 500))
    expect(Array.from(got.quote)).toHaveLength(QUOTE_MAX)
    expect(got.truncated).toBe(true)
    expect(normalizeQuote('字'.repeat(QUOTE_MAX)).truncated).toBe(false)
  })

  it('按字算，不按 UTF-16 码元：表情、生僻字不会被从中间切开', () => {
    const got = normalizeQuote('😀'.repeat(QUOTE_MAX + 1))
    expect(Array.from(got.quote)).toHaveLength(QUOTE_MAX)
    expect(got.quote.endsWith('😀')).toBe(true)
  })

  it('空白归一：行内连着的空格与制表压成一个，行首行尾的去掉，三个以上的换行压成一个空行，首尾去掉', () => {
    expect(normalizeQuote('  状态\t\t 3   是\r\n\r\n\r\n\r\n  已取消  ').quote).toBe('状态 3 是\n\n已取消')
  })

  it('sectionPath：跳级也收得住；空标题跳过', () => {
    expect(sectionPath([{ level: 2, text: 'A' }, { level: 4, text: 'B' }, { level: 3, text: 'C' }])).toBe('A > C')
    expect(sectionPath([{ level: 2, text: '' }, { level: 3, text: 'D' }])).toBe('D')
    expect(sectionPath([])).toBe('')
  })

  it('小节的标题路径超过 500 字（后端 SECTION_MAX）：留后面 500 字——离选区最近的标题在后面；同样按字算', () => {
    const long = sectionPath([{ level: 2, text: '甲'.repeat(400) }, { level: 3, text: '😀'.repeat(200) }])
    const got = clampSection(long)
    expect(Array.from(got)).toHaveLength(SECTION_MAX)
    expect(got.endsWith('😀'.repeat(200))).toBe(true)
    expect(clampSection('API 面 > 登录')).toBe('API 面 > 登录')
  })
})
