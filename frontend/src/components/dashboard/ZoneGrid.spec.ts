import { mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { setLayout } from '../../lib/layout'
import { useNav } from '../../stores/nav'
import ZoneGrid from './ZoneGrid.vue'

const doc = (title: string, zone: string) => ({ path: `${zone}/${title}.md`, basename: title, title, dir: zone, zone })

const mountWith = (zones: { zone: string; count: number }[]) =>
  mount(ZoneGrid, { props: { zones }, global: { stubs: { RouterLink: RouterLinkStub } } })

beforeEach(() => {
  setActivePinia(createPinia())
  setLayout({ name: '', sections: [{ path: 'apis', label: '接口契约', kind: 'api', declared: true, protected: false }] })
})
afterEach(() => setLayout(null))

describe('首页的分区入口', () => {
  it('一格一个分区：显示名、篇数、去目录页的链接；根目录的几篇不单独占一格', () => {
    const w = mountWith([{ zone: 'apis', count: 10 }, { zone: '.', count: 2 }])
    expect(w.findAll('.name').map((n) => n.text())).toEqual(['接口契约'])
    expect(w.findAll('.n').map((n) => n.text())).toEqual(['10'])
    expect(w.findAllComponents(RouterLinkStub).map((l) => l.props('to'))).toEqual(['/dir/apis'])
  })

  it('整个库都平铺在根目录：根目录就是那一格', () => {
    const w = mountWith([{ zone: '.', count: 12 }])
    expect(w.get('.name').text()).toBe('根目录')
    expect(w.findComponent(RouterLinkStub).props('to')).toBe('/dir/')
  })

  it('下面一行带前三篇的标题；清单还没拉到就不画', async () => {
    const w = mountWith([{ zone: 'apis', count: 4 }])
    expect(w.find('.peek').exists()).toBe(false)
    useNav().docs = [doc('下单', 'apis'), doc('总览', 'guides'), doc('支付', 'apis'), doc('退款', 'apis'), doc('库存', 'apis')]
    await w.vm.$nextTick()
    expect(w.get('.peek').text()).toBe('下单、支付、退款')
  })
})
