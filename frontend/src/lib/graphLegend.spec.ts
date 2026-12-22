import { describe, expect, it } from 'vitest'

import type { GraphEdge, GraphNode } from '../types'
import { degrees, graphLegend, nodeFill, ORPHAN_COLOR } from './graphLegend'
import { SERVICE_COLOR, zoneColor } from './zoneColor'

const node = (id: string, kind: string, zone: string | null, focus = false): GraphNode => ({
  data: { id, label: id, kind, zone, href: null, focus },
})
const edge = (source: string, target: string): GraphEdge => ({
  data: { id: `${source}>${target}`, source, target, kind: 'link', derivation: null },
})

describe('nodeFill：节点什么颜色', () => {
  it('服务永远是服务色，连没连线都一样', () => {
    expect(nodeFill('service', null, 0, false)).toBe(SERVICE_COLOR)
  })

  it('一条链接都没有的文档是暖灰', () => {
    expect(nodeFill('doc', 'llm', 0, false)).toBe(ORPHAN_COLOR)
  })

  it('有连线的文档用 zone 色——只认 zoneColor()', () => {
    expect(nodeFill('doc', 'llm', 3, false)).toBe(zoneColor('llm'))
  })

  it('局部图的焦点即使孤零零也保留 zone 色：它是这张图的主角', () => {
    expect(nodeFill('doc', 'llm', 0, true)).toBe(zoneColor('llm'))
  })
})

describe('degrees', () => {
  it('每条边给两头各记一次', () => {
    expect([...degrees([edge('a', 'b'), edge('a', 'c')])]).toEqual([
      ['a', 2],
      ['b', 1],
      ['c', 1],
    ])
  })
})

describe('graphLegend：图例只列图上真出现的颜色', () => {
  it('服务在最前、zone 按字母、没有链接的文档垫底；孤点所在的 zone 不单列', () => {
    const nodes = [
      node('s', 'service', null),
      node('b', 'doc', 'requirements'),
      node('a', 'doc', 'llm'),
      node('o', 'doc', 'sensitive'),
    ]
    expect(graphLegend(nodes, [edge('s', 'a'), edge('a', 'b')])).toEqual([
      { label: '服务', color: SERVICE_COLOR },
      { label: 'llm', color: zoneColor('llm') },
      { label: 'requirements', color: zoneColor('requirements') },
      { label: '没有链接的文档', color: ORPHAN_COLOR },
    ])
  })

  it('没有孤点就没有那一条；空图没有图例', () => {
    expect(graphLegend([node('a', 'doc', 'llm'), node('b', 'doc', 'llm')], [edge('a', 'b')])).toEqual([
      { label: 'llm', color: zoneColor('llm') },
    ])
    expect(graphLegend([], [])).toEqual([])
  })
})
