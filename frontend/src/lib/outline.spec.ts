import { describe, expect, it } from 'vitest'

import { demoteLeadingH1, outlineFor, plainHeading } from './outline'
import type { Section } from '../types'

function sections(spec: [number, string][]): Section[] {
  return spec.map(([level, heading], i) => ({ level, heading, line: i, anchor: heading }))
}

describe('大纲标题', () => {
  it('去掉反引号与加粗记号', () => {
    expect(plainHeading('`user_group`')).toBe('user_group')
    expect(plainHeading('**必读**')).toBe('必读')
  })

  it('wikilink 只留显示名', () => {
    expect(plainHeading('见 [[crm-库表结构|库表]]')).toBe('见 库表')
    expect(plainHeading('[[crm-库表结构]]')).toBe('crm-库表结构')
  })

  it('普通标题原样', () => {
    expect(plainHeading('GET /api/deposit — 付款')).toBe('GET /api/deposit — 付款')
  })
})

describe('大纲深度', () => {
  it('短文档全列', () => {
    const s = sections([
      [2, '概述'],
      [3, '细节'],
    ])
    expect(outlineFor(s)).toHaveLength(2)
  })

  it('三级标题太多时只留二级——否则大纲就成了另一份正文', () => {
    const s = sections([
      [2, '表清单'],
      [2, '表结构'],
      ...Array.from({ length: 200 }, (_, i) => [3, `\`t${i}\``] as [number, string]),
    ])
    const out = outlineFor(s)
    expect(out).toHaveLength(2)
    expect(out.every((x) => x.level <= 2)).toBe(true)
  })

  it('全是三级标题时退而求其次，截断而不是给个空大纲', () => {
    const s = sections(Array.from({ length: 100 }, (_, i) => [3, `t${i}`] as [number, string]))
    expect(outlineFor(s, 40)).toHaveLength(40)
  })
})

describe('demoteLeadingH1', () => {
  it('开头的 h1 降成 h2：id、属性与里面的标记原样', () => {
    expect(demoteLeadingH1('\n<h1 id="a" class="x">account <code>v2</code></h1><p>正文</p>')).toBe(
      '\n<h2 id="a" class="x">account <code>v2</code></h2><p>正文</p>',
    )
  })

  it('开头不是 h1 就原样返回；正文中间的 h1 也不动', () => {
    const html = '<p>导语</p><h1>中间的</h1>'
    expect(demoteLeadingH1(html)).toBe(html)
    expect(demoteLeadingH1('')).toBe('')
  })
})
