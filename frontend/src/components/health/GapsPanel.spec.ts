import { RouterLinkStub, flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const adminGaps = vi.hoisted(() => vi.fn())
const gapDismiss = vi.hoisted(() => vi.fn())
const gapTrack = vi.hoisted(() => vi.fn())
const gapDelete = vi.hoisted(() => vi.fn())
const gapsClearResolved = vi.hoisted(() => vi.fn())
const missingTargets = vi.hoisted(() => vi.fn())
const missingReports = vi.hoisted(() => vi.fn())
const contribute = vi.hoisted(() => vi.fn())
const navDocs = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      adminGaps,
      gapDismiss,
      gapTrack,
      gapDelete,
      gapsClearResolved,
      missingTargets,
      missingReports,
      contribute,
      nav: navDocs,
    },
  }
})

import { ApiError, NotFound } from '../../api'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { ContributionItem, GapItem, GapList, Session } from '../../types'
import GapsPanel from './GapsPanel.vue'

// jsdom 没实现 <dialog> 的模态行为（同 ContributeDialog.spec）
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

function gap(over: Partial<GapItem> = {}): GapItem {
  return {
    id: 1,
    kind: 'query',
    text: '退款 对账',
    n: 5,
    days: 3,
    channels: ['网页', 'mcp'],
    first_at: '2026-11-01T10:00:00',
    last_at: '2026-11-10T09:30:00',
    status: 'open',
    contribution_id: null,
    note: null,
    handled_by: null,
    handled_at: null,
    resolved: false,
    hits: 0,
    ...over,
  }
}

function list(items: GapItem[], over: Partial<GapList> = {}): GapList {
  return { status: 'open', total: items.length, truncated: false, items, ...over }
}

function report(over: Partial<ContributionItem> = {}): ContributionItem {
  return {
    kind: 'contribution',
    id: 21,
    type: 'missing',
    status: 'pending',
    target: null,
    dir: 'llm/services',
    summary: '没有退款回调的重试说明',
    author: 'zhangsan',
    created_at: '2026-11-09T10:00:00',
    claimed_by: null,
    triage: null,
    ...over,
  }
}

const TERMS = [
  gap({ id: 1, text: '退款 对账', n: 5, days: 3 }),
  gap({ id: 2, kind: 'term', text: '对账单', n: 2, days: 2, channels: ['问答'] }),
  gap({ id: 3, text: '发票', n: 4, days: 2, resolved: true, hits: 3 }),
]
const TARGETS = [
  {
    target: '退款流程',
    count: 7,
    sources: [
      { path: 'program/apis/crm/crm-Foo.md', title: 'crm Foo' },
      { path: 'llm/services/pay.md', title: '' },
    ],
  },
  { target: '对账', count: 1, sources: [{ path: 'README.md', title: '总览' }] },
]
const ACCEPTED = { accepted: true, id: 61, status: 'pending', triage: 'queued' }

function session(over: Partial<Session> = {}): Session {
  return {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
    writeback: { enabled: true, ready: true, reason: null },
    can_write_any: true,
    ...over,
  }
}

let wrapper: VueWrapper | null = null

async function mountPanel(props: { active?: boolean } = {}) {
  wrapper = mount(GapsPanel, {
    props,
    attachTo: document.body,
    global: { stubs: { RouterLink: RouterLinkStub } },
  })
  await flushPromises()
  return wrapper
}

const col = (w: VueWrapper, name: string) => w.get(`[data-col="${name}"]`)
const row = (w: VueWrapper, id: number) => w.get(`tr[data-gap="${id}"]`)
const btn = (root: Pick<VueWrapper, 'findAll'>, text: string) => root.findAll('button').find((b) => b.text() === text)!
const links = (w: VueWrapper, name: string) =>
  col(w, name)
    .findAllComponents(RouterLinkStub)
    .map((l: { props: (key: string) => unknown }) => l.props('to') as string)
const lastCount = (w: VueWrapper) => w.emitted('count')!.at(-1)![0]

