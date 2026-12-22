import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const adminAudit = vi.hoisted(() => vi.fn())
const adminAuditFacets = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, adminAudit, adminAuditFacets } }
})

import { ApiError } from '../../api'
import { useToast } from '../../stores/toast'
import type { AuditFacets, AuditPage, AuditRow } from '../../types'
import AuditLog from './AuditLog.vue'

function facets(): AuditFacets {
  return {
    groups: [
      { group: '登录', actions: [{ action: 'login', label: '登录' }, { action: 'login_failed', label: '登录失败' }] },
      { group: '账号与权限', actions: [{ action: 'user_create', label: '建账号' }, { action: 'user_roles', label: '改账号角色' }] },
    ],
    actors: ['henry', 'zhangsan'],
    total: 1234,
    earliest: '2026-10-01',
  }
}

function row(id: number, over: Partial<AuditRow> = {}): AuditRow {
  return {
    id,
    ts: '2026-11-12T14:03:22+08:00',
    actor: 'henry',
    action: 'user_roles',
    label: '改账号角色',
    group: '账号与权限',
    detail: { user: 'zhangsan', roles: ['dev'] },
    ...over,
  }
}

function page(rows: AuditRow[], over: Partial<AuditPage> = {}): AuditPage {
  return { rows, next_before: null, defaulted_since: null, ...over }
}

const Blank = defineComponent({ render: () => h('div') })
let wrapper: VueWrapper | null = null

async function mountAt(path = '/admin/activity?tab=audit') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/activity', name: 'activity', component: Blank },
      { path: '/search', name: 'search', component: Blank },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(AuditLog, { attachTo: document.body, global: { plugins: [router] } })
  await flushPromises()
  return { w: wrapper, router }
}

/** 第 n 次（从 0 起）发给后端的参数。 */
const params = (n: number) => (adminAudit.mock.calls[n][0] as URLSearchParams)
const lastParams = () => params(adminAudit.mock.calls.length - 1)
const sel = (w: VueWrapper, label: string) => w.get(`select[aria-label="${label}"]`)
const dataRows = (w: VueWrapper) => w.findAll('tr.auditrow')

