import { describe, expect, it } from 'vitest'

import { brokenTarget } from './links'

describe('断链目标怎么写', () => {
  it('[[名字]] 照原样带方括号，普通链接给路径', () => {
    expect(brokenTarget('订单接口', 'bare')).toBe('[[订单接口]]')
    expect(brokenTarget('docs/a.md', 'rel')).toBe('docs/a.md')
    expect(brokenTarget('img/x.png', 'rel')).toBe('img/x.png')
  })

  it('不知道写法时：带 .md 的一定是普通链接', () => {
    expect(brokenTarget('docs/a.md')).toBe('docs/a.md')
    expect(brokenTarget('订单接口')).toBe('[[订单接口]]')
  })
})
