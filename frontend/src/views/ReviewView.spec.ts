import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, inject } from 'vue'
import type { Component } from 'vue'
import { RouterView, createMemoryHistory, createRouter } from 'vue-router'

import type { ContributionItem, NotifyStatus, Proposal, Session } from '../types'

const contributions = vi.hoisted(() => vi.fn())
const proposals = vi.hoisted(() => vi.fn())
const adminWriteback = vi.hoisted(() => vi.fn())
const testNotify = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, contributions, proposals, adminWriteback, testNotify } }
})

import { ApiError } from '../api'
import { LIST_CHANGED } from '../components/contrib/listChanged'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import ReviewView from './ReviewView.vue'

const Stub = defineComponent({
  props: { id: { type: Number, required: true } },
  emits: ['changed'],
  setup: (props) => () => h('div', { class: 'stub' }, `详情 ${props.id}`),
})

function item(over: Partial<ContributionItem> = {}): ContributionItem {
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
    triage: { status: 'done', route: 'text', confidence: 'high' },
    ...over,
  }
}
const DELETE = {
  id: 12,
  kind: 'delete',
  target: 'crm-Old',
  target_path: null,
  rationale: '早就没人用了',
  author: 'wangwu',
  created_at: '2026-09-30T10:00:00',
  status: 'pending',
} as Proposal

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
    counts: { review: 2, todo: 5, todo_claimed_by_me: 0, mine_unseen: 0 },
    ...over,
  }
}

let wrapper: VueWrapper | null = null

