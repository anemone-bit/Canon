import { createPinia, setActivePinia } from 'pinia'
import { nextTick, watch } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { SseEvent } from '../lib/sse'

// 脚本里放 Promise 就是一道闸：流走到这里停住，等测试放行
const script: (SseEvent | Promise<void>)[] = []
/** 每次发给服务端的请求体 */
const sent = vi.hoisted(() => [] as { messages: { role: string; content?: string }[] }[])

vi.mock('../lib/sse', async () => {
  const actual = await vi.importActual<typeof import('../lib/sse')>('../lib/sse')
  return {
    ...actual,
    streamSse: async function* (_url: string, body: unknown, { signal }: { signal?: AbortSignal } = {}) {
      sent.push(body as (typeof sent)[number])
      for (const event of script) {
        if (event instanceof Promise) {
          // 闸门也要认中止信号，这样 stop() / discardLive() 的中止路径是真的走过
          await Promise.race([
            event,
            new Promise<never>((_, reject) => {
              const abort = () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))
              if (signal?.aborted) abort()
              else signal?.addEventListener('abort', abort)
            }),
          ])
        } else yield event
      }
    },
  }
})

import { setUnauthorizedHandler } from '../api'
import { ChatStore } from '../lib/chatStore'
import { SseError } from '../lib/sse'
import { useAgent } from './agent'
import { forgetUser } from './forgetUser'
import { useSession } from './session'
import { useToast } from './toast'

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  script.length = 0
  sent.length = 0
  useSession().session = {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: true,
  }
})

/** 数一数「最后一条消息的正文」这个依赖被触发了几次。 */
function countRenders(read: () => unknown) {
  let n = 0
  const stop = watch(read, () => {
    n += 1
  })
  return {
    get count() {
      return n
    },
    stop,
  }
}

/** 造一道闸：await 它的流会停住，直到 open() 被调用。 */
function gate() {
  let open!: () => void
  const promise = new Promise<void>((resolve) => {
    open = resolve
  })
  return { promise, open }
}
const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

