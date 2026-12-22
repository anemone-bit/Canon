import { describe, expect, it } from 'vitest'

import { stepMenu, stepTab, tabId } from './tablist'

describe('stepTab：页签组的方向键（WAI-ARIA tabs）', () => {
  it('右键走一格，走到头绕回第一个', () => {
    expect(stepTab(4, 1, 'ArrowRight')).toBe(2)
    expect(stepTab(4, 3, 'ArrowRight')).toBe(0)
  })

  it('左键退一格，退到头绕回最后一个', () => {
    expect(stepTab(4, 2, 'ArrowLeft')).toBe(1)
    expect(stepTab(4, 0, 'ArrowLeft')).toBe(3)
  })

  it('Home / End 到头尾', () => {
    expect(stepTab(4, 2, 'Home')).toBe(0)
    expect(stepTab(4, 1, 'End')).toBe(3)
  })

  it('一个都没选中时：右键到第一个，左键到最后一个', () => {
    expect(stepTab(4, -1, 'ArrowRight')).toBe(0)
    expect(stepTab(4, -1, 'ArrowLeft')).toBe(3)
  })

  it('别的键、空的页签组都返回 null——调用方就不拦这个键', () => {
    expect(stepTab(4, 1, 'Enter')).toBeNull()
    expect(stepTab(0, 0, 'ArrowRight')).toBeNull()
  })
})

describe('tabId：页签与面板配对', () => {
  it('<面板 id>-tab-<值>：页签拿它做 id，面板拿当前那一页签的它做 aria-labelledby', () => {
    expect(tabId('doc-related-list', 'backlinks')).toBe('doc-related-list-tab-backlinks')
  })
})

describe('stepMenu：菜单的方向键（WAI-ARIA menu）', () => {
  it('下键走一格、上键退一格，两头绕回；Home / End 到头尾；焦点不在菜单里时下键给第一项、上键给最后一项；别的键不管', () => {
    expect(stepMenu(3, 0, 'ArrowDown')).toBe(1)
    expect(stepMenu(3, 2, 'ArrowDown')).toBe(0)
    expect(stepMenu(3, 0, 'ArrowUp')).toBe(2)
    expect(stepMenu(3, 1, 'Home')).toBe(0)
    expect(stepMenu(3, 0, 'End')).toBe(2)
    expect(stepMenu(3, -1, 'ArrowDown')).toBe(0)
    expect(stepMenu(3, -1, 'ArrowUp')).toBe(2)
    expect(stepMenu(3, 1, 'ArrowRight')).toBeNull()
    expect(stepMenu(0, 0, 'ArrowDown')).toBeNull()
  })
})
