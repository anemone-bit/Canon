import { describe, expect, it } from 'vitest'

import type { AuditFilters } from './activity'
import {
  appendPage,
  auditParams,
  channelColor,
  detailSummary,
  detailValue,
  failureRate,
  filtersFromQuery,
  filtersToQuery,
  fmtMs,
  fmtTs,
  sortUsers,
  stackDaily,
} from './activity'
import { TAG_OTHER, TAG_PALETTE } from './dashboard'
import type { AuditRow, UsageDay, UsageTotals, UsageUser } from '../types'

const EMPTY: AuditFilters = { actor: '', group: '', action: '', since: '', until: '', q: '' }

function row(id: number, over: Partial<AuditRow> = {}): AuditRow {
  return { id, ts: '2026-11-12T10:00:00+08:00', actor: 'henry', action: 'login', label: '登录', group: '登录', detail: {}, ...over }
}

function user(username: string, last_active: string | null, over: Partial<UsageUser> = {}): UsageUser {
  return { username, display_name: username, roles: [], status: 'active', last_active, calls: 0, by_channel: {}, tokens: 0, ...over }
}

describe('filtersFromQuery：地址栏 → 筛选', () => {
  it('六个键各取各的；没有的给空串', () => {
    expect(filtersFromQuery({})).toEqual(EMPTY)
    expect(
      filtersFromQuery({ tab: 'audit', actor: 'zhangsan', group: '登录', action: 'login_failed', since: '2026-11-01', until: '2026-11-12', q: '张三' }),
    ).toEqual({ actor: 'zhangsan', group: '登录', action: 'login_failed', since: '2026-11-01', until: '2026-11-12', q: '张三' })
  })

  it('认不出的值落回空串：数组、null、数字、undefined 都不要', () => {
    expect(filtersFromQuery({ actor: ['a', 'b'], group: null, action: 3, q: undefined })).toEqual(EMPTY)
  })

  it('日期格式不对（后端会 422）落回空串；合规的原样保留', () => {
    expect(filtersFromQuery({ since: '2026-1-1', until: 'yesterday' })).toEqual(EMPTY)
    expect(filtersFromQuery({ since: '2026-11-01T00:00:00' })).toEqual(EMPTY)
    expect(filtersFromQuery({ since: '2026-11-01' }).since).toBe('2026-11-01')
  })
})

describe('filtersToQuery：筛选 → 地址栏', () => {
  it('空值不写进地址栏；tab 由调用方加，这里不出现', () => {
    expect(filtersToQuery(EMPTY)).toEqual({})
    expect(filtersToQuery({ ...EMPTY, actor: 'zhangsan', q: '张三' })).toEqual({ actor: 'zhangsan', q: '张三' })
  })

  it('与 filtersFromQuery 互为逆运算', () => {
    const f: AuditFilters = { actor: 'a', group: '登录', action: 'login', since: '2026-11-01', until: '2026-11-12', q: 'x y' }
    expect(filtersFromQuery(filtersToQuery(f))).toEqual(f)
    expect(filtersToQuery(filtersFromQuery({}))).toEqual({})
  })
})

describe('auditParams：发给后端的参数', () => {
  it('空筛选只剩空的参数串；before 不给就不带', () => {
    expect(auditParams(EMPTY).toString()).toBe('')
    expect(auditParams(EMPTY, undefined).has('before')).toBe(false)
  })

  it('有值的才带；action 用 action 这个键（后端可重复，界面只选一个）', () => {
    const p = auditParams({ ...EMPTY, actor: 'zhangsan', group: '登录', action: 'login', since: '2026-11-01', until: '2026-11-12', q: '100%' }, 57)
    expect(p.get('actor')).toBe('zhangsan')
    expect(p.getAll('action')).toEqual(['login'])
    expect(p.get('group')).toBe('登录')
    expect(p.get('since')).toBe('2026-11-01')
    expect(p.get('until')).toBe('2026-11-12')
    expect(p.get('q')).toBe('100%')
    expect(p.get('before')).toBe('57')
  })

  it('before 为 0 也是合法的 id 边界，照样带上', () => {
    expect(auditParams(EMPTY, 0).get('before')).toBe('0')
  })
})