beforeEach(() => {
  setActivePinia(createPinia())
  useSession().session = session()
  for (const fn of [adminGaps, gapDismiss, gapTrack, gapDelete, gapsClearResolved, missingTargets, missingReports, contribute, navDocs]) {
    fn.mockReset()
  }
  adminGaps.mockResolvedValue(list(TERMS))
  missingTargets.mockResolvedValue({ items: TARGETS })
  missingReports.mockResolvedValue({ items: [report()] })
  navDocs.mockResolvedValue({
    docs: [
      { path: 'llm/services/pay.md', basename: 'pay', title: 'pay', dir: 'llm/services', zone: 'llm' },
      { path: 'README.md', basename: 'README', title: 'README', dir: '', zone: '.' },
    ],
  })
  gapDismiss.mockResolvedValue({ ok: true })
  gapTrack.mockResolvedValue({ ok: true })
  gapDelete.mockResolvedValue(undefined)
  gapsClearResolved.mockResolvedValue({ deleted: 1 })
  contribute.mockResolvedValue(ACCEPTED)
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('缺口页签：谁看得到哪一栏', () => {
  it('非 admin：不请求「搜不到的词」、也不画那一栏；另外两栏照常', async () => {
    useSession().session = session({ is_admin: false, user_id: 'zhangsan', roles: ['dev'] })
    const w = await mountPanel()
    expect(adminGaps).not.toHaveBeenCalled()
    expect(w.find('[data-col="terms"]').exists()).toBe(false)
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(2)
    expect(col(w, 'reports').findAll('tbody tr')).toHaveLength(1)
  })

  it('admin：三栏都在，「搜不到的词」按 status=open、不带 all 去取', async () => {
    const w = await mountPanel()
    expect(adminGaps).toHaveBeenCalledWith('open', false)
    expect(['terms', 'targets', 'reports'].every((n) => w.find(`[data-col="${n}"]`).exists())).toBe(true)
  })

  it('卡片上的数字：被引用的不存在文档数 + 用户报的缺失数（admin 再加上够格的、未解决的词数）', async () => {
    const w = await mountPanel()
    // 2 个目标 + 1 条报告 + 2 个够格且未解决的词（第 3 行已解决不算）
    expect(lastCount(w)).toBe(5)
  })

  it('非 admin 的数字里没有词那一份', async () => {
    useSession().session = session({ is_admin: false, user_id: 'zhangsan', roles: ['dev'] })
    const w = await mountPanel()
    expect(lastCount(w)).toBe(3)
  })
})

describe('「搜不到的词」只在缺口页签第一次亮出来时才取（复核最多 100 次检索，不能每进一次健康页就来一遍）', () => {
  it('页签没亮出来（active=false）：另外两份照取（卡片数字要用），admin 的词清单不请求，数字里也还没有词那一份', async () => {
    const w = await mountPanel({ active: false })
    expect(adminGaps).not.toHaveBeenCalled()
    expect(missingTargets).toHaveBeenCalledTimes(1)
    expect(missingReports).toHaveBeenCalledTimes(1)
    expect(lastCount(w)).toBe(3) // 2 个目标 + 1 条报告
  })

  it('第一次亮出来（active 变 true）才取，只取一次；切走再切回来不重取；数字补上词那一份', async () => {
    const w = await mountPanel({ active: false })
    await w.setProps({ active: true })
    await flushPromises()
    expect(adminGaps).toHaveBeenCalledTimes(1)
    expect(adminGaps).toHaveBeenCalledWith('open', false)
    expect(lastCount(w)).toBe(5)
    await w.setProps({ active: false })
    await w.setProps({ active: true })
    await flushPromises()
    expect(adminGaps).toHaveBeenCalledTimes(1)
  })

  it('亮出来之后自己的切换照常重取（状态、显示全部）', async () => {
    const w = await mountPanel({ active: false })
    await w.setProps({ active: true })
    await flushPromises()
    adminGaps.mockResolvedValue(list([], { status: 'dismissed' }))
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    expect(adminGaps).toHaveBeenCalledTimes(2)
    expect(adminGaps).toHaveBeenLastCalledWith('dismissed', false)
  })

  it('没传 active 就是单独用：一挂上就取（与页面上直接 #gaps 进来同一回事）', async () => {
    await mountPanel()
    expect(adminGaps).toHaveBeenCalledTimes(1)
  })

  it('非 admin：亮出来也不请求', async () => {
    useSession().session = session({ is_admin: false, user_id: 'zhangsan', roles: ['dev'] })
    const w = await mountPanel({ active: false })
    await w.setProps({ active: true })
    await flushPromises()
    expect(adminGaps).not.toHaveBeenCalled()
  })
})

describe('搜不到的词（仅 admin）', () => {
  it('表头与每行：词、次数、天数、渠道、最近一次；单词类型多一个小标签；渠道串成一句', async () => {
    const w = await mountPanel()
    const terms = col(w, 'terms')
    expect(terms.findAll('th').map((t) => t.text())).toEqual(['词', '次数', '天数', '渠道', '最近一次', '操作'])
    const first = row(w, 1)
    expect(first.get('.termtext').text()).toBe('退款 对账')
    expect(first.find('.tagchip').exists()).toBe(false)
    expect(first.findAll('td').map((td) => td.text()).slice(1, 5)).toEqual(['5', '3', '网页、MCP', '2026-11-10 09:30'])
    const single = row(w, 2)
    expect(single.get('.tagchip').text()).toBe('单词')
    expect(single.findAll('td')[3].text()).toBe('问答')
  })

  it('现在能搜到了的行归到下方一组：带命中篇数，组头一个「清掉已解决」；点了之后从后端重取清单（不在本地猜删了哪些）', async () => {
    const w = await mountPanel()
    const bodies = col(w, 'terms').findAll('tbody')
    expect(bodies[0].findAll('tr[data-gap]').map((r) => r.attributes('data-gap'))).toEqual(['1', '2'])
    expect(bodies[1].get('.grouphead').text()).toContain('现在能搜到了')
    expect(bodies[1].findAll('tr[data-gap]').map((r) => r.attributes('data-gap'))).toEqual(['3'])
    expect(row(w, 3).text()).toContain('命中 3 篇')
    // 后端只清「够格展示、且现在搜得到」的那一批，剩下什么以重取为准：这里让重取回来的清单里还留着一条已解决的
    adminGaps.mockResolvedValueOnce(
      list([TERMS[0], TERMS[1], gap({ id: 5, text: '超出一批的', resolved: true, hits: 1 })]),
    )
    await btn(bodies[1], '清掉已解决').trigger('click')
    await flushPromises()
    expect(gapsClearResolved).toHaveBeenCalledTimes(1)
    expect(adminGaps).toHaveBeenCalledTimes(2)
    expect(w.find('tr[data-gap="3"]').exists()).toBe(false)
    expect(w.find('tr[data-gap="5"]').exists()).toBe(true)
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)
    expect(useToast().items.map((t) => t.text)).toEqual(['已清掉 1 条现在能搜到的词'])
  })

  it('清掉已解决失败：原话提示，行都还在', async () => {
    gapsClearResolved.mockRejectedValue(new ApiError(500, '库忙，稍后再试'))
    const w = await mountPanel()
    await btn(w.get('.grouphead'), '清掉已解决').trigger('click')
    await flushPromises()
    expect(adminGaps).toHaveBeenCalledTimes(1)
    expect(w.find('tr[data-gap="3"]').exists()).toBe(true)
    expect(useToast().items.map((t) => t.text)).toEqual(['库忙，稍后再试'])
  })

  it('被截断时提示「只显示了前 N 条」', async () => {
    adminGaps.mockResolvedValue(list(TERMS, { truncated: true, total: 240 }))
    const w = await mountPanel()
    expect(col(w, 'terms').text()).toContain('只显示了前 3 条（共 240 条）')
  })

  it('没截断就不提示', async () => {
    const w = await mountPanel()
    expect(col(w, 'terms').text()).not.toContain('只显示了前')
  })

  it('三个状态切换与「显示全部」都重新取：dismissed / tracked / all=1', async () => {
    const w = await mountPanel()
    adminGaps.mockResolvedValue(list([], { status: 'dismissed' }))
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    expect(adminGaps).toHaveBeenLastCalledWith('dismissed', false)
    await btn(col(w, 'terms'), '已转成贡献').trigger('click')
    await flushPromises()
    expect(adminGaps).toHaveBeenLastCalledWith('tracked', false)
    await col(w, 'terms').get('input[type="checkbox"]').setValue(true)
    await flushPromises()
    expect(adminGaps).toHaveBeenLastCalledWith('tracked', true)
  })

  it('各状态的空态文案各不相同；待处理没有任何词时提示怎么看单次的', async () => {
    adminGaps.mockResolvedValue(list([]))
    const w = await mountPanel()
    expect(col(w, 'terms').get('.emptystate').text()).toContain('没有够格的搜不到的词')
    adminGaps.mockResolvedValue(list([], { status: 'dismissed' }))
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    expect(col(w, 'terms').get('.emptystate').text()).toContain('没有忽略的词')
  })

  it('已忽略的行显示备注、只剩「删除」；已转成贡献的行链到审核台里那条贡献', async () => {
    adminGaps.mockResolvedValueOnce(list(TERMS))
    const w = await mountPanel()
    adminGaps.mockResolvedValue(
      list([gap({ id: 8, status: 'dismissed', note: '这是别的系统的词' })], { status: 'dismissed' }),
    )
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    const dismissed = row(w, 8)
    expect(dismissed.text()).toContain('这是别的系统的词')
    expect(dismissed.findAll('button').map((b) => b.text())).toEqual(['删除'])

    adminGaps.mockResolvedValue(
      list([gap({ id: 9, status: 'tracked', contribution_id: 61 })], { status: 'tracked' }),
    )
    await btn(col(w, 'terms'), '已转成贡献').trigger('click')
    await flushPromises()
    const tracked = row(w, 9)
    expect(tracked.get('a').text()).toBe('贡献 #61')
    expect(tracked.getComponent(RouterLinkStub).props('to')).toBe('/review/c/61')
    expect(tracked.findAll('button').map((b) => b.text())).toEqual(['删除'])
  })

  it('这一栏取失败：只这一栏出错条与重试，另两栏照常', async () => {
    adminGaps.mockRejectedValueOnce(new ApiError(500, '检索挂了'))
    const w = await mountPanel()
    expect(col(w, 'terms').get('[role="alert"]').text()).toContain('检索挂了')
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(2)
    expect(col(w, 'reports').findAll('tbody tr')).toHaveLength(1)
    await btn(col(w, 'terms'), '重试').trigger('click')
    await flushPromises()
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)
  })
})

