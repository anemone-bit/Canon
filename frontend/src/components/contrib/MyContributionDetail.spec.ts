import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { ContributionDetail } from '../../types'

const contribution = vi.hoisted(() => vi.fn())
const contributionAct = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, contribution, contributionAct, session } }
})

import { ApiError } from '../../api'
import { useToast } from '../../stores/toast'
import MyContributionDetail from './MyContributionDetail.vue'

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

const Blank = defineComponent({ render: () => h('div') })

function detail(over: Partial<ContributionDetail> = {}): ContributionDetail {
  return {
    id: 57,
    created_at: '2026-09-30T09:00:00',
    updated_at: '2026-09-30T09:00:00',
    author: 'zhangsan',
    channel: 'web',
    agent_name: null,
    type: 'error',
    target_basename: 'crm-Foo',
    target_dir: 'program/apis/crm',
    target_exists: true,
    quote: null,
    quote_section: null,
    quote_found: null,
    description: '状态 3 其实是已退款',
    suggestion: null,
    evidence_refs: [],
    base_version: 'a1b2c3d4e5f60718',
    status: 'pending',
    triage_status: 'queued',
    triage: null,
    draft_diff: null,
    draft_content: null,
    draft_base_version: null,
    draft_stale: false,
    reviewed_by: null,
    reviewed_at: null,
    review_note: null,
    claimed_by: null,
    claimed_at: null,
    claim_expires_at: null,
    resolved_by: null,
    resolved_at: null,
    commit_sha: null,
    reopen_count: 0,
    events: [{ id: 1, ts: '2026-09-30T09:00:00', actor: 'zhangsan', action: 'submit', detail: {} }],
    actions: ['withdraw'],
    ...over,
  }
}

let wrapper: VueWrapper | null = null

