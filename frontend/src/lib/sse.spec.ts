import { afterEach, describe, expect, it, vi } from 'vitest'

import { OFFLINE_MESSAGE } from '../api'
import { parseSse, streamSse } from './sse'

describe('SSE 解析', () => {
  it('切出完整事件，把没凑够的尾巴留给下一片', () => {
    const first = parseSse('event: text\ndata: {"delta": "你')
    expect(first.events).toEqual([])
    expect(first.rest).toBe('event: text\ndata: {"delta": "你')

    const second = parseSse(`${first.rest}好"}\n\nevent: done\ndata: {"stop": "end_turn"}\n\n`)
    expect(second.events).toEqual([
      { event: 'text', data: { delta: '你好' } },
      { event: 'done', data: { stop: 'end_turn' } },
    ])
    expect(second.rest).toBe('')
  })

  it('一片里有多个事件时全部切出来', () => {
    const { events } = parseSse(
      'event: text\ndata: {"delta": "a"}\n\nevent: text\ndata: {"delta": "b"}\n\n',
    )
    expect(events.map((e) => (e.data as { delta: string }).delta)).toEqual(['a', 'b'])
  })

  it('认 \\r\\n —— 反代会改行尾', () => {
    const { events } = parseSse('event: tool\r\ndata: {"name": "get_doc"}\r\n\r\n')
    expect(events).toEqual([{ event: 'tool', data: { name: 'get_doc' } }])
  })

  it('心跳注释被忽略，不当成事件', () => {
    const { events } = parseSse(': keep-alive\n\nevent: text\ndata: {"delta": "x"}\n\n')
    expect(events).toHaveLength(1)
  })

  it('没有 event 行时按 message 算', () => {
    expect(parseSse('data: {"a": 1}\n\n').events).toEqual([{ event: 'message', data: { a: 1 } }])
  })

  it('data 不是 JSON 时原样带出去，不吞掉', () => {
    expect(parseSse('event: text\ndata: 裸文本\n\n').events).toEqual([
      { event: 'text', data: '裸文本' },
    ])
  })

  it('多行 data 拼成一条', () => {
    const { events } = parseSse('event: text\ndata: {"delta":\ndata: "换行"}\n\n')
    expect(events).toEqual([{ event: 'text', data: { delta: '换行' } }])
  })

  it('空块不产生事件', () => {
    expect(parseSse('\n\n\n\n').events).toEqual([])
  })
})

describe('streamSse 连不上服务器', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('fetch 抛 TypeError：换成中文的 SseError(0)，不把「Failed to fetch」带进对话里', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    const drain = async () => {
      for await (const event of streamSse('/api/agent/chat', {})) void event
    }
    await expect(drain()).rejects.toMatchObject({ name: 'SseError', status: 0, message: OFFLINE_MESSAGE })
  })

  it('流到一半断网（reader.read() 抛 TypeError，Chrome 写「network error」）：同样换成中文的 SseError(0)', async () => {
    const reader = { read: () => Promise.reject(new TypeError('network error')), cancel: () => Promise.resolve() }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, body: { getReader: () => reader } }))
    const drain = async () => {
      for await (const event of streamSse('/api/agent/chat', {})) void event
    }
    await expect(drain()).rejects.toMatchObject({ name: 'SseError', status: 0, message: OFFLINE_MESSAGE })
  })
})
