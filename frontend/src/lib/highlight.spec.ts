import { describe, expect, it } from 'vitest'

import { highlight, snippetParts } from './highlight'
import type { Segment } from './highlight'

const hits = (segs: Segment[]) => segs.filter((s) => s.hit).map((s) => s.text)

describe('命中分段', () => {
  it('中文词分开命中：前端不自己切词，只认后端给的 terms', () => {
    expect(hits(highlight('账户权限的说明', ['账户', '权限']))).toEqual(['账户', '权限'])
  })

  it('长词优先：母子词同时给出时，不把长词切成两截', () => {
    expect(highlight('账户权限说明', ['账户', '账户权限'])).toEqual([
      { text: '账户权限', hit: true },
      { text: '说明', hit: false },
    ])
  })

  it('大小写不敏感，原文大小写不变', () => {
    expect(hits(highlight('CRM 与 crm', ['crm']))).toEqual(['CRM', 'crm'])
  })

  it('正则元字符按字面匹配', () => {
    expect(hits(highlight('c++ 和 a.b 以及 axb', ['c++', 'a.b']))).toEqual(['c++', 'a.b'])
  })

  it('没有 terms 就原样一段', () => {
    expect(highlight('原文', [])).toEqual([{ text: '原文', hit: false }])
  })

  it('空白与重复的词不影响结果', () => {
    expect(highlight('苹果', ['', ' ', '苹果', '苹果'])).toEqual([{ text: '苹果', hit: true }])
  })

  it('分段拼回去一字不差——像标签的文字也只是文字', () => {
    const text = '<img src=x onerror=alert(1)> 苹果 &amp;'
    expect(highlight(text, ['苹果']).map((s) => s.text).join('')).toBe(text)
  })

  it('空串给空数组', () => {
    expect(highlight('', ['a'])).toEqual([])
  })
})

describe('片段里的行内 code', () => {
  it('成对的反引号变成 code，里面照样高亮', () => {
    const parts = snippetParts('调用 `getUser` 返回用户', ['getuser', '用户'])
    expect(parts.map((p) => p.code)).toEqual([false, true, false])
    expect(hits(parts[1].segments)).toEqual(['getUser'])
    expect(hits(parts[2].segments)).toEqual(['用户'])
  })

  it('落单的反引号原样留着——片段可能正好截在代码中间', () => {
    expect(snippetParts('截断处 `half', [])).toEqual([
      { code: false, segments: [{ text: '截断处 `half', hit: false }] },
    ])
  })
})
