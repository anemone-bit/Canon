import { describe, expect, it } from 'vitest'

import { renderMarkdown } from './markdown'

/** 按浏览器解析之后的样子看：属性注入只看字符串是看不准的。 */
function dom(text: string): HTMLElement {
  const box = document.createElement('div')
  box.innerHTML = renderMarkdown(text)
  return box
}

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

  it('地址、标题、说明里的双引号出不了属性：注不进 onerror / onmouseover', () => {
    const payloads = [
      '![架构图](/asset/x"onerror="alert(1))',
      '![架构图](/asset/x \'t" onerror="alert(1)\')',
      '![a" onerror="alert(1)](/asset/x)',
      '![a" onmouseover="alert(1)](https://a.example/x"onmouseover="alert(1))',
      '[点](/a"onmouseover="alert(1))',
      '[点](/a \'t" onmouseover="alert(1)\')',
      // 自动链接、裸网址不写方括号，走的也是同一个 link
      '<https://a.example/x"onmouseover="alert(1)>',
      'https://a.example/x"onmouseover="alert(1)',
      'www.a.example/x"onmouseover="alert(1)',
    ]
    for (const text of payloads) {
      const names = [...dom(text).querySelectorAll('*')].flatMap((el) => el.getAttributeNames())
      expect(names.filter((n) => n.startsWith('on')), text).toEqual([])
    }
  })

  it('没写完的标签、代码标签里夹带的标签，也都只是文字', () => {
    // marked 认得原始 HTML 时，<code>、<pre> 后面的文字它会当成「已经转义过」原样放行
    const payloads = [
      '<code><img src=x onerror=alert(1)//',
      '<pre><img src=x onerror=alert(1)//',
      '<svg/onload=alert(1)>',
      '<!-- <img src=x onerror=alert(1)> -->',
      '<div>\n<img src=x onerror=alert(1)>\n</div>',
    ]
    for (const text of payloads) {
      const box = dom(text)
      expect(box.querySelector('img, svg, script, div, pre, code'), text).toBeNull()
      expect(box.textContent?.trim(), text).toContain(text.split('\n')[0])
    }
  })

  it('没放进代码块的 XML：每行照原样看得到，后面的 markdown 照常排', () => {
    const box = dom('<dependency>\n<groupId>a</groupId>\n</dependency>\n\n**接着说**')
    expect(box.textContent).toContain('<groupId>a</groupId>')
    expect(box.querySelectorAll('br').length).toBe(2)
    expect(box.querySelector('strong')?.textContent).toBe('接着说')
  })

  it('代码里的尖括号与 & 只转义一次：看到的、复制走的都是原文', () => {
    const box = dom('`List<String>` 和 `a && b`\n\n```java\nMap<String, Integer> m = a && b ? x : y;\n```')
    expect([...box.querySelectorAll('code')].map((c) => c.textContent?.trim())).toEqual([
      'List<String>',
      'a && b',
      'Map<String, Integer> m = a && b ? x : y;',
    ])
  })

  it('正文里的 < > & 原样显示', () => {
    expect(dom('a < b && c > d').textContent?.trim()).toBe('a < b && c > d')
  })

  it('行首的 > 是引用块', () => {
    expect(dom('> 引用一句').querySelector('blockquote')?.textContent?.trim()).toBe('引用一句')
  })

  it('链接里的 & 不多转一遍：参数名不会变成 amp;b', () => {
    expect(dom('[b](https://a.example/x?a=1&b=2)').querySelector('a')?.getAttribute('href')).toBe(
      'https://a.example/x?a=1&b=2',
    )
  })

  it('库里的图片（/asset/…）照常显示', () => {
    const img = dom('![架构图](/asset/图/总览.png)').querySelector('img')
    expect(img?.getAttribute('src')).toBe('/asset/图/总览.png')
    expect(img?.getAttribute('alt')).toBe('架构图')
  })

  it('外链图片不自动加载：换成写明去向的链接，点不点由人决定', () => {
    // 一渲染就发请求的话，被注入的回答能把库里的内容拼进地址带出去
    const box = dom('![架构图](https://img.example/leak?q=1)')
    expect(box.querySelector('img')).toBeNull()
    const a = box.querySelector('a')
    expect(a?.getAttribute('href')).toBe('https://img.example/leak?q=1')
    expect(a?.textContent).toBe('架构图（img.example）')
    expect(a?.getAttribute('rel')).toBe('noopener noreferrer')
    expect(dom('![](https://img.example/x.png)').textContent?.trim()).toBe('图片（img.example）')
  })

  it('站内别的地址、绕过前缀的写法也不出 <img>', () => {
    for (const url of ['/api/export', '/asset/../api/export', '/\\\\img.example/x.png', '//img.example/x.png', '/assets/x.png']) {
      const box = dom(`![图](${url})`)
      expect(box.querySelector('img'), url).toBeNull()
      expect(box.textContent?.trim(), url).toBe('图')
    }
  })

  it('链接里包着外链图片：外层链接还在，图片只剩说明', () => {
    const links = [...dom('[![状态](https://img.example/b.svg)](https://ci.example/run)').querySelectorAll('a')]
    expect(links.map((a) => [a.getAttribute('href'), a.textContent])).toEqual([['https://ci.example/run', '状态']])
  })

  it('反斜杠开头的地址浏览器当外站处理，不当站内链接', () => {
    expect(renderMarkdown('[x](/\\\\evil.example)')).not.toContain('<a ')
  })
})
