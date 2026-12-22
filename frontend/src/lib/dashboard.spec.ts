import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

import { contrastRatio, parseTokens, resolveToken } from './contrast'
import { TAG_OTHER, TAG_PALETTE, barHeights, weekTicks } from './dashboard'

describe('barHeights', () => {
  it('按最大值归一到百分数', () => {
    expect(barHeights([0, 5, 10])).toEqual([0, 50, 100])
  })

  it('全零不除零', () => {
    expect(barHeights([0, 0])).toEqual([0, 0])
  })
})

describe('图表的分类色', () => {
  const css = readFileSync(join(process.cwd(), 'src/styles/base.css'), 'utf8')
  const { light, dark } = parseTokens(css)
  const cards = [resolveToken(light, '--surface'), resolveToken({ ...light, ...dark }, '--surface')]

  it('每一色落在浅色与深色卡片底上都 ≥ 3:1（WCAG 1.4.11 非文字对比度）', () => {
    for (const color of [...TAG_PALETTE, TAG_OTHER]) {
      for (const card of cards) expect(contrastRatio(color, card)).toBeGreaterThanOrEqual(3)
    }
  })

  it('八种颜色两两不同，「其他」不和它们撞', () => {
    expect(new Set(TAG_PALETTE).size).toBe(8)
    expect(TAG_PALETTE).not.toContain(TAG_OTHER)
  })
})

describe('weekTicks：横轴三个刻度', () => {
  const weeks = (n: number) =>
    Array.from({ length: n }, (_, i) => ({ week: `2026-01-${String(i + 1).padStart(2, '0')}` }))

  it('头、中、尾，写成 MM-DD', () => {
    expect(weekTicks(weeks(26))).toEqual(['01-01', '01-13', '01-26'])
  })

  it('周数少于三时有几周标几周，不重复', () => {
    expect(weekTicks(weeks(1))).toEqual(['01-01'])
    expect(weekTicks(weeks(2))).toEqual(['01-01', '01-02'])
  })

  it('没有数据就没有刻度', () => {
    expect(weekTicks([])).toEqual([])
  })
})
