import { RouterLinkStub, config, flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { name: 'account' } }),
  useRouter: () => ({ push: vi.fn() }),
  RouterLink: { props: ['to'], template: '<a><slot /></a>' },
}))

const service = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, service } }
})

import ServiceView from './ServiceView.vue'

// <RouterLink> 是全局注册的组件，vi.mock('vue-router') 顶替不了它；整份文件统一用 RouterLinkStub。
config.global.stubs = { ...config.global.stubs, RouterLink: RouterLinkStub }

beforeEach(() => {
  service.mockReset()
})

describe('服务页', () => {
  it('标题是服务名，按 zone 分组列文档，路径照写', async () => {
    service.mockResolvedValue({
      name: 'account',
      domain: 'crm',
      external: false,
      profile: null,
      profile_html: null,
      docs_by_zone: {
        'program/apis': [{ basename: 'a', path: 'program/apis/account/a.md', title: 'A 接口' }],
      },
    })
    const wrapper = mount(ServiceView)
    await flushPromises()
    expect(wrapper.get('h1').text()).toBe('account')
    expect(wrapper.get('.group h2').text()).toContain('program/apis')
    expect(wrapper.get('.doclist .path').text()).toBe('program/apis/account/a.md')
    expect(wrapper.text()).toContain('有事实档案')
  })

  it('没有可见文档给空状态，原话不改；越界服务照旧标出来', async () => {
    service.mockResolvedValue({
      name: 'x',
      domain: null,
      external: true,
      profile: null,
      profile_html: null,
      docs_by_zone: {},
    })
    const wrapper = mount(ServiceView)
    await flushPromises()
    expect(wrapper.text()).toContain('该服务下没有你可见的文档。')
    expect(wrapper.text()).toContain('没有服务档案')
  })

  it('档案正文开头的 h1 降成 h2：整页只有一个 h1，就是服务名', async () => {
    service.mockResolvedValue({
      name: 'account',
      domain: null,
      external: false,
      profile: null,
      profile_html: '<h1 id="t">account 服务档案（v2）</h1><p>正文</p>',
      docs_by_zone: {},
    })
    const wrapper = mount(ServiceView)
    await flushPromises()
    expect(wrapper.findAll('h1').map((h) => h.text())).toEqual(['account'])
    expect(wrapper.get('.profile h2#t').text()).toBe('account 服务档案（v2）')
  })
})
