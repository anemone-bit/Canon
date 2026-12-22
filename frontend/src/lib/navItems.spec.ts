import { describe, expect, it } from 'vitest'

import { router } from '../router'
import type { Session } from '../types'
import { navAriaLabel, navGroups } from './navItems'

type S = Pick<Session, 'is_admin' | 'writeback' | 'can_write_any' | 'counts' | 'skills'>

const ON = { enabled: true, ready: true, reason: null }
const OFF = { ...ON, enabled: false }
const BASE = ['home', 'search', 'ask', 'graph', 'health', 'tokens']

const keys = (groups: ReturnType<typeof navGroups>) => groups.flatMap((g) => g.items.map((i) => i.key))
const labels = (groups: ReturnType<typeof navGroups>) => groups.map((g) => g.label)
const s = (over: Partial<S> = {}): S => ({
  is_admin: false,
  writeback: ON,
  can_write_any: false,
  counts: { review: 3, todo: 5, todo_claimed_by_me: 0, mine_unseen: 1 },
  ...over,
})

describe('导航入口', () => {
  it('写回关着的普通用户：只有常用与个人两组，个人里只有 MCP token', () => {
    const groups = navGroups(s({ writeback: OFF }))
    expect(labels(groups)).toEqual(['', '个人'])
    expect(keys(groups)).toEqual(BASE)
  })

  it('写回开着的读者：个人组多「我的贡献」，角标是有新进展的条数；没有「协作」', () => {
    const groups = navGroups(s())
    expect(labels(groups)).toEqual(['', '个人'])
    expect(groups[1].items.map((i) => [i.key, i.badge])).toEqual([
      ['tokens', undefined],
      ['contributions', 1],
    ])
  })

  it('写权限者：多一组「协作」，审核台的角标只数待审（待修复在审核台自己的页签上）', () => {
    const groups = navGroups(s({ can_write_any: true }))
    expect(labels(groups)).toEqual(['', '个人', '协作'])
    expect(groups[2].items.map((i) => [i.key, i.badge, i.to])).toEqual([['review', 3, '/review']])
  })

  it('admin：协作 + 管理；管理组是访问管理、使用与审计、系统设置，依次排列', () => {
    const groups = navGroups(s({ is_admin: true }))
    expect(labels(groups)).toEqual(['', '个人', '协作', '管理'])
    expect(groups[3].items.map((i) => [i.key, i.label, i.to])).toEqual([
      ['users', '访问管理', '/admin/users'],
      ['activity', '使用与审计', '/admin/activity'],
      ['settings', '系统设置', '/admin/settings'],
    ])
  })

  it('系统设置只给 admin：读者、写权限者的导航里都没有；图标不与别的管理入口重样', () => {
    for (const over of [{}, { can_write_any: true }, { writeback: OFF }]) {
      expect(keys(navGroups(s(over)))).not.toContain('settings')
    }
    const items = navGroups(s({ is_admin: true })).flatMap((g) => g.items)
    const icon = (key: string) => items.find((i) => i.key === key)!.icon
    expect(icon('settings')).not.toBe(icon('activity'))
    expect(icon('settings')).not.toBe(icon('users'))
  })

  it('使用与审计只给 admin：读者、写权限者的导航里都没有；图标不与「库健康」重样', () => {
    for (const over of [{}, { can_write_any: true }, { writeback: OFF }]) {
      expect(keys(navGroups(s(over)))).not.toContain('activity')
    }
    const items = navGroups(s({ is_admin: true })).flatMap((g) => g.items)
    const icon = (key: string) => items.find((i) => i.key === key)!.icon
    expect(icon('activity')).not.toBe(icon('health'))
  })

  it('写回关着：写权限者、admin 也没有我的贡献与审核台（后端整组 404）；管理组不受写回开关影响', () => {
    expect(keys(navGroups(s({ is_admin: true, writeback: OFF })))).toEqual([...BASE, 'users', 'activity', 'settings'])
    expect(keys(navGroups(s({ can_write_any: true, writeback: OFF })))).toEqual(BASE)
  })

  it('还没拿到会话、或会话里没有写回字段（旧后端）：按最少的画，不抛', () => {
    expect(keys(navGroups(null))).toEqual(BASE)
    expect(keys(navGroups({ is_admin: false }))).toEqual(BASE)
  })

  it('每个入口都能解析到同名路由——改路由名时不会悄悄失联', () => {
    for (const item of navGroups(s({ is_admin: true })).flatMap((g) => g.items)) {
      expect(router.resolve(item.to).name).toBe(item.key)
    }
  })
})

describe('导航：技能', () => {
  const ON_SKILLS = { enabled: true, updates: 2, pending_review: 1 }

  it('技能区开着：「技能」排在第一组「库健康」之后，指向 /skills', () => {
    const groups = navGroups(s({ skills: ON_SKILLS }))
    expect(groups[0].items.map((i) => i.key)).toEqual(['home', 'search', 'ask', 'graph', 'health', 'skills'])
    const item = groups[0].items[5]
    expect([item.label, item.to]).toEqual(['技能', '/skills'])
  })

  it('技能区关着、没给技能字段：没有这一项', () => {
    expect(keys(navGroups(s({ writeback: OFF, skills: { ...ON_SKILLS, enabled: false } })))).toEqual(BASE)
    expect(keys(navGroups(s({ writeback: OFF })))).toEqual(BASE)
    expect(keys(navGroups(null))).toEqual(BASE)
  })

  it('角标 = 可更新数 +（admin）待审数；读屏说清两种各几个，为 0 的那半不说', () => {
    const user = navGroups(s({ skills: ON_SKILLS }))[0].items[5]
    expect([user.badge, user.badgeHint]).toEqual([2, '2 个技能可更新'])
    expect(navAriaLabel(user)).toBe('技能，2 个技能可更新')
    const admin = navGroups(s({ is_admin: true, skills: ON_SKILLS }))[0].items[5]
    expect([admin.badge, admin.badgeHint]).toEqual([3, '2 个技能可更新、1 个待审'])
    expect(navAriaLabel(admin)).toBe('技能，2 个技能可更新、1 个待审')
  })

  it('没有可更新也没有待审：角标为 0，读屏回到链接文字', () => {
    const item = navGroups(s({ skills: { enabled: true, updates: 0, pending_review: 0 } }))[0].items[5]
    expect(item.badge).toBe(0)
    expect(navAriaLabel(item)).toBeUndefined()
  })

  it('「技能」入口能解析到同名路由', () => {
    const item = navGroups(s({ skills: ON_SKILLS }))[0].items[5]
    expect(router.resolve(item.to).name).toBe(item.key)
  })

  it('技能区与写回开关互不相干：写回关着技能照常有', () => {
    expect(keys(navGroups(s({ writeback: OFF, skills: ON_SKILLS })))).toEqual([...BASE.slice(0, 5), 'skills', 'tokens'])
  })
})

describe('导航链接的读屏名字', () => {
  it('有角标：把数说出来；没有角标：用链接文字，不另给名字', () => {
    const groups = navGroups(s({ can_write_any: true }))
    expect(navAriaLabel(groups[1].items[1])).toBe('我的贡献，1 条有新进展')
    expect(navAriaLabel(groups[2].items[0])).toBe('审核台，3 条待审')
    expect(navAriaLabel(groups[1].items[0])).toBeUndefined()
  })

  it('计数为 0：不算有角标', () => {
    const groups = navGroups(s({ can_write_any: true, counts: { review: 0, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 } }))
    expect(groups[2].items[0].badge).toBe(0)
    expect(navAriaLabel(groups[2].items[0])).toBeUndefined()
  })
})