describe('「忽略」与「删除」', () => {
  it('忽略：行内一个备注框（可空），确认后带着备注调用，行就地消失，数字跟着少一个', async () => {
    const w = await mountPanel()
    expect(lastCount(w)).toBe(5)
    await btn(row(w, 1), '忽略').trigger('click')
    const note = w.get('tr.inlineform input')
    await note.setValue('  这是别的系统的词  ')
    await btn(w.get('tr.inlineform'), '确认忽略').trigger('click')
    await flushPromises()
    expect(gapDismiss).toHaveBeenCalledWith(1, '这是别的系统的词')
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
    expect(w.find('tr.inlineform').exists()).toBe(false)
    expect(lastCount(w)).toBe(4)
  })

  it('备注可以留空；取消就收起、不发请求', async () => {
    const w = await mountPanel()
    await btn(row(w, 2), '忽略').trigger('click')
    await btn(w.get('tr.inlineform'), '确认忽略').trigger('click')
    await flushPromises()
    expect(gapDismiss).toHaveBeenCalledWith(2, '')
    await btn(row(w, 1), '忽略').trigger('click')
    await btn(w.get('tr.inlineform'), '取消').trigger('click')
    expect(w.find('tr.inlineform').exists()).toBe(false)
    expect(gapDismiss).toHaveBeenCalledTimes(1)
  })

  it('忽略失败：原话提示，行与备注框都留着', async () => {
    gapDismiss.mockRejectedValue(new ApiError(403, '只读 token 不能改'))
    const w = await mountPanel()
    await btn(row(w, 1), '忽略').trigger('click')
    await btn(w.get('tr.inlineform'), '确认忽略').trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => t.text)).toEqual(['只读 token 不能改'])
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)
    expect(w.find('tr.inlineform').exists()).toBe(true)
  })

  it('删除要二次确认：第一下只换成「确认删除」，取消能退回；确认后行消失', async () => {
    const w = await mountPanel()
    await btn(row(w, 1), '删除').trigger('click')
    expect(gapDelete).not.toHaveBeenCalled()
    await btn(row(w, 1), '取消').trigger('click')
    expect(row(w, 1).findAll('button').map((b) => b.text())).toEqual(['转成贡献', '忽略', '删除'])
    await btn(row(w, 1), '删除').trigger('click')
    await btn(row(w, 1), '确认删除').trigger('click')
    await flushPromises()
    expect(gapDelete).toHaveBeenCalledWith(1)
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
  })

  it('已解决的行也能单独删除', async () => {
    const w = await mountPanel()
    expect(row(w, 3).findAll('button').map((b) => b.text())).toEqual(['删除'])
    await btn(row(w, 3), '删除').trigger('click')
    await btn(row(w, 3), '确认删除').trigger('click')
    await flushPromises()
    expect(gapDelete).toHaveBeenCalledWith(3)
    expect(w.find('tr[data-gap="3"]').exists()).toBe(false)
  })
})

