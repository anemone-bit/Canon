import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { useSession } from '../stores/session'
import type { Session } from '../types'
import SideNav from './SideNav.vue'

const Blank = defineComponent({ render: () => h('div') })

function signIn(over: Partial<Session> = {}) {
  useSession().session = {
    user_id: 'lisi',
    roles: ['dev'],
    scopes: [],
    is_admin: false,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
    writeback: { enabled: true, ready: true, reason: null },
    can_write_any: true,
    counts: { review: 3, todo: 5, todo_claimed_by_me: 0, mine_unseen: 0 },
    ...over,
  }
}

let wrapper: VueWrapper | null = null

async function mountAt(path: string, props: { rail?: boolean; part?: 'main' | 'more' | 'all' } = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      ...['home:/', 'search:/search', 'ask:/ask', 'graph:/graph', 'health:/health', 'tokens:/tokens', 'contributions:/contributions', 'users:/admin/users'].map(
        (s) => {
          const [name, p] = s.split(':')
          return { path: p, name, component: Blank }
        },
      ),
      { path: '/review', name: 'review', component: Blank, children: [{ path: 'c/:id', name: 'review-contribution', component: Blank }] },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(SideNav, { props, global: { plugins: [router] } })
  await flushPromises()
  return wrapper
}

const link = (w: VueWrapper, href: string) => w.get(`a[href="${href}"]`)

beforeEach(() => {
  setActivePinia(createPinia())
  signIn()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('导航的角标', () => {
  it('审核台带数，读屏名字把数说出来；计数为 0 的我的贡献不带', async () => {
    const w = await mountAt('/')
    const review = link(w, '/review')
    expect(review.get('.nbadge').text()).toBe('3')
    expect(review.get('.nbadge').attributes('aria-hidden')).toBe('true')
    expect(review.attributes('aria-label')).toBe('审核台，3 条待审')
    const mine = link(w, '/contributions')
    expect(mine.find('.nbadge').exists()).toBe(false)
    expect(mine.attributes('aria-label')).toBeUndefined()
  })

  it('打开审核台里的一条（嵌套路由）：父入口照样是当前项', async () => {
    const w = await mountAt('/review/c/57')
    expect(link(w, '/review').classes()).toContain('on')
    expect(link(w, '/review').attributes('aria-current')).toBe('page')
  })

  it('图标栏：数字换成一个点，名字与 title 都带计数', async () => {
    const review = link(await mountAt('/', { rail: true }), '/review')
    expect(review.find('.nbadge').exists()).toBe(false)
    expect(review.find('.ndot').exists()).toBe(true)
    expect(review.attributes('title')).toBe('审核台，3 条待审')
  })

  it('列表里超过 99 写 99+', async () => {
    signIn({ counts: { review: 120, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 } })
    expect(link(await mountAt('/'), '/review').get('.nbadge').text()).toBe('99+')
  })
})

describe('导航分两处画', () => {
  const hrefs = (w: VueWrapper) => w.findAll('a').map((a) => a.attributes('href'))

  it('图标栏只画常用的一组，其余的进「我的」，两处合起来就是全部', async () => {
    const all = hrefs(await mountAt('/'))
    wrapper?.unmount()
    const main = hrefs(await mountAt('/', { part: 'main', rail: true }))
    wrapper?.unmount()
    const more = hrefs(await mountAt('/', { part: 'more' }))
    expect(main).toEqual(['/', '/search', '/ask', '/graph', '/health'])
    expect(more).toEqual(['/tokens', '/contributions', '/review'])
    expect([...main, ...more]).toEqual(all)
  })
})