describe('appendPage：续页拼接', () => {
  it('把新页接在后面，保持顺序', () => {
    expect(appendPage([row(5), row(4)], [row(3), row(2)]).map((r) => r.id)).toEqual([5, 4, 3, 2])
  })

  it('按 id 去重：后端翻页之间有新行或重叠时不会出现重复行，先到的那条留着', () => {
    const old = row(4, { actor: 'old' })
    const out = appendPage([row(5), old], [row(4, { actor: 'new' }), row(3)])
    expect(out.map((r) => r.id)).toEqual([5, 4, 3])
    expect(out[1].actor).toBe('old')
  })

  it('空页、空表都不出错，也不改原数组', () => {
    const rows = [row(2)]
    expect(appendPage(rows, [])).toEqual(rows)
    expect(appendPage([], [row(1)]).map((r) => r.id)).toEqual([1])
    expect(appendPage([], [])).toEqual([])
    expect(rows).toHaveLength(1)
  })
})

describe('detailSummary：一行摘要', () => {
  it('前几个键值拼成一行，用 · 隔开', () => {
    expect(detailSummary({ user: 'zhangsan', roles: ['dev'] })).toBe('user=zhangsan · roles=dev')
  })

  it('默认最多三项，max 可调', () => {
    const d = { a: 1, b: 2, c: 3, d: 4 }
    expect(detailSummary(d)).toBe('a=1 · b=2 · c=3')
    expect(detailSummary(d, 2)).toBe('a=1 · b=2')
    expect(detailSummary(d, 10)).toBe('a=1 · b=2 · c=3 · d=4')
  })

  it('空对象给空串', () => {
    expect(detailSummary({})).toBe('')
  })

  it('值过长截到 40 字再加省略号；正好 40 字不截；按字符数算，汉字不会被劈半', () => {
    expect(detailSummary({ msg: 'x'.repeat(40) })).toBe(`msg=${'x'.repeat(40)}`)
    expect(detailSummary({ msg: 'x'.repeat(41) })).toBe(`msg=${'x'.repeat(40)}…`)
    expect(detailSummary({ msg: '字'.repeat(60) })).toBe(`msg=${'字'.repeat(40)}…`)
  })

  it('数组、对象、null、布尔都有稳妥的写法', () => {
    expect(detailSummary({ roles: ['dev', 'qa'], flag: true, none: null })).toBe('roles=dev,qa · flag=true · none=null')
    expect(detailSummary({ obj: { a: 1 } })).toBe('obj={"a":1}')
  })
})

describe('detailValue：展开行里的完整值', () => {
  it('字符串原样，不截断；其余用 JSON', () => {
    expect(detailValue('x'.repeat(100))).toBe('x'.repeat(100))
    expect(detailValue(['a', 'b'])).toBe('a,b')
    expect(detailValue({ a: [1] })).toBe('{"a":[1]}')
    expect(detailValue(0)).toBe('0')
    expect(detailValue(undefined)).toBe('')
  })
})

describe('fmtTs：时间列', () => {
  it('去掉 T 与时区尾巴，只留到秒', () => {
    expect(fmtTs('2026-11-12T14:03:22+08:00')).toBe('2026-11-12 14:03:22')
  })

  it('不是 ISO 串也不抛', () => {
    expect(fmtTs('')).toBe('')
    expect(fmtTs('昨天')).toBe('昨天')
  })
})