describe('转成贡献', () => {
  async function convert(w: VueWrapper, id = 1) {
    await btn(row(w, id), '转成贡献').trigger('click')
    await flushPromises()
  }

  it('打开不挂文档的对话框：类型固定「缺了什么」，说明预填缺口描述，目录默认根目录、候选是自己看得见的目录', async () => {
    const w = await mountPanel()
    await convert(w)
    const dialog = w.get('dialog')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    expect(dialog.get('.fixedtype').text()).toBe('缺了什么')
    expect((dialog.get('textarea').element as HTMLTextAreaElement).value).toBe(
      '「退款 对账」累计被搜了 5 次（3 天）没有结果，库里可能缺这部分内容。',
    )
    const select = dialog.get('select')
    expect((select.element as HTMLSelectElement).value).toBe('.')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['根目录', 'llm/services'])
  })

  it('提交成功（拿到贡献 id）后调 track；这一行就地离开「待处理」，数字少一个', async () => {
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog select').setValue('llm/services')
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    expect(contribute).toHaveBeenCalledWith({
      type: 'missing',
      description: '「退款 对账」累计被搜了 5 次（3 天）没有结果，库里可能缺这部分内容。',
      basename: null,
      directory: 'llm/services',
      quote: null,
      quote_section: null,
      suggestion: null,
    })
    expect(gapTrack).toHaveBeenCalledWith(1, 61)
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
    expect(lastCount(w)).toBe(4)
    expect(w.find('.linkfail').exists()).toBe(false)
  })

  it('单词类型的行预填的是「检索词」那一句', async () => {
    const w = await mountPanel()
    await convert(w, 2)
    expect((w.get('dialog textarea').element as HTMLTextAreaElement).value).toBe(
      '检索词「对账单」累计 2 次（2 天）在库里找不到，库里可能缺这部分内容。',
    )
  })

  it('track 失败：说「贡献 #N 已提交，但关联这条缺口失败」，行还在；「重试关联」只重调 track，不再提交贡献', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    const fail = w.get('.linkfail')
    expect(fail.text()).toContain('贡献 #61 已提交，但关联这条缺口失败（库忙）')
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)

    await btn(fail, '重试关联').trigger('click')
    await flushPromises()
    expect(contribute).toHaveBeenCalledTimes(1)
    expect(gapTrack).toHaveBeenCalledTimes(2)
    expect(gapTrack).toHaveBeenLastCalledWith(1, 61)
    expect(w.find('.linkfail').exists()).toBe(false)
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
  })

  it('track 失败后这一行不能再「转成贡献」（再点就会提出第二条、#61 成孤儿）：行里写「贡献 #61 已提交，待关联」，提示与重试贴在这一行下面', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    const tr = row(w, 1)
    expect(tr.findAll('button').map((b) => b.text())).not.toContain('转成贡献')
    expect(tr.text()).toContain('贡献 #61 已提交，待关联')
    // 提示条是这一行紧挨着的下一行，不是浮在表格上面够不着的地方
    const next = tr.element.nextElementSibling as HTMLElement
    expect(next.classList.contains('linkfailrow')).toBe(true)
    expect(next.querySelector('.linkfail')?.textContent).toContain('贡献 #61 已提交，但关联这条缺口失败')
    expect(Array.from(next.querySelectorAll('button')).map((b) => b.textContent?.trim())).toEqual(['重试关联'])
    // 别的行不受影响
    expect(row(w, 2).findAll('button').map((b) => b.text())).toContain('转成贡献')
    expect(contribute).toHaveBeenCalledTimes(1)
  })

  it('track 请求在途时：这一行没有「转成贡献」、写「正在关联…」，也没有失败提示；resolve 之后行按成功的样子走掉', async () => {
    let finish!: (v: unknown) => void
    gapTrack.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    expect(gapTrack).toHaveBeenCalledTimes(1)
    const tr = row(w, 1)
    expect(tr.findAll('button').map((b) => b.text())).not.toContain('转成贡献')
    expect(tr.text()).toContain('正在关联…')
    expect(tr.text()).not.toContain('待关联')
    expect(w.find('.linkfail').exists()).toBe(false)
    // 别的行不受影响
    expect(row(w, 2).findAll('button').map((b) => b.text())).toContain('转成贡献')

    finish({ ok: true })
    await flushPromises()
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
    expect(w.text()).not.toContain('正在关联')
    expect(lastCount(w)).toBe(4)
    expect(contribute).toHaveBeenCalledTimes(1)
  })

  it('track 请求在途时：先在「已忽略」再切回「待处理」、清单重取回这一行，它仍然不能「转成贡献」', async () => {
    let finish!: (v: unknown) => void
    gapTrack.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()

    adminGaps.mockResolvedValue(list([], { status: 'dismissed' }))
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    // 请求还没回来：这一行不在清单里，也不该冒出一条「关联失败」的提示
    expect(w.find('.linkfail').exists()).toBe(false)

    adminGaps.mockResolvedValue(list(TERMS))
    await btn(col(w, 'terms'), '待处理').trigger('click')
    await flushPromises()
    const tr = row(w, 1)
    expect(tr.findAll('button').map((b) => b.text())).not.toContain('转成贡献')
    expect(tr.text()).toContain('正在关联…')

    finish({ ok: true })
    await flushPromises()
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
    expect(gapTrack).toHaveBeenCalledTimes(1)
  })

  it('track 请求在途时切到别的状态，随后失败：提示留在这一栏上方，仍能重试关联', async () => {
    let fail!: (e: unknown) => void
    gapTrack.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    adminGaps.mockResolvedValue(list([], { status: 'dismissed' }))
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    expect(w.find('.linkfail').exists()).toBe(false)

    fail(new ApiError(500, '库忙'))
    await flushPromises()
    const notice = w.get('.linkfail')
    expect(notice.element.closest('tr')).toBeNull()
    expect(notice.text()).toContain('贡献 #61 已提交，但关联这条缺口失败')
    await btn(notice, '重试关联').trigger('click')
    await flushPromises()
    expect(gapTrack).toHaveBeenLastCalledWith(1, 61)
    expect(w.find('.linkfail').exists()).toBe(false)
  })

  it('重试关联在途时：行里写「正在关联…」、仍不能「转成贡献」，重试按钮禁用', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    let finish!: (v: unknown) => void
    gapTrack.mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    await btn(w.get('.linkfail'), '重试关联').trigger('click')
    await flushPromises()
    const tr = row(w, 1)
    expect(tr.findAll('button').map((b) => b.text())).not.toContain('转成贡献')
    expect(tr.text()).toContain('正在关联…')
    expect(btn(w.get('.linkfail'), '重试关联').attributes('disabled')).toBeDefined()
    finish({ ok: true })
    await flushPromises()
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
  })

  it('关联好之后这一行就走了，不留「待关联」', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    await btn(w.get('.linkfail'), '重试关联').trigger('click')
    await flushPromises()
    expect(w.find('tr[data-gap="1"]').exists()).toBe(false)
    expect(w.find('.linkfailrow').exists()).toBe(false)
    expect(w.text()).not.toContain('待关联')
  })

  it('切到别的状态、那一行不在清单里了：提示留在这一栏上方，仍然能重试关联', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    adminGaps.mockResolvedValue(list([], { status: 'dismissed' }))
    await btn(col(w, 'terms'), '已忽略').trigger('click')
    await flushPromises()
    const fail = w.get('.linkfail')
    expect(fail.element.closest('tr')).toBeNull()
    expect(fail.text()).toContain('贡献 #61 已提交，但关联这条缺口失败')
    await btn(fail, '重试关联').trigger('click')
    await flushPromises()
    expect(gapTrack).toHaveBeenLastCalledWith(1, 61)
    expect(w.find('.linkfail').exists()).toBe(false)
  })

  it('失败原因本来就以句号结尾：括号后只有一个句号，不出现「。）。」', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙，请稍后重试。'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    const text = w.get('.linkfail span').text()
    expect(text).toContain('（库忙，请稍后重试）。')
    expect(text).not.toContain('。）')
  })

  it('重试关联又失败：提示还在，原因写出来；那条缺口已经没了（404）就收起提示', async () => {
    gapTrack.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    gapTrack.mockRejectedValueOnce(new ApiError(422, '这条贡献不存在，或不在你的可见范围内'))
    await btn(w.get('.linkfail'), '重试关联').trigger('click')
    await flushPromises()
    expect(w.get('.linkfail').text()).toContain('这条贡献不存在，或不在你的可见范围内')
    gapTrack.mockRejectedValueOnce(new NotFound())
    await btn(w.get('.linkfail'), '重试关联').trigger('click')
    await flushPromises()
    expect(w.find('.linkfail').exists()).toBe(false)
  })

  it('贡献没提交成功（对话框里被拒）：不调 track', async () => {
    contribute.mockRejectedValue(new ApiError(429, '今天已经提交了 50 条，明天再来'))
    const w = await mountPanel()
    await convert(w)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    expect(gapTrack).not.toHaveBeenCalled()
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)
  })

  it('写回没开：没有「转成贡献」；「搜不到的词」本身照常（记录、清单不依赖写回）', async () => {
    useSession().session = session({ writeback: { enabled: false, ready: false, reason: null }, can_write_any: false })
    const w = await mountPanel()
    expect(row(w, 1).findAll('button').map((b) => b.text())).toEqual(['忽略', '删除'])
    expect(w.find('dialog').exists()).toBe(false)
  })
})