async function mountDetail() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Blank },
      { path: '/doc/:basename(.*)', component: Blank },
      { path: '/history/:basename(.*)', component: Blank },
    ],
  })
  await router.push('/')
  await router.isReady()
  wrapper = mount(MyContributionDetail, { props: { id: 57 }, global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

const button = (w: VueWrapper, text: string) => w.findAll('.acts button').find((b) => b.text() === text)

beforeEach(() => {
  setActivePinia(createPinia())
  contribution.mockReset()
  contributionAct.mockReset().mockResolvedValue({})
  session.mockReset().mockResolvedValue(null)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('我的贡献 · 详情', () => {
  it('载入：说「看过了」（c57），并重取会话让侧栏的未读数跟着变', async () => {
    contribution.mockResolvedValue(detail())
    const w = await mountDetail()
    expect(contribution).toHaveBeenCalledWith(57)
    expect(w.emitted('seen')).toEqual([['c57']])
    expect(session).toHaveBeenCalled()
    expect(w.get('h2').text()).toContain('贡献 #57')
    expect(w.get('.timeline').text()).toContain('提交')
  })

  it('待审核：只有「撤回」；确认之后发 withdraw、提示、通知列表、重取详情', async () => {
    contribution.mockResolvedValueOnce(detail()).mockResolvedValue(detail({ status: 'withdrawn', actions: [] }))
    const w = await mountDetail()
    expect(w.findAll('.acts button').map((b) => b.text())).toEqual(['撤回'])
    await button(w, '撤回')!.trigger('click')
    await flushPromises()
    await w.get('dialog.dlg form').trigger('submit')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledWith(57, 'withdraw', {})
    expect(useToast().items.map((t) => t.text)).toEqual(['已撤回'])
    expect(w.emitted('changed')).toHaveLength(1)
    expect(contribution).toHaveBeenCalledTimes(2)
    expect(w.find('.acts').exists()).toBe(false)
  })

  it('撤回的确认框点了取消：什么都不发', async () => {
    contribution.mockResolvedValue(detail())
    const w = await mountDetail()
    await button(w, '撤回')!.trigger('click')
    await flushPromises()
    await w.get('dialog.dlg button.ghost').trigger('click')
    await flushPromises()
    expect(contributionAct).not.toHaveBeenCalled()
  })

  it('撤回撞上 409、另一位审核人正在采纳（LANDING_BUSY，状态没变）：后端原话显示，给「重试」（不再问确认）与「刷新」', async () => {
    const BUSY = '另一位审核人正在采纳这条贡献，刷新后再看'
    contribution.mockResolvedValue(detail())
    contributionAct.mockRejectedValueOnce(new ApiError(409, BUSY, { reason: BUSY })).mockResolvedValueOnce({})
    const w = await mountDetail()
    await button(w, '撤回')!.trigger('click')
    await flushPromises()
    await w.get('dialog.dlg form').trigger('submit')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain(BUSY)
    expect(contribution).toHaveBeenCalledTimes(2)
    expect(alert.findAll('button').map((b) => b.text())).toEqual(['重试', '刷新'])
    await alert.findAll('button')[0].trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledTimes(2)
    expect(contributionAct).toHaveBeenLastCalledWith(57, 'withdraw', {})
    expect(useToast().items.map((t) => t.text)).toEqual(['已撤回'])
  })

  it('被驳回：驳回理由写在上面；「重新打开」要写理由，没写不发', async () => {
    contribution.mockResolvedValue(
      detail({ status: 'rejected', review_note: '核实后库里是对的', reviewed_by: 'lisi', actions: ['reopen'] }),
    )
    const w = await mountDetail()
    expect(w.get('.notice-bad').text()).toBe('驳回理由：核实后库里是对的')
    await button(w, '重新打开')!.trigger('click')
    expect(w.get('[role="alert"]').text()).toBe('重新打开要写理由。')
    expect(contributionAct).not.toHaveBeenCalled()
    await w.get('.acts textarea').setValue('acme.crm 最新代码里还是已退款')
    await button(w, '重新打开')!.trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledWith(57, 'reopen', { note: 'acme.crm 最新代码里还是已退款' })
  })

  it('已落库：给一条「看这次修改」链到修改历史的那一次提交', async () => {
    contribution.mockResolvedValue(detail({ status: 'landed', commit_sha: '3f9c21a8899aa', actions: ['reopen'] }))
    const w = await mountDetail()
    expect(w.get('.landed a').attributes('href')).toBe('/history/crm-Foo?sha=3f9c21a8899aa')
    expect(w.get('.landed a').text()).toBe('看这次修改（3f9c21a889）')
  })
})

describe('我的贡献 · 上一条还没返回就去看下一条', () => {
  async function moveOn(settle: (done: { ok: (v: unknown) => void; fail: (e: unknown) => void }) => void) {
    contribution.mockImplementation(async (id: number) => detail({ id, status: 'rejected', actions: ['reopen'] }))
    let done!: { ok: (v: unknown) => void; fail: (e: unknown) => void }
    contributionAct.mockImplementationOnce(() => new Promise((ok, fail) => (done = { ok, fail })))
    const w = await mountDetail()
    await w.get('.acts textarea').setValue('第一条的理由')
    await button(w, '重新打开')!.trigger('click')
    await w.setProps({ id: 58 })
    await flushPromises()
    expect(button(w, '重新打开')!.attributes('disabled')).toBeUndefined()
    await w.get('.acts textarea').setValue('我给第二条写的理由')
    settle(done)
    await flushPromises()
    return { w, text: (w.get('.acts textarea').element as HTMLTextAreaElement).value }
  }

  it('上一条成功：提示与列表照旧，下一条刚写的理由不动', async () => {
    const { w, text } = await moveOn((done) => done.ok({}))
    expect(useToast().items.map((t) => t.text)).toEqual(['已重新打开，会重新预处理'])
    expect(w.emitted('changed')).toHaveLength(1)
    expect(text).toBe('我给第二条写的理由')
  })

  it('上一条失败：原因用提示说清是哪一条，不画在下一条下面', async () => {
    const { w, text } = await moveOn((done) => done.fail(new ApiError(409, '超过 30 天了')))
    expect(w.find('[role="alert"]').exists()).toBe(false)
    expect(text).toBe('我给第二条写的理由')
    expect(useToast().items.map((t) => [t.text, t.tone, t.sticky])).toEqual([['贡献 #57：超过 30 天了', 'bad', true]])
  })
})
