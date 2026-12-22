import { mount, RouterLinkStub } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import TopServices from './TopServices.vue'

const mountWith = (n: number) =>
  mount(TopServices, {
    props: { services: Array.from({ length: n }, (_, i) => ({ name: `svc${i}`, count: 9 - i })) },
    global: { stubs: { RouterLink: RouterLinkStub } },
  })

describe('首页「常提到的服务」', () => {
  it('画前五个，各链到自己的服务页', () => {
    const links = mountWith(8).findAllComponents(RouterLinkStub)
    expect(links).toHaveLength(5)
    expect(links[0].props('to')).toEqual({ name: 'service', params: { name: 'svc0' } })
    expect(links[0].text()).toBe('svc09')
  })

  it('库里没有服务就整块不画', () => {
    expect(mountWith(0).find('section').exists()).toBe(false)
  })
})
