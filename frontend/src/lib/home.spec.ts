import { describe, expect, it } from 'vitest'

import { fmtCount, greeting, shortDate, summaryLine } from './home'

describe('greeting：按时段问好', () => {
  it.each([
    [0, 30, '晚上好'],
    [4, 59, '晚上好'],
    [5, 0, '早上好'],
    [8, 59, '早上好'],
    [9, 0, '上午好'],
    [11, 59, '上午好'],
    [12, 0, '中午好'],
    [13, 59, '中午好'],
    [14, 0, '下午好'],
    [17, 59, '下午好'],
    [18, 0, '晚上好'],
    [23, 59, '晚上好'],
  ])('%i 点 %i 分 → %s', (h, m, hello) => {
    expect(greeting(new Date(2026, 8, 24, h, m))).toBe(hello)
  })
})

describe('fmtCount', () => {
  it('千分位，不跟浏览器语言走', () => {
    expect(fmtCount(1739)).toBe('1,739')
    expect(fmtCount(821)).toBe('821')
    expect(fmtCount(0)).toBe('0')
  })
})

describe('summaryLine：问候下面那句概况', () => {
  it('篇数、服务数、索引时间写成一句话', () => {
    expect(summaryLine(821, 75, '19 天前')).toBe('821 篇文档、75 个服务，索引 19 天前更新。')
    expect(summaryLine(8, 0, '刚刚')).toBe('8 篇文档，索引刚刚更新。')
  })

  it('不知道索引什么时候建的就不提那半句；数字照样带千分位', () => {
    expect(summaryLine(1739, 1, null)).toBe('1,739 篇文档、1 个服务。')
  })

  it('库里没有服务就不提服务', () => {
    expect(summaryLine(12, 0, null)).toBe('12 篇文档。')
  })
})

describe('shortDate：列表里的日期', () => {
  const now = new Date(2026, 11, 22)

  it('今年的只写月日，往年的写全', () => {
    expect(shortDate('2026-12-20', now)).toBe('12-20')
    expect(shortDate('2025-12-20', now)).toBe('2025-12-20')
  })

  it('没有日期写「缺失」', () => {
    expect(shortDate(null, now)).toBe('缺失')
  })
})
