import { flushPromises } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { reloadOnStaleChunk } from './staleChunk'

const Blank = { render: () => null }
const GONE = 'Failed to fetch dynamically imported module: http://kb.example/static/dist/assets/SearchView-a1.js'

const go = vi.fn()
const tell = vi.fn()

/** 旧标签页：首页已经在内存里，检索页的分块随 `error` 决定加载成不成。 */
async function openTab(error: () => Error | null) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Blank },
      {
        path: '/search',
        component: async () => {
          const err = error()
          if (err) throw err
          return Blank
        },
      },
    ],
  })
  reloadOnStaleChunk(router, tell, go)
  await router.push('/')
  return router
}

beforeEach(() => {
  sessionStorage.clear()
  go.mockReset()
  tell.mockReset()
})
afterEach(() => vi.restoreAllMocks())

describe('升级之后没刷新的旧标签页', () => {
  it('要去的页面分块已经没了：整页加载那个地址，拿到新版本', async () => {
    const router = await openTab(() => new Error(GONE))
    await router.push('/search?q=a#x').catch(() => {})
    expect(go).toHaveBeenCalledExactlyOnceWith('/search?q=a#x')
    expect(tell).not.toHaveBeenCalled()
  })

  it.each(['error loading dynamically imported module: x', 'Importing a module script failed.', 'Unable to preload CSS for /static/dist/assets/a.css'])(
    '别的浏览器、样式分块的说法也认：%s',
    async (message) => {
      const router = await openTab(() => new Error(message))
      await router.push('/search').catch(() => {})
      expect(go).toHaveBeenCalledOnce()
    },
  )

  it('整页加载过一次还是没有：不再反复刷新，说一句', async () => {
    const router = await openTab(() => new Error(GONE))
    await router.push('/search').catch(() => {})
    await router.push('/search').catch(() => {})
    expect(go).toHaveBeenCalledOnce()
    expect(tell).toHaveBeenCalledOnce()
  })

  it('打开成功之后重新算：下次升级还会再刷', async () => {
    let broken = true
    const router = await openTab(() => (broken ? new Error(GONE) : null))
    await router.push('/search').catch(() => {})
    broken = false
    await router.push('/search')
    await flushPromises()
    expect(sessionStorage.length).toBe(0)
  })

  it('断网时不整页刷（会换成浏览器的错误页，手上这页也没了），只说一句', async () => {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    const router = await openTab(() => new Error(GONE))
    await router.push('/search').catch(() => {})
    expect(go).not.toHaveBeenCalled()
    expect(tell).toHaveBeenCalledOnce()
  })

  it('浏览器不给用 sessionStorage：记不住刷没刷过，就不刷', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied')
    })
    const router = await openTab(() => new Error(GONE))
    await router.push('/search').catch(() => {})
    expect(go).not.toHaveBeenCalled()
    expect(tell).toHaveBeenCalledOnce()
  })

  it('不是分块的错：不刷新，错误照常留在控制台', async () => {
    const logged = vi.spyOn(console, 'error').mockImplementation(() => {})
    const oops = new Error('守卫里的别的错')
    const router = await openTab(() => oops)
    await router.push('/search').catch(() => {})
    expect(go).not.toHaveBeenCalled()
    expect(tell).not.toHaveBeenCalled()
    expect(logged).toHaveBeenCalledWith(oops)
  })
})