describe('问答 store', () => {
  it('每来一片文本都要触发一次重渲染，不能等流结束才一起出来', async () => {
    // 这条盯的是 Vue 的一个坑：把一个普通对象 push 进响应式数组之后，
    // 数组里存的是它的代理；继续拿**原始引用**去改属性，数据是变了，但依赖
    // 收集不到，界面要等到别的响应式写入（比如 streaming = false）才顺带刷一次。
    // 症状就是「不流式」——全部内容在结束的那一刻一起冒出来。
    script.push(
      { event: 'text', data: { delta: '第一段。' } },
      { event: 'text', data: { delta: '第二段。' } },
      { event: 'text', data: { delta: '第三段。' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()

    const renders = countRenders(() => agent.messages.at(-1)?.content)
    await agent.send('问一句')
    await nextTick()
    renders.stop()

    expect(agent.messages.at(-1)?.content).toBe('第一段。第二段。第三段。')
    expect(renders.count).toBeGreaterThanOrEqual(3)
  })

  it('工具事件也要边发生边可见', async () => {
    script.push(
      { event: 'tool', data: { name: 'get_index', args: {}, state: 'start' } },
      { event: 'tool', data: { name: 'get_index', args: {}, state: 'ok' } },
      { event: 'text', data: { delta: '好' } },
      { event: 'done', data: { stop: 'end_turn', steps: 1 } },
    )
    const agent = useAgent()
    agent.load()

    // 盯 assistant 那条，不是 .at(-1)——工具跑完会往后面追加一条 tool 指针，
    // .at(-1) 会漂走。
    const assistant = () => agent.messages.find((m) => m.role === 'assistant')
    const renders = countRenders(() => assistant()?.calls?.map((c) => c.state).join())
    await agent.send('问一句')
    await nextTick()
    renders.stop()

    // start 一次、变 ok 一次：两次都得让界面动，否则「查了几次」是结束后才出现的
    expect(renders.count).toBeGreaterThanOrEqual(2)
    const calls = assistant()?.calls ?? []
    expect(calls.map((c) => [c.name, c.state])).toEqual([['get_index', 'ok']])
  })

  it('工具跑完才把指针写进历史，且历史里不带正文', async () => {
    script.push(
      { event: 'tool', data: { name: 'get_doc', args: { basename: 'crm-库表结构' }, state: 'start' } },
      { event: 'tool', data: { name: 'get_doc', args: { basename: 'crm-库表结构' }, state: 'ok' } },
      { event: 'text', data: { delta: '见 [[crm-库表结构]]' } },
      { event: 'citation', data: { basename: 'crm-库表结构', section: null, provenance: {} } },
      { event: 'done', data: { stop: 'end_turn', steps: 1 } },
    )
    const agent = useAgent()
    agent.load()
    await agent.send('订单表')
    await nextTick()

    const roles = agent.messages.map((m) => m.role)
    expect(roles).toEqual(['user', 'assistant', 'tool'])
    const pointer = agent.messages.at(-1)!
    expect(pointer.tool).toBe('get_doc')
    expect(pointer.args).toEqual({ basename: 'crm-库表结构' })
    expect(pointer.content).toBeUndefined()
    expect(agent.messages[1].citations).toHaveLength(1)
  })

  it('done 事件的结束方式记在这条回答上（步数用尽时问答里要亮「报缺口」提示条）；落进历史、刷新后还在', async () => {
    script.push(
      { event: 'text', data: { delta: '查了很多次也没查全' } },
      { event: 'done', data: { stop: 'max_steps', steps: 8 } },
    )
    const agent = useAgent()
    agent.load()
    await agent.send('一个很绕的问题')

    expect(agent.messages[1].stop).toBe('max_steps')
    const saved = new ChatStore('henry').list()[0].messages
    expect(saved.find((m) => m.role === 'assistant')?.stop).toBe('max_steps')
  })

  it('传输层失败（网络 / 浏览器侧）写进 fallback 并打上 transport 标记——与服务端发的真降级可区分；落进历史后标记还在', async () => {
    script.push({ event: 'text', data: { delta: '查到一半' } })
    let boom!: (e: unknown) => void
    script.push(new Promise<void>((_, reject) => (boom = reject)))
    const agent = useAgent()
    agent.load()
    const sending = agent.send('一个问题')
    boom(new Error('Failed to fetch'))
    await sending

    expect(agent.messages[1].fallback).toEqual({ reason: 'Failed to fetch', results: [], transport: true })
    const saved = new ChatStore('henry').list()[0].messages
    expect(saved.find((m) => m.role === 'assistant')?.fallback?.transport).toBe(true)
  })

  it('服务端发的 fallback 事件是真降级：不带 transport 标记', async () => {
    script.push(
      { event: 'fallback', data: { reason: '模型超时', results: [{ basename: 'crm-Foo', title: 'Foo', snippet: '…' }] } },
      { event: 'done', data: { stop: 'error', steps: 1 } },
    )
    const agent = useAgent()
    agent.load()
    await agent.send('问一句')

    const fallback = agent.messages[1].fallback!
    expect(fallback.reason).toBe('模型超时')
    expect(fallback.results).toHaveLength(1)
    expect(fallback.transport).toBeUndefined()
  })

  it('真降级之后流又断了：保留真降级（别让传输错误把已检索到的结果和「真降级」的身份抹掉）', async () => {
    script.push({
      event: 'fallback',
      data: { reason: '模型超时', results: [{ basename: 'crm-Foo', title: 'Foo', snippet: '…' }] },
    })
    let boom!: (e: unknown) => void
    script.push(new Promise<void>((_, reject) => (boom = reject)))
    const agent = useAgent()
    agent.load()
    const sending = agent.send('问一句')
    boom(new Error('Failed to fetch'))
    await sending

    const fallback = agent.messages[1].fallback!
    expect(fallback.reason).toBe('模型超时')
    expect(fallback.results).toHaveLength(1)
    expect(fallback.transport).toBeUndefined()
  })

  it('流结束后 pending 落下来，历史里存得到这一段', async () => {
    script.push(
      { event: 'text', data: { delta: '答完了' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    await agent.send('问一句')
    await nextTick()

    expect(agent.messages.at(-1)?.pending).toBe(false)
    expect(agent.streaming).toBe(false)
    expect(agent.history[0]?.messages.at(-1)?.content).toBe('答完了')
  })

  it('老后端还发 file 事件也不理——文件卡片随私有区一起没了', async () => {
    script.push(
      { event: 'file', data: { name: '笔记.md', size: 3, mode: 'overwrite', created: true } },
      { event: 'text', data: { delta: '好' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    await agent.send('记一下')
    await nextTick()

    const answer = agent.messages.at(-1) as unknown as Record<string, unknown>
    expect(answer.content).toBe('好')
    expect(answer.files).toBeUndefined()
  })
})

describe('服务端一次收不下的', () => {
  const history = () => new ChatStore('henry').list()

  it('对话太长：前面的不发，在这条回答上说一句；页面上、历史里都还在', async () => {
    script.push({ event: 'text', data: { delta: '好' } }, { event: 'done', data: { stop: 'end_turn', steps: 0 } })
    const agent = useAgent()
    agent.load()
    for (let i = 0; i < 150; i += 1) {
      agent.conversation!.messages.push({ role: 'user', content: `问${i}` }, { role: 'assistant', content: `答${i}` })
    }
    await agent.send('接着问')
    expect(sent[0].messages.length).toBeLessThanOrEqual(200)
    expect(sent[0].messages[0].role).toBe('user')
    expect(sent[0].messages.at(-1)?.content).toBe('接着问')
    expect(agent.messages.at(-1)).toMatchObject({ content: '好', trimmed: true })
    expect(agent.messages).toHaveLength(302)
    expect(history()[0].messages).toHaveLength(302)
  })

  it('发得下的：不挂这个标记', async () => {
    script.push({ event: 'done', data: { stop: 'end_turn', steps: 0 } })
    const agent = useAgent()
    agent.load()
    await agent.send('问一句')
    expect(agent.messages[1].trimmed).toBeUndefined()
  })

  it('这一条自己就太长：不发、不存进会话，说清楚限多少、有多少', async () => {
    const agent = useAgent()
    agent.load()
    await agent.send('长'.repeat(20_001))
    expect(sent).toEqual([])
    expect(agent.messages).toEqual([])
    expect(history()).toEqual([])
    expect(agent.streaming).toBe(false)
    expect(useToast().items.map((t) => t.text)).toEqual(['一条最多 20,000 字，这条有 20,001 字，缩短后再发。'])
  })

  it('正好 20,000 字：照发', async () => {
    script.push({ event: 'done', data: { stop: 'end_turn', steps: 0 } })
    const agent = useAgent()
    agent.load()
    await agent.send('长'.repeat(20_000))
    expect(sent).toHaveLength(1)
  })
})

describe('回答途中切换会话', () => {
  const stored = () => new ChatStore('henry').list()

  it('切走后流式结果照样存回它自己那段，被切去的那段不受牵连', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '前半' } },
      g.promise,
      { event: 'text', data: { delta: '后半' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    // 先存一段 B，再回到 A 发问
    const b = new ChatStore('henry').create()
    b.messages.push({ role: 'user', content: 'B 的旧问题' })
    new ChatStore('henry').save(b)
    agent.load()
    agent.start()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()

    agent.select(b.id)
    const bId = b.id
    const bBefore = stored().find((c) => c.id === bId)!.updated_at
    await new Promise((resolve) => setTimeout(resolve, 5))
    g.open()
    await sending

    const a = stored().find((c) => c.id === aId)!
    expect(a.messages.find((m) => m.role === 'assistant')?.content).toBe('前半后半')
    expect(a.messages.find((m) => m.role === 'assistant')?.pending).toBe(false)
    // 流不许替 B 存：它的 updated_at 没动，历史顺序里 A 仍排在最前
    expect(stored().find((c) => c.id === bId)!.updated_at).toBe(bBefore)
    expect(stored()[0].id).toBe(aId)
    expect(agent.conversation!.id).toBe(bId)
  })

  it('切走再切回来，看到的是还在长的那个活对象', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '前半' } },
      g.promise,
      { event: 'text', data: { delta: '后半' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()
    agent.start()
    agent.select(aId)

    const answer = () => agent.messages.find((m) => m.role === 'assistant')
    expect(answer()?.content).toBe('前半')
    expect(answer()?.pending).toBe(true)
    g.open()
    await sending
    expect(answer()?.content).toBe('前半后半')
    expect(answer()?.pending).toBe(false)
  })

  it('流结束后从历史里选它，是完整的答案', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '完整答案' } },
      g.promise,
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()
    agent.start()
    g.open()
    await sending

    agent.select(aId)
    const answer = agent.messages.find((m) => m.role === 'assistant')
    expect(answer?.content).toBe('完整答案')
    expect(answer?.pending).toBe(false)
  })

  it('流着的会话被删掉后，流的收尾不会把它又存回来', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '前半' } },
      g.promise,
      { event: 'text', data: { delta: '后半' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()
    agent.remove(aId)
    g.open()
    await sending

    expect(stored().find((c) => c.id === aId)).toBeUndefined()
    expect(agent.history.find((c) => c.id === aId)).toBeUndefined()
    expect(agent.streaming).toBe(false)
  })

  it('流着的会话被清空全部后，流停住且不会回到历史里', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '前半' } },
      g.promise,
      { event: 'text', data: { delta: '后半' } },
    )
    const agent = useAgent()
    agent.load()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()
    agent.clearAll()
    await sending

    expect(stored().find((c) => c.id === aId)).toBeUndefined()
    expect(agent.history.find((c) => c.id === aId)).toBeUndefined()
    expect(agent.streaming).toBe(false)
  })

  it('流着的会话在别处被选中再删掉后，load 回到的仍是活对象', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '前半' } },
      g.promise,
      { event: 'text', data: { delta: '后半' } },
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    const c = new ChatStore('henry').create()
    c.messages.push({ role: 'user', content: '旧的' })
    new ChatStore('henry').save(c)
    agent.load()
    agent.start()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()
    const live = agent.conversation

    agent.select(c.id)
    agent.remove(c.id)
    expect(agent.conversation!.id).toBe(aId)
    expect(agent.conversation).toBe(live)
    g.open()
    await sending
    const answer = agent.messages.find((m) => m.role === 'assistant')
    expect(answer?.content).toBe('前半后半')
    expect(answer?.pending).toBe(false)
  })

  it('后台给流着的会话改名，后续存盘不会把标题改回去', async () => {
    const g = gate()
    script.push(
      { event: 'text', data: { delta: '前半' } },
      g.promise,
      { event: 'done', data: { stop: 'end_turn', steps: 0 } },
    )
    const agent = useAgent()
    agent.load()
    const aId = agent.conversation!.id
    const sending = agent.send('问一句')
    await flush()
    agent.start()
    agent.rename(aId, '  新标题  ')
    g.open()
    await sending

    expect(stored().find((c) => c.id === aId)!.title).toBe('新标题')
    agent.select(aId)
    expect(agent.conversation!.title).toBe('新标题')
  })
})

