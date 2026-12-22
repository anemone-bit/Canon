import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const adminUsage = vi.hoisted(() => vi.fn())
const adminAudit = vi.hoisted(() => vi.fn())
const adminAuditFacets = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, adminUsage, adminAudit, adminAuditFacets } }
})

import type { UsageBoard } from '../types'
import AdminActivityView from './AdminActivityView.vue'

function board(): UsageBoard {
  return {
    days: 30,
    since: '2026-10-14',
    until: '2026-11-12',
    tracking_since: '2026-11-01',
    totals: { active_users: 1, calls: 10, refused: 0, failed: 0, unauthenticated: 0, asks: 2 },
    channels: ['网页'],
    daily: [{ day: '2026-11-12', by_channel: { 网页: 10 } }],
    users: [
      { username: 'zhangsan', display_name: '张三', roles: ['dev'], status: 'active', last_active: '2026-11-12', calls: 10, by_channel: { 网页: 10 }, tokens: 0 },
    ],
    tools: [],
    docs: [],
  }
}

const Blank = defineComponent({ render: () => h('div') })
let wrapper: VueWrapper | null = null

async function mountAt(path = '/admin/activity') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/activity', name: 'activity', component: Blank },
      { path: '/search', name: 'search', component: Blank },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(AdminActivityView, { attachTo: document.body, global: { plugins: [router] } })
  await flushPromises()
  return { w: wrapper, router }
}

// 只认页签条（.utabs）：使用概况里还有一个区间切换（Segmented），它的按钮也是 role=tab。
const tab = (w: VueWrapper, label: string) => w.findAll('.utabs [role="tab"]').find((t) => t.text() === label)!
const shown = (w: VueWrapper, sel: string) => (w.get(sel).element as HTMLElement).style.display !== 'none'
const lastAuditParams = () => adminAudit.mock.calls[adminAudit.mock.calls.length - 1][0] as URLSearchParams

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [adminUsage, adminAudit, adminAuditFacets]) fn.mockReset()
  adminUsage.mockResolvedValue(board())
  adminAudit.mockResolvedValue({ rows: [], next_before: null, defaulted_since: null })
  adminAuditFacets.mockResolvedValue({ groups: [], actors: ['zhangsan'], total: 0, earliest: null })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('使用与审计：页签', () => {
  it('标题「使用与审计」；两个下划线页签：使用概况、审计流水；默认前者', async () => {
    const { w } = await mountAt()
    expect(w.get('h1').text()).toBe('使用与审计')
    expect(w.findAll('.utabs [role="tab"]').map((t) => t.text())).toEqual(['使用概况', '审计流水'])
    expect(tab(w, '使用概况').attributes('aria-selected')).toBe('true')
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('false')
  })

  it('页签与面板配对：#activity-panel 是 tabpanel，被当前页签标注', async () => {
    const { w } = await mountAt()
    const panel = w.get('#activity-panel')
    expect(panel.attributes('role')).toBe('tabpanel')
    expect(panel.attributes('aria-labelledby')).toBe(tab(w, '使用概况').attributes('id'))
    await tab(w, '审计流水').trigger('click')
    await flushPromises()
    expect(panel.attributes('aria-labelledby')).toBe(tab(w, '审计流水').attributes('id'))
  })

  it('默认页签只拉使用看板；审计的两条请求等第一次切过去才发', async () => {
    const { w } = await mountAt()
    expect(adminUsage).toHaveBeenCalledTimes(1)
    expect(adminAudit).not.toHaveBeenCalled()
    expect(adminAuditFacets).not.toHaveBeenCalled()
    await tab(w, '审计流水').trigger('click')
    await flushPromises()
    expect(adminAudit).toHaveBeenCalledTimes(1)
    expect(adminAuditFacets).toHaveBeenCalledTimes(1)
  })

  it('?tab=audit 直接进审计流水页签；看板那一边同样等切过去才拉', async () => {
    const { w } = await mountAt('/admin/activity?tab=audit')
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('true')
    expect(adminAudit).toHaveBeenCalledTimes(1)
    expect(adminUsage).not.toHaveBeenCalled()
    await tab(w, '使用概况').trigger('click')
    await flushPromises()
    expect(adminUsage).toHaveBeenCalledTimes(1)
  })

  it('认不出的 tab 值落回使用概况', async () => {
    const { w } = await mountAt('/admin/activity?tab=nope')
    expect(tab(w, '使用概况').attributes('aria-selected')).toBe('true')
  })

  it('两页都 v-show 常驻：切走再切回来不重拉、状态不丢', async () => {
    const { w } = await mountAt()
    await tab(w, '审计流水').trigger('click')
    await flushPromises()
    expect(shown(w, '.usagepane')).toBe(false)
    expect(shown(w, '.auditpane')).toBe(true)
    await tab(w, '使用概况').trigger('click')
    await flushPromises()
    expect(shown(w, '.usagepane')).toBe(true)
    expect(shown(w, '.auditpane')).toBe(false)
    expect(adminUsage).toHaveBeenCalledTimes(1)
    expect(adminAudit).toHaveBeenCalledTimes(1)
  })

  it('方向键在两个页签之间走（沿用 UnderlineTabs）', async () => {
    const { w, router } = await mountAt()
    await tab(w, '使用概况').trigger('keydown', { key: 'ArrowRight' })
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('audit')
  })
})

