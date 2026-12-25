import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { GraphPayload } from '../types'

const graphGlobal = vi.hoisted(() => vi.fn())
const graphLocal = vi.hoisted(() => vi.fn())
const graphService = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, graphGlobal, graphLocal, graphService } }
})

import { NotFound } from '../api'
import GraphView from './GraphView.vue'

const zoomIn = vi.fn()
const zoomOut = vi.fn()
const fit = vi.fn()

/** canvas 在 jsdom 里画不出来：换成一个只暴露三颗缩放键要调的方法、记下 props 的替身。 */
const ForceGraphStub = defineComponent({
  name: 'ForceGraph',
  props: {
    nodes: { type: Array, default: () => [] },
    edges: { type: Array, default: () => [] },
    height: { type: String, default: undefined },
    repel: { type: Number, default: undefined },
    linkDistance: { type: Number, default: undefined },
    labels: { type: Boolean, default: undefined },
  },
  setup(_, { expose }) {
    expose({ zoomIn, zoomOut, fit })
    return () => h('div', { class: 'fg-stub' })
  },
})

const Blank = defineComponent({ render: () => h('div') })

function payload(): GraphPayload {
  return {
    elements: {
      nodes: [
        {
          data: {
            id: 'svc:account',
            label: 'account',
            kind: 'service',
            zone: null,
            href: '/service/account',
            focus: false,
          },
        },
        {
          data: {
            id: 'account',
            label: 'account 服务档案',
            kind: 'doc',
            zone: 'llm',
            href: '/doc/account',
            focus: false,
          },
        },
        {
          data: {
            id: 'lonely',
            label: '孤零零',
            kind: 'doc',
            zone: 'requirements',
            href: '/doc/lonely',
            focus: false,
          },
        },
      ],
      edges: [
        { data: { id: 'e1', source: 'svc:account', target: 'account', kind: 'service', derivation: null } },
      ],
    },
    counts: { nodes: 800, edges: 3187 },
    truncated: true,
  }
}

let wrapper: VueWrapper | null = null

async function mountAt(path = '/graph') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/graph', name: 'graph', component: Blank },
      { path: '/:rest(.*)*', component: Blank },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(GraphView, {
    global: { plugins: [router], stubs: { ForceGraph: ForceGraphStub, RouterLink: RouterLinkStub } },
  })
  await flushPromises()
  return { wrapper, router }
}

const tab = (w: VueWrapper, label: string) => w.findAll('[role="tab"]').find((t) => t.text() === label)!
const labelled = (w: VueWrapper, text: string) => w.findAll('label').find((l) => l.text().includes(text))