async function mountAt(path: string, Contribution: Component = Stub) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: '/review',
        name: 'review',
        component: ReviewView,
        children: [
          { path: 'c/:id(\\d+)', name: 'review-contribution', component: Contribution, props: (r) => ({ id: Number(r.params.id) }) },
          { path: 'p/:id(\\d+)', name: 'review-proposal', component: Stub, props: (r) => ({ id: Number(r.params.id) }) },
        ],
      },
      // 通知状态条末尾「设置」链接的去处
      { path: '/admin/settings', component: defineComponent({ render: () => null }) },
    ],
  })
  await router.push(path)
  await router.isReady()
  // 页面里套着 RouterView：从顶层 RouterView 挂进去（Global Constraints）
  wrapper = mount(defineComponent({ render: () => h(RouterView) }), { global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  setActivePinia(createPinia())
  signIn()
  contributions.mockReset().mockImplementation(async (view: string) => ({
    view,
    items: view === 'todo' ? [item({ id: 60, status: 'todo', claimed_by: 'lisi', triage: { status: 'done', route: 'verify', confidence: 'medium' } })] : [item()],
  }))
  proposals.mockReset().mockResolvedValue({ scope: 'review', proposals: [DELETE] })
  adminWriteback.mockReset().mockResolvedValue({
    enabled: true,
    ready: true,
    reason: null,
    unpushed: 2,
    last_sync_at: '2026-10-01T08:00:00',
    last_sync_error: null,
    triage: { queued: 1, failed: 0 },
  })
  testNotify.mockReset().mockResolvedValue({ ok: true })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('审核台 · 列表里机器人代提的贡献', () => {
  it('作者写「机器人 · 名称」，不露 bot:；普通贡献与提案的作者原样', async () => {
    contributions.mockResolvedValue({
      view: 'review',
      items: [item({ id: 58, author: 'bot:客服助手', bot_id: 3, reporter_id: 'ou_abcdef3f9a', reporter_name: '张三' })],
    })
    const { wrapper } = await mountAt('/review')
    const l3 = wrapper.findAll('.mdrow .l3').map((l) => l.text())
    expect(l3).toEqual([expect.stringContaining('提案 #12 · wangwu'), expect.stringContaining('贡献 #58 · 机器人 · 客服助手')])
    expect(wrapper.find('.mdlist').text()).not.toContain('bot:')
  })
})

describe('审核台', () => {
  it('待审核：贡献与提案在同一列表、新的在前；类型 / 动作 chip、分诊徽章；页签计数取会话', async () => {
    const { wrapper } = await mountAt('/review')
    expect(contributions).toHaveBeenCalledWith('review')
    expect(proposals).toHaveBeenCalledWith('review')
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs.map((t) => t.text())).toEqual(['待审核2', '待修复5', '已处理'])
    expect(tabs[0].attributes('aria-selected')).toBe('true')
    const rows = wrapper.findAll('.mdrow')
    expect(rows.map((r) => r.attributes('href'))).toEqual(['/review/p/12', '/review/c/57'])
    expect(rows[0].text()).toContain('删除')
    expect(rows[1].text()).toContain('纯文字')
    expect(rows[1].text()).toContain('内容有误')
    expect(wrapper.get('.mddetail').text()).toContain('选一条开始审核。')
  })

  it('换到「待修复」：地址栏记下页签、只列贡献；行里写着认领人；链接带着页签', async () => {
    const { wrapper, router } = await mountAt('/review')
    await wrapper.findAll('[role="tab"]')[1].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('todo')
    expect(contributions).toHaveBeenLastCalledWith('todo')
    const rows = wrapper.findAll('.mdrow')
    expect(rows.map((r) => r.attributes('href'))).toEqual(['/review/c/60?tab=todo'])
    expect(rows[0].text()).toContain('已认领：lisi')
    expect(rows[0].text()).toContain('需核实')
  })

  it('待审核里有人正在采纳（落库占位：claimed_by 短暂是那位审核人）：行上写「正在采纳」，不写「已认领」', async () => {
    contributions.mockResolvedValue({ view: 'review', items: [item({ claimed_by: 'wangwu' })] })
    const { wrapper } = await mountAt('/review')
    const row = wrapper.findAll('.mdrow').find((r) => r.attributes('href') === '/review/c/57')!
    expect(row.text()).toContain('正在采纳：wangwu')
    expect(row.text()).not.toContain('已认领')
  })

  it('打开一条：那一行是当前项，右栏是它；手机上（一栏）只显示详情', async () => {
    const { wrapper } = await mountAt('/review/c/57')
    expect(wrapper.findAll('.mdrow')[1].attributes('aria-current')).toBe('page')
    expect(wrapper.get('.stub').text()).toBe('详情 57')
    expect(wrapper.get('.mdsplit').classes()).toContain('has-detail')
  })

  it('admin：页头一条写回状态（就绪、未推送、预处理排队含进行中 / 失败、上次同步）与「＋ 新建文档」；不是 admin 都没有', async () => {
    const plain = await mountAt('/review')
    expect(adminWriteback).not.toHaveBeenCalled()
    expect(plain.wrapper.find('.wbstrip').exists()).toBe(false)
    plain.wrapper.unmount()
    signIn({ user_id: 'henry', is_admin: true })
    const { wrapper } = await mountAt('/review')
    const strip = wrapper.get('.wbstrip')
    expect(strip.text()).toContain('写回就绪')
    expect(strip.text()).toContain('未推送 2')
    expect(strip.text()).toContain('预处理排队（含进行中）1 · 失败 0')
    expect(strip.text()).toContain('上次同步 2026-10-01 08:00')
  })

  it('右栏动作成功后（changed）：列表重拉；admin 的写回状态条也重取（未推送数会变）', async () => {
    signIn({ user_id: 'henry', is_admin: true })
    const { wrapper } = await mountAt('/review/c/57')
    expect(contributions).toHaveBeenCalledTimes(1)
    expect(adminWriteback).toHaveBeenCalledTimes(1)
    adminWriteback.mockResolvedValue({
      enabled: true,
      ready: true,
      reason: null,
      unpushed: 3,
      last_sync_at: '2026-10-01T08:00:00',
      last_sync_error: null,
      triage: { queued: 0, failed: 0 },
    })
    wrapper.findComponent(Stub).vm.$emit('changed')
    await flushPromises()
    expect(contributions).toHaveBeenCalledTimes(2)
    expect(adminWriteback).toHaveBeenCalledTimes(2)
    expect(wrapper.get('.wbstrip').text()).toContain('未推送 3')
  })

  it('动作还在路上就从一条贡献切到一份提案：右栏换了组件，返回时列表照样重拉', async () => {
    let done!: () => void
    const Slow = defineComponent({
      props: { id: { type: Number, required: true } },
      setup() {
        done = inject(LIST_CHANGED)!
        return () => h('div', '贡献')
      },
    })
    const { router } = await mountAt('/review/c/57', Slow)
    const finish = done
    await router.push('/review/p/12')
    await flushPromises()
    const before = contributions.mock.calls.length
    finish()
    await flushPromises()
    expect(contributions).toHaveBeenCalledTimes(before + 1)
  })

  it('admin：通过了但没推上去的提案也在待审核里、行上标着「已通过·待推送」（只有 admin 能重推）；不是 admin 不去取', async () => {
    const plain = await mountAt('/review')
    expect(proposals).not.toHaveBeenCalledWith('all', 'approved_pending_push')
    plain.wrapper.unmount()
    signIn({ user_id: 'henry', is_admin: true })
    proposals.mockImplementation(async (scope: string, status?: string) =>
      scope === 'all' && status === 'approved_pending_push'
        ? { scope: 'all', proposals: [DELETE, { ...DELETE, id: 13, status: 'approved_pending_push' }] }
        : { scope: 'review', proposals: [DELETE] },
    )
    const { wrapper } = await mountAt('/review')
    expect(proposals).toHaveBeenCalledWith('all', 'approved_pending_push')
    const rows = wrapper.findAll('.mdrow')
    expect(rows.map((r) => r.attributes('href'))).toEqual(['/review/p/12', '/review/p/13', '/review/c/57'])
    // 它等的是重推、不是审核：行上标出状态；待审的那份不标
    expect(rows[1].text()).toContain('已通过·待推送')
    expect(rows[0].text()).not.toContain('待审核')
  })

  it('admin 的「已处理」：贡献之外另列处理过的提案，待审与待推送的不重复；不是 admin 不去取提案', async () => {
    const plain = await mountAt('/review?tab=done')
    expect(contributions).toHaveBeenCalledWith('done')
    expect(proposals).not.toHaveBeenCalled()
    plain.wrapper.unmount()
    signIn({ user_id: 'henry', is_admin: true })
    proposals.mockResolvedValue({
      scope: 'all',
      proposals: [DELETE, { ...DELETE, id: 13, status: 'approved_pending_push' }, { ...DELETE, id: 14, status: 'rejected' }],
    })
    const { wrapper } = await mountAt('/review?tab=done')
    expect(proposals).toHaveBeenCalledWith('all')
    const rows = wrapper.findAll('.mdrow')
    expect(rows.map((r) => r.attributes('href'))).toEqual(['/review/p/14?tab=done', '/review/c/57?tab=done'])
    expect(rows[0].text()).toContain('已拒绝')
  })

  it('写回开着但没就绪：页头说出原因（Review Focus）', async () => {
    signIn({ writeback: { enabled: true, ready: false, reason: '工作树不干净，维护请改 /srv/canon-edit' } })
    const { wrapper } = await mountAt('/review')
    expect(wrapper.get('.blocked').text()).toBe('写回暂停：工作树不干净，维护请改 /srv/canon-edit。采纳、修复、通过要等它恢复。')
  })

  it('没有待审的：空状态', async () => {
    contributions.mockResolvedValue({ view: 'review', items: [] })
    proposals.mockResolvedValue({ scope: 'review', proposals: [] })
    const { wrapper } = await mountAt('/review')
    expect(wrapper.get('.emptystate .title').text()).toBe('没有待审的。')
  })
})

describe('审核台里的 Lark 通知状态行', () => {
  const NOTIFY: NotifyStatus = {
    enabled: true,
    missing: [],
    channels: { group: true },
    digest_at: '09:30',
    pending: 3,
    failed: 0,
    last_sent_at: '2026-11-12T09:31:07+08:00',
    last_error: null,
  }
  const withNotify = (over: Partial<NotifyStatus> = {}) =>
    adminWriteback.mockResolvedValue({
      enabled: true,
      ready: true,
      reason: null,
      unpushed: 0,
      last_sync_at: null,
      last_sync_error: null,
      triage: { queued: 0, failed: 0 },
      notify: { ...NOTIFY, ...over },
    })
  const asAdmin = () => signIn({ user_id: 'henry', is_admin: true })
  const testBtn = (w: VueWrapper, text = '发测试消息') => w.findAll('.notifyline button').find((b) => b.text() === text)!

  it('启用：只显示通知机器人 ✓、待发 N、失败 N、最近一次成功时间；失败为 0 时没有告警色', async () => {
    withNotify()
    asAdmin()
    const { wrapper } = await mountAt('/review')
    const line = wrapper.get('.notifyline')
    expect(line.text()).toContain('Lark 通知')
    expect(line.text()).toContain('通知机器人 ✓')
    expect(line.findAll('.chan').length).toBe(1)
    expect(line.text()).not.toContain('审核群')
    expect(line.text()).toContain('待发 3')
    expect(line.text()).toContain('失败 0')
    expect(line.text()).toContain('最近成功 2026-11-12 09:31')
    expect(line.find('.badge-bad').exists()).toBe(false)
    expect(line.text()).not.toContain('未启用')
    // 与写回状态在同一块里、各占一行
    expect(wrapper.get('.wbstrip').find('.notifyline').exists()).toBe(true)
  })

  it('通知机器人没配：显示 ✗（灰）', async () => {
    withNotify({ channels: { group: false } })
    asAdmin()
    const { wrapper } = await mountAt('/review')
    const chan = wrapper.get('.notifyline .chan')
    expect(chan.text()).toBe('通知机器人 ✗')
    expect(chan.classes()).toContain('off')
  })

  it('failed > 0：失败数用告警色，并显示最近一条失败原因', async () => {
    withNotify({ failed: 2, last_error: 'Lark 返回 19021：sign match fail' })
    asAdmin()
    const { wrapper } = await mountAt('/review')
    const line = wrapper.get('.notifyline')
    expect(line.get('.badge-bad').text()).toBe('失败 2')
    expect(line.text()).toContain('Lark 返回 19021：sign match fail')
  })

  it('还没发成功过：最近成功写「还没有」', async () => {
    withNotify({ last_sent_at: null })
    asAdmin()
    const { wrapper } = await mountAt('/review')
    expect(wrapper.get('.notifyline').text()).toContain('最近成功 还没有')
  })

  it('未启用：写「未启用（缺 …）」，不画通道与数字', async () => {
    withNotify({ enabled: false, missing: ['CANON_PUBLIC_URL', 'Lark 通道'], channels: { group: false } })
    asAdmin()
    const { wrapper } = await mountAt('/review')
    const line = wrapper.get('.notifyline')
    expect(line.text()).toContain('未启用（缺 CANON_PUBLIC_URL、Lark 通道）')
    expect(line.text()).not.toContain('待发')
    expect(line.text()).not.toContain('通知机器人 ')
  })

  it('admin 的通知状态条里有一个指向 /admin/settings 的「设置」链接，排在「发测试消息」之后；未启用时也在', async () => {
    withNotify()
    asAdmin()
    const { wrapper } = await mountAt('/review')
    const link = wrapper.get('.notifyline a[href="/admin/settings"]')
    expect(link.text()).toBe('设置')
    const children = [...wrapper.get('.notifyline').element.children]
    expect(children.indexOf(link.element)).toBeGreaterThan(children.indexOf(testBtn(wrapper).element))
    wrapper.unmount()

    withNotify({ enabled: false, missing: ['Lark 通道'], channels: { group: false } })
    const off = await mountAt('/review')
    expect(off.wrapper.get('.notifyline a[href="/admin/settings"]').text()).toBe('设置')
  })

  it('老后端没有 notify 块：整行不渲染，写回状态条照旧', async () => {
    asAdmin()
    const { wrapper } = await mountAt('/review') // beforeEach 的写回状态里没有 notify
    expect(wrapper.find('.wbstrip').exists()).toBe(true)
    expect(wrapper.find('.notifyline').exists()).toBe(false)
  })

  it('不是 admin：不取写回状态，也没有这一行', async () => {
    withNotify()
    const { wrapper } = await mountAt('/review')
    expect(adminWriteback).not.toHaveBeenCalled()
    expect(wrapper.find('.notifyline').exists()).toBe(false)
  })

  it('「发测试消息」：调 testNotify()，成功走 toast', async () => {
    withNotify()
    asAdmin()
    const { wrapper } = await mountAt('/review')
    await testBtn(wrapper).trigger('click')
    await flushPromises()
    expect(testNotify).toHaveBeenCalledTimes(1)
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['测试消息已发到通知机器人的群', 'ok']])
  })

  it('测试消息失败：后端原话进 bad toast；发送中禁用按钮防连点', async () => {
    withNotify()
    asAdmin()
    let reject!: (e: unknown) => void
    testNotify.mockReturnValue(new Promise((_, r) => (reject = r)))
    const { wrapper } = await mountAt('/review')
    await testBtn(wrapper).trigger('click')
    expect(testBtn(wrapper, '发送中…').attributes('disabled')).toBeDefined()
    await testBtn(wrapper, '发送中…').trigger('click')
    expect(testNotify).toHaveBeenCalledTimes(1)
    reject(new ApiError(502, 'Lark 返回 19021：sign match fail', { reason: 'Lark 返回 19021：sign match fail' }))
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['Lark 返回 19021：sign match fail', 'bad']])
    expect(testBtn(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('通知机器人没配：测试键禁用并说明（没地方可发）', async () => {
    withNotify({ channels: { group: false } })
    asAdmin()
    const { wrapper } = await mountAt('/review')
    expect(testBtn(wrapper).attributes('disabled')).toBeDefined()
    expect(testBtn(wrapper).attributes('title')).toBe('通知机器人没配')
  })
})
