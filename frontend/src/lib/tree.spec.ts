import { describe, expect, it } from 'vitest'

import { buildTree, filterTree, findFolder } from './tree'
import type { NavDoc } from './tree'

const doc = (path: string, zone = 'program/apis'): NavDoc => {
  const basename = path.split('/').pop()!.replace(/\.md$/, '')
  const slash = path.lastIndexOf('/')
  return { path, basename, title: basename, dir: slash < 0 ? '.' : path.slice(0, slash), zone }
}

const KB: NavDoc[] = [
  doc('README.md', '.'),
  doc('business_documentation/platform/crm/流转.md', 'business_documentation'),
  doc('program/apis/crm-Customer.md'),
  doc('program/apis/account/account-Balance.md'),
  doc('program/apis/activitytemplate/depositbonus/dep-Bonus.md'),
  doc('program/databases/crm-库表.md', 'program/databases'),
]

describe('建树', () => {
  const root = buildTree(KB)

  it('最外层就是库的顶层目录，不是 zone', () => {
    expect(root.folders.map((f) => f.name)).toEqual(['business_documentation', 'program'])
  })

  it('根级散文件（dir 是 "."）直接挂在树根', () => {
    expect(root.docs.map((d) => d.basename)).toEqual(['README'])
  })

  it('program 下面还是目录，不是四个平级 zone', () => {
    const program = root.folders.find((f) => f.name === 'program')!
    expect(program.folders.map((f) => f.name)).toEqual(['apis', 'databases'])
  })

  it('一路嵌套到最深一层', () => {
    const apis = root.folders
      .find((f) => f.name === 'program')!
      .folders.find((f) => f.name === 'apis')!
    expect(apis.folders.map((f) => f.name)).toEqual(['account', 'activitytemplate'])
    expect(apis.docs.map((d) => d.basename)).toEqual(['crm-Customer'])
  })

  it('path 是完整相对路径，可以直接当开合状态的键', () => {
    const program = root.folders.find((f) => f.name === 'program')!
    expect(program.folders.map((f) => f.path)).toEqual(['program/apis', 'program/databases'])
  })

  it('计数含全部子孙', () => {
    expect(root.count).toBe(6)
    expect(root.folders.find((f) => f.name === 'program')!.count).toBe(4)
  })

  it('不剥公共前缀：只看得见一个深目录时，树根仍是真实顶层', () => {
    const narrow = buildTree([doc('program/apis/account/account-Balance.md')])
    expect(narrow.folders.map((f) => f.name)).toEqual(['program'])
  })
})

describe('过滤', () => {
  const root = buildTree(KB)

  it('空关键词原样返回', () => {
    expect(filterTree(root, '  ')).toBe(root)
  })

  it('只留命中的文档与通往它们的路径', () => {
    const hit = filterTree(root, 'dep-')!
    expect(hit.folders.map((f) => f.name)).toEqual(['program'])
    expect(hit.count).toBe(1)
  })

  it('整支没命中就返回 null，别留一堆空文件夹', () => {
    expect(filterTree(root, '绝对不存在')).toBeNull()
  })
})

describe('按路径找目录', () => {
  const root = buildTree(KB)

  it('根（"." 或空串）就是树根', () => {
    expect(findFolder(root, '.')).toBe(root)
    expect(findFolder(root, '')).toBe(root)
  })

  it('一级级往下找', () => {
    expect(findFolder(root, 'program/apis')?.path).toBe('program/apis')
  })

  it('找不到给 null，不回落到别处', () => {
    expect(findFolder(root, 'program/nope')).toBeNull()
  })
})
