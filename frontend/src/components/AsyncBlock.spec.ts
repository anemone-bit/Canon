import { mount, RouterLinkStub } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { h } from 'vue'

import { ApiError, NotFound } from '../api'
import NotFoundView from '../views/NotFoundView.vue'
import AsyncBlock from './AsyncBlock.vue'

const stubs = { RouterLink: RouterLinkStub }

const mountWith = (props: Partial<{ loading: boolean; error: unknown; rows: number; width: string }>) =>
  mount(AsyncBlock, {
    props: { loading: false, error: null, ...props },
    slots: { default: () => h('p', { class: 'body' }, '正文') },
    global: { stubs },
  })

describe('AsyncBlock：加载中 / 出错 / 不存在', () => {
  it('加载中：骨架默认 1100px 宽、居中——阅读页在宽屏上居中了，骨架不能先靠左闪一下', () => {
    const w = mountWith({ loading: true })
    const box = w.get('.loading')
    expect(box.attributes('aria-busy')).toBe('true')
    expect(box.attributes('style')).toContain('--w: 1100px')
    // 超宽屏（≥2200px）列表页放到 1380：默认宽度的骨架带 .listw 跟着放（jsdom 不算媒体查询，只查类名）
    expect(box.classes()).toContain('listw')
    expect(w.findAll('.skeleton')).toHaveLength(6)
    expect(w.find('.body').exists()).toBe(false)
  })

  it('首页这种铺满的页面传 width="none"，骨架也铺满；超宽屏那一档不管它', () => {
    const box = mountWith({ loading: true, width: 'none' }).get('.loading')
    expect(box.attributes('style')).toContain('--w: none')
    expect(box.classes()).not.toContain('listw')
  })

  it('404：不存在——原话不变，给回首页与去检索两条路；绝不提「权限」', () => {
    const w = mountWith({ error: new NotFound() })
    expect(w.get('h1').text()).toBe('不存在')
    expect(w.text()).toContain('没有这个东西。本站不做模糊猜测，也不提示「换个身份也许能看到」。')
    expect(w.findAllComponents(RouterLinkStub).map((l) => l.props('to'))).toEqual(['/', '/search'])
    expect(w.text()).not.toContain('权限')
  })

  it('别的错：红色 callout 里说后端给的原因，「重试」往外发 retry', async () => {
    const w = mountWith({ error: new ApiError(500, '索引还没建好') })
    expect(w.get('[role="alert"]').text()).toBe('索引还没建好')
    await w.get('button').trigger('click')
    expect(w.emitted('retry')).toHaveLength(1)
  })

  it('不在加载也没出错：原样画插槽', () => {
    expect(mountWith({}).get('.body').text()).toBe('正文')
  })
})

describe('404 页', () => {
  it('居中空状态：不存在 + 原来那句话 + 回首页 / 去检索', () => {
    const w = mount(NotFoundView, { global: { stubs } })
    expect(w.get('h1').text()).toBe('不存在')
    expect(w.text()).toContain('本站对「看不到」与「不存在」给出同一个答案')
    expect(w.findAllComponents(RouterLinkStub).map((l) => l.text())).toEqual(['回首页', '去检索'])
  })
})