beforeEach(() => {
  setActivePinia(createPinia())
  adminAudit.mockReset()
  adminAuditFacets.mockReset()
  adminAudit.mockResolvedValue(page([row(3), row(2, { actor: 'zhangsan', action: 'login', label: '登录', group: '登录', detail: {} }), row(1)]))
  adminAuditFacets.mockResolvedValue(facets())
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('审计流水：表格与页头', () => {
  it('进来拉 facets 与第一页（不带任何参数）；页头写「共 N 条，最早 …」', async () => {
    const { w } = await mountAt()
    expect(adminAuditFacets).toHaveBeenCalledTimes(1)
    expect(adminAudit).toHaveBeenCalledTimes(1)
    expect(params(0).toString()).toBe('')
    expect(w.get('.auditmeta').text()).toBe('共 1,234 条，最早 2026-10-01')
  })

  it('四列：时间、人、动作、摘要；动作写中文名、原名放 title；摘要是 detail 前几项', async () => {
    const { w } = await mountAt()
    expect(w.findAll('table.audit th').map((t) => t.text())).toEqual(['时间', '人', '动作', '摘要'])
    const first = dataRows(w)[0].findAll('td')
    expect(first[0].text()).toBe('2026-11-12 14:03:22')
    expect(first[1].text()).toBe('henry')
    expect(first[2].text()).toBe('改账号角色')
    expect(first[2].get('.act').attributes('title')).toBe('user_roles')
    expect(first[3].text()).toBe('user=zhangsan · roles=dev')
    expect(dataRows(w)).toHaveLength(3)
  })

  it('没有记录：说一句，不画空表', async () => {
    adminAudit.mockResolvedValue(page([]))
    const { w } = await mountAt()
    expect(w.find('table.audit').exists()).toBe(false)
    expect(w.get('.emptystate').text()).toContain('没有符合条件的记录')
  })

  it('facets 里没有最早日期（库里一行审计都没有）：只写总数', async () => {
    adminAuditFacets.mockResolvedValue({ ...facets(), total: 0, earliest: null })
    const { w } = await mountAt()
    expect(w.get('.auditmeta').text()).toBe('共 0 条')
  })

  it('第一页拉失败：错误提示加重试，重试再拉', async () => {
    adminAudit.mockReset()
    adminAudit.mockRejectedValueOnce(new ApiError(422, '日期格式不对')).mockResolvedValue(page([row(1)]))
    const { w } = await mountAt()
    expect(w.get('[role="alert"]').text()).toContain('日期格式不对')
    await w.findAll('button').find((b) => b.text().includes('重试'))!.trigger('click')
    await flushPromises()
    expect(adminAudit).toHaveBeenCalledTimes(2)
    expect(dataRows(w)).toHaveLength(1)
  })
})

describe('审计流水：展开一行看 detail 的全部键值', () => {
  it('点一行展开、再点收起；展开的是完整值，不截断', async () => {
    const long = '很长的说明'.repeat(20)
    adminAudit.mockResolvedValue(page([row(9, { detail: { user: 'zhangsan', roles: ['dev', 'qa'], note: long, ok: true, extra: { a: 1 } } })]))
    const { w } = await mountAt()
    expect(w.find('tr.detailrow').exists()).toBe(false)
    expect(dataRows(w)[0].get('button.rowbtn').attributes('aria-expanded')).toBe('false')
    await dataRows(w)[0].trigger('click')
    const dl = w.get('tr.detailrow dl')
    expect(dl.findAll('dt').map((d) => d.text())).toEqual(['user', 'roles', 'note', 'ok', 'extra'])
    expect(dl.findAll('dd').map((d) => d.text())).toEqual(['zhangsan', 'dev,qa', long, 'true', '{"a":1}'])
    expect(dataRows(w)[0].get('button.rowbtn').attributes('aria-expanded')).toBe('true')
    await dataRows(w)[0].trigger('click')
    expect(w.find('tr.detailrow').exists()).toBe(false)
  })

  it('键盘：行首的按钮就是真按钮，点它同样展开（点击冒泡到行上，只切换一次）', async () => {
    const { w } = await mountAt()
    await dataRows(w)[1].get('button.rowbtn').trigger('click')
    expect(w.findAll('tr.detailrow')).toHaveLength(1)
  })

  it('detail 是空对象的行：展开说「没有更多内容」', async () => {
    const { w } = await mountAt()
    await dataRows(w)[1].trigger('click')
    expect(w.get('tr.detailrow').text()).toContain('没有更多内容')
  })
})

describe('审计流水：筛选 → 带参数重查，并写回地址栏', () => {
  it('选人：请求带 actor；地址栏变成 ?tab=audit&actor=…；只多拉一次（写回地址栏不会再触发一轮）', async () => {
    const { w, router } = await mountAt()
    await sel(w, '人').setValue('zhangsan')
    await flushPromises()
    expect(adminAudit).toHaveBeenCalledTimes(2)
    expect(lastParams().get('actor')).toBe('zhangsan')
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit', actor: 'zhangsan' })
    expect(router.currentRoute.value.path).toBe('/admin/activity')
  })

  it('人的下拉来自 facets.actors，首项「全部人」；选回去就把参数与地址栏里的 actor 去掉', async () => {
    const { w, router } = await mountAt()
    expect(sel(w, '人').findAll('option').map((o) => o.text())).toEqual(['全部人', 'henry', 'zhangsan'])
    await sel(w, '人').setValue('henry')
    await flushPromises()
    await sel(w, '人').setValue('')
    await flushPromises()
    expect(lastParams().has('actor')).toBe(false)
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit' })
  })

  it('分组 → 动作：动作下拉只列这个分组里的；选了动作请求带 group 与 action', async () => {
    const { w } = await mountAt()
    expect(sel(w, '动作').findAll('option').map((o) => o.text())).toEqual(['全部动作', '登录', '登录失败', '建账号', '改账号角色'])
    await sel(w, '分组').setValue('登录')
    await flushPromises()
    expect(lastParams().get('group')).toBe('登录')
    expect(sel(w, '动作').findAll('option').map((o) => o.text())).toEqual(['全部动作', '登录', '登录失败'])
    await sel(w, '动作').setValue('login_failed')
    await flushPromises()
    expect(lastParams().get('group')).toBe('登录')
    expect(lastParams().getAll('action')).toEqual(['login_failed'])
  })

  it('换分组时，已选的动作不在新分组里就清掉（一次换分组只发一次请求）', async () => {
    const { w, router } = await mountAt('/admin/activity?tab=audit&group=%E7%99%BB%E5%BD%95&action=login_failed')
    expect((sel(w, '动作').element as HTMLSelectElement).value).toBe('login_failed')
    const before = adminAudit.mock.calls.length
    await sel(w, '分组').setValue('账号与权限')
    await flushPromises()
    expect(adminAudit.mock.calls.length).toBe(before + 1)
    expect(lastParams().has('action')).toBe(false)
    expect(lastParams().get('group')).toBe('账号与权限')
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit', group: '账号与权限' })
  })

  it('起止日期（type=date）与关键字：请求带 since / until / q', async () => {
    const { w, router } = await mountAt()
    await w.get('input[type="date"][aria-label="起始日期"]').setValue('2026-11-01')
    await w.get('input[type="date"][aria-label="截止日期"]').setValue('2026-11-12')
    await w.get('input[aria-label="关键字"]').setValue('100%')
    await flushPromises()
    const p = lastParams()
    expect([p.get('since'), p.get('until'), p.get('q')]).toEqual(['2026-11-01', '2026-11-12', '100%'])
    expect(router.currentRoute.value.query).toEqual({ tab: 'audit', since: '2026-11-01', until: '2026-11-12', q: '100%' })
  })

  it('关键字只在提交（回车 / 离开输入框）时才查——q 是不走索引的子串扫描，不能每敲一个字查一次', async () => {
    const { w } = await mountAt()
    const before = adminAudit.mock.calls.length
    const input = w.get('input[aria-label="关键字"]')
    ;(input.element as HTMLInputElement).value = '张'
    await input.trigger('input')
    await flushPromises()
    expect(adminAudit.mock.calls.length).toBe(before)
    await input.trigger('change')
    await flushPromises()
    expect(adminAudit.mock.calls.length).toBe(before + 1)
    expect(lastParams().get('q')).toBe('张')
  })

  it('改筛选会收起已展开的行，不带着旧结果的展开状态', async () => {
    const { w } = await mountAt()
    await dataRows(w)[0].trigger('click')
    expect(w.find('tr.detailrow').exists()).toBe(true)
    await sel(w, '人').setValue('zhangsan')
    await flushPromises()
    expect(w.find('tr.detailrow').exists()).toBe(false)
  })

  it('慢的旧请求晚到不覆盖新的结果', async () => {
    adminAudit.mockReset()
    let resolveOld!: (p: AuditPage) => void
    adminAudit.mockReturnValueOnce(new Promise<AuditPage>((r) => (resolveOld = r)))
    adminAudit.mockResolvedValueOnce(page([row(50, { actor: 'zhangsan' })]))
    const { w } = await mountAt()
    await sel(w, '人').setValue('zhangsan')
    await flushPromises()
    expect(dataRows(w)).toHaveLength(1)
    resolveOld(page([row(7), row(6)]))
    await flushPromises()
    expect(dataRows(w).map((r) => r.findAll('td')[1].text())).toEqual(['zhangsan'])
  })
})

describe('审计流水：地址栏就是筛选（链接可以转发）', () => {
  it('带着筛选的链接直接打开：第一次请求就带上，控件也回显', async () => {
    const { w } = await mountAt('/admin/activity?tab=audit&actor=zhangsan&since=2026-11-01&q=%E5%BC%A0')
    expect(adminAudit).toHaveBeenCalledTimes(1)
    expect(params(0).get('actor')).toBe('zhangsan')
    expect(params(0).get('since')).toBe('2026-11-01')
    expect(params(0).get('q')).toBe('张')
    expect((sel(w, '人').element as HTMLSelectElement).value).toBe('zhangsan')
    expect((w.get('input[aria-label="起始日期"]').element as HTMLInputElement).value).toBe('2026-11-01')
    expect((w.get('input[aria-label="关键字"]').element as HTMLInputElement).value).toBe('张')
  })

  it('认不出的值被丢掉：坏日期不会发给后端；不在词表里的分组落回「全部」', async () => {
    const { w } = await mountAt('/admin/activity?tab=audit&since=yesterday&group=%E4%B9%B1%E5%86%99')
    expect(adminAudit.mock.calls.length).toBeGreaterThanOrEqual(1)
    for (const [p] of adminAudit.mock.calls) {
      expect((p as URLSearchParams).has('since')).toBe(false)
    }
    expect(lastParams().has('group')).toBe(false)
    expect((sel(w, '分组').element as HTMLSelectElement).value).toBe('')
  })

  it('facets 里没有的人或动作（已删账号、老版本写的动作）也能带着查：下拉里补一项', async () => {
    const { w } = await mountAt('/admin/activity?tab=audit&actor=ghost&action=legacy_thing')
    expect(params(0).get('actor')).toBe('ghost')
    expect(sel(w, '人').findAll('option').map((o) => o.text())).toContain('ghost')
    expect(sel(w, '动作').findAll('option').map((o) => o.text())).toContain('legacy_thing')
    expect((sel(w, '人').element as HTMLSelectElement).value).toBe('ghost')
  })

  it('别处导航过来改了地址栏（比如人员表点人名）：筛选跟着变、重查一次', async () => {
    const { w, router } = await mountAt()
    await router.push('/admin/activity?tab=audit&actor=zhangsan')
    await flushPromises()
    expect(adminAudit).toHaveBeenCalledTimes(2)
    expect(lastParams().get('actor')).toBe('zhangsan')
    expect((sel(w, '人').element as HTMLSelectElement).value).toBe('zhangsan')
  })

  it('离开本页（导航到别的路由）不触发查询', async () => {
    const { router } = await mountAt('/admin/activity?tab=audit&actor=zhangsan')
    await router.push('/search?q=abc')
    await flushPromises()
    expect(adminAudit).toHaveBeenCalledTimes(1)
  })
})

describe('审计流水：只按关键字查时的默认区间提示', () => {
  it('defaulted_since 非空：表上方提示，写明起始日期', async () => {
    adminAudit.mockResolvedValue(page([row(1)], { defaulted_since: '2026-10-13' }))
    const { w } = await mountAt('/admin/activity?tab=audit&q=zhangsan')
    expect(w.get('.defaulted').text()).toBe('只按关键字查时默认看最近 30 天（自 2026-10-13）')
    expect(w.get('.defaulted').element.compareDocumentPosition(w.get('table.audit').element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('为空：没有这条提示', async () => {
    const { w } = await mountAt()
    expect(w.find('.defaulted').exists()).toBe(false)
  })

  it('没有结果时提示也在（解释为什么只看了 30 天）', async () => {
    adminAudit.mockResolvedValue(page([], { defaulted_since: '2026-10-13' }))
    const { w } = await mountAt('/admin/activity?tab=audit&q=nobody')
    expect(w.get('.defaulted').text()).toContain('自 2026-10-13')
  })
})

describe('审计流水：「更早的」续页', () => {
  it('next_before 为空：不显示按钮', async () => {
    const { w } = await mountAt()
    expect(w.find('button.more').exists()).toBe(false)
  })

  it('有 next_before：点一下把第二页拼在后面，请求带 before 与当前筛选；拿到最后一页后按钮消失', async () => {
    adminAudit.mockReset()
    adminAudit
      .mockResolvedValueOnce(page([row(5), row(4)], { next_before: 4 }))
      .mockResolvedValueOnce(page([row(4), row(3)], { next_before: 3 }))
      .mockResolvedValueOnce(page([row(2)], { next_before: null }))
    const { w } = await mountAt('/admin/activity?tab=audit&actor=henry')
    expect(w.get('button.more').text()).toBe('更早的')

    await w.get('button.more').trigger('click')
    await flushPromises()
    expect(params(1).get('before')).toBe('4')
    expect(params(1).get('actor')).toBe('henry')
    // row(4) 在两页里重叠：按 id 去重
    expect(dataRows(w)).toHaveLength(3)
    expect(w.findAll('tr.auditrow').map((r) => r.attributes('data-id'))).toEqual(['5', '4', '3'])

    await w.get('button.more').trigger('click')
    await flushPromises()
    expect(params(2).get('before')).toBe('3')
    expect(dataRows(w)).toHaveLength(4)
    expect(w.find('button.more').exists()).toBe(false)
  })

  it('续页时已展开的行保持展开；续页失败：报一条提示，已有的行与按钮都还在', async () => {
    adminAudit.mockReset()
    adminAudit
      .mockResolvedValueOnce(page([row(5), row(4)], { next_before: 4 }))
      .mockRejectedValueOnce(new ApiError(500, '后端挂了'))
    const { w } = await mountAt()
    await dataRows(w)[0].trigger('click')
    await w.get('button.more').trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => t.text)).toEqual(['后端挂了'])
    expect(dataRows(w)).toHaveLength(2)
    expect(w.find('tr.detailrow').exists()).toBe(true)
    expect(w.find('button.more').exists()).toBe(true)
    expect((w.get('button.more').element as HTMLButtonElement).disabled).toBe(false)
  })

  it('续页进行中按钮禁用，不会连点发两次', async () => {
    adminAudit.mockReset()
    let resolve!: (p: AuditPage) => void
    adminAudit
      .mockResolvedValueOnce(page([row(5)], { next_before: 5 }))
      .mockReturnValueOnce(new Promise<AuditPage>((r) => (resolve = r)))
    const { w } = await mountAt()
    await w.get('button.more').trigger('click')
    expect((w.get('button.more').element as HTMLButtonElement).disabled).toBe(true)
    await w.get('button.more').trigger('click')
    expect(adminAudit).toHaveBeenCalledTimes(2)
    resolve(page([row(4)]))
    await flushPromises()
    expect(dataRows(w)).toHaveLength(2)
  })
})
