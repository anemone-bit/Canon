import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { NavDoc } from '../lib/tree'

const routeParams = vi.hoisted(() => ({} as Record<string, string>))
const fullPath = vi.hoisted(() => ({ value: '/' }))

const RouterLinkStub = vi.hoisted(() => ({ props: ['to'], template: '<a><slot /></a>' }))

vi.mock('vue-router', () => ({
  useRoute: () => ({
    params: routeParams,
    get fullPath() {
      return fullPath.value
    },
  }),
  RouterLink: RouterLinkStub,
}))

const nav = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: { ...actual.api, nav },
  }
})

import { useNav } from '../stores/nav'
import NavSidebar from './NavSidebar.vue'

/**
 * `NavSidebar.vue` 用的是全局 `<RouterLink>`（不在 `<script setup>` 里 import），
 * 靠真实路由插件在生产环境里全局注册；测试里没装那个插件，Vue 解析不到组件名，
 * 会把它当成裸元素渲染（`to` 这种非字符串 prop 会被字符串化成 "[object Object]"，
 * 没法断言）。这里通过 `global.components` 把它注册成上面同一个 stub 对象，
 * 让 `findComponent` 能按对象引用真正命中、拿到结构化的 `to` prop。
 */
function mountSidebar() {
  return mount(NavSidebar, { global: { components: { RouterLink: RouterLinkStub } } })
}

const docs: NavDoc[] = [
  { path: 'notes/shared-a.md', basename: 'shared-a', title: '共享计划', dir: 'notes', zone: 'requirements' },
  { path: 'llm/services/crm.md', basename: 'crm', title: 'crm 服务档案', dir: 'llm/services', zone: 'llm' },
]

beforeEach(() => {
  setActivePinia(createPinia())
  // 真实路由只带**当前匹配路由**的参数：停在 /doc/:basename 时根本没有 path 这个
  // 键。写成空串会让 `path ?? hit?.dir` 这一支永远短路在空串上，测不出真实分支。
  delete routeParams.path
  delete routeParams.basename
  fullPath.value = '/'
  nav.mockReset()
  nav.mockResolvedValue({ docs })
})

describe('NavSidebar：只有一棵目录树（私有区已移除）', () => {
  it('不再按 zone 切出「我的私有区」：带着旧 zone 的条目也按目录进同一棵树', async () => {
    nav.mockResolvedValue({
      docs: [...docs, { path: 'notes/old.md', basename: 'old', title: '旧条目', dir: 'notes', zone: 'private' }],
    })
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.find('.pinned').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('我的私有区')
    expect(wrapper.findAll('.folder .name').map((n) => n.text())).toEqual(['llm', 'notes'])
    await wrapper.findAll('.folder')[1].trigger('click')
    expect(wrapper.text()).toContain('共享计划')
    expect(wrapper.text()).toContain('旧条目')
  })

  it('跟着路由把当前目录摊开——停在 /dir/notes 时不用再点一下就看到文档', async () => {
    routeParams.path = 'notes'
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.text()).toContain('共享计划')
  })

  it('从 /doc/:basename 进来，一路开到它所在的目录', async () => {
    routeParams.basename = 'crm'
    fullPath.value = '/doc/crm'
    const wrapper = mountSidebar()
    await flushPromises()

    expect(wrapper.text()).toContain('crm 服务档案')
    expect(wrapper.text()).not.toContain('共享计划')
  })

  it('每个顶层文件夹都带一个指向 /dir/<path> 的入口', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    const dirLinks = wrapper
      .findAllComponents(RouterLinkStub)
      .filter((l) => String(l.props('to')).startsWith('/dir/'))
    expect(dirLinks.map((l) => l.props('to'))).toEqual(['/dir/llm', '/dir/notes'])
  })
})

describe('NavSidebar：清单在后台重取之后', () => {
  const names = (w: ReturnType<typeof mountSidebar>) => w.findAll('.folder .name').map((n) => n.text())

  it('正看着的这篇被移走：树跟着换，新位置沿途摊开（总篇数没变也认）', async () => {
    routeParams.basename = 'crm'
    const wrapper = mountSidebar()
    await flushPromises()
    nav.mockResolvedValue({ docs: [docs[0], { ...docs[1], path: 'archive/2026/crm.md', dir: 'archive/2026' }] })
    await useNav().refresh()
    await flushPromises()
    expect(names(wrapper)).toEqual(['archive', '2026', 'notes'])
    expect(wrapper.text()).toContain('crm 服务档案')
  })

  it('别处多了一篇：自己收起来的目录不会又被摊开', async () => {
    routeParams.basename = 'crm'
    const wrapper = mountSidebar()
    await flushPromises()
    await wrapper.get('button[aria-label="全部收起"]').trigger('click')
    expect(names(wrapper)).toEqual(['llm', 'notes'])
    nav.mockResolvedValue({ docs: [...docs, { ...docs[0], path: 'notes/b.md', basename: 'b', title: '新的一篇' }] })
    await useNav().refresh()
    await flushPromises()
    expect(names(wrapper)).toEqual(['llm', 'notes'])
  })
})

describe('NavSidebar：过滤没命中时的逃生口', () => {
  it('侧栏（标题/文件名）过滤空手而归，给一个带关键词的「去全库检索」链接', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    await wrapper.find('input[type="search"]').setValue('压根不存在的关键词')
    await flushPromises()

    const hint = wrapper.find('p.hint.indent')
    expect(hint.exists()).toBe(true)
    expect(hint.text()).toContain('没有匹配的文档')

    // 只在「没有匹配的文档」这条提示里找出口链接——文档命中时行内也有 RouterLink
    // （指向文档本身），不能拿全页面找第一个 RouterLink 来断言。
    const link = hint.findComponent(RouterLinkStub)
    expect(link.exists()).toBe(true)
    expect(link.props('to')).toEqual({
      name: 'search',
      query: { q: '压根不存在的关键词' },
    })
    expect(link.text()).toContain('压根不存在的关键词')
  })

  it('过滤有命中时不出现这条逃生口——不打扰', async () => {
    const wrapper = mountSidebar()
    await flushPromises()

    await wrapper.find('input[type="search"]').setValue('共享计划')
    await flushPromises()

    // 命中时那条「没有匹配的文档」提示（连带逃生口）整段都不该渲染
    expect(wrapper.find('p.hint.indent').exists()).toBe(false)
  })
})