describe('使用与审计：页签写进地址栏（?tab=）', () => {
  it('切到审计流水写 tab=audit；切回使用概况去掉 tab（默认值不写）', async () => {
    const { w, router } = await mountAt()
    await tab(w, '审计流水').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit' })
    await tab(w, '使用概况').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({})
  })

  it('筛选条件留在地址栏里：切页签不丢 actor 等其它键，切回来审计页还是那个筛选', async () => {
    const { w, router } = await mountAt('/admin/activity?tab=audit&actor=zhangsan')
    await tab(w, '使用概况').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ actor: 'zhangsan' })
    await tab(w, '审计流水').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit', actor: 'zhangsan' })
    expect(adminAudit).toHaveBeenCalledTimes(1)
  })

  it('页签用的是 router.replace，不往历史里堆条目：后退直接离开本页', async () => {
    const { w, router } = await mountAt()
    const push = vi.spyOn(router, 'push')
    const replace = vi.spyOn(router, 'replace')
    await tab(w, '审计流水').trigger('click')
    await tab(w, '使用概况').trigger('click')
    await flushPromises()
    expect(push).not.toHaveBeenCalled()
    expect(replace).toHaveBeenCalledTimes(2)
    expect(router.currentRoute.value.fullPath).toBe('/admin/activity')
  })

  it('真的发生了导航（深链打开后又点侧栏、或有人点了人名链接）：页签跟着新的 query 走', async () => {
    const { w, router } = await mountAt('/admin/activity?tab=audit')
    await router.push('/admin/activity')
    await flushPromises()
    expect(tab(w, '使用概况').attributes('aria-selected')).toBe('true')
    await router.push('/admin/activity?tab=audit&actor=zhangsan')
    await flushPromises()
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('true')
    expect(lastAuditParams().get('actor')).toBe('zhangsan')
  })
})

describe('使用概况 → 审计流水：点人名', () => {
  it('点人员表里的用户名：切到审计流水并带上 actor 筛选，审计查询带 actor', async () => {
    const { w, router } = await mountAt()
    await w.get('table.users a.uname').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.fullPath).toBe('/admin/activity?tab=audit&actor=zhangsan')
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('true')
    expect(lastAuditParams().get('actor')).toBe('zhangsan')
  })

  it('再切回使用概况、再点同一个人名：照样回到审计流水（地址栏与页签状态不能各说各话）', async () => {
    const { w } = await mountAt()
    await w.get('table.users a.uname').trigger('click')
    await flushPromises()
    await tab(w, '使用概况').trigger('click')
    await flushPromises()
    expect(tab(w, '使用概况').attributes('aria-selected')).toBe('true')
    await w.get('table.users a.uname').trigger('click')
    await flushPromises()
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('true')
    expect(lastAuditParams().get('actor')).toBe('zhangsan')
  })
})

describe('使用与审计：藏起来的审计面板不抢地址栏', () => {
  it('从人名下钻到审计流水后按「后退」：回到使用概况，地址栏保持后退后的样子，不被改写成 tab=audit', async () => {
    const { w, router } = await mountAt()
    await w.get('table.users a.uname').trigger('click')
    await flushPromises()
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('true')
    const replace = vi.spyOn(router, 'replace')
    const calls = adminAudit.mock.calls.length

    router.back()
    await flushPromises()
    expect(tab(w, '使用概况').attributes('aria-selected')).toBe('true')
    expect(router.currentRoute.value.query).toEqual({})
    // 审计面板还在（v-show），但它不能因为地址栏变了就自己重查、或把地址栏写回 tab=audit
    expect(replace).not.toHaveBeenCalled()
    expect(adminAudit.mock.calls.length).toBe(calls)
    expect(shown(w, '.usagepane')).toBe(true)
  })

  it('后退之后再回到审计流水页签（?tab=audit&actor=另一个人）：筛选照样同步、重查一次', async () => {
    const { w, router } = await mountAt()
    await w.get('table.users a.uname').trigger('click')
    await flushPromises()
    router.back()
    await flushPromises()
    const calls = adminAudit.mock.calls.length

    await router.push('/admin/activity?tab=audit&actor=lisi')
    await flushPromises()
    expect(tab(w, '审计流水').attributes('aria-selected')).toBe('true')
    expect(adminAudit.mock.calls.length).toBe(calls + 1)
    expect(lastAuditParams().get('actor')).toBe('lisi')
    expect((w.get('select[aria-label="人"]').element as HTMLSelectElement).value).toBe('lisi')
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit', actor: 'lisi' })
  })

  it('审计面板里带着筛选时点侧栏的「使用与审计」（push /admin/activity）：留在使用概况，地址栏是 {}，不改写', async () => {
    const { w, router } = await mountAt('/admin/activity?tab=audit&actor=zhangsan')
    const replace = vi.spyOn(router, 'replace')
    const calls = adminAudit.mock.calls.length

    await router.push('/admin/activity')
    await flushPromises()
    expect(tab(w, '使用概况').attributes('aria-selected')).toBe('true')
    expect(router.currentRoute.value.query).toEqual({})
    expect(replace).not.toHaveBeenCalled()
    expect(adminAudit.mock.calls.length).toBe(calls)
  })

  it('侧栏跳回来之后再点审计流水页签：地址栏里没有筛选，审计面板就跟着回到无筛选', async () => {
    const { w, router } = await mountAt('/admin/activity?tab=audit&actor=zhangsan')
    await router.push('/admin/activity')
    await flushPromises()
    await tab(w, '审计流水').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit' })
    expect(lastAuditParams().has('actor')).toBe(false)
    expect((w.get('select[aria-label="人"]').element as HTMLSelectElement).value).toBe('')
  })
})