describe('sortUsers：人员表', () => {
  const users = [
    user('c', null),
    user('b', '2026-11-10'),
    user('a', '2026-11-12'),
    user('d', '2026-11-12'),
    user('e', null),
  ]

  it('最近活跃的在前，没用过的排最后，同一天按用户名', () => {
    expect(sortUsers(users, false).map((u) => u.username)).toEqual(['a', 'd', 'b', 'c', 'e'])
  })

  it('「只看没用过的」：只剩 last_active 为空的，按用户名', () => {
    expect(sortUsers(users, true).map((u) => u.username)).toEqual(['c', 'e'])
  })

  it('空表、全都用过：不抛；返回新数组，不改入参', () => {
    expect(sortUsers([], true)).toEqual([])
    expect(sortUsers([user('a', '2026-11-12')], true)).toEqual([])
    const input = [user('z', null), user('a', '2026-11-12')]
    sortUsers(input, false)
    expect(input.map((u) => u.username)).toEqual(['z', 'a'])
  })
})

describe('failureRate：被拒与出错占比', () => {
  const totals = (over: Partial<UsageTotals>): UsageTotals => ({
    active_users: 0, calls: 0, refused: 0, failed: 0, unauthenticated: 0, asks: 0, ...over,
  })

  it('(refused + failed) / calls，一位小数', () => {
    expect(failureRate(totals({ calls: 1234, refused: 20, failed: 3 }))).toBe('1.9%')
    expect(failureRate(totals({ calls: 4, refused: 1, failed: 0 }))).toBe('25.0%')
  })

  it('一次都没出错是 0.0%；全都出错是 100.0%', () => {
    expect(failureRate(totals({ calls: 10 }))).toBe('0.0%')
    expect(failureRate(totals({ calls: 10, refused: 6, failed: 4 }))).toBe('100.0%')
  })

  it('calls 为 0 不除零，写破折号', () => {
    expect(failureRate(totals({ calls: 0 }))).toBe('—')
    expect(failureRate(totals({ calls: 0, refused: 2 }))).toBe('—')
  })
})

describe('stackDaily：堆叠柱的几何', () => {
  const daily: UsageDay[] = [
    { day: '2026-11-10', by_channel: { 网页: 6, mcp: 2 } },
    { day: '2026-11-11', by_channel: { 网页: 2 } },
    { day: '2026-11-12', by_channel: {} },
  ]

  it('每天一项；按渠道顺序从底往上叠；全图共用一个刻度（最高的那天顶到 height）', () => {
    const bars = stackDaily(daily, ['网页', 'mcp'], 100)
    expect(bars.map((b) => [b.day, b.total])).toEqual([
      ['2026-11-10', 8],
      ['2026-11-11', 2],
      ['2026-11-12', 0],
    ])
    const [first, second] = bars
    // 网页 6/8 在底：高 75、顶边在 25；mcp 2/8 叠上去：高 25、顶边在 0
    expect(first.segments.map((s) => s.channel)).toEqual(['网页', 'mcp'])
    expect(first.segments[0].h).toBeCloseTo(75)
    expect(first.segments[0].y).toBeCloseTo(25)
    expect(first.segments[0].n).toBe(6)
    expect(first.segments[1].h).toBeCloseTo(25)
    expect(first.segments[1].y).toBeCloseTo(0)
    // 第二天只有网页 2：同一个刻度，高 25，贴底
    expect(second.segments).toHaveLength(1)
    expect(second.segments[0].h).toBeCloseTo(25)
    expect(second.segments[0].y).toBeCloseTo(75)
  })

  it('没数据的天、次数为 0 的渠道、不在渠道表里的渠道，都不出段', () => {
    const bars = stackDaily(
      [{ day: 'a', by_channel: { 网页: 3, mcp: 0, 别的: 9 } }, { day: 'b', by_channel: {} }],
      ['网页', 'mcp'],
      60,
    )
    expect(bars[0].segments.map((s) => s.channel)).toEqual(['网页'])
    expect(bars[0].total).toBe(3)
    expect(bars[1].segments).toEqual([])
  })

  it('全是 0 不除零；空数组给空数组', () => {
    expect(stackDaily([{ day: 'a', by_channel: {} }], ['网页'], 80)).toEqual([{ day: 'a', total: 0, segments: [] }])
    expect(stackDaily([], ['网页'], 80)).toEqual([])
  })

  it('非 0 的段至少 2 个单位高，量级悬殊也看得见；叠出来的总高不超过 height', () => {
    const bars = stackDaily(
      [{ day: 'big', by_channel: { 网页: 1000, mcp: 1 } }, { day: 'small', by_channel: { mcp: 1 } }],
      ['网页', 'mcp'],
      100,
    )
    for (const bar of bars) {
      for (const seg of bar.segments) expect(seg.h).toBeGreaterThanOrEqual(1.9)
      const top = Math.min(...bar.segments.map((s) => s.y))
      const bottom = Math.max(...bar.segments.map((s) => s.y + s.h))
      expect(top).toBeGreaterThanOrEqual(-1e-9)
      expect(bottom).toBeCloseTo(100)
    }
    // 最高的那天顶边贴着图顶
    expect(Math.min(...bars[0].segments.map((s) => s.y))).toBeCloseTo(0)
  })

  it('每一段都贴着下一段：y + h 等于下面那段的 y', () => {
    const [bar] = stackDaily([{ day: 'a', by_channel: { 网页: 5, mcp: 3, 问答: 2 } }], ['网页', 'mcp', '问答'], 100)
    expect(bar.segments[0].y + bar.segments[0].h).toBeCloseTo(100)
    expect(bar.segments[1].y + bar.segments[1].h).toBeCloseTo(bar.segments[0].y)
    expect(bar.segments[2].y + bar.segments[2].h).toBeCloseTo(bar.segments[1].y)
  })
})

