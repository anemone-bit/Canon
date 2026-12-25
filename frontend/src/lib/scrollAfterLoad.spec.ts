import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { RouteLocationNormalized } from 'vue-router'

import { scrollAfterLoad } from './scrollAfterLoad'

const route = (path: string, hash = '') => ({ path, hash, fullPath: path + hash }) as RouteLocationNormalized
const VIEWPORT = window.innerHeight

let height = 0
let current: RouteLocationNormalized
const scrollTo = vi.fn()

/** 换页：内容区先是骨架，页面只有一屏高。 */
function loading() {
  height = VIEWPORT
  document.body.innerHTML = '<main id="main"><div aria-busy="true"></div></main>'
}
/** 接口回来：骨架换成正文，页面长高。 */
function loaded(html: string, tall: number) {
  height = tall
  document.querySelector('#main')!.innerHTML = html
}
function go(to: RouteLocationNormalized, from: RouteLocationNormalized, saved: { left: number; top: number } | null) {
  current = to
  let result: unknown = 'waiting'
  void Promise.resolve(scrollAfterLoad(to, from, saved, () => current === to)).then((r) => (result = r))
  return { get result() { return result } }
}
const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms)

beforeEach(() => {
  vi.useFakeTimers()
  scrollTo.mockReset()
  window.scrollTo = scrollTo as unknown as typeof window.scrollTo
  Object.defineProperty(document.documentElement, 'scrollHeight', { configurable: true, get: () => height })
})
afterEach(() => {
  vi.useRealTimers()
  delete (document.documentElement as unknown as Record<string, unknown>).scrollHeight
  document.body.innerHTML = ''
})

describe('换页之后滚到哪', () => {
  it('普通跳转：马上回到页顶', async () => {
    loading()
    const nav = go(route('/doc/乙'), route('/doc/甲'), null)
    await wait(0)
    expect(nav.result).toEqual({ top: 0 })
  })

  it('带小节的链接：先到页顶，等正文出来再滚到那一节', async () => {
    loading()
    const nav = go(route('/doc/乙', '#说明'), route('/doc/甲'), null)
    await wait(1200)
    expect(scrollTo).toHaveBeenCalledWith(0, 0)
    expect(nav.result).toBe('waiting')
    loaded('<h2 id="说明">说明</h2>', 5000)
    await wait(100)
    expect(nav.result).toEqual({ el: document.getElementById('说明'), top: 84 })
  })

  it('同一篇里跳小节：那一节就在页面上，不用等，也不先回页顶', async () => {
    loading()
    loaded('<h2 id="说明">说明</h2>', 5000)
    const nav = go(route('/doc/乙', '#说明'), route('/doc/乙'), null)
    await wait(0)
    expect(nav.result).toMatchObject({ top: 84 })
    expect(scrollTo).not.toHaveBeenCalled()
  })

  it('没有这一节：正文出来后就不再等，停在原处', async () => {
    loading()
    const nav = go(route('/doc/乙', '#改过名的小节'), route('/doc/甲'), null)
    await wait(300)
    loaded('<p>正文</p>', 5000)
    await wait(1000)
    expect(nav.result).toBe(false)
  })

  it('后退：等页面长到够高，再回到离开时的位置', async () => {
    loading()
    const saved = { left: 0, top: 2500 }
    const nav = go(route('/search'), route('/doc/甲'), saved)
    await wait(1500)
    expect(nav.result).toBe('waiting')
    loaded('<ul></ul>', 6000)
    await wait(100)
    expect(nav.result).toEqual(saved)
  })

  it('后退时内容比离开时短了：出来以后不一直等，能滚多少滚多少', async () => {
    loading()
    const saved = { left: 0, top: 2500 }
    const nav = go(route('/search'), route('/doc/甲'), saved)
    loaded('<ul></ul>', VIEWPORT + 200)
    await wait(1000)
    expect(nav.result).toEqual(saved)
  })

  it('等的时候人已经去了别的页面：不动那一页的位置', async () => {
    loading()
    const nav = go(route('/doc/乙', '#说明'), route('/doc/甲'), null)
    await wait(200)
    current = route('/search')
    await wait(100)
    expect(nav.result).toBe(false)
  })

  it('等的时候人自己滚了：不把他拽走', async () => {
    loading()
    const nav = go(route('/search'), route('/doc/甲'), { left: 0, top: 2500 })
    await wait(200)
    window.dispatchEvent(new Event('wheel'))
    loaded('<ul></ul>', 6000)
    await wait(200)
    expect(nav.result).toBe(false)
  })

  it('等的时候人用键盘翻了页：同样不拽；按别的键（打字、Tab）不算', async () => {
    loading()
    const paged = go(route('/search'), route('/doc/甲'), { left: 0, top: 2500 })
    await wait(200)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'PageDown' }))
    loaded('<ul></ul>', 6000)
    await wait(200)
    expect(paged.result).toBe(false)

    loading()
    const saved = { left: 0, top: 2500 }
    const typed = go(route('/search'), route('/doc/甲'), saved)
    await wait(200)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }))
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab' }))
    loaded('<ul></ul>', 6000)
    await wait(200)
    expect(typed.result).toEqual(saved)
  })

  it('接口一直不回来：到点就算了，不无限等下去', async () => {
    loading()
    const nav = go(route('/doc/乙', '#说明'), route('/doc/甲'), null)
    await wait(20_000)
    expect(nav.result).toBe(false)
  })
})