beforeEach(() => {
  for (const fn of [graphGlobal, graphLocal, graphService, zoomIn, zoomOut, fit]) fn.mockReset()
  graphGlobal.mockResolvedValue(payload())
  graphLocal.mockResolvedValue(payload())
  graphService.mockResolvedValue(payload())
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('关系图：整页画布与浮层控件', () => {
  it('视图分段与画布配对：画布那块是 tabpanel，被当前看着的那张图的页签标注', async () => {
    const { wrapper } = await mountAt('/graph?scope=local&key=account')
    const stage = wrapper.get('#graph-stage')
    expect(stage.attributes('role')).toBe('tabpanel')
    expect(tab(wrapper, '局部图').attributes('aria-controls')).toBe('graph-stage')
    expect(stage.attributes('aria-labelledby')).toBe(tab(wrapper, '局部图').attributes('id'))
    // 方向键只改表单：分段停到「全局图」，画布还是局部图，标注它的仍是「局部图」
    await wrapper.get('[role="tablist"]').trigger('keydown', { key: 'ArrowRight' })
    expect(stage.attributes('aria-labelledby')).toBe(tab(wrapper, '局部图').attributes('id'))
  })

  it('右上计数卡：节点数 · 边数，截断了挂黄徽章；原来 lede 里说可见范围的那句挪到这里', async () => {
    const { wrapper } = await mountAt()
    const stats = wrapper.get('.stats')
    expect(stats.text()).toContain('800 个节点 · 3187 条边')
    expect(stats.get('.badge-warn').text()).toBe('文档太多，只画了一部分')
    expect(stats.text()).toContain('只画你看得到的文档')
    expect(wrapper.get('h1').text()).toBe('全局图')
  })

  it('局部图里的服务枢纽：图例有「服务」，清单里点得到服务页，画布上点它也去服务页', async () => {
    const { wrapper, router } = await mountAt('/graph?scope=local&key=account')
    expect(wrapper.findAll('.legend li').map((l) => l.text())).toContain('服务')
    const graph = wrapper.findComponent(ForceGraphStub)
    expect((graph.props('nodes') as { data: { kind: string } }[]).map((n) => n.data.kind)).toContain('service')

    const lists = wrapper.get<HTMLDetailsElement>('details.fallback')
    lists.element.open = true
    await lists.trigger('toggle')
    const hub = lists.findAll('li').find((l) => l.text().includes('service'))!
    expect(hub.text()).toContain('account')
    expect(hub.getComponent(RouterLinkStub).props('to')).toBe('/service/account')

    graph.vm.$emit('navigate', '/service/account')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/service/account')
  })

  it('左下图例：服务、有连线的 zone、没有链接的文档', async () => {
    const { wrapper } = await mountAt()
    expect(wrapper.findAll('.legend li').map((l) => l.text())).toEqual(['服务', 'llm', '没有链接的文档'])
  })

  it('右下缩放三键调画布暴露的方法', async () => {
    const { wrapper } = await mountAt()
    await wrapper.get('button[aria-label="放大"]').trigger('click')
    await wrapper.get('button[aria-label="缩小"]').trigger('click')
    await wrapper.get('button[aria-label="适应视图"]').trigger('click')
    expect([zoomIn, zoomOut, fit].map((f) => f.mock.calls.length)).toEqual([1, 1, 1])
  })

  it('「布局」面板默认展开：两个旋钮与标签开关直接喂给画布；「布局设置」收起它', async () => {
    const { wrapper } = await mountAt()
    const toggle = wrapper.get('button[aria-label="布局设置"]')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    const [repelRange, distanceRange] = wrapper.findAll('#graph-layout input[type="range"]')
    await repelRange.setValue('1200')
    await distanceRange.setValue('40')
    await labelled(wrapper, '显示标签')!.get('input').setValue(false)
    const graph = wrapper.findComponent(ForceGraphStub)
    expect(graph.props('repel')).toBe(1200)
    expect(graph.props('linkDistance')).toBe(40)
    expect(graph.props('labels')).toBe(false)
    expect(wrapper.get('#graph-layout').text()).toContain('悬停只亮出它的邻居')
    await toggle.trigger('click')
    // v-show：收起后面板还在，aria-controls 指得到它（第二轮审查 Minor 5）
    expect(wrapper.get('#graph-layout').attributes('style')).toContain('display: none')
    expect(toggle.attributes('aria-expanded')).toBe('false')
  })

  it('分段切到「局部图」不立刻请求；填了对象点「切换」才去局部图', async () => {
    const { wrapper, router } = await mountAt()
    await tab(wrapper, '局部图').trigger('click')
    expect(router.currentRoute.value.query.scope).toBeUndefined()
    expect(graphLocal).not.toHaveBeenCalled()
    await wrapper.get('input[aria-label="对象"]').setValue('account')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(router.currentRoute.value.query).toMatchObject({ scope: 'local', key: 'account' })
    expect(graphLocal).toHaveBeenCalledWith('account')
  })

  it('从局部图切回「全局图」：一点就切；「按服务归属连线」只在全局图上出现', async () => {
    const { wrapper, router } = await mountAt('/graph?scope=local&key=account')
    expect(graphLocal).toHaveBeenCalledWith('account')
    expect(labelled(wrapper, '按服务归属连线')).toBeUndefined()
    await tab(wrapper, '全局图').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.scope).toBe('global')
    expect(router.currentRoute.value.query.key).toBeUndefined()
    expect(graphGlobal).toHaveBeenCalledWith(false)
    await labelled(wrapper, '按服务归属连线')!.get('input').trigger('change')
    await flushPromises()
    expect(router.currentRoute.value.query.hubs).toBe('1')
    expect(graphGlobal).toHaveBeenLastCalledWith(true)
  })

  it('方向键从「局部图」绕到「全局图」：只改表单，不请求、不清掉填好的对象', async () => {
    const { wrapper, router } = await mountAt('/graph?scope=local&key=account')
    graphGlobal.mockClear()
    await wrapper.get('[role="tablist"]').trigger('keydown', { key: 'ArrowRight' })
    await flushPromises()
    expect(tab(wrapper, '全局图').attributes('aria-selected')).toBe('true')
    expect(router.currentRoute.value.query).toMatchObject({ scope: 'local', key: 'account' })
    expect(graphGlobal).not.toHaveBeenCalled()
    expect((wrapper.get('input[aria-label="对象"]').element as HTMLInputElement).value).toBe('account')
  })

  it('已经在全局图上再点「全局图」：不推地址、不重拉——重拉就是 800 个节点重排、丢掉缩放', async () => {
    const { wrapper, router } = await mountAt()
    expect(graphGlobal).toHaveBeenCalledTimes(1)
    await tab(wrapper, '全局图').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/graph')
    expect(graphGlobal).toHaveBeenCalledTimes(1)
  })

  it('一个可见节点都没有：画布的位置换成空状态，工具条照样能用', async () => {
    graphGlobal.mockResolvedValue({
      ...payload(),
      elements: { nodes: [], edges: [] },
      counts: { nodes: 0, edges: 0 },
      truncated: false,
    })
    const { wrapper } = await mountAt()
    expect(wrapper.findComponent(ForceGraphStub).exists()).toBe(false)
    expect(wrapper.text()).toContain('这张图上没有你可见的节点。')
    expect(wrapper.find('form').exists()).toBe(true)
  })

  it('失败但没带消息（空 message）：出错条兜底成「加载失败」，不出空条', async () => {
    graphLocal.mockRejectedValue(new Error(''))
    const { wrapper } = await mountAt('/graph?scope=local&key=x')
    expect(wrapper.get('[role="alert"]').text()).toBe('加载失败')
  })

  it('局部图的对象不存在：说「不存在」、不提权限；工具条照样能用；重试也还是不存在，不给重试', async () => {
    graphLocal.mockRejectedValue(new NotFound())
    const { wrapper } = await mountAt('/graph?scope=local&key=nope')
    expect(wrapper.get('[role="alert"]').text()).toBe('不存在')
    expect(wrapper.find('form').exists()).toBe(true)
    expect(wrapper.findAll('button').some((b) => b.text() === '重试')).toBe(false)
  })

  it('出错了可以重试：点「重试」重拉这张图', async () => {
    graphLocal.mockReset().mockRejectedValueOnce(new Error('服务暂时不可用')).mockResolvedValue(payload())
    const { wrapper } = await mountAt('/graph?scope=local&key=account')
    expect(wrapper.get('[role="alert"]').text()).toBe('服务暂时不可用')
    await wrapper.findAll('button').find((b) => b.text() === '重试')!.trigger('click')
    await flushPromises()
    expect(graphLocal).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
    expect(wrapper.findComponent(ForceGraphStub).exists()).toBe(true)
  })

  it('手机与矮屏（高 ≤ 700px）：「布局」面板默认收起——展开的面板会压住计数卡、把画布挤出一屏', async () => {
    const original = window.matchMedia
    window.matchMedia = vi.fn().mockReturnValue({ matches: true }) as unknown as typeof window.matchMedia
    try {
      const { wrapper } = await mountAt()
      expect(window.matchMedia).toHaveBeenCalledWith('(max-width: 900px), (max-height: 700px)')
      expect(wrapper.get('button[aria-label="布局设置"]').attributes('aria-expanded')).toBe('false')
      expect(wrapper.get('#graph-layout').attributes('style')).toContain('display: none')
    } finally {
      window.matchMedia = original
    }
  })
})
