import { describe, expect, it } from 'vitest'

import { indexAge } from './indexAge'

describe('索引建于多久之前', () => {
  it('不知道就不说', () => {
    expect(indexAge(null)).toBeNull()
    expect(indexAge(undefined)).toBeNull()
  })

  it('一分钟内是「刚刚」', () => {
    expect(indexAge(0)).toBe('刚刚')
  })

  it('一小时内按分钟', () => {
    expect(indexAge(1)).toBe('1 分钟前')
    expect(indexAge(59)).toBe('59 分钟前')
  })

  it('一天内按小时，向下取整', () => {
    expect(indexAge(60)).toBe('1 小时前')
    expect(indexAge(23 * 60 + 59)).toBe('23 小时前')
  })

  it('再往后按天', () => {
    expect(indexAge(24 * 60)).toBe('1 天前')
    expect(indexAge(19 * 24 * 60 + 5)).toBe('19 天前')
  })
})
