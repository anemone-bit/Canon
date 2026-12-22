import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, onMounted } from 'vue'
import { RouterView, createMemoryHistory, createRouter } from 'vue-router'

import type { ContributionItem, Proposal } from '../types'

const contributions = vi.hoisted(() => vi.fn())
const proposals = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, contributions, proposals } }
})

import MyContributionsView from './MyContributionsView.vue'

/** 右栏子页面的替身：载入就发 seen，和真的 MyContributionDetail 一样。 */
const DetailStub = defineComponent({
  props: { id: { type: Number, required: true } },
  emits: ['seen', 'changed'],
  setup(props, { emit }) {
    onMounted(() => emit('seen', `c${props.id}`))
    return () => h('div', { class: 'stub' }, `贡献详情 ${props.id}`)
  },
})
const ProposalStub = defineComponent({
  props: { id: { type: Number, required: true } },
  setup: (props) => () => h('div', { class: 'stub' }, `提案详情 ${props.id}`),
})

function item(over: Partial<ContributionItem>): ContributionItem {
  return {
    id: 57,
    type: 'error',
    status: 'pending',
    target: 'crm-Foo',
    dir: 'program/apis/crm',
    summary: '状态 3 其实是已退款',
    author: 'zhangsan',
    created_at: '2026-09-30T09:00:00',
    claimed_by: null,
    triage: { status: 'queued', route: null, confidence: null },
    author_seen: false,
    ...over,
  }
}
const MOVE = {
  id: 12,
  kind: 'delete',
  target: 'crm-Old',
  target_path: null,
  rationale: '早就没人用了',
  author: 'zhangsan',
  created_at: '2026-09-30T10:00:00',
  status: 'pending',
} as Proposal

let wrapper: VueWrapper | null = null

async function mountAt(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: '/contributions',
        name: 'contributions',
        component: MyContributionsView,
        children: [
          { path: ':id(\\d+)', name: 'contribution', component: DetailStub, props: (r) => ({ id: Number(r.params.id) }) },
          { path: 'p/:id(\\d+)', name: 'my-proposal', component: ProposalStub, props: (r) => ({ id: Number(r.params.id) }) },
        ],
      },
    ],
  })
  await router.push(path)
  await router.isReady()
  // 页面里套着 RouterView：从顶层 RouterView 挂进去，内层的才渲染子路由（Global Constraints）
  wrapper = mount(defineComponent({ render: () => h(RouterView) }), { global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  setActivePinia(createPinia())
  contributions.mockReset().mockResolvedValue({
    view: 'mine',
    items: [item({}), item({ id: 51, status: 'landed', author_seen: true, created_at: '2026-09-28T09:00:00' })],
  })
  proposals.mockReset().mockResolvedValue({ scope: 'mine', proposals: [MOVE] })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('我的贡献', () => {
  it('贡献与我发起的提案在一张列表里、新的在前；状态 chip；有更新没看的带圆点与读屏文字', async () => {
    const { wrapper } = await mountAt('/contributions')
    expect(contributions).toHaveBeenCalledWith('mine')
    expect(proposals).toHaveBeenCalledWith('mine')
    const rows = wrapper.findAll('.mdrow')
    expect(rows.map((r) => r.attributes('href'))).toEqual(['/contributions/p/12', '/contributions/57', '/contributions/51'])
    expect(rows[1].get('.badge').text()).toBe('待审核')
    expect(rows[1].find('.unread').exists()).toBe(true)
    expect(rows[1].get('.sr-only').text()).toBe('有新进展：')
    expect(rows[2].find('.unread').exists()).toBe(false)
    expect(rows[1].get('.l3').text()).toBe('贡献 #57 · 2026-09-30 09:00')
    expect(rows[0].get('.l3').text()).toBe('提案 #12 · 2026-09-30 10:00')
    // 没选中：右栏给一句提示；手机上（一栏）先给列表
    expect(wrapper.get('.mddetail').text()).toContain('选一条看进度。')
    expect(wrapper.get('.mdsplit').classes()).not.toContain('has-detail')
  })

  it('打开一条：那一行是当前项，右栏是它；子页面说看过了，圆点当场去掉', async () => {
    const { wrapper } = await mountAt('/contributions/57')
    const row = wrapper.findAll('.mdrow')[1]
    expect(row.attributes('aria-current')).toBe('page')
    expect(wrapper.get('.stub').text()).toBe('贡献详情 57')
    expect(row.find('.unread').exists()).toBe(false)
    expect(wrapper.get('.mdsplit').classes()).toContain('has-detail')
  })

  it('我发起的提案：右栏是提案详情', async () => {
    const { wrapper } = await mountAt('/contributions/p/12')
    expect(wrapper.get('.stub').text()).toBe('提案详情 12')
    expect(wrapper.findAll('.mdrow')[0].attributes('aria-current')).toBe('page')
  })

  it('一条都没有：空状态，告诉人从哪里反馈', async () => {
    contributions.mockResolvedValue({ view: 'mine', items: [] })
    proposals.mockResolvedValue({ scope: 'mine', proposals: [] })
    const { wrapper } = await mountAt('/contributions')
    expect(wrapper.get('.emptystate .title').text()).toBe('还没有反馈。')
  })
})
