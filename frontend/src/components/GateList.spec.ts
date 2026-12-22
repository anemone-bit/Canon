import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { GateResult } from '../types'
import GateList from './GateList.vue'

const GATES: GateResult[] = [
  { gate: 'inbound_links', ok: false, level: 'error', message: '会断 2 处链' },
  { gate: 'frontmatter', ok: true, level: 'info', message: '齐全' },
  { gate: 'naming', ok: false, level: 'warn', message: '文件名带日期' },
]

const mountWith = (gates: GateResult[]) => mount(GateList, { props: { gates } })

describe('GateList：六道闸门的结果（写回的审核台也复用）', () => {
  it('每条带档位类与图标，读屏文字说清过没过——不再是 ✓ ⚠ ✗ 字符', () => {
    const items = mountWith(GATES).findAll('li')
    expect(items.map((g) => g.get('.sr-only').text())).toEqual(['拦下：', '通过：', '提醒：'])
    expect(items.map((g) => g.classes().find((c) => ['ok', 'warn', 'bad'].includes(c)))).toEqual([
      'bad',
      'ok',
      'warn',
    ])
    expect(items.every((g) => g.find('svg.gicon').exists())).toBe(true)
    expect(mountWith(GATES).text()).not.toMatch(/[✓⚠✗]/)
  })

  it('闸门名加粗、后面接说明，读屏从头念下来是一句完整的话', () => {
    const first = mountWith(GATES).findAll('li')[0]
    expect(first.get('strong').text()).toBe('inbound_links')
    expect(first.text()).toBe('拦下：inbound_links — 会断 2 处链')
  })

  it('说明里像 HTML 的字按字面显示，不变成元素', () => {
    const w = mountWith([{ gate: 'naming', ok: false, level: 'error', message: '<b>x</b><img src=x>' }])
    expect(w.find('li b').exists()).toBe(false)
    expect(w.find('li img').exists()).toBe(false)
    expect(w.get('li').text()).toContain('<b>x</b><img src=x>')
  })

  it('根就是 ul.gates，不带卡片外观的类；没有闸门就是一个空列表', () => {
    const w = mountWith([])
    expect(w.element.tagName).toBe('UL')
    expect(w.classes()).toEqual(['gates'])
    expect(w.findAll('li')).toHaveLength(0)
  })
})
