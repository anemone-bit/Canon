/**
 * 会话仓库：**只在浏览器里**。
 *
 * 服务端不存会话——没有表、没有增删改查端点。新建 / 切换 / 改名 / 删除 / 清空
 * 全在这里，删即清除。
 *
 * 两件事必须在代码里堵死，不能靠约定：
 *
 * 1. **key 里带 username。** localStorage 是按 origin 隔离的，不按人。共用一台
 *    机器的两个人，不带 username 就会互相看到对方的历史。
 * 2. **登出清掉当前用户那一份。** 换人登录之前把上一个人的东西抹掉。
 *
 * 还有一件不是安全但会咬人的：写满配额时按 updated_at 淘汰最旧的一段，
 * 并把这件事**说出来**（返回 evicted），不静默丢。
 */

const PREFIX = 'canon:chat:'

/** 服务端一次最多收几条、每条最多几个字（web/api/agent.py 的 MAX_HISTORY、MAX_TEXT）。 */
export const MAX_HISTORY = 200
export const MAX_TEXT = 20_000

export interface ChatToolCall {
  name: string
  args: Record<string, unknown>
  state: 'start' | 'ok' | 'error'
  detail?: string
}

export interface ChatCitation {
  basename: string
  section: string | null
  provenance: Record<string, unknown>
}

/**
 * 一条消息。
 *
 * `role: 'tool'` 的条目**故意不存正文**——服务端也不会收。存的是指针：
 * 工具名与参数。续聊时服务端按它用当下的可见范围重跑一遍。
 */
export interface ChatMessage {
  role: 'user' | 'assistant' | 'tool'
  content?: string
  tool?: string
  tool_call_id?: string
  args?: Record<string, unknown>
  /** 仅前端渲染用，不发给服务端 */
  calls?: ChatToolCall[]
  citations?: ChatCitation[]
  unsourced?: string[]
  /**
   * 回答没能给全，下面摆的是已经检索到的结果。`transport` 为真 = 不是服务端降级，而是浏览器侧的网络 / 传输失败
   * （reason 是错误信息、results 为空）：那不是「库里缺内容」，「报缺口」提示条不认它。旧会话里没有这个字段，
   * 当作服务端的降级，行为与以前一致。只在前端用，不发给服务端（toWire 只带 role / content）。
   */
  fallback?: { reason: string; results: unknown[]; transport?: boolean }
  /** 本轮压缩掉的早期工具结果条数（灰章用） */
  compacted?: number
  /** 对话太长，前面的一部分这一次没有发出去。只在前端用。 */
  trimmed?: boolean
  /** 本轮怎么结束的（SSE done 事件）：end_turn | max_steps | error。「报缺口」提示条认 max_steps；旧会话里没有。 */
  stop?: string
  pending?: boolean
}

export interface Conversation {
  id: string
  title: string
  created_at: number
  updated_at: number
  messages: ChatMessage[]
}

export interface SaveResult {
  ok: boolean
  evicted: number
}

function newId(): string {
  const c = globalThis.crypto
  if (c && 'randomUUID' in c) return c.randomUUID()
  return `c${Date.now()}${Math.random().toString(36).slice(2, 8)}`
}

/** 标题默认取首问前 30 字。 */
export function titleFrom(messages: ChatMessage[]): string {
  const first = messages.find((m) => m.role === 'user' && m.content?.trim())
  const text = (first?.content ?? '').trim().replace(/\s+/g, ' ')
  if (!text) return '新会话'
  return text.length > 30 ? `${text.slice(0, 30)}…` : text
}

export class ChatStore {
  private readonly key: string

  constructor(
    username: string,
    private readonly storage: Storage | null = safeStorage(),
  ) {
    this.key = PREFIX + username
  }

  /** 按 updated_at 倒序。读不出来或存了脏东西一律当空，不让界面崩在缓存上。 */
  list(): Conversation[] {
    if (!this.storage) return []
    let raw: string | null = null
    try {
      raw = this.storage.getItem(this.key)
    } catch {
      return []
    }
    if (!raw) return []
    try {
      const parsed = JSON.parse(raw)
      if (!Array.isArray(parsed)) return []
      return parsed.filter(isConversation).sort((a, b) => b.updated_at - a.updated_at)
    } catch {
      return []
    }
  }

