import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const adminUsage = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, adminUsage } }
})

import { ApiError } from '../../api'
import { TAG_PALETTE } from '../../lib/dashboard'
import type { UsageBoard as UsageBoardData } from '../../types'
import UsageBoard from './UsageBoard.vue'

function board(over: Partial<UsageBoardData> = {}): UsageBoardData {
  return {
    days: 30,
    since: '2026-10-14',
    until: '2026-11-12',
    tracking_since: '2026-11-01',
    totals: { active_users: 5, calls: 1234, refused: 20, failed: 3, unauthenticated: 7, asks: 41 },
    channels: ['网页', 'mcp'],
    daily: [
      { day: '2026-11-11', by_channel: { 网页: 10, mcp: 2 } },
      { day: '2026-11-12', by_channel: { 网页: 4 } },
    ],
    users: [
      { username: 'wangwu', display_name: 'wangwu', roles: [], status: 'disabled', last_active: null, calls: 0, by_channel: {}, tokens: 0 },
      { username: 'zhangsan', display_name: '张三', roles: ['dev'], status: 'active', last_active: '2026-11-12', calls: 80, by_channel: { 网页: 70, mcp: 10 }, tokens: 1 },
      { username: 'lisi', display_name: 'lisi', roles: ['qa', 'dev'], status: 'active', last_active: '2026-11-05', calls: 5, by_channel: { 网页: 5 }, tokens: 0 },
      { username: 'zhao liu', display_name: 'zhao liu', roles: [], status: 'active', last_active: null, calls: 0, by_channel: {}, tokens: 2 },
    ],
    tools: [
      { channel: 'mcp', what: 'search_kb', n: 300, refused: 2, failed: 1, avg_ms: 42 },
      { channel: '网页', what: '读文档', n: 150, refused: 0, failed: 0, avg_ms: 1840 },
    ],
    docs: [{ basename: 'crm-Customer', title: '客户接口', dir: 'program/apis/crm', n: 57 }],
    ...over,
  }
}

const Blank = defineComponent({ render: () => h('div') })
let wrapper: VueWrapper | null = null

async function mountBoard() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/activity', name: 'activity', component: Blank },
      { path: '/doc/:basename(.*)', name: 'doc', component: Blank },
    ],
  })
  await router.push('/admin/activity')
  await router.isReady()
  wrapper = mount(UsageBoard, { attachTo: document.body, global: { plugins: [router] } })
  await flushPromises()
  return wrapper
}

const range = (w: VueWrapper, label: string) => w.findAll('.seg [role="tab"]').find((t) => t.text() === label)!
const tiles = (w: VueWrapper) => w.findAll('.stats .stat').map((t) => [t.get('.label').text(), t.get('.num').text()])
const userNames = (w: VueWrapper) => w.findAll('table.users tbody tr').map((r) => r.get('.uname').text())

