import { beforeEach, describe, expect, it } from 'vitest'

import { dropDraft, dropDrafts, findDraft, sameText, saveDraft, withOlder } from './draft'

const body = (content: string, base = 'v1') => ({ what: 'edit:支付接口', base, content, previous: null, extra: {} })

beforeEach(() => sessionStorage.clear())

describe('没保存的改动留一份底', () => {
  it('按人、按文档存：别人在同一个标签页登录找不到，别的文档也不串', () => {
    expect(saveDraft('zhangsan', body('改到一半'))).toBe(true)
    expect(findDraft('zhangsan', 'edit:支付接口')).toMatchObject({ content: '改到一半', base: 'v1' })
    expect(findDraft('lisi', 'edit:支付接口')).toBeNull()
    expect(findDraft('zhangsan', 'edit:支付')).toBeNull()
    expect(findDraft('zhangsan', 'edit')).toBeNull()
  })

  it('同一篇不同版本各留各的，找的时候给最新的那份；丢一份不动另一份', () => {
    saveDraft('zhangsan', body('旧版上改的', 'v1'), 1000)
    saveDraft('zhangsan', body('新版上改的', 'v2'), 2000)
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('新版上改的')
    dropDraft('zhangsan', 'edit:支付接口', 'v2')
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('旧版上改的')
  })

  it('保存成功后这一篇的都清掉；登出时这个人的都清掉', () => {
    saveDraft('zhangsan', body('a', 'v1'))
    saveDraft('zhangsan', body('b', 'v2'))
    saveDraft('zhangsan', { ...body('c'), what: 'contribution:57' })
    saveDraft('lisi', body('d'))
    dropDrafts('zhangsan', 'edit:支付接口')
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
    expect(findDraft('zhangsan', 'contribution:57')?.content).toBe('c')
    dropDrafts('zhangsan')
    expect(findDraft('zhangsan', 'contribution:57')).toBeNull()
    expect(findDraft('lisi', 'edit:支付接口')?.content).toBe('d')
  })

  it('存不下（写满了、被浏览器禁了）：说没存上，不抛', () => {
    const full = { ...sessionStorage, setItem: () => { throw new DOMException('满了', 'QuotaExceededError') } } as unknown as Storage
    expect(saveDraft('zhangsan', body('a'), 1, full)).toBe(false)
    expect(saveDraft('zhangsan', body('a'), 1, null)).toBe(false)
    expect(findDraft('zhangsan', 'edit:支付接口', null)).toBeNull()
  })

  it('存着的东西坏了：当没有', () => {
    saveDraft('zhangsan', body('a'))
    sessionStorage.setItem(sessionStorage.key(0)!, '{坏的')
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
  })
})

describe('算不算改过', () => {
  it('只有换行写法不同不算：文本框会把 \\r\\n 换成 \\n', () => {
    expect(sameText('a\r\nb', 'a\nb')).toBe(true)
    expect(sameText('a\nb', 'a\nb ')).toBe(false)
  })
})

describe('「你刚才的版本」里已经有一份了', () => {
  it('新的在前，旧的接在后面，中间隔开；没有旧的、或者一样，就只有一份', () => {
    expect(withOlder('新写的', null)).toBe('新写的')
    expect(withOlder('a\nb', 'a\r\nb')).toBe('a\nb')
    expect(withOlder('新写的', '早先写的')).toMatch(/^新写的\n\n─.*更早.*─\n\n早先写的$/)
  })
})
