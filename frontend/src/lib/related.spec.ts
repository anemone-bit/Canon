import { describe, expect, it } from 'vitest'

import { RELATED_LIMIT, clipList } from './related'

const items = (n: number) => Array.from({ length: n }, (_, i) => i)

describe('关联列表的收起', () => {
  it('默认显示 7 条', () => {
    expect(RELATED_LIMIT).toBe(7)
  })

  it('不超过 7 条就全显示，不出「查看全部」', () => {
    expect(clipList(items(7), false)).toEqual({ shown: items(7), hidden: 0 })
  })

  it('超过就截到 7 条，报出藏了几条', () => {
    const r = clipList(items(27), false)
    expect(r.shown).toEqual(items(7))
    expect(r.hidden).toBe(20)
  })

  it('展开后全显示', () => {
    expect(clipList(items(27), true)).toEqual({ shown: items(27), hidden: 0 })
  })

  it('空列表', () => {
    expect(clipList([], false)).toEqual({ shown: [], hidden: 0 })
  })
})
