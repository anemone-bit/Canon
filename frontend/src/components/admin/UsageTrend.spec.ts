import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import { TAG_PALETTE } from '../../lib/dashboard'
import type { UsageDay } from '../../types'
import UsageTrend from './UsageTrend.vue'

const daily: UsageDay[] = [
  { day: '2026-11-10', by_channel: { 网页: 6, mcp: 2 } },
  { day: '2026-11-11', by_channel: { 网页: 2 } },
  { day: '2026-11-12', by_channel: {} },
]

const mountTrend = (d: UsageDay[] = daily, channels = ['网页', 'mcp']) =>
  mount(UsageTrend, { props: { daily: d, channels } })

describe('每日趋势（按渠道堆叠的手写 SVG）', () => {
  it('每天一组；有次数的渠道才画一段，段数 = 各天非 0 渠道数之和', () => {
    const w = mountTrend()
    expect(w.findAll('g.day')).toHaveLength(3)
    expect(w.findAll('g.day')[0].findAll('rect.seg')).toHaveLength(2)
    expect(w.findAll('g.day')[1].findAll('rect.seg')).toHaveLength(1)
    expect(w.findAll('g.day')[2].findAll('rect.seg')).toHaveLength(0)
    expect(w.findAll('rect.seg')).toHaveLength(3)
  })

  it('悬停 title 写当天各渠道次数与合计；没有调用的天也说一句', () => {
    const titles = mountTrend().findAll('g.day > title').map((t) => t.text())
    expect(titles[0]).toBe('2026-11-10：网页 6 次 · mcp 2 次（共 8 次）')
    expect(titles[1]).toBe('2026-11-11：网页 2 次（共 2 次）')
    expect(titles[2]).toBe('2026-11-12：没有调用')
  })

  it('每天有一块整列高的透明命中区：几乎看不见的矮柱也能悬停', () => {
    const hits = mountTrend().findAll('rect.hit')
    expect(hits).toHaveLength(3)
    expect(hits[2].attributes('height')).toBe('170')
  })

  it('段的颜色按渠道固定（网页永远是第一色），与这一次区间里有哪几个渠道无关', () => {
    const segs = mountTrend().findAll('g.day')[0].findAll('rect.seg')
    expect(segs[0].attributes('fill')).toBe(TAG_PALETTE[0])
    expect(segs[1].attributes('fill')).toBe(TAG_PALETTE[1])
    const only = mountTrend([{ day: 'a', by_channel: { mcp: 1 } }], ['mcp']).get('rect.seg')
    expect(only.attributes('fill')).toBe(TAG_PALETTE[1])
  })

  it('图下有图例：每个渠道一项，写色块、名字和区间内合计', () => {
    const items = mountTrend().findAll('ul.legend li')
    expect(items.map((li) => [li.get('.name').text(), li.get('.n').text()])).toEqual([
      ['网页', '8 次'],
      ['mcp', '2 次'],
    ])
    expect(items[0].get('i').attributes('style')).toContain('background')
  })

  it('刻度参照：右上写「最高 N 次/天」', () => {
    expect(mountTrend().get('.peak').text()).toBe('最高 8 次/天')
  })

  it('图是 role=img、有总括的 aria-label；另附一张只给读屏器的数据表', () => {
    const w = mountTrend()
    const svg = w.get('svg.chart')
    expect(svg.attributes('role')).toBe('img')
    expect(svg.attributes('aria-label')).toContain('共 10 次')
    const table = w.get('table.sr-only')
    expect(table.findAll('thead th').map((t) => t.text())).toEqual(['日期', '网页', 'mcp'])
    expect(table.findAll('tbody tr')).toHaveLength(3)
    // 每行的日期是行表头（th scope=row），读屏器念数字时带着日期
    expect(table.findAll('tbody tr')[0].findAll('th, td').map((t) => t.text())).toEqual(['2026-11-10', '6', '2'])
    expect(table.findAll('tbody tr')[2].findAll('th, td').map((t) => t.text())).toEqual(['2026-11-12', '0', '0'])
  })

  it('横轴只标头、中、尾三个日期（MM-DD）', () => {
    const many = Array.from({ length: 30 }, (_, i) => ({
      day: `2026-10-${String(i + 1).padStart(2, '0')}`,
      by_channel: { 网页: i + 1 },
    }))
    expect(mountTrend(many, ['网页']).findAll('.ticks span').map((s) => s.text())).toEqual(['10-01', '10-15', '10-30'])
  })

  it('没有任何数据、或根本没有天：不抛，只剩空图', () => {
    const empty = mountTrend([{ day: 'a', by_channel: {} }], [])
    expect(empty.findAll('rect.seg')).toHaveLength(0)
    expect(mountTrend([], []).findAll('g.day')).toHaveLength(0)
  })
})