beforeEach(() => {
  setActivePinia(createPinia())
  adminUsage.mockReset()
  adminUsage.mockResolvedValue(board())
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('使用概况：区间', () => {
  it('进来先拉 30 天；三个区间用分段控件，当前是 30 天', async () => {
    const w = await mountBoard()
    expect(adminUsage).toHaveBeenCalledTimes(1)
    expect(adminUsage).toHaveBeenCalledWith(30)
    expect(w.findAll('.seg [role="tab"]').map((t) => t.text())).toEqual(['7 天', '30 天', '90 天'])
    expect(range(w, '30 天').attributes('aria-selected')).toBe('true')
  })

  it('切区间重新请求；等新数据回来之前旧数据留着，分段控件不被骨架屏换掉', async () => {
    const w = await mountBoard()
    let resolve!: (b: UsageBoardData) => void
    adminUsage.mockReturnValueOnce(new Promise<UsageBoardData>((r) => (resolve = r)))
    await range(w, '7 天').trigger('click')
    expect(adminUsage).toHaveBeenLastCalledWith(7)
    expect(range(w, '7 天').attributes('aria-selected')).toBe('true')
    expect(w.find('.stats').exists()).toBe(true)
    resolve(board({ days: 7, totals: { ...board().totals, calls: 99 } }))
    await flushPromises()
    expect(tiles(w)[1]).toEqual(['总调用次数', '99'])
    await range(w, '90 天').trigger('click')
    expect(adminUsage).toHaveBeenLastCalledWith(90)
    expect(adminUsage).toHaveBeenCalledTimes(3)
  })

  it('请求失败：给错误提示和重试，重试再拉一次', async () => {
    adminUsage.mockReset()
    adminUsage.mockRejectedValueOnce(new ApiError(500, '后端挂了')).mockResolvedValue(board())
    const w = await mountBoard()
    expect(w.get('[role="alert"]').text()).toContain('后端挂了')
    await w.findAll('button').find((b) => b.text().includes('重试'))!.trigger('click')
    await flushPromises()
    expect(adminUsage).toHaveBeenCalledTimes(2)
    expect(w.find('[role="alert"]').exists()).toBe(false)
    expect(w.find('.stats').exists()).toBe(true)
  })
})

describe('使用概况：四个数字块', () => {
  it('活跃人数、总调用次数、被拒与出错占比、问答次数', async () => {
    const w = await mountBoard()
    expect(tiles(w)).toEqual([
      ['活跃人数', '5'],
      ['总调用次数', '1,234'],
      ['被拒与出错占比', '1.9%'],
      ['问答次数', '41'],
    ])
  })

  it('占比那块把被拒、出错各多少写在下面；一次调用都没有时占比是破折号（该状态由空态接管，这里只验算法落点）', async () => {
    const w = await mountBoard()
    expect(w.findAll('.stats .stat')[2].get('.sub').text()).toBe('被拒 20 · 出错 3')
  })
})

describe('使用概况：空态', () => {
  const TEXT = '使用统计从本版本上线那一刻开始累积，没有历史。审计流水有全部历史，可以到『审计流水』页签查。'

  it('tracking_since 为 null：只说这句话，不画数字块、趋势、各表', async () => {
    adminUsage.mockResolvedValue(board({ tracking_since: null, totals: { ...board().totals, calls: 0 } }))
    const w = await mountBoard()
    expect(w.get('.emptystate').text()).toContain(TEXT)
    for (const sel of ['.stats', 'svg.chart', 'table.users', '.tools', '.docs']) expect(w.find(sel).exists()).toBe(false)
    // 区间切换还在：用户可以换个区间试试
    expect(w.findAll('.seg [role="tab"]')).toHaveLength(3)
  })

  it('已经开始统计、但这个区间里 calls 为 0：同一句空态', async () => {
    adminUsage.mockResolvedValue(board({ totals: { ...board().totals, calls: 0 } }))
    const w = await mountBoard()
    expect(w.get('.emptystate').text()).toContain(TEXT)
    expect(w.find('.stats').exists()).toBe(false)
  })

  it('有数据时没有空态', async () => {
    expect((await mountBoard()).find('.emptystate').exists()).toBe(false)
  })
})

describe('使用概况：每日趋势', () => {
  it('趋势图收到每日数据与渠道表', async () => {
    const w = await mountBoard()
    expect(w.findAll('svg.chart g.day')).toHaveLength(2)
    expect(w.findAll('ul.legend li').map((li) => [li.get('.name').text(), li.get('.n').text()])).toEqual([
      ['网页', '14 次'],
      ['mcp', '2 次'],
    ])
  })
})

describe('使用概况：Lark 渠道（机器人问答）', () => {
  it('channels 里带 Lark：图例、趋势表头、人员表的渠道分布、工具排行里都原样出现「Lark」，问答次数那块不改名', async () => {
    adminUsage.mockResolvedValue(
      board({
        channels: ['网页', 'mcp', 'Lark'],
        daily: [{ day: '2026-11-12', by_channel: { 网页: 4, Lark: 6 } }],
        users: [
          { username: 'zhangsan', display_name: '张三', roles: ['dev'], status: 'active', last_active: '2026-11-12', calls: 10, by_channel: { 网页: 4, Lark: 6 }, tokens: 1 },
        ],
        tools: [{ channel: 'Lark', what: '问答提问', n: 6, refused: 0, failed: 0, avg_ms: 900 }],
      }),
    )
    const w = await mountBoard()
    expect(w.findAll('ul.legend li').map((li) => [li.get('.name').text(), li.get('.n').text()])).toEqual([
      ['网页', '4 次'],
      ['mcp', '0 次'],
      ['Lark', '6 次'],
    ])
    // 柱上 Lark 那一段用它自己固定的一色，不与网页撞
    expect(w.findAll('svg.chart rect.seg').map((r) => r.attributes('fill'))).toEqual([TAG_PALETTE[0], TAG_PALETTE[4]])
    expect(w.findAll('table.sr-only th[scope="col"]').map((th) => th.text())).toEqual(['日期', '网页', 'mcp', 'Lark'])
    expect(w.get('table.users tbody tr').text()).toContain('Lark 6')
    expect(w.get('.tools tbody tr .tagchip').text()).toBe('Lark')
    expect(tiles(w)[3]).toEqual(['问答次数', '41'])
  })
})

describe('使用概况：人员表', () => {
  it('默认最近活跃的在前，没用过的排后面；每行写显示名、角色、最近活跃、次数、token', async () => {
    const w = await mountBoard()
    expect(userNames(w)).toEqual(['zhangsan', 'lisi', 'wangwu', 'zhao liu'])
    const first = w.findAll('table.users tbody tr')[0]
    expect(first.text()).toContain('张三')
    expect(first.text()).toContain('dev')
    expect(first.text()).toContain('2026-11-12')
    expect(first.text()).toContain('80')
    expect(first.text()).toContain('网页 70')
    const idle = w.findAll('table.users tbody tr')[2]
    expect(idle.text()).toContain('没用过')
    expect(idle.text()).toContain('已停用')
  })

  it('「只看没用过的」：只剩 last_active 为空的人，关掉又回来', async () => {
    const w = await mountBoard()
    const box = w.get('label.idle input[type="checkbox"]')
    await box.setValue(true)
    expect(userNames(w)).toEqual(['wangwu', 'zhao liu'])
    await box.setValue(false)
    expect(userNames(w)).toHaveLength(4)
  })

  it('全都用过时打开「只看没用过的」：说一句，不留空表', async () => {
    adminUsage.mockResolvedValue(board({ users: board().users.slice(1, 3) }))
    const w = await mountBoard()
    await w.get('label.idle input').setValue(true)
    expect(w.find('table.users').exists()).toBe(false)
    expect(w.get('.people').text()).toContain('每个人都用过')
  })

  it('点用户名跳到审计流水并带上 actor：/admin/activity?tab=audit&actor=<用户名>；用户名里的特殊字符要转义', async () => {
    const w = await mountBoard()
    const links = w.findAll('table.users a.uname')
    expect(links[0].attributes('href')).toBe('/admin/activity?tab=audit&actor=zhangsan')
    const spaced = links.find((a) => a.text() === 'zhao liu')!
    // 空格在地址里怎么编码是 vue-router 的事（+ 或 %20），解出来必须还是原名
    const url = new URL(spaced.attributes('href')!, 'http://x')
    expect(url.pathname).toBe('/admin/activity')
    expect([url.searchParams.get('tab'), url.searchParams.get('actor')]).toEqual(['audit', 'zhao liu'])
  })
})

describe('使用概况：工具排行', () => {
  it('每行：渠道、做了什么、次数条、被拒、出错、平均耗时；条长按最大次数归一', async () => {
    const w = await mountBoard()
    const rows = w.findAll('.tools tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('mcp')
    expect(rows[0].text()).toContain('search_kb')
    expect(rows[0].get('.bar > i').attributes('style')).toContain('width: 100%')
    expect(rows[1].get('.bar > i').attributes('style')).toContain('width: 50%')
    expect(rows[0].get('td .tagchip').text()).toBe('mcp')
    expect(rows[0].get('td .what').text()).toBe('search_kb')
    expect(rows[0].findAll('td').slice(1).map((td) => td.text())).toEqual(['300', '2', '1', '42 ms'])
    expect(rows[1].findAll('td')[4].text()).toBe('1.8 s')
  })

  it('被拒、出错大于 0 才上色；为 0 不吓人', async () => {
    const rows = (await mountBoard()).findAll('.tools tbody tr')
    expect(rows[0].findAll('td')[2].classes()).toContain('warn')
    expect(rows[0].findAll('td')[3].classes()).toContain('bad')
    expect(rows[1].findAll('td')[2].classes()).not.toContain('warn')
    expect(rows[1].findAll('td')[3].classes()).not.toContain('bad')
  })
})

describe('使用概况：热门文档', () => {
  it('点标题进文档页 /doc/<basename>；旁边写目录与次数', async () => {
    const w = await mountBoard()
    const link = w.get('.docs li a')
    expect(link.text()).toBe('客户接口')
    expect(link.attributes('href')).toBe('/doc/crm-Customer')
    expect(w.get('.docs li').text()).toContain('program/apis/crm')
    expect(w.get('.docs li').text()).toContain('57')
  })

  it('没有可见的热门文档：说一句', async () => {
    adminUsage.mockResolvedValue(board({ docs: [] }))
    expect((await mountBoard()).get('.docs').text()).toContain('这段时间没有文档被读过')
  })
})
