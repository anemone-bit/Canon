import { describe, expect, it } from 'vitest'

import { ALL, ROOT, deciding, isVisible, reason, toggle } from './scopes'

const DIRS = [
  ROOT,
  'business_documentation/platform/crm',
  'program/apis/crm',
  'program/databases',
  'program/pages',
]

describe('目录前缀判定', () => {
  it('父目录递归覆盖子目录', () => {
    const rules = [{ prefix: 'program', allow: true }]
    expect(isVisible('program/apis/crm', rules)).toBe(true)
    expect(isVisible('business_documentation/platform/crm', rules)).toBe(false)
  })

  it('最长前缀说话，deny 能从放行的整片里抠一个洞', () => {
    const rules = [
      { prefix: 'program', allow: true },
      { prefix: 'program/databases', allow: false },
    ]
    expect(isVisible('program/apis/crm', rules)).toBe(true)
    expect(isVisible('program/databases', rules)).toBe(false)
  })

  it('更深一层的放行能把 deny 翻回来', () => {
    const rules = [
      { prefix: 'program', allow: false },
      { prefix: 'program/databases', allow: true },
    ]
    expect(isVisible('program/databases', rules)).toBe(true)
    expect(isVisible('program/apis/crm', rules)).toBe(false)
  })

  it('`.` 只管根级，不递归；`*` 管全部', () => {
    expect(isVisible(ROOT, [{ prefix: ROOT, allow: true }])).toBe(true)
    expect(isVisible('program/pages', [{ prefix: ROOT, allow: true }])).toBe(false)
    for (const dir of DIRS) expect(isVisible(dir, [{ prefix: ALL, allow: true }])).toBe(true)
  })

  it('private 现在就是个普通目录名（私有区已移除，不再是保留值）', () => {
    expect(isVisible('private/notes', [{ prefix: 'private', allow: true }])).toBe(true)
    expect(isVisible('program/pages', [{ prefix: 'private', allow: true }])).toBe(false)
  })

  it('一条都不命中就是不可见', () => {
    expect(deciding('program/pages', [{ prefix: 'requirements', allow: true }])).toBeNull()
    expect(isVisible('program/pages', [])).toBe(false)
  })
})

describe('reason 说清是哪条规则决定的', () => {
  it('继承与就地两种说法分开', () => {
    const rules = [
      { prefix: 'program', allow: true },
      { prefix: 'program/databases', allow: false },
    ]
    expect(reason('program/apis/crm', rules)).toContain('继承自 program')
    expect(reason('program/databases', rules)).toContain('规则就写在这个目录上')
    expect(reason('requirements', rules)).toContain('默认不可见')
    expect(reason('requirements', [{ prefix: ALL, allow: true }])).toContain('继承自全库')
  })
})

describe('toggle 在界面上点一下', () => {
  it('可见的点成 deny，不可见的点成 allow', () => {
    let rules = [{ prefix: 'program', allow: true }]
    rules = toggle('program/databases', rules)
    expect(rules).toEqual([
      { prefix: 'program', allow: true },
      { prefix: 'program/databases', allow: false },
    ])
    rules = toggle('program/databases', rules)
    expect(rules).toEqual([{ prefix: 'program', allow: true }])
  })

  it('继承来的结果已经对了就不留多余规则', () => {
    // program 整片放行时，再点一次 program/apis 应当只留下那条 deny；
    // 再点回来则把它撤掉，而不是堆一条 allow 上去
    let rules = [{ prefix: 'program', allow: true }]
    rules = toggle('program/apis', rules)
    expect(rules.map((r) => r.prefix)).toEqual(['program', 'program/apis'])
    rules = toggle('program/apis', rules)
    expect(rules.map((r) => r.prefix)).toEqual(['program'])
  })

  it('同一个目录不会留下两条互相矛盾的规则', () => {
    let rules = [{ prefix: 'program', allow: false }]
    rules = toggle('program', rules)
    expect(rules.filter((r) => r.prefix === 'program')).toHaveLength(1)
    expect(isVisible('program/apis', rules)).toBe(true)
  })
})

describe('buildScopeTree', () => {
  it('把拍平的目录还原成树，并把文档数往上累加', async () => {
    const { buildScopeTree } = await import('./scopes')
    const tree = buildScopeTree([
      { dir: '.', docs: 4, tier: 'L0' },
      { dir: 'program/apis/crm', docs: 51, tier: 'L1' },
      { dir: 'program/databases', docs: 61, tier: 'L1' },
      { dir: 'business_documentation/platform/crm', docs: 7, tier: 'L0' },
    ])
    expect(tree.map((n) => n.name)).toEqual(['business_documentation', 'program'])
    const program = tree.find((n) => n.name === 'program')!
    expect(program.total).toBe(112)
    expect(program.children.map((c) => c.name)).toEqual(['apis', 'databases'])
    // 中间层目录自己没文档，但要在树里出现（否则勾不到它，也就没法整棵授权）
    const apis = program.children.find((c) => c.name === 'apis')!
    expect(apis.docs).toBe(0)
    expect(apis.total).toBe(51)
    // 根级那一行不进树（模板里单独一行，且它不递归）
    expect(tree.some((n) => n.path === '.')).toBe(false)
  })
})
