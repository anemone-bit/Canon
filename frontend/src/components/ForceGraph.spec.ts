import { mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { GraphEdge, GraphNode } from '../types'
import ForceGraph from './ForceGraph.vue'

const node = (id: string): GraphNode => ({
  data: { id, label: id, kind: 'doc', zone: 'llm', href: `/doc/${id}`, focus: false },
})
const edge = (source: string, target: string): GraphEdge => ({
  data: { id: `${source}>${target}`, source, target, kind: 'link', derivation: null },
})
const NODES = [node('a'), node('b'), node('c')]
const EDGES = [edge('a', 'b'), edge('b', 'c')]

let wrapper: VueWrapper | null = null

beforeEach(() => {
  // jsdom 没有 canvas、ResizeObserver：画不出来没关系，这里只验交互的接线。
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  vi.restoreAllMocks()
  delete document.documentElement.dataset.theme
})

function mountGraph(props: Record<string, unknown> = {}) {
  wrapper = mount(ForceGraph, {
    props: { nodes: NODES, edges: EDGES, ...props },
    attachTo: document.body,
  })
  return wrapper
}

/** 往上滚一格（放大）：往下滚在 jsdom 里会撞到最小缩放、d3-zoom 直接不理。 */
function wheel(el: Element) {
  const event = new WheelEvent('wheel', { deltaY: -100, bubbles: true, cancelable: true })
  el.dispatchEvent(event)
  return event
}

describe('ForceGraph', () => {
  it('整页画布吃滚轮：滚轮就是缩放', () => {
    const w = mountGraph()
    expect(wheel(w.get('canvas').element).defaultPrevented).toBe(true)
  })

  it('缩放键：放大一档是 1.3 倍，缩小一档回到原样', () => {
    const w = mountGraph()
    const el = w.get('canvas').element as HTMLCanvasElement & { __zoom: { k: number } }
    const k0 = el.__zoom.k
    const vm = w.vm as unknown as { zoomIn: () => void; zoomOut: () => void }
    vm.zoomIn()
    expect(el.__zoom.k).toBeCloseTo(k0 * 1.3)
    vm.zoomOut()
    expect(el.__zoom.k).toBeCloseTo(k0)
  })

  it('不再自带布局控件与操作提示：都挪到了关系图页的浮层上', () => {
    const w = mountGraph()
    expect(w.find('input').exists()).toBe(false)
    expect(w.find('button').exists()).toBe(false)
    expect(w.text()).toBe('')
  })

  it('局部图以焦点为中心适配视图：焦点落在画布正中，不被挤到角上', () => {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(800)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600)
    const focusNode = { data: { ...node('f').data, focus: true } }
    const chain = [focusNode, node('a'), node('b'), node('c')]
    const links = [edge('f', 'a'), edge('a', 'b'), edge('b', 'c')]
    const w = mountGraph({ nodes: chain, edges: links })
    w.get('canvas').element.dispatchEvent(
      new MouseEvent('click', { clientX: 400, clientY: 300, bubbles: true }),
    )
    expect(w.emitted('navigate')?.[0]).toEqual(['/doc/f'])
  })

  it('局部图上的服务枢纽：点它去服务页', () => {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(800)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600)
    const hub: GraphNode = {
      data: { id: 'svc:account', label: 'account', kind: 'service', zone: null, href: '/service/account', focus: false },
    }
    const member = (id: string): GraphEdge => ({
      data: { id, source: hub.data.id, target: id, kind: 'service', derivation: 'frontmatter' },
    })
    // 只剩枢纽自己有焦点时它落在正中，坐标才说得准；边的形状与真的一样：从枢纽指向文档
    const w = mountGraph({ nodes: [{ data: { ...hub.data, focus: true } }, node('a'), node('b')], edges: [member('a'), member('b')] })
    w.get('canvas').element.dispatchEvent(new MouseEvent('click', { clientX: 400, clientY: 300, bubbles: true }))
    expect(w.emitted('navigate')?.[0]).toEqual(['/service/account'])
  })

  it('切深浅色（html 的 data-theme 变了）就重读画布颜色；卸载时摘掉监听——从前只挂不摘，每进一次关系图就多挂一个', async () => {
    mountGraph()
    const read = vi.spyOn(window, 'getComputedStyle')
    document.documentElement.dataset.theme = 'dark'
    await new Promise((resolve) => setTimeout(resolve)) // 属性变化的回调在微任务里
    expect(read).toHaveBeenCalled()

    wrapper!.unmount()
    wrapper = null
    read.mockClear()
    document.documentElement.dataset.theme = 'light'
    await new Promise((resolve) => setTimeout(resolve))
    expect(read).not.toHaveBeenCalled()
  })

  it('画布变宽（侧栏收起、拉窗口）：视图中心跟着画布中心走，缩放倍数不变，不重新 fit', () => {
    const observed: { callback?: () => void } = {}
    globalThis.ResizeObserver = class {
      constructor(callback: () => void) {
        observed.callback = callback
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver
    const width = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(800)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(600)
    const w = mountGraph()
    const el = w.get('canvas').element as HTMLCanvasElement & { __zoom: { k: number; x: number; y: number } }
    // 人自己缩放过一档：变宽之后这一档还在
    ;(w.vm as unknown as { zoomIn: () => void }).zoomIn()
    const before = { k: el.__zoom.k, x: el.__zoom.x, y: el.__zoom.y }
    width.mockReturnValue(1000)
    observed.callback?.()
    expect(el.__zoom.k).toBeCloseTo(before.k)
    expect(el.__zoom.x).toBeCloseTo(before.x + 100)
    expect(el.__zoom.y).toBeCloseTo(before.y)
  })
})
