import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { ContributionDetail } from '../../types'

const contribution = vi.hoisted(() => vi.fn())
const contributionAct = vi.hoisted(() => vi.fn())
const docRaw = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, contribution, contributionAct, docRaw, session } }
})

import { ApiError } from '../../api'
import { useToast } from '../../stores/toast'
import ContributionReview from './ContributionReview.vue'

const Blank = defineComponent({ render: () => h('div') })
const EDIT = '--- a/crm-Foo\n+++ b/crm-Foo\n@@ -1 +1 @@\n-状态 3 是已取消\n+状态 3 是已退款\n'
const DRAFT = '---\ntitle: crm\n---\n状态 3 是已退款\n'
const RAW = { basename: 'crm-Foo', path: 'program/apis/crm/crm-Foo.md', version: '9e8d7c6b5a493827', raw: '---\ntitle: crm\n---\n最新原文\n' }
// 后端原话（review.STALE_DRAFT / STALE_EDIT、contributions.READ_ONLY_REVIEW）：替身照抄，前端不拿文案做判断
const STALE_DRAFT = '草稿基于的版本已过期：重新预处理，或在最新版上手动编辑'
const STALE_EDIT = '文档在你打开编辑器之后被改过：不会自动合并，先复制留底，再载入最新版重改'
const READ_ONLY_REVIEW = '正在用只读 token：审核与处理待修复都是写操作，要用网页登录或可写 token'

function detail(over: Partial<ContributionDetail> = {}): ContributionDetail {
  return {
    id: 57,
    created_at: '2026-09-30T09:00:00',
    updated_at: '2026-09-30T09:05:00',
    author: 'zhangsan',
    channel: 'web',
    agent_name: null,
    type: 'error',
    target_basename: 'crm-Foo',
    target_dir: 'program/apis/crm',
    target_exists: true,
    quote: '状态 3 是已取消',
    quote_section: '订单 > 状态',
    quote_found: true,
    description: '其实是已退款',
    suggestion: null,
    evidence_refs: [],
    base_version: 'a1b2c3d4e5f60718',
    status: 'pending',
    triage_status: 'done',
    triage: {
      status: 'done',
      route: 'text',
      summary: '状态 3 的含义写错了',
      located: null,
      reasoning: '库内一致性修正',
      reasoning_hidden: false,
      duplicate_of: null,
      suggested_location: null,
      confidence: 'high',
      error: null,
      gate_report: [{ path: 'program/apis/crm/crm-Foo.md', results: [{ gate: 'frontmatter', ok: true, level: 'info', message: '齐全' }] }],
      warnings: ['草稿引入了原文与贡献里都没有的标识符 / 数字：REFUNDED——这通常意味着事实性改动'],
      model: 'deepseek-chat',
    },
    draft_diff: EDIT,
    draft_content: DRAFT,
    draft_base_version: 'a1b2c3d4e5f60718',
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
    actions: ['adopt', 'todo', 'reject', 'retriage'],
    ...over,
  }
}

/** 待修复、由我（lisi）认领着的那一种 */
const CLAIMED = (): Partial<ContributionDetail> => ({
  status: 'todo',
  claimed_by: 'lisi',
  claim_expires_at: '2026-10-07T09:00:00',
  actions: ['release', 'fix', 'close'],
  draft_diff: null,
  draft_content: null,
  draft_base_version: null,
})

let wrapper: VueWrapper | null = null

