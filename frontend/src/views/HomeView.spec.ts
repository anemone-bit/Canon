import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { HomePayload } from '../types'

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRouter: () => ({ push: vi.fn() }),
}))

const home = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, home } }
})

import BoardSearch from '../components/dashboard/BoardSearch.vue'
import TopServices from '../components/dashboard/TopServices.vue'
import ZoneGrid from '../components/dashboard/ZoneGrid.vue'
import HomeView from './HomeView.vue'

function payload(): HomePayload {
  return {
    total: 8,
    zones: [{ zone: 'llm', count: 8 }],
    broken_count: 0,
    frontmatter_count: 0,
    orphan_count: 9,
    stale_count: 0,
    stale_days: 90,
    recent: [],
    index: { commit_sha: 'a5e6f9b0c9', indexed_at: '2026-09-05T08:00:00', age_minutes: 27360, behind: false },
    today: '2026-09-24',
    overview: { docs: 821, services: 75, routes: 1739, tables: 668, links: 3922, tags: 148 },
    terms: [],
    tag_dist: { zones: [{ name: 'llm', count: 8 }], tags: [] },
    entities: { service: [], route: [], table: [] },
    timeline: [],
    graph: { elements: { nodes: [], edges: [] }, counts: { nodes: 80, edges: 212 }, truncated: true },
  }
}

async function mountHome() {
  const wrapper = mount(HomeView, { global: { stubs: { RouterLink: RouterLinkStub } } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  home.mockReset()
  home.mockResolvedValue(payload())
})

describe('首页', () => {
  it('一个请求拿完，分给各块：分区、需要处理、服务', async () => {
    const p = payload()
    p.entities.service = [{ name: 'crm', count: 5 }]
    home.mockResolvedValue(p)
    const wrapper = await mountHome()
    expect(home).toHaveBeenCalledOnce()
    expect(wrapper.findComponent(ZoneGrid).props('zones')).toEqual([{ zone: 'llm', count: 8 }])
    expect(wrapper.findComponent(TopServices).props('services')).toEqual([{ name: 'crm', count: 5 }])
    expect(wrapper.get('.alert').text()).toBe('孤立页面9')
    expect(wrapper.get('.line').text()).toContain('821 篇文档、75 个服务')
  })

  it('常用标签取标签分布的前几名，「其他」那一桶不算', async () => {
    const p = payload()
    p.tag_dist.tags = [
      { name: 'acme/crm', count: 5 },
      { name: '其他', count: 3 },
    ]
    home.mockResolvedValue(p)
    const wrapper = await mountHome()
    expect(wrapper.findComponent(BoardSearch).props('tags')).toEqual(['acme/crm'])
  })
})