  get(id: string): Conversation | null {
    return this.list().find((c) => c.id === id) ?? null
  }

  create(): Conversation {
    const now = Date.now()
    return { id: newId(), title: '新会话', created_at: now, updated_at: now, messages: [] }
  }

  /** 存一段（新建或覆盖）。配额满了就丢最旧的再试，最多丢到只剩这一段。 */
  save(conversation: Conversation): SaveResult {
    const next = { ...conversation, updated_at: Date.now() }
    if (!next.title || next.title === '新会话') next.title = titleFrom(next.messages)
    const rest = this.list().filter((c) => c.id !== next.id)
    return this.write([next, ...rest])
  }

  rename(id: string, title: string): void {
    const all = this.list()
    const found = all.find((c) => c.id === id)
    if (!found) return
    found.title = title.trim() || titleFrom(found.messages)
    this.write(all)
  }

  /** 删即清除。服务端本来也没有副本。 */
  remove(id: string): void {
    this.write(this.list().filter((c) => c.id !== id))
  }

  clear(): void {
    if (!this.storage) return
    try {
      this.storage.removeItem(this.key)
    } catch {
      /* 存不了也删不了，那本来就没东西 */
    }
  }

  private write(all: Conversation[]): SaveResult {
    if (!this.storage) return { ok: false, evicted: 0 }
    let items = [...all].sort((a, b) => b.updated_at - a.updated_at)
    let evicted = 0
    for (;;) {
      try {
        this.storage.setItem(this.key, JSON.stringify(items))
        return { ok: true, evicted }
      } catch {
        if (items.length <= 1) return { ok: false, evicted }
        items = items.slice(0, -1)
        evicted += 1
      }
    }
  }
}

/** 登出时清掉那个人的历史。 */
export function clearChatFor(username: string, storage: Storage | null = safeStorage()): void {
  new ChatStore(username, storage).clear()
}

/**
 * 发给服务端的形状：**只有指针，没有工具正文**。
 *
 * 渲染用的字段（calls / citations / …）一概不发——服务端不看，
 * 发过去只是浪费带宽，还会让人误以为它是上下文的一部分。
 */
export function toWire(messages: ChatMessage[]): ChatMessage[] {
  return messages
    .filter((m) => !m.pending)
    .map((m) => {
      if (m.role === 'tool') {
        return { role: 'tool' as const, tool: m.tool, tool_call_id: m.tool_call_id, args: m.args ?? {} }
      }
      return { role: m.role, content: m.content ?? '' }
    })
    .filter((m) => (m.role === 'tool' ? Boolean(m.tool) : true))
}

/** 有几个字，数法同服务端（Python 按码点数）：一个表情是一个字，`length` 会算成两个。 */
export function sizeOf(text: string): number {
  return text.length > MAX_TEXT ? [...text].length : text.length
}

const SHORTENED = '…（太长，后面的没有发送）'

/**
 * 裁到服务端一次收得下。超了是整个请求被拒，不裁的话一段对话聊长了就再也接不下去。
 *
 * 从最新的往回留，开头落在某一次提问上：工具指针离开它跟着的那条回答，服务端就不认了。一轮都留不下时
 * 只剩最后这一问（`slice(-1)`）。留下来的里面哪条太长，只发开头。`cut` = 有没发出去的，要说给人听。
 */
export function fitWire(wire: ChatMessage[]): { messages: ChatMessage[]; cut: boolean } {
  const from = wire.findIndex((m, i) => m.role === 'user' && wire.length - i <= MAX_HISTORY)
  let cut = from !== 0
  const messages = wire.slice(from).map((m) => {
    if (sizeOf(m.content ?? '') <= MAX_TEXT) return m
    cut = true
    const kept = [...m.content!].slice(0, MAX_TEXT - SHORTENED.length).join('')
    return { ...m, content: kept + SHORTENED }
  })
  return { messages, cut }
}

function isConversation(value: unknown): value is Conversation {
  if (!value || typeof value !== 'object') return false
  const c = value as Record<string, unknown>
  return (
    typeof c.id === 'string' &&
    typeof c.title === 'string' &&
    typeof c.updated_at === 'number' &&
    Array.isArray(c.messages)
  )
}

function safeStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null
  } catch {
    // 隐私模式 / 站点数据被禁：整个功能降级成「本次会话有效」，不崩
    return null
  }
}