async function mountReview() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Blank },
      { path: '/doc/:basename(.*)', component: Blank },
      { path: '/review/c/:id', component: Blank },
    ],
  })
  await router.push('/')
  await router.isReady()
  wrapper = mount(ContributionReview, { props: { id: 57 }, global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

const labels = (w: VueWrapper) => w.findAll('.acts .btns button').map((b) => b.text())
const button = (w: VueWrapper, text: string) => w.findAll('button').find((b) => b.text() === text)!
const editor = (w: VueWrapper) => w.get('.editbox textarea')
const noteBox = (w: VueWrapper) => w.get('.acts textarea')

beforeEach(() => {
  setActivePinia(createPinia())
  contribution.mockReset().mockResolvedValue(detail())
  // 采纳 / 修复之外的动作回的是最新的详情：里面那个以前的 commit_sha 不该进这一次的提示
  contributionAct.mockReset().mockResolvedValue(detail({ commit_sha: 'olderolder123456' }))
  docRaw.mockReset().mockResolvedValue(RAW)
  session.mockReset().mockResolvedValue(null)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('审核台 · 一条贡献', () => {
  it('从上到下：贡献原文 → 预处理卡 → 草稿 diff 与提醒 → 闸门结论 → 五个动作', async () => {
    const w = await mountReview()
    expect(contribution).toHaveBeenCalledWith(57)
    expect(w.get('h2').text()).toContain('贡献 #57')
    expect(w.get('.cbody .desc').text()).toBe('其实是已退款')
    expect(w.get('.triage .summary').text()).toBe('状态 3 的含义写错了')
    const draft = w.get('[aria-label="草稿"]')
    expect(draft.find('.diffview tr.add').exists()).toBe(true)
    expect(draft.text()).toContain('这通常意味着事实性改动')
    expect(draft.text()).toContain('frontmatter')
    expect(labels(w)).toEqual(['采纳并落库', '编辑后采纳', '转入待修复', '重新预处理', '驳回'])
  })

  it('采纳并落库：发 adopt、提示带 commit、通知列表、重取会话与详情；焦点落到标题', async () => {
    contribution.mockResolvedValueOnce(detail()).mockResolvedValue(detail({ status: 'landed', commit_sha: '3f9c21a8899aa', actions: [] }))
    contributionAct.mockResolvedValue({
      ok: true,
      commit: '3f9c21a8899aabb',
      pushed: true,
      files: [{ path: 'program/apis/crm/crm-Foo.md', basename: 'crm-Foo', op: 'edit', version: 'ffff000011112222', url: 'https://kb.example.com/doc/crm-Foo' }],
      warnings: [],
      contribution: { id: 57, status: 'landed' },
    })
    const w = await mountReview()
    await button(w, '采纳并落库').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledWith(57, 'adopt', {})
    expect(useToast().items.map((t) => t.text)).toEqual(['已采纳并落库（commit 3f9c21a889）'])
    expect(w.emitted('changed')).toHaveLength(1)
    expect(session).toHaveBeenCalled()
    expect(contribution).toHaveBeenCalledTimes(2)
    expect(w.find('.acts').exists()).toBe(false)
    expect(document.activeElement).toBe(w.get('h2').element)
  })

  it('驳回必须写理由：没写不发；写了带着发。转入待修复的备注可以不写', async () => {
    const w = await mountReview()
    await button(w, '驳回').trigger('click')
    expect(w.get('[role="alert"]').text()).toContain('驳回必须写理由。')
    expect(contributionAct).not.toHaveBeenCalled()
    await button(w, '转入待修复').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenLastCalledWith(57, 'todo', {})
    expect(useToast().items.map((t) => t.text)).toEqual(['已转入待修复'])
    await noteBox(w).setValue('核实后库里是对的')
    await button(w, '驳回').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenLastCalledWith(57, 'reject', { note: '核实后库里是对的' })
  })

  it('采纳撞上 409（草稿过期）：先重取详情，再给两个选择；在最新版上手动编辑 → 载入原文、带新版本号重交（Review Focus）', async () => {
    // 后端原话与形状（review.STALE_DRAFT，ContributionError 的 detail 只有 reason）
    contributionAct
      .mockRejectedValueOnce(new ApiError(409, STALE_DRAFT, { reason: STALE_DRAFT }))
      .mockResolvedValue({ ok: true, commit: 'abcdef0123456', pushed: true, files: [], warnings: [], contribution: { id: 57, status: 'landed' } })
    // 第一次是还没过期的详情；采纳撞上 409 之后重取，草稿已经过期
    contribution.mockResolvedValueOnce(detail()).mockResolvedValueOnce(detail({ draft_stale: true, draft_content: null }))
    const w = await mountReview()
    await button(w, '采纳并落库').trigger('click')
    await flushPromises()
    expect(contribution).toHaveBeenCalledTimes(2)
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain('草稿基于的版本已过期')
    expect(alert.findAll('button').map((b) => b.text())).toEqual(['重新预处理', '在最新版上手动编辑'])
    await button(w, '在最新版上手动编辑').trigger('click')
    await flushPromises()
    expect(docRaw).toHaveBeenCalledWith('crm-Foo')
    expect((editor(w).element as HTMLTextAreaElement).value).toBe(RAW.raw)
    expect(w.find('[role="alert"]').exists()).toBe(false)
    await editor(w).setValue('---\ntitle: crm\n---\n状态 3 是已退款\n')
    await button(w, '采纳并落库').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenLastCalledWith(57, 'adopt', {
      content: '---\ntitle: crm\n---\n状态 3 是已退款\n',
      base_version: '9e8d7c6b5a493827',
    })
  })

  it('编辑后采纳：草稿没过期就载入「草稿应用后的全文」，不去拉原文；说明写进提交说明；可以取消', async () => {
    const w = await mountReview()
    await button(w, '编辑后采纳').trigger('click')
    await flushPromises()
    expect(docRaw).not.toHaveBeenCalled()
    expect((editor(w).element as HTMLTextAreaElement).value).toBe(DRAFT)
    expect(labels(w)).toEqual(['采纳并落库', '取消编辑'])
    await editor(w).setValue(DRAFT + '补一句\n')
    await noteBox(w).setValue('顺手补了一句')
    await button(w, '采纳并落库').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledWith(57, 'adopt', {
      content: DRAFT + '补一句\n',
      base_version: 'a1b2c3d4e5f60718',
      note: '顺手补了一句',
    })
  })

  it('草稿过期了：没有「采纳并落库」，编辑后采纳载入当前原文', async () => {
    contribution.mockResolvedValue(detail({ draft_stale: true, draft_content: null }))
    const w = await mountReview()
    expect(labels(w)).toEqual(['编辑后采纳', '转入待修复', '重新预处理', '驳回'])
    expect(w.get('[aria-label="草稿"]').text()).toContain('草稿基于的版本已过期')
    await button(w, '编辑后采纳').trigger('click')
    await flushPromises()
    expect(docRaw).toHaveBeenCalledWith('crm-Foo')
  })

  it('待修复、我认领着：我来改 / 释放认领 / 判定无需修改；我来改载入原文、修复并落库', async () => {
    contribution.mockResolvedValue(detail(CLAIMED()))
    const w = await mountReview()
    expect(labels(w)).toEqual(['我来改', '释放认领', '判定无需修改'])
    expect(w.get('.claim').text()).toBe('认领人 lisi（2026-10-07 09:00 前不修就自动释放）')
    await button(w, '我来改').trigger('click')
    await flushPromises()
    expect((editor(w).element as HTMLTextAreaElement).value).toBe(RAW.raw)
    await editor(w).setValue('---\ntitle: crm\n---\n修好了\n')
    await button(w, '修复并落库').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledWith(57, 'fix', {
      content: '---\ntitle: crm\n---\n修好了\n',
      base_version: '9e8d7c6b5a493827',
    })
  })

  it('修复被拦下（422）：按文件给闸门报告，errors 逐条列出（统一的 [{index, path, message}]），编辑器留着、不重取', async () => {
    contribution.mockResolvedValue(detail(CLAIMED()))
    contributionAct.mockRejectedValue(
      new ApiError(422, '有闸门没过，整组未落库', {
        reason: '有闸门没过，整组未落库',
        code: 'rejected',
        conflicts: [],
        errors: [{ index: 0, path: null, message: '整组超过 4 MB' }],
        gate_report: [
          { path: 'program/apis/crm/crm-Foo.md', results: [{ gate: 'links_resolve', ok: false, level: 'error', message: '[[crm-Bar]] 解析不到' }] },
        ],
      }),
    )
    const w = await mountReview()
    await button(w, '我来改').trigger('click')
    await flushPromises()
    await button(w, '修复并落库').trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain('有闸门没过，整组未落库')
    expect(alert.findAll('.problems li').map((l) => l.text())).toEqual(['整组超过 4 MB'])
    expect(alert.get('.gatereport').text()).toContain('links_resolve')
    expect(w.find('.editbox').exists()).toBe(true)
    expect(contribution).toHaveBeenCalledTimes(1)
  })

  it('修复撞上 409（文档在打开编辑器之后被改过）：后端那句话原样显示、冲突逐条列出，给「载入最新版」；载入后刚才那份只读留着', async () => {
    contribution.mockResolvedValue(detail(CLAIMED()))
    contributionAct.mockRejectedValue(
      new ApiError(409, STALE_EDIT, {
        reason: STALE_EDIT,
        code: 'conflict',
        conflicts: [
          { index: 1, path: 'program/apis/crm/crm-Foo.md', basename: 'crm-Foo', expected: '9e8d7c6b5a493827', actual: '1122334455667788', message: '版本对不上：有人先改过了' },
        ],
        errors: [],
        gate_report: [],
      }),
    )
    const w = await mountReview()
    await button(w, '我来改').trigger('click')
    await flushPromises()
    await editor(w).setValue('我改到一半的稿子')
    await button(w, '修复并落库').trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain('不会自动合并，先复制留底，再载入最新版重改')
    expect(alert.findAll('.problems li').map((l) => l.text())).toEqual(['crm-Foo：版本对不上：有人先改过了'])
    await button(w, '载入最新版').trigger('click')
    await flushPromises()
    expect(docRaw).toHaveBeenCalledTimes(2)
    expect((editor(w).element as HTMLTextAreaElement).value).toBe(RAW.raw)
    // 后端那句话说「先复制留底」：编辑器里的字不能就这么没了
    expect((w.get('.previous textarea').element as HTMLTextAreaElement).value).toBe('我改到一半的稿子')
  })

  it('修复撞上 409、原因是刚被别人认领（没有 code）：只显示原因，不给「载入最新版」', async () => {
    contribution.mockResolvedValue(detail(CLAIMED()))
    contributionAct.mockRejectedValue(new ApiError(409, '这条待修复刚被别人认领了，刷新后再看', { reason: '这条待修复刚被别人认领了，刷新后再看' }))
    const w = await mountReview()
    await button(w, '我来改').trigger('click')
    await flushPromises()
    await button(w, '修复并落库').trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toContain('刚被别人认领')
    expect(w.get('[role="alert"]').findAll('button')).toHaveLength(0)
  })

  it('编辑后采纳撞上 409、重取后已经不是待审核：编辑器收起，不留一颗交不上去的「采纳并落库」', async () => {
    contribution.mockResolvedValueOnce(detail()).mockResolvedValue(detail({ status: 'rejected', actions: [] }))
    contributionAct.mockRejectedValue(new ApiError(409, '只有待审核的贡献能采纳，当前是 rejected', { reason: '只有待审核的贡献能采纳，当前是 rejected' }))
    const w = await mountReview()
    await button(w, '编辑后采纳').trigger('click')
    await flushPromises()
    await button(w, '采纳并落库').trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toContain('当前是 rejected')
    expect(w.find('.editbox').exists()).toBe(false)
    expect(w.find('.acts').exists()).toBe(false)
  })

  it('采纳撞上 409、重取后发现别人已经驳回了：只显示原因，不给「在最新版上手动编辑」', async () => {
    contributionAct.mockRejectedValueOnce(new ApiError(409, '只有待审核的贡献能采纳，当前是 rejected', { reason: '只有待审核的贡献能采纳，当前是 rejected' }))
    contribution.mockResolvedValueOnce(detail()).mockResolvedValueOnce(detail({ status: 'rejected', actions: [] }))
    const w = await mountReview()
    await button(w, '采纳并落库').trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain('当前是 rejected')
    expect(alert.findAll('button')).toHaveLength(0)
    expect(w.find('.acts').exists()).toBe(false)
  })

  it('驳回撞上 409、另一位审核人正在采纳（LANDING_BUSY，重取后还是待审核）：原话显示，给「重试」「刷新」，备注留着', async () => {
    const BUSY = '另一位审核人正在采纳这条贡献，刷新后再看'
    // 落库占位期间，待审核的条目上 claimed_by 短暂是那位审核人
    contribution.mockResolvedValueOnce(detail()).mockResolvedValue(detail({ claimed_by: 'wangwu', claim_expires_at: '2026-09-30T09:15:00' }))
    contributionAct.mockRejectedValueOnce(new ApiError(409, BUSY, { reason: BUSY })).mockResolvedValueOnce(detail({ status: 'rejected', actions: [] }))
    const w = await mountReview()
    await noteBox(w).setValue('库里是对的')
    await button(w, '驳回').trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain(BUSY)
    expect(alert.findAll('button').map((b) => b.text())).toEqual(['重试', '刷新'])
    expect(w.get('.meta.claim').text()).toBe('wangwu 正在采纳这条（落库中）')
    expect((noteBox(w).element as HTMLTextAreaElement).value).toBe('库里是对的')
    await button(w, '重试').trigger('click')
    await flushPromises()
    expect(contributionAct).toHaveBeenCalledTimes(2)
    expect(contributionAct).toHaveBeenLastCalledWith(57, 'reject', { note: '库里是对的' })
  })

  it('admin 释放别人刚动过的认领（409 CLAIM_FRESH）：后端原话显示，不给重试；备注留着', async () => {
    const FRESH = '认领人刚刚动过这条待修复（可能正在落库修复），过几分钟再释放'
    contribution.mockResolvedValue(detail({ ...CLAIMED(), claimed_by: 'wangwu', actions: ['release', 'close'] }))
    contributionAct.mockRejectedValueOnce(new ApiError(409, FRESH, { reason: FRESH }))
    const w = await mountReview()
    await noteBox(w).setValue('认领太久没动了')
    await button(w, '释放认领').trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain(FRESH)
    expect(alert.findAll('button')).toHaveLength(0)
    expect((noteBox(w).element as HTMLTextAreaElement).value).toBe('认领太久没动了')
  })

  it('403（只读 token 审核，READ_ONLY_REVIEW）：原话显示，不重取、不给别的出路、备注留着', async () => {
    contributionAct.mockRejectedValueOnce(new ApiError(403, READ_ONLY_REVIEW, { reason: READ_ONLY_REVIEW }))
    const w = await mountReview()
    await noteBox(w).setValue('库里是对的')
    await button(w, '驳回').trigger('click')
    await flushPromises()
    const alert = w.get('[role="alert"]')
    expect(alert.text()).toContain('正在用只读 token')
    expect(alert.findAll('button')).toHaveLength(0)
    expect(contribution).toHaveBeenCalledTimes(1)
    expect((noteBox(w).element as HTMLTextAreaElement).value).toBe('库里是对的')
  })

  it('目标文档已不存在：标出来；只剩转入待修复 / 重新预处理 / 驳回', async () => {
    contribution.mockResolvedValue(detail({ target_exists: false }))
    const w = await mountReview()
    expect(w.get('.notice-warn.has-icon').text()).toContain('目标文档已不存在')
    expect(labels(w)).toEqual(['转入待修复', '重新预处理', '驳回'])
  })
})

describe('审核台 · 机器人代提的贡献（Lark 机器人设计）', () => {
  const BOT = (): Partial<ContributionDetail> => ({
    author: 'bot:客服助手',
    bot_id: 3,
    reporter_id: 'ou_abcdef3f9a',
    reporter_name: '张三',
    events: [{ id: 1, ts: '2026-09-30T09:00:00', actor: 'bot:客服助手', action: 'submit', detail: {} }],
  })

  it('作者写「机器人 · 名称」，下面多一行「报告人：张三（Lark）」；页面上没有裸的 bot:，时间线也是', async () => {
    contribution.mockResolvedValue(detail(BOT()))
    const w = await mountReview()
    const metas = w.findAll('.chead .meta')
    expect(metas[0].text()).toContain('机器人 · 客服助手')
    expect(metas[1].classes()).toContain('reporter')
    expect(metas[1].text()).toBe('报告人：张三（Lark）')
    expect(w.get('.timeline .what').text()).toBe('提交 · 机器人 · 客服助手')
    expect(w.text()).not.toContain('bot:')
  })

  it('报告人没有姓名：写 open_id 末 4 位；机器人已被删（bot_id 还在）也只靠这几个字段，不去查机器人', async () => {
    contribution.mockResolvedValue(detail({ ...BOT(), reporter_name: null }))
    const w = await mountReview()
    expect(w.get('.chead .reporter').text()).toBe('报告人：…3f9a（Lark）')
  })

  it('普通贡献（bot_id 为 null 或没有这几个字段）：作者原样、没有报告人那一行', async () => {
    contribution.mockResolvedValue(detail({ bot_id: null, reporter_id: null, reporter_name: null }))
    const w = await mountReview()
    expect(w.get('.chead .meta').text()).toContain('zhangsan')
    expect(w.find('.chead .reporter').exists()).toBe(false)
    expect(w.text()).not.toContain('报告人')
    expect(w.text()).not.toContain('机器人')
  })
})
