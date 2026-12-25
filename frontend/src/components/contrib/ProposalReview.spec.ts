import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Proposal, Session } from '../../types'

const proposal = vi.hoisted(() => vi.fn())
const approve = vi.hoisted(() => vi.fn())
const reject = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, proposal, approve, reject, session } }
})

import { ApiError } from '../../api'
import { useNav } from '../../stores/nav'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import ProposalReview from './ProposalReview.vue'

function p(over: Partial<Proposal> = {}): Proposal {
  return {
    id: 12,
    created_at: '2026-09-30T10:00:00',
    author: 'zhangsan',
    author_kind: 'human',
    agent_name: null,
    kind: 'delete',
    target: 'crm-Old',
    target_zone: 'program',
    target_dir: null,
    target_path: null,
    rationale: '早就没人用了',
    evidence_refs: [],
    base_commit: null,
    status: 'pending',
    gate_report: [],
    review_note: null,
    reviewed_by: null,
    commit_sha: null,
    content: '',
    diff: '--- a/crm-Old\n+++ /dev/null\n@@ -1 +0,0 @@\n-旧的\n',
    base_version: 'a1b2c3d4e5f60718',
    contribution_id: null,
    rewrite_links: false,
    ...over,
  }
}

function me(over: Partial<Session> = {}) {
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
    ...over,
  }
}

let wrapper: VueWrapper | null = null
const refreshNav = vi.fn()

async function mountReview() {
  wrapper = mount(ProposalReview, { props: { id: 12 }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

const button = (w: VueWrapper, text: string) => w.findAll('button').find((b) => b.text() === text)

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [proposal, approve, reject, session]) fn.mockReset()
  session.mockResolvedValue(null)
  refreshNav.mockReset().mockResolvedValue(undefined)
  useNav().refresh = refreshNav
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('审核台 · 一份提案', () => {
  it('别人发起的待审提案：提案卡 + 「通过并落库」「拒绝」；通过带上备注、提示、通知列表、重取会话', async () => {
    me()
    proposal.mockResolvedValueOnce(p()).mockResolvedValue(p({ status: 'merged', commit_sha: 'abcdef012345' }))
    approve.mockResolvedValue(p({ status: 'merged', commit_sha: 'abcdef012345' }))
    const w = await mountReview()
    expect(proposal).toHaveBeenCalledWith(12)
    expect(w.get('h2.ptitle').text()).toContain('提案 #12')
    await w.get('.acts textarea').setValue('确实没人用了')
    await button(w, '通过并落库')!.trigger('click')
    await flushPromises()
    expect(approve).toHaveBeenCalledWith(12, '确实没人用了')
    expect(useToast().items.map((t) => t.text)).toEqual(['提案 #12 已落库：abcdef0123'])
    expect(w.emitted('changed')).toHaveLength(1)
    expect(session).toHaveBeenCalled()
    expect(w.find('.acts').exists()).toBe(false)
  })

  it('拒绝必须写理由；写了才发', async () => {
    me()
    proposal.mockResolvedValue(p())
    reject.mockResolvedValue(p({ status: 'rejected' }))
    const w = await mountReview()
    await button(w, '拒绝')!.trigger('click')
    expect(w.get('[role="alert"]').text()).toBe('拒绝必须写明理由。')
    expect(reject).not.toHaveBeenCalled()
    await w.get('.acts textarea').setValue('还有三处在引用')
    await button(w, '拒绝')!.trigger('click')
    await flushPromises()
    expect(reject).toHaveBeenCalledWith(12, '还有三处在引用')
  })

  it('非 admin 打开自己发起的提案：没有审核键，说清要由别人来审（不能审自己的）', async () => {
    me()
    proposal.mockResolvedValue(p({ author: 'lisi' }))
    const w = await mountReview()
    expect(button(w, '通过并落库')).toBeUndefined()
    expect(button(w, '拒绝')).toBeUndefined()
    expect(w.get('.self').text()).toBe('这是你自己发起的提案，要由另一位写权限者或管理员来审。')
  })

  it('admin 自己的提案照样能批', async () => {
    me({ user_id: 'henry', is_admin: true })
    proposal.mockResolvedValue(p({ author: 'henry' }))
    const w = await mountReview()
    expect(button(w, '通过并落库')).toBeDefined()
    expect(w.find('.self').exists()).toBe(false)
  })

  it('只读 token（403 {reason}）：原话显示、不重取；审核人写不了全部要改写的反链（409，detail 是字符串）：原话显示，重取一次、状态没变就不动列表', async () => {
    const readOnly = '正在用只读 token：审核与处理待修复都是写操作，要用网页登录或可写 token'
    me()
    proposal.mockResolvedValue(p({ kind: 'move', rewrite_links: true }))
    approve
      .mockRejectedValueOnce(new ApiError(403, readOnly, { reason: readOnly }))
      .mockRejectedValueOnce(new ApiError(409, '要改写的反链里有你不能写的文档：crm-Bar'))
    const w = await mountReview()
    await button(w, '通过并落库')!.trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toBe(readOnly)
    expect(proposal).toHaveBeenCalledTimes(1)
    await button(w, '通过并落库')!.trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toBe('要改写的反链里有你不能写的文档：crm-Bar')
    expect(proposal).toHaveBeenCalledTimes(2)
    expect(button(w, '通过并落库')).toBeDefined()
    expect(w.emitted('changed')).toBeUndefined()
  })

  it('拒绝撞上 409：别人刚批准、已落库只等推送（COMMITTED_CANNOT_REJECT）——原话显示；重取后不再有「拒绝」，写的意见照样摆着', async () => {
    const SAID = '这条提案已经落库、只是还没推上去，不能再拒绝；要撤销请再提一条删除 / 移动，或请 admin 处理'
    me()
    proposal
      .mockResolvedValueOnce(p())
      .mockResolvedValue(p({ status: 'approved_pending_push', commit_sha: 'abcdef012345', reviewed_by: 'wangwu' }))
    reject.mockRejectedValue(new ApiError(409, SAID))
    const w = await mountReview()
    await w.get('.acts textarea').setValue('还有三处在引用')
    await button(w, '拒绝')!.trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain(SAID)
    expect(button(w, '拒绝')).toBeUndefined()
    expect(button(w, '通过并落库')).toBeUndefined()
    expect(alert.get('.kept blockquote').text()).toBe('还有三处在引用')
    expect(w.emitted('changed')).toHaveLength(1)
  })

  it('通过了但还没完成：常驻的黄色提示，原话带上原因', async () => {
    me()
    proposal.mockResolvedValue(p())
    approve.mockResolvedValue(p({ status: 'approved_pending_push', publish_error: '推不上去' }))
    const w = await mountReview()
    await button(w, '通过并落库')!.trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone, t.sticky])).toEqual([
      ['提案 #12 已通过，但还没完成：推不上去', 'warn', true],
    ])
  })

  it('通过了：侧栏的清单跟着重取；拒绝没动到库，不取', async () => {
    me()
    proposal.mockResolvedValue(p())
    reject.mockResolvedValue(p({ status: 'rejected' }))
    approve.mockResolvedValue(p({ status: 'merged', commit_sha: 'abcdef012345' }))
    const w = await mountReview()
    await w.get('.acts textarea').setValue('还有三处在引用')
    await button(w, '拒绝')!.trigger('click')
    await flushPromises()
    expect(refreshNav).not.toHaveBeenCalled()
    await button(w, '通过并落库')!.trigger('click')
    await flushPromises()
    expect(refreshNav).toHaveBeenCalledTimes(1)
  })
})

