import { describe, expect, it } from 'vitest'

import { renderMarkdown } from './markdown'

describe('回答的 markdown 渲染', () => {
  it('标题、列表、表格都要真的排出来', () => {
    // 模型爱用 ## 和表格。以前这些原样当纯文本显示，回答看起来像一堆竖线。
    const html = renderMarkdown(
      ['## 一、直接扣回的系统', '', '| # | 系统 |', '|---|---|', '| 1 | account |', '', '- 甲', '- 乙'].join(
        '\n',
      ),
    )
    expect(html).toContain('<h2>')
    expect(html).toContain('<table>')
    expect(html).toContain('<td>account</td>')
    expect(html).toContain('<li>甲</li>')
  })

  it('行内代码与代码块保留', () => {
    const html = renderMarkdown('服务 `depositcredit`\n\n```sql\nSELECT 1\n```')
    expect(html).toContain('<code>depositcredit</code>')
    expect(html).toContain('SELECT 1')
  })

  it('单个换行就是换行——聊天不是排版精美的文档', () => {
    expect(renderMarkdown('第一行\n第二行')).toContain('<br>')
  })

  it('原始 HTML 一律当文字，不当标签', () => {
    const html = renderMarkdown('<script>alert(1)</script> 和 <b>粗</b>')
    expect(html).not.toContain('<script>')
    expect(html).not.toContain('<b>粗</b>')
    expect(html).toContain('&lt;script&gt;')
  })

  it('javascript: 链接不给可点的坑，只留文字', () => {
    // 转义拦不住这个——它是 markdown 语法，不是标签
    const html = renderMarkdown('[点我](javascript:alert(1))')
    expect(html).not.toContain('javascript:')
    expect(html).toContain('点我')
    expect(html).not.toContain('<a ')
  })

  it('data: 与 vbscript: 同样拦掉', () => {
    expect(renderMarkdown('[x](data:text/html,<script>1</script>)')).not.toContain('<a ')
    expect(renderMarkdown('![x](vbscript:msgbox)')).not.toContain('<img')
  })

  it('正常链接照常，外链新窗口打开且带 noopener', () => {
    const html = renderMarkdown('[文档](https://example.com/a) 与 [站内](/doc/crm-库表结构)')
    expect(html).toContain('href="https://example.com/a"')
    expect(html).toContain('rel="noopener noreferrer"')
    // 站内相对路径不该被当成外链
    expect(html).toContain('href="/doc/crm-库表结构"')
    expect((html.match(/target="_blank"/g) ?? []).length).toBe(1)
  })

  it('协议相对的 //evil.com 不算站内路径', () => {
    expect(renderMarkdown('[x](//evil.com)')).not.toContain('<a ')
  })

  it('空字符串不炸', () => {
    expect(renderMarkdown('')).toBe('')
  })
})
