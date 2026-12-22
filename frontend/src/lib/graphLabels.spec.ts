import { describe, expect, it } from 'vitest'

import { LABEL_ALL_ZOOM, LABEL_MIN, labelCandidates, placeBoxes } from './graphLabels'

/** n 个节点，id 按名次 n0、n1…——已按「焦点优先、度数降序」排好，和 ForceGraph 的 byDegree 一样。 */
const ranked = (n: number) => Array.from({ length: n }, (_, i) => ({ id: `n${i}` }))
const ids = (list: { id: string }[]) => list.map((n) => n.id)
const all = () => true
const idle = { hovered: null, neighbours: null, k: 1 }

describe('labelCandidates：这一帧谁有资格画标签', () => {
  it('平时只标视野里度数前 5%：800 个里的前 40 个', () => {
    expect(ids(labelCandidates(ranked(800), all, idle))).toEqual(ids(ranked(40)))
  })

  it(`5% 不到 ${LABEL_MIN} 个时按 ${LABEL_MIN} 个算；节点比这还少就全标`, () => {
    expect(labelCandidates(ranked(60), all, idle)).toHaveLength(LABEL_MIN)
    expect(labelCandidates(ranked(5), all, idle)).toHaveLength(5)
  })

  it('只数视野里的：视野外的枢纽不占名额，也不画', () => {
    const inView = (n: { id: string }) => Number(n.id.slice(1)) >= 100
    const out = labelCandidates(ranked(300), inView, idle)
    // 视野里 200 个 → 5% 是 10 个，从 n100 起
    expect(ids(out)).toEqual(ids(ranked(110)).slice(100))
  })

  it('悬停：只标它和一跳邻居——它自己排第一，邻居按名次，不限数', () => {
    const out = labelCandidates(ranked(800), all, {
      hovered: 'n500',
      neighbours: new Set(['n700', 'n3', 'n9']),
      k: 1,
    })
    expect(ids(out)).toEqual(['n500', 'n3', 'n9', 'n700'])
  })

  it('悬停的节点被拖出了视野：邻居照标', () => {
    const inView = (n: { id: string }) => n.id !== 'n0'
    const out = labelCandidates(ranked(50), inView, { hovered: 'n0', neighbours: new Set(['n4']), k: 1 })
    expect(ids(out)).toEqual(['n4'])
  })

  it(`放大到 ${LABEL_ALL_ZOOM} 倍以上：视野里的全都有资格（挤不下的留给 placeBoxes 跳过）`, () => {
    expect(labelCandidates(ranked(800), all, { ...idle, k: LABEL_ALL_ZOOM })).toHaveLength(800)
    expect(labelCandidates(ranked(800), all, { ...idle, k: LABEL_ALL_ZOOM - 0.01 })).toHaveLength(40)
  })
})

describe('placeBoxes：按先后摆矩形，撞上已摆下的就跳过', () => {
  const box = (x0: number, y0: number, w = 40, h = 14) => ({ x0, y0, x1: x0 + w, y1: y0 + h })

  it('后来的和先摆下的重叠就跳过：先来先得', () => {
    expect(placeBoxes([box(0, 0), box(20, 5), box(100, 0)])).toEqual([0, 2])
  })

  it('只是边挨着边不算重叠', () => {
    expect(placeBoxes([box(0, 0), box(40, 0), box(0, 14)])).toEqual([0, 1, 2])
  })

  it('被跳过的不占位：后面的只和真正摆下的比', () => {
    // 1 撞 0 被跳过；2 只和 1 重叠、不和 0 重叠 → 摆得下
    expect(placeBoxes([box(0, 0), box(30, 0), box(60, 0)])).toEqual([0, 2])
  })

  it('没有候选就什么都不摆', () => {
    expect(placeBoxes([])).toEqual([])
  })
})
