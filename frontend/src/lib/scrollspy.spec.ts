import { describe, expect, it } from 'vitest'

import { activeSection, scrollToShow } from './scrollspy'

const heads = (...tops: number[]) => tops.map((top, i) => ({ anchor: `h${i}`, top }))

describe('大纲的当前节', () => {
  it('还没越过第一个标题：没有当前节', () => {
    expect(activeSection(heads(120, 400), 90)).toBeNull()
  })

  it('越过判定线的最后一个标题是当前节', () => {
    expect(activeSection(heads(-300, -20, 40, 500), 90)).toBe('h2')
  })

  it('正好压在判定线上也算越过', () => {
    expect(activeSection(heads(-10, 90, 300), 90)).toBe('h1')
  })

  it('滚到底取最后一个——最后几节太短，永远顶不到判定线', () => {
    expect(activeSection(heads(-300, 200, 400), 90, true)).toBe('h2')
  })

  it('页面上找不到的标题（Infinity）跳过，滚到底也不取它', () => {
    expect(
      activeSection(
        [
          { anchor: 'a', top: -10 },
          { anchor: 'gone', top: Infinity },
        ],
        90,
        true,
      ),
    ).toBe('a')
  })

  it('没有标题就没有当前节', () => {
    expect(activeSection([], 90, true)).toBeNull()
  })
})

describe('右栏里的大纲跟着滚', () => {
  it('当前节在可视范围上面：滚到它顶上再露 8px', () => {
    expect(scrollToShow(300, 400, 120, 24)).toBe(112)
  })

  it('当前节在可视范围下面：滚到它底下再露 8px', () => {
    expect(scrollToShow(0, 400, 500, 24)).toBe(132)
  })

  it('已经看得见（含边上 8px）：不滚；滚也不滚到负数', () => {
    expect(scrollToShow(0, 400, 100, 24)).toBeNull()
    expect(scrollToShow(10, 400, 4, 24)).toBe(0)
  })
})
