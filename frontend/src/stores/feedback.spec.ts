import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const docContributions = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, docContributions } }
})

import { ApiError, NotFound } from '../api'
import { FRESH_MS, useFeedback } from './feedback'

const P = { quote: '状态 3 是已取消', section: '订单 > 状态' }

beforeEach(() => {
  setActivePinia(createPinia())
  docContributions.mockReset()
})

describe('反馈对话框的开关与预填', () => {
  it('划词的小按钮：带着引文打开', () => {
    const f = useFeedback()
    f.ask('crm-Foo', P)
    expect(f.request).toEqual({ basename: 'crm-Foo', prefill: P })
  })

  it('「⋯」菜单（不传引文）：10 秒内记下的那段选区还能预填；过了、换了一篇都不填', () => {
    const f = useFeedback()
    f.noteSelection('crm-Foo', P, 1000)
    f.ask('crm-Foo', undefined, 1000 + FRESH_MS)
    expect(f.request?.prefill).toEqual(P)
    f.ask('crm-Foo', undefined, 1000 + FRESH_MS + 1)
    expect(f.request?.prefill).toBeNull()
    f.noteSelection('crm-Foo', P, 5000)
    f.ask('ekyc', undefined, 5001)
    expect(f.request).toEqual({ basename: 'ekyc', prefill: null })
  })

  it('明确传 null：不预填，哪怕刚选过', () => {
    const f = useFeedback()
    f.noteSelection('crm-Foo', P, 1000)
    f.ask('crm-Foo', null, 1001)
    expect(f.request?.prefill).toBeNull()
  })

  it('关掉：对话框收起，记下的选区也丢掉', () => {
    const f = useFeedback()
    f.noteSelection('crm-Foo', P, 1000)
    f.ask('crm-Foo', P)
    f.close()
    expect(f.request).toBeNull()
    f.ask('crm-Foo', undefined, 1001)
    expect(f.request?.prefill).toBeNull()
  })
})

describe('这篇尚未关闭的贡献', () => {
  it('拉到就存；能不能写跟着存', async () => {
    docContributions.mockResolvedValue({
      basename: 'crm-Foo',
      can_write: true,
      items: [{ id: 51, type: 'outdated', description: '枚举过时', status: 'todo' }],
    })
    const f = useFeedback()
    expect(f.openFor('crm-Foo')).toEqual([])
    expect(f.canWriteFor('crm-Foo')).toBeUndefined()
    await f.load('crm-Foo')
    expect(docContributions).toHaveBeenCalledWith('crm-Foo')
    expect(f.openFor('crm-Foo').map((o) => o.id)).toEqual([51])
    expect(f.canWriteFor('crm-Foo')).toBe(true)
  })

  it('写回关着（整组 404）或这篇看不到：当成没有；别的错误留着上一份、不抛', async () => {
    const f = useFeedback()
    docContributions.mockResolvedValueOnce({
      basename: 'crm-Foo',
      can_write: false,
      items: [{ id: 1, type: 'error', description: 'x', status: 'pending' }],
    })
    await f.load('crm-Foo')
    docContributions.mockRejectedValueOnce(new ApiError(502, '网关出错'))
    await expect(f.load('crm-Foo')).resolves.toBeUndefined()
    expect(f.openFor('crm-Foo')).toHaveLength(1)
    docContributions.mockRejectedValueOnce(new NotFound())
    await f.load('crm-Foo')
    expect(f.openFor('crm-Foo')).toEqual([])
  })
})
