import { beforeEach, describe, expect, it } from 'vitest'

import { ChatStore, clearChatFor, titleFrom, toWire } from './chatStore'
import type { ChatMessage } from './chatStore'

class MemStorage implements Storage {
  private data = new Map<string, string>()
  cap = Infinity

  get length() {
    return this.data.size
  }
  clear() {
    this.data.clear()
  }
  key(i: number) {
    return [...this.data.keys()][i] ?? null
  }
  getItem(k: string) {
    return this.data.get(k) ?? null
  }
  removeItem(k: string) {
    this.data.delete(k)
  }
  setItem(k: string, v: string) {
    if (v.length > this.cap) throw new DOMException('quota', 'QuotaExceededError')
    this.data.set(k, v)
  }
}

let storage: MemStorage

beforeEach(() => {
  storage = new MemStorage()
})

function seed(store: ChatStore, title: string, text = '问题') {
  const c = store.create()
  c.title = title
  c.messages = [{ role: 'user', content: text }]
  store.save(c)
  return c
}

describe('会话仓库', () => {
  it('新建、改名、删除都只发生在本地', () => {
    const store = new ChatStore('henry', storage)
    const c = seed(store, '第一段')
    expect(store.list().map((x) => x.title)).toEqual(['第一段'])

    store.rename(c.id, '改过的名字')
    expect(store.get(c.id)?.title).toBe('改过的名字')

    store.remove(c.id)
    expect(store.list()).toEqual([])
    expect(store.get(c.id)).toBeNull()
  })

  it('历史按最近更新倒序', () => {
    const store = new ChatStore('henry', storage)
    const a = seed(store, 'A')
    seed(store, 'B')
    store.save({ ...a, title: 'A' })
    expect(store.list().map((x) => x.title)).toEqual(['A', 'B'])
  })

  it('标题默认取首问前 30 字', () => {
    expect(titleFrom([{ role: 'user', content: '  crm 的订单表   长什么样 ' }])).toBe(
      'crm 的订单表 长什么样',
    )
    expect(titleFrom([{ role: 'user', content: 'x'.repeat(50) }])).toBe(`${'x'.repeat(30)}…`)
    expect(titleFrom([])).toBe('新会话')
  })

  it('换个人就读不到上一个人的历史', () => {
    // localStorage 按 origin 隔离而不按人——共用一台机器时这条是唯一的屏障
    seed(new ChatStore('henry', storage), '哈利的会话')
    expect(new ChatStore('petra', storage).list()).toEqual([])
  })

  it('登出清掉那个人的历史，且不动别人的', () => {
    seed(new ChatStore('henry', storage), '哈利的')
    seed(new ChatStore('petra', storage), '佩特拉的')

    clearChatFor('henry', storage)

    expect(new ChatStore('henry', storage).list()).toEqual([])
    expect(new ChatStore('petra', storage).list().map((c) => c.title)).toEqual(['佩特拉的'])
  })

  it('配额写满时淘汰最旧的一段，并把淘汰了几段说出来', () => {
    const store = new ChatStore('henry', storage)
    seed(store, '最旧', 'a'.repeat(200))
    seed(store, '中间', 'b'.repeat(200))
    storage.cap = 700

    const fresh = store.create()
    fresh.messages = [{ role: 'user', content: 'c'.repeat(200) }]
    const result = store.save(fresh)

    expect(result.ok).toBe(true)
    expect(result.evicted).toBeGreaterThan(0)
    expect(store.list().some((c) => c.title === '最旧')).toBe(false)
  })

  it('缓存里是脏东西时当空处理，不让界面崩在缓存上', () => {
    storage.setItem('canon:chat:henry', '{不是 JSON')
    expect(new ChatStore('henry', storage).list()).toEqual([])

    storage.setItem('canon:chat:henry', JSON.stringify([{ nope: 1 }, null]))
    expect(new ChatStore('henry', storage).list()).toEqual([])
  })

  it('没有 localStorage 时降级成本次有效，不抛', () => {
    const store = new ChatStore('henry', null)
    expect(store.list()).toEqual([])
    expect(store.save(store.create())).toEqual({ ok: false, evicted: 0 })
    expect(() => store.clear()).not.toThrow()
  })
})

describe('发给服务端的形状', () => {
  const messages: ChatMessage[] = [
    { role: 'user', content: '订单表' },
    {
      role: 'assistant',
      content: '见 [[crm-库表结构]]',
      citations: [{ basename: 'crm-库表结构', section: null, provenance: {} }],
      calls: [{ name: 'get_doc', args: { basename: 'crm-库表结构' }, state: 'ok' }],
    },
    {
      role: 'tool',
      tool: 'get_doc',
      tool_call_id: 'c1',
      args: { basename: 'crm-库表结构' },
      content: '这里本来就不该有正文',
    },
    { role: 'assistant', content: '', pending: true },
  ]

  it('tool 条目只发指针，正文一个字节都不发', () => {
    const wire = toWire(messages)
    const tool = wire.find((m) => m.role === 'tool')
    expect(tool).toEqual({
      role: 'tool',
      tool: 'get_doc',
      tool_call_id: 'c1',
      args: { basename: 'crm-库表结构' },
    })
    expect(JSON.stringify(wire)).not.toContain('不该有正文')
  })

  it('渲染用的字段不发，未完成的气泡也不发', () => {
    const wire = toWire(messages)
    expect(JSON.stringify(wire)).not.toContain('citations')
    expect(JSON.stringify(wire)).not.toContain('calls')
    expect(wire.filter((m) => m.role === 'assistant')).toHaveLength(1)
  })

  it('只发 role 与 content：fallback（含 transport 标记）、stop 这类前端自己记的字段一概不上线', () => {
    const wire = toWire([
      { role: 'user', content: '退款怎么对账' },
      {
        role: 'assistant',
        content: '查到一半',
        stop: 'end_turn',
        fallback: { reason: 'Failed to fetch', results: [], transport: true },
      },
    ])
    expect(wire).toEqual([
      { role: 'user', content: '退款怎么对账' },
      { role: 'assistant', content: '查到一半' },
    ])
    expect(JSON.stringify(wire)).not.toContain('transport')
    expect(JSON.stringify(wire)).not.toContain('fallback')
  })

  it('没有工具名的 tool 条目直接丢掉', () => {
    expect(toWire([{ role: 'tool', tool_call_id: 'x' }])).toEqual([])
  })
})