describe('审核台 · 上一份提案还没返回就去看下一份', () => {
  async function moveOn(settle: (done: { ok: (v: unknown) => void; fail: (e: unknown) => void }) => void) {
    me()
    proposal.mockImplementation(async (id: number) => p({ id }))
    let done!: { ok: (v: unknown) => void; fail: (e: unknown) => void }
    approve.mockImplementationOnce(() => new Promise((ok, fail) => (done = { ok, fail })))
    const w = await mountReview()
    await button(w, '通过并落库')!.trigger('click')
    await w.setProps({ id: 13 })
    await flushPromises()
    expect(button(w, '拒绝')!.attributes('disabled')).toBeUndefined()
    const box = w.get('.acts textarea').element as HTMLTextAreaElement
    await w.get('.acts textarea').setValue('我给第二份写的意见')
    box.focus()
    settle(done)
    await flushPromises()
    return { w, box: w.get('.acts textarea').element as HTMLTextAreaElement }
  }

  it('上一份通过了：提示与列表照旧，下一份刚写的意见、焦点都不动', async () => {
    const { w, box } = await moveOn((done) => done.ok(p({ status: 'merged', commit_sha: 'abcdef012345' })))
    expect(useToast().items.map((t) => t.text)).toEqual(['提案 #12 已落库：abcdef0123'])
    expect(w.emitted('changed')).toHaveLength(1)
    expect(box.value).toBe('我给第二份写的意见')
    expect(document.activeElement).toBe(box)
  })

  it('上一份没成：原因用提示说清是哪一份，不画在下一份下面', async () => {
    const { w, box } = await moveOn((done) => done.fail(new ApiError(409, '目标已经被改过')))
    expect(w.find('[role="alert"]').exists()).toBe(false)
    expect(box.value).toBe('我给第二份写的意见')
    expect(useToast().items.map((t) => [t.text, t.tone, t.sticky])).toEqual([['提案 #12：目标已经被改过', 'bad', true]])
  })
})
