import { describe, expect, it } from 'vitest'

import { highlightSource } from './sourceHighlight'

const kinds = (src: string) => highlightSource(src).map((l) => l.parts.map((p) => `${p.kind}:${p.text}`))

describe('highlightSource：编辑器着色（提交补充）', () => {
  it('frontmatter：两条分隔线是 delim，键名是 key、冒号是 delim，整段标 frontmatter', () => {
    const lines = highlightSource('---\nservice: account\n---\n正文')
    expect(lines.map((l) => l.frontmatter)).toEqual([true, true, true, false])
    expect(kinds('---\nservice: account\n---\n正文')).toEqual([
      ['delim:---'],
      ['key:service', 'delim::', 'text: account'],
      ['delim:---'],
      ['text:正文'],
    ])
  })

  it('缩进的键、列表项里的 wikilink 都认得', () => {
    expect(kinds("---\nsources:\n  done:\n  - '[[account-grpc]]'\n---")).toEqual([
      ['delim:---'],
      ['key:sources', 'delim::'],
      ['text:  ', 'key:done', 'delim::'],
      ["text:  - '", 'link:[[account-grpc]]', "text:'"],
      ['delim:---'],
    ])
  })

  it('正文里的 wikilink、嵌入、一行好几个都标出来', () => {
    expect(kinds('见 [[crm]] 与 [[account|账户]]，图 ![[a.png]]')).toEqual([
      ['text:见 ', 'link:[[crm]]', 'text: 与 ', 'link:[[account|账户]]', 'text:，图 ', 'link:![[a.png]]'],
    ])
  })

  it('frontmatter 没合上就不算：整篇按正文处理（Obsidian 也这么认）', () => {
    expect(highlightSource('---\ntitle: 写了一半').every((l) => !l.frontmatter)).toBe(true)
  })

  it('只有第一行的 --- 才开 frontmatter；正文中间的 --- 是分隔线，不着色', () => {
    const lines = highlightSource('正文\n---\na: 1\n---')
    expect(lines.every((l) => !l.frontmatter)).toBe(true)
    expect(lines[2].parts).toEqual([{ text: 'a: 1', kind: 'text' }])
  })

  it('CRLF 原文按行切开、不留 \\r；结尾的空行也算一行（textarea 里光标能停在那里）', () => {
    const lines = highlightSource('---\r\na: 1\r\n---\r\n')
    expect(lines.map((l) => l.text)).toEqual(['---', 'a: 1', '---', ''])
    expect(lines[3].parts).toEqual([])
  })

  it('每一行的段拼回去一字不差——像 HTML 的字也原样是字', () => {
    const src = "---\nx: '<b>[[y]]</b>'\n---\n<script>alert(1)</script> [[z]] `[[`"
    for (const line of highlightSource(src)) {
      expect(line.parts.map((p) => p.text).join('')).toBe(line.text)
    }
  })

  it('没合上的 [[ 不当 wikilink', () => {
    expect(kinds('[[写了一半')).toEqual([['text:[[写了一半']])
  })
})