describe('问答时会话没了', () => {
  afterEach(() => {
    setUnauthorizedHandler(() => {})
    vi.unstubAllGlobals()
  })

  it('流回 401：走全局那条会话过期的路，这一问带着原因留在自己的历史里', async () => {
    vi.stubGlobal('fetch', async () => new Response('{"detail":"需要登录"}', {
      status: 401,
      headers: { 'content-type': 'application/json' },
    }))
    const expired = vi.fn(() => forgetUser())
    setUnauthorizedHandler(expired)
    const refused = Promise.reject(new SseError(401, '需要登录'))
    refused.catch(() => {})
    script.push(refused)

    const agent = useAgent()
    agent.load()
    await agent.send('问一句')

    expect(expired).toHaveBeenCalledOnce()
    expect(useSession().session).toBeNull()
    expect(agent.conversation).toBeNull()
    expect(agent.streaming).toBe(false)
    const [kept] = new ChatStore('henry').list()
    expect(kept.messages.map((m) => m.content)).toEqual(['问一句', ''])
    expect(kept.messages[1].pending).toBe(false)
    expect(kept.messages[1].fallback).toMatchObject({ reason: '登录已过期', transport: true })
  })

  it('流到一半会话被别的请求发现过期：停下来，已经答出来的部分存好，不会一直显示在生成', async () => {
    const g = gate()
    script.push({ event: 'text', data: { delta: '前半' } }, g.promise, { event: 'text', data: { delta: '后半' } })
    const agent = useAgent()
    agent.load()
    const sending = agent.send('问一句')
    await flush()
    forgetUser()
    await sending

    const [kept] = new ChatStore('henry').list()
    expect(kept.messages[1]).toMatchObject({ content: '前半', pending: false })
    expect(agent.conversation).toBeNull()
    expect(agent.history).toEqual([])
    expect(agent.streaming).toBe(false)
  })
})
