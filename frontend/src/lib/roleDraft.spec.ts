import { describe, expect, it } from 'vitest'

import type { RoleGrant, ScopeDir } from '../types'
import {
  isLocked,
  pickRole,
  previewCount,
  sameRules,
  savedRules,
  savedWriteRules,
  splitRules,
  visibleDirs,
  writableCount,
} from './roleDraft'

function grant(over: Partial<RoleGrant> = {}): RoleGrant {
  return {
    role: 'dev',
    label: '',
    builtin: true,
    allow: ['llm', 'program'],
    deny: ['program/databases'],
    doc_count: 500,
    unrestricted: false,
    users: 1,
    ...over,
  }
}

const DIRS: ScopeDir[] = [
  { dir: '.', docs: 4, tier: 'L0' },
  { dir: 'llm', docs: 70, tier: 'L1' },
  { dir: 'program', docs: 10, tier: 'L1' },
  { dir: 'program/databases', docs: 20, tier: 'L2' },
]

const ADMIN = grant({ role: 'admin', allow: ['*'], deny: [], doc_count: 821, unrestricted: true })

describe('savedRules：后端的两串 → 界面上的一串', () => {
  it('先放行、后扣掉，各自保持原顺序', () => {
    expect(savedRules(grant())).toEqual([
      { prefix: 'llm', allow: true },
      { prefix: 'program', allow: true },
      { prefix: 'program/databases', allow: false },
    ])
  })

  it('找不到这个角色（刚被删掉）就是空规则', () => {
    expect(savedRules(undefined)).toEqual([])
  })
})

describe('sameRules：两套规则说的是不是同一件事', () => {
  const rules = savedRules(grant())

  it('顺序不同也算同一套', () => {
    expect(sameRules(rules, [...rules].reverse())).toBe(true)
  })

  it('多一条、少一条、放行改成扣掉都不算', () => {
    expect(sameRules(rules, [...rules, { prefix: 'sensitive', allow: true }])).toBe(false)
    expect(sameRules(rules, rules.slice(1))).toBe(false)
    expect(sameRules(rules, rules.map((r) => ({ ...r, allow: !r.allow })))).toBe(false)
  })
})

describe('splitRules：拆回后端要的 allow / deny', () => {
  it('顺序照旧', () => {
    expect(
      splitRules([
        { prefix: 'llm', allow: true },
        { prefix: 'llm/services', allow: false },
        { prefix: 'sensitive', allow: true },
      ]),
    ).toEqual({ allow: ['llm', 'sensitive'], deny: ['llm/services'] })
  })
})

describe('previewCount：保存前先算这个角色最终看得到多少篇', () => {
  it('按规则把看得见的目录的篇数加起来', () => {
    // llm 70 + program 10；program/databases 扣掉；根级那一行没放行
    expect(previewCount(grant(), savedRules(grant()), DIRS, false)).toBe(80)
  })

  it('全库放行又没动过：用后端的数（它把树里还没有的新目录也算进去了）', () => {
    expect(previewCount(ADMIN, savedRules(ADMIN), DIRS, false)).toBe(821)
  })

  it('全库放行但草稿和已保存的不同：按草稿现算', () => {
    const rules = [...savedRules(ADMIN), { prefix: 'llm', allow: false }]
    // 根级 4 + program 10 + program/databases 20；llm 扣掉
    expect(previewCount(ADMIN, rules, DIRS, true)).toBe(34)
  })
})

describe('pickRole：右栏显示哪个角色（地址栏 ?role= 深链）', () => {
  const roles = [grant({ role: 'admin' }), grant({ role: 'dev' }), grant({ role: 'analyst' })]

  it('地址栏里的角色还在就选它', () => {
    expect(pickRole(roles, 'analyst')).toBe('analyst')
  })

  it('被删了、拼错了、没给：落回第一个', () => {
    expect(pickRole(roles, 'nope')).toBe('admin')
    expect(pickRole(roles, '')).toBe('admin')
    expect(pickRole(roles, null)).toBe('admin')
    expect(pickRole(roles, undefined)).toBe('admin')
  })

  it('一个角色都没有：null', () => {
    expect(pickRole([], 'dev')).toBeNull()
  })
})

describe('可写范围（可写 = 看得见 ∩ 写规则）', () => {
  it('savedWriteRules：后端的 write_rules 转成规则；没有这个字段（非 admin 默认）就是空的', () => {
    expect(
      savedWriteRules(grant({ write_rules: [{ prefix: 'llm', allow: true }, { prefix: 'llm/x', allow: false }] })),
    ).toEqual([
      { prefix: 'llm', allow: true },
      { prefix: 'llm/x', allow: false },
    ])
    expect(savedWriteRules(grant())).toEqual([])
    expect(savedWriteRules(undefined)).toEqual([])
  })

  it('visibleDirs：写规则那棵树只列这个角色看得见的目录', () => {
    expect(visibleDirs(DIRS, savedRules(grant())).map((d) => d.dir)).toEqual(['llm', 'program'])
  })

  it('writableCount：看得见、写规则也放行的目录数；写规则放行了看不见的目录不算；受保护目录扣掉', () => {
    const read = savedRules(grant())
    expect(writableCount(DIRS, read, [{ prefix: 'program', allow: true }])).toBe(1)
    expect(writableCount(DIRS, read, [{ prefix: '*', allow: true }])).toBe(2)
    expect(writableCount(DIRS, read, [])).toBe(0)
    expect(writableCount(DIRS, read, [{ prefix: '*', allow: true }], ['program'])).toBe(1)
  })

  it('isLocked：拦着的目录连同它下面的子目录都算；名字只是前缀相同的不算', () => {
    expect(isLocked('sensitive', ['sensitive'])).toBe(true)
    expect(isLocked('sensitive/hr', ['sensitive'])).toBe(true)
    expect(isLocked('sensitive-notes', ['sensitive'])).toBe(false)
    expect(isLocked('llm', [])).toBe(false)
  })
})