describe('被引用的不存在文档', () => {
  it('目标名、被几篇引用、来源文档前几篇（链到 /doc/<basename>；没有标题用路径；比列出的多就写「等 N 篇」）', async () => {
    const w = await mountPanel()
    const targets = col(w, 'targets')
    expect(targets.findAll('th').map((t) => t.text())).toEqual(['目标', '被引用', '来源'])
    const first = targets.findAll('tbody tr')[0]
    expect(first.get('code').text()).toBe('[[退款流程]]')
    expect(first.findAll('td')[1].text()).toBe('7')
    expect(first.findAll('td')[2].text()).toContain('crm Foo、llm/services/pay.md')
    expect(first.findAll('td')[2].text()).toContain('等 7 篇')
    expect(targets.findAll('tbody tr')[1].findAll('td')[2].text()).not.toContain('等')
    expect(links(w, 'targets')).toEqual(['/doc/crm-Foo', '/doc/pay', '/doc/README'])
  })

  it('没有时是绿勾空态', async () => {
    missingTargets.mockResolvedValue({ items: [] })
    const w = await mountPanel()
    const empty = col(w, 'targets').get('.emptystate')
    expect(empty.classes()).toContain('tone-ok')
    expect(empty.text()).toContain('没有被引用的不存在文档')
  })

  it('这一栏取失败：另外两栏不受影响，重试只重取这一栏', async () => {
    missingTargets.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    expect(col(w, 'targets').get('[role="alert"]').text()).toContain('库忙')
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)
    expect(col(w, 'reports').findAll('tbody tr')).toHaveLength(1)
    await btn(col(w, 'targets'), '重试').trigger('click')
    await flushPromises()
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(2)
    expect(adminGaps).toHaveBeenCalledTimes(1)
    expect(missingReports).toHaveBeenCalledTimes(1)
  })
})

