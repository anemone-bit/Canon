import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'

/**
 * 用真路由走一遍：页面里的链接（换同义词、只搜原词、恢复同义词扩展）改了地址，就得按新地址搜。
 * SearchView.spec.ts 把 vue-router 整个打了桩，看不到「地址变了 → 重新取结果」这一步，所以单开一份。
 */

const search = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: { ...actual.api, search, facets: vi.fn().mockResolvedValue({ zones: [], services: [], evidence: [] }) },
  }
})

import SearchView from './SearchView.vue'

let router: Router
let wrapper: VueWrapper | null = null

async function open(query: Record<string, string>) {
  router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/search', name: 'search', component: SearchView }],
  })
  await router.push({ name: 'search', query })
  await router.isReady()
  wrapper = mount(SearchView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

async function clickLink(w: VueWrapper, text: string) {
  const a = w.findAll('a').find((l) => l.text() === text)
  expect(a, `应有「${text}」链接`).toBeTruthy()
  await a!.trigger('click')
  await flushPromises()
}

const lastParams = () => search.mock.calls.at(-1)![0]

beforeEach(() => {
  search.mockReset()
  search.mockResolvedValue({
    query: '',
    count: 1,
    match: 'all',
    dropped: [],
    expanded: [{ term: '提现', synonyms: ['退款'] }],
    synonym_count: 4,
    results: [],
  })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('页面里的链接改了地址：按新地址重搜', () => {
  it('点同义词：换词后的查询发给接口，其余筛选照旧', async () => {
    const w = await open({ q: '提现 审核', service: 'finance' })
    expect(lastParams()).toMatchObject({ q: '提现 审核', service: 'finance' })
    await clickLink(w, '退款')
    expect(router.currentRoute.value.query).toEqual({ q: '退款 审核', service: 'finance' })
    expect(lastParams()).toMatchObject({ q: '退款 审核', service: 'finance' })
  })

  it('点「只搜原词」：接口收到 exact；点「恢复同义词扩展」：不再带', async () => {
    const w = await open({ q: '提现 审核' })
    await clickLink(w, '只搜原词')
    expect(lastParams()).toMatchObject({ q: '提现 审核', exact: 1 })
    expect(w.text()).toContain('正在只搜原词')
    await clickLink(w, '恢复同义词扩展')
    expect(lastParams()).not.toHaveProperty('exact')
    expect(w.text()).toContain('已按同义词扩展：')
  })
})

describe('续页', () => {
  const page = (prefix: string, from: number, to: number, total: number) => ({
    query: '',
    count: to - from + 1,
    total,
    match: 'all',
    dropped: [],
    results: Array.from({ length: to - from + 1 }, (_, i) => ({
      basename: `${prefix}${from + i}`,
      title: `${prefix}${from + i}`,
      zone: 'z',
      provenance: { path: 'a.md', stale: false },
      snippet: '',
    })),
  })
  const names = (w: VueWrapper) => w.findAll('.hit-title').map((t) => t.text())

  it('加完之后焦点落在新加的第一条上，键盘接着往下走；人已经去搜索框打字了就不抢', async () => {
    search.mockResolvedValueOnce(page('甲', 1, 50, 150))
    const w = await open({ q: '甲' })
    const button = w.get<HTMLButtonElement>('.morerow button')
    button.element.focus()
    search.mockResolvedValueOnce(page('甲', 51, 100, 150))
    await button.trigger('click')
    await flushPromises()
    expect(document.activeElement?.textContent).toBe('甲51')

    const box = w.get<HTMLInputElement>('input[type="search"]').element
    search.mockResolvedValueOnce(page('甲', 101, 150, 150))
    await button.trigger('click')
    box.focus()
    await flushPromises()
    expect(names(w)).toHaveLength(150)
    expect(document.activeElement).toBe(box)
  })

  it('换了检索，上一次的续页晚到：不掺进新结果，新结果自己的续页从头数', async () => {
    let late!: (value: unknown) => void
    search.mockResolvedValueOnce(page('旧', 1, 50, 90))
    const w = await open({ q: '旧词' })
    search.mockReturnValueOnce(new Promise((resolve) => (late = resolve)))
    await w.get('.morerow button').trigger('click')

    search.mockResolvedValueOnce(page('新', 1, 50, 70))
    await router.push({ name: 'search', query: { q: '新词' } })
    await flushPromises()
    late(page('旧', 51, 90, 90))
    await flushPromises()
    expect(names(w)).toHaveLength(50)
    expect(names(w).every((n) => n.startsWith('新'))).toBe(true)
    expect(w.get('.resultcount').text()).toBe('70 条结果')

    search.mockResolvedValueOnce(page('新', 51, 70, 70))
    await w.get('.morerow button').trigger('click')
    await flushPromises()
    expect(lastParams()).toMatchObject({ q: '新词', offset: 50 })
    expect(names(w)).toHaveLength(70)
  })
})
