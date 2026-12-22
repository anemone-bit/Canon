import { flushPromises } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { describe, expect, it, vi } from 'vitest'

import { handleUnauthorized } from './unauthorized'

const Blank = { render: () => null }

/** 真路由（内存历史）：login 与 anon 标记照 router.ts 的样子。 */
function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', name: 'login', component: Blank, meta: { anon: true } },
      { path: '/welcome', name: 'welcome', component: Blank, meta: { anon: true } },
      { path: '/', name: 'home', component: Blank },
      { path: '/doc/:basename(.*)', name: 'doc', component: Blank },
    ],
  })
}

describe('全局 401 处理器', () => {
  it('第一次导航还没完成：什么都不做，登录页的查询串（error、next）原样留着', async () => {
    const router = makeRouter()
    const clear = vi.fn()
    const replaced = vi.spyOn(router, 'replace')
    // 整页打开 /login?error=…：页面一加载，守卫里的请求就可能回 401——这时 currentRoute 还是起始位置。
    router.beforeEach(() => {
      handleUnauthorized(router, clear)
    })

    await router.push('/login?error=state&next=/doc/x')
    await flushPromises()

    expect(clear).toHaveBeenCalledOnce()
    expect(replaced).not.toHaveBeenCalled()
    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query).toEqual({ error: 'state', next: '/doc/x' })
  })

  it('第一次导航要去的是普通页面时同样不动（守卫自己会处理未登录）', async () => {
    const router = makeRouter()
    const replaced = vi.spyOn(router, 'replace')
    router.beforeEach(() => {
      handleUnauthorized(router, () => {})
    })

    await router.push('/doc/x')
    await flushPromises()

    expect(replaced).not.toHaveBeenCalled()
    expect(router.currentRoute.value.fullPath).toBe('/doc/x')
  })

  it('已停在文档页：踢到登录页，带上 next（老行为）', async () => {
    const router = makeRouter()
    const clear = vi.fn()
    await router.push('/doc/x')

    handleUnauthorized(router, clear)
    await flushPromises()

    expect(clear).toHaveBeenCalledOnce()
    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query).toEqual({ next: '/doc/x' })
  })

  it('next 是完整地址：查询串与锚点都带着', async () => {
    const router = makeRouter()
    await router.push('/doc/x?tab=a#p2')

    handleUnauthorized(router, () => {})
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query).toEqual({ next: '/doc/x?tab=a#p2' })
  })

  it('已停在首页：踢到登录页，不带 next', async () => {
    const router = makeRouter()
    await router.push('/')

    handleUnauthorized(router, () => {})
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('login')
    expect(router.currentRoute.value.query).toEqual({})
  })

  it('已经在登录页：不动，地址栏里的 error、next 照旧；但会话照样清', async () => {
    const router = makeRouter()
    const clear = vi.fn()
    await router.push('/login?error=state&next=/doc/x')
    const replaced = vi.spyOn(router, 'replace')

    handleUnauthorized(router, clear)
    await flushPromises()

    expect(clear).toHaveBeenCalledOnce()
    expect(replaced).not.toHaveBeenCalled()
    expect(router.currentRoute.value.query).toEqual({ error: 'state', next: '/doc/x' })
  })

  it('停在别的匿名页（meta.anon）：同样不动', async () => {
    const router = makeRouter()
    await router.push('/welcome')
    const replaced = vi.spyOn(router, 'replace')

    handleUnauthorized(router, () => {})
    await flushPromises()

    expect(replaced).not.toHaveBeenCalled()
    expect(router.currentRoute.value.name).toBe('welcome')
  })
})