describe('用户报的缺失', () => {
  it('编号、目录、说明摘要、状态；能审的人点进审核台', async () => {
    const w = await mountPanel()
    const reports = col(w, 'reports')
    expect(reports.findAll('th').map((t) => t.text())).toEqual(['编号', '目录', '说明', '状态'])
    const tr = reports.get('tbody tr')
    expect(tr.findAll('td').map((td) => td.text())).toEqual(['#21', 'llm/services', '没有退款回调的重试说明', '待审核'])
    expect(links(w, 'reports')).toEqual(['/review/c/21'])
  })

  it('根目录写成「根目录」；提交人自己（不能审）点进「我的贡献」，别人的只显示编号', async () => {
    useSession().session = session({ is_admin: false, user_id: 'zhangsan', roles: ['dev'], can_write_any: false })
    missingReports.mockResolvedValue({
      items: [report({ id: 21, dir: '.' }), report({ id: 22, author: 'lisi' })],
    })
    const w = await mountPanel()
    const rows = col(w, 'reports').findAll('tbody tr')
    expect(rows[0].findAll('td')[1].text()).toBe('根目录')
    expect(links(w, 'reports')).toEqual(['/contributions/21'])
    expect(rows[1].findAll('td')[0].text()).toBe('#22')
  })

  it('提交人自己同时也能审（admin、或在别的目录有写权限）：自己提交的仍进「我的贡献」，别人提交的进审核台', async () => {
    missingReports.mockResolvedValue({
      items: [report({ id: 21, author: 'henry' }), report({ id: 22, author: 'lisi' })],
    })
    const w = await mountPanel()
    expect(links(w, 'reports')).toEqual(['/contributions/21', '/review/c/22'])
  })

  it('写回没开：不请求，这一栏是「写回未开启」的空态；数字里没有这一份', async () => {
    useSession().session = session({ writeback: { enabled: false, ready: false, reason: null }, can_write_any: false })
    const w = await mountPanel()
    expect(missingReports).not.toHaveBeenCalled()
    expect(col(w, 'reports').get('.emptystate').text()).toContain('写回未开启')
    expect(lastCount(w)).toBe(4) // 2 个目标 + 2 个够格的词
  })

  it('没有时是绿勾空态', async () => {
    missingReports.mockResolvedValue({ items: [] })
    const w = await mountPanel()
    expect(col(w, 'reports').get('.emptystate').text()).toContain('没有用户报的缺失')
  })

  it('这一栏取失败：另外两栏不受影响', async () => {
    missingReports.mockRejectedValueOnce(new ApiError(500, '库忙'))
    const w = await mountPanel()
    expect(col(w, 'reports').get('[role="alert"]').text()).toContain('库忙')
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(2)
    expect(w.find('tr[data-gap="1"]').exists()).toBe(true)
  })
})

describe('长清单与没亮出来的时候', () => {
  const many = (n: number) => Array.from({ length: n }, (_, i) => ({ target: `缺的${i + 1}`, count: 1, sources: [] }))

  it('没亮出来：不画清单，数字照报；亮出来才画', async () => {
    missingTargets.mockResolvedValue({ items: many(30) })
    const w = await mountPanel({ active: false })
    expect(w.findAll('tr')).toHaveLength(0)
    expect(lastCount(w)).toBeGreaterThanOrEqual(30)
    await w.setProps({ active: true })
    await flushPromises()
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(30)
  })

  it('被引用的不存在文档很多：先画 100 行，点「显示更多」再加', async () => {
    missingTargets.mockResolvedValue({ items: many(130) })
    const w = await mountPanel()
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(100)
    await btn(col(w, 'targets'), '显示更多（还有 30 条）').trigger('click')
    expect(col(w, 'targets').findAll('tbody tr')).toHaveLength(130)
  })
})
