import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'

import LoginCards from './LoginCards.vue'

let wrapper: VueWrapper | null = null

/** 两个插槽各放一个能聚焦的东西：Lark 卡一颗按钮，密码卡一个输入框。 */
function mountCards(props: { mode: 'deck' | 'password'; front: 'lark' | 'password' }) {
  wrapper = mount(LoginCards, {
    props,
    attachTo: document.body,
    slots: {
      lark: '<button type="button" class="larkgo">用 Lark 登录</button>',
      password: '<input class="user" />',
    },
  })
  return wrapper
}

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('LoginCards', () => {
  it('password 模式：只有一张卡、没有露边按钮', () => {
    const w = mountCards({ mode: 'password', front: 'lark' })
    const cards = w.findAll('section.logincard')
    expect(cards).toHaveLength(1)
    expect(cards[0].classes()).toContain('front')
    // 这一张放的是密码插槽，Lark 插槽不渲染（front 属性在 password 模式下不起作用）
    expect(cards[0].find('input.user').exists()).toBe(true)
    expect(w.find('.larkgo').exists()).toBe(false)
    expect(w.find('.peek').exists()).toBe(false)
  })

  it('deck 模式：前卡 front、后卡 behind 且 inert', () => {
    const w = mountCards({ mode: 'deck', front: 'lark' })
    const lark = w.find('section.logincard.lark')
    const password = w.find('section.logincard.password')
    expect(lark.classes()).toContain('front')
    expect(lark.classes()).not.toContain('behind')
    expect(lark.attributes('inert')).toBeUndefined()
    expect(password.classes()).toContain('behind')
    expect(password.attributes('inert')).toBeDefined()
    expect(w.find('.peek').text()).toBe('↑ 账号密码登录')
    // 箭头只是装饰：读屏读到的名字是「账号密码登录」，不会念「向上箭头」
    expect(w.find('.peek span').text()).toBe('↑')
    expect(w.find('.peek span').attributes('aria-hidden')).toBe('true')
  })

  it('后卡不可聚焦、露边按钮可点', async () => {
    const w = mountCards({ mode: 'deck', front: 'lark' })
    const peek = w.find('.peek')
    // 露边按钮是卡片外面的兄弟元素：不在任何 inert 的祖先里，才点得到、Tab 得到
    expect(peek.element.closest('[inert]')).toBeNull()
    expect(w.find('section.logincard.password').element.contains(peek.element)).toBe(false)
    // 后卡里的输入框在 inert 里（浏览器据此不可聚焦、不可点）
    expect(w.find('input.user').element.closest('[inert]')).not.toBeNull()

    await peek.trigger('click')
    expect(w.emitted('update:front')).toEqual([['password']])
  })

  it('换卡后焦点进新前卡', async () => {
    const w = mountCards({ mode: 'deck', front: 'lark' })
    await w.setProps({ front: 'password' })
    await flushPromises()
    expect(document.activeElement).toBe(w.find('input.user').element)
    expect(w.find('.peek').text()).toBe('↑ 用 Lark 登录')

    await w.setProps({ front: 'lark' })
    await flushPromises()
    expect(document.activeElement).toBe(w.find('.larkgo').element)
  })

  it('首次渲染不抢焦点', async () => {
    mountCards({ mode: 'deck', front: 'lark' })
    await flushPromises()
    expect(document.activeElement).toBe(document.body)
  })

  it('换卡时新前卡带一次抽出动画，首次渲染没有；切到 password 模式时清掉', async () => {
    const w = mountCards({ mode: 'deck', front: 'lark' })
    expect(w.find('.logincard.lift').exists()).toBe(false)

    await w.setProps({ front: 'password' })
    expect(w.find('.logincard.password').classes()).toContain('lift')
    expect(w.find('.logincard.lark').classes()).not.toContain('lift')

    // 密码卡在 password 模式下是同一个元素：别让残留的 lift 在以后回到 deck 时重放
    await w.setProps({ mode: 'password' })
    expect(w.find('.logincard.lift').exists()).toBe(false)
  })

  it('password 模式下 front 变了：不动、不抢焦点', async () => {
    const w = mountCards({ mode: 'password', front: 'lark' })
    await w.setProps({ front: 'password' })
    await flushPromises()
    expect(w.find('.logincard.lift').exists()).toBe(false)
    expect(document.activeElement).toBe(document.body)
  })
})