describe('channelColor：渠道配色', () => {
  it('四个常见渠道固定一色（color follows the entity）：不因这次区间里出现了哪几个渠道而变', () => {
    expect(channelColor('网页', ['网页', 'mcp'])).toBe(TAG_PALETTE[0])
    expect(channelColor('网页', ['mcp', '网页'])).toBe(TAG_PALETTE[0])
    expect(channelColor('mcp', ['mcp'])).toBe(TAG_PALETTE[1])
    expect(channelColor('问答', ['问答'])).toBe(TAG_PALETTE[2])
    expect(channelColor('git', ['git'])).toBe(TAG_PALETTE[3])
  })

  it('Lark 也固定一色，排在 git 后面：前四个渠道的颜色一个都没动，Lark 不与它们撞色', () => {
    expect(channelColor('Lark', ['Lark'])).toBe(TAG_PALETTE[4])
    expect(channelColor('Lark', ['网页', 'mcp', 'Lark'])).toBe(TAG_PALETTE[4])
    // 不因别的渠道排在它前面而挪色
    expect(channelColor('Lark', ['x1', 'x2', 'Lark'])).toBe(TAG_PALETTE[4])
    expect(channelColor('Lark', ['Lark', 'x1', 'mcp'])).toBe(TAG_PALETTE[4])
    const fixed = ['网页', 'mcp', '问答', 'git', 'Lark'].map((c) => channelColor(c, ['网页', 'mcp', '问答', 'git', 'Lark']))
    expect(new Set(fixed).size).toBe(5)
  })

  it('别的渠道按出现顺序接着往后发，不与上面五个撞色；发完了落到「其他」灰', () => {
    const channels = ['网页', 'x1', 'x2', 'x3', 'x4', 'Lark']
    expect(channelColor('x1', channels)).toBe(TAG_PALETTE[5])
    expect(channelColor('x3', channels)).toBe(TAG_PALETTE[7])
    expect(channelColor('x4', channels)).toBe(TAG_OTHER)
  })
})

describe('fmtMs：平均耗时', () => {
  it('不到一秒写毫秒，一秒以上写秒；0 表示没有耗时数据', () => {
    expect(fmtMs(42)).toBe('42 ms')
    expect(fmtMs(999)).toBe('999 ms')
    expect(fmtMs(1000)).toBe('1.0 s')
    expect(fmtMs(1840)).toBe('1.8 s')
    expect(fmtMs(0)).toBe('—')
  })
})
