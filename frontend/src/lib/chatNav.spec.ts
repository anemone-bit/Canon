import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'

import { DraftHistory, ReplyCursor, isNearBottom } from './chatNav'
import { copyText } from './clipboard'

describe('贴底判定', () => {
  const el = (scrollTop: number, scrollHeight = 1000, clientHeight = 400) => ({
    scrollTop,
    scrollHeight,
    clientHeight,
  })

  it('贴着底、以及差一点点，都算贴底', () => {
    expect(isNearBottom(el(600))).toBe(true)
    expect(isNearBottom(el(540))).toBe(true) // 差 60px，在余量内
  })

  it('往上翻了就不算——这时候不该把人拽回底部', () => {
    expect(isNearBottom(el(200))).toBe(false)
  })

  it('还没渲染出来（null）当贴底，第一次进来要停在底部', () => {
    expect(isNearBottom(null)).toBe(true)
  })

  it('内容不足一屏时永远算贴底', () => {
    expect(isNearBottom(el(0, 300, 400))).toBe(true)
  })
})

describe('发送历史的上下键', () => {
  let h: DraftHistory

  beforeEach(() => {
    h = new DraftHistory(['第一句', '第二句', '第三句'])
  })

  it('↑ 从最新一条开始，一路往老里翻', () => {
    expect(h.up('草稿')).toBe('第三句')
    expect(h.up('第三句')).toBe('第二句')
    expect(h.up('第二句')).toBe('第一句')
  })

  it('翻到最老就停住，不绕回最新', () => {
    h.up('')
    h.up('')
    h.up('')
    expect(h.up('')).toBeNull()
  })

  it('一路 ↓ 回到底，把草稿还回来', () => {
    h.up('写了一半的草稿')
    h.up('')
    expect(h.down()).toBe('第三句')
    expect(h.down()).toBe('写了一半的草稿')
    expect(h.browsing).toBe(false)
  })

  it('没在翻的时候按 ↓ 不管事，让按键照常走', () => {
    expect(h.down()).toBeNull()
  })

  it('没有历史时 ↑ 也不管事', () => {
    expect(new DraftHistory([]).up('草稿')).toBeNull()
  })

  it('发出去之后重新载入历史，游标归零', () => {
    h.up('')
    h.load(['第一句', '第二句', '第三句', '第四句'])
    expect(h.browsing).toBe(false)
    expect(h.up('新草稿')).toBe('第四句')
  })
})

describe('上一条 / 下一条回复', () => {
  it('从底部按上一条，落在最后一条回复上；再按往前走', () => {
    const c = new ReplyCursor(3)
    expect(c.prev()).toBe(2)
    expect(c.prev()).toBe(1)
    expect(c.prev()).toBe(0)
  })

  it('两条回复时，上去之后一定能下得来', () => {
    // 这就是报上来的那个：按序号走就不会「跳回自己」
    const c = new ReplyCursor(2)
    expect(c.prev()).toBe(1)
    expect(c.prev()).toBe(0)
    expect(c.next()).toBe(1)
    expect(c.next()).toBe('bottom')
  })

  it('走过最后一条回到底部，而不是停在最后一条的开头', () => {
    const c = new ReplyCursor(2)
    c.prev()
    expect(c.next()).toBe('bottom')
    expect(c.current).toBeNull()
  })

  it('到头了就走不动，按钮该是禁用态', () => {
    const c = new ReplyCursor(2)
    expect(c.canNext).toBe(false) // 在底部，没有「下一条」
    c.prev()
    c.prev()
    expect(c.canPrev).toBe(false) // 已经在第一条
    expect(c.prev()).toBeNull()
  })

  it('没有回复时两个都走不动', () => {
    const c = new ReplyCursor(0)
    expect(c.canPrev).toBe(false)
    expect(c.canNext).toBe(false)
    expect(c.prev()).toBeNull()
  })

  it('又答了一轮就回到底部那个状态', () => {
    const c = new ReplyCursor(2)
    c.prev()
    c.sync(3)
    expect(c.current).toBeNull()
    expect(c.prev()).toBe(2)
  })

  it('条数没变时 sync 不打断正在翻的位置', () => {
    const c = new ReplyCursor(3)
    c.prev()
    c.prev()
    c.sync(3)
    expect(c.current).toBe(1)
  })

  it('用户自己滚回底部，游标松开', () => {
    const c = new ReplyCursor(3)
    c.prev()
    c.release()
    expect(c.current).toBeNull()
    expect(c.prev()).toBe(2)
  })
})

describe('复制', () => {
  const original = navigator.clipboard

  afterEach(() => {
    Object.defineProperty(navigator, 'clipboard', { value: original, configurable: true })
  })

  it('有 clipboard API 就用它', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    expect(await copyText('内容')).toBe(true)
    expect(writeText).toHaveBeenCalledWith('内容')
  })

  it('http 内网下没有 clipboard API，落回 execCommand', async () => {
    // 这不是假设——navigator.clipboard 只在安全上下文里存在，
    // 而同事是通过 http://内网域名 访问的
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const exec = vi.fn().mockReturnValue(true)
    ;(document as any).execCommand = exec
    expect(await copyText('内容')).toBe(true)
    expect(exec).toHaveBeenCalledWith('copy')
  })

  it('clipboard API 抛了（权限被拒）也落回去', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) },
      configurable: true,
    })
    ;(document as any).execCommand = vi.fn().mockReturnValue(true)
    expect(await copyText('内容')).toBe(true)
  })

  it('两条路都不行就老实回 false，让界面提示失败', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    ;(document as any).execCommand = vi.fn().mockReturnValue(false)
    expect(await copyText('内容')).toBe(false)
  })

  it('空内容不复制', async () => {
    expect(await copyText('')).toBe(false)
  })
})
