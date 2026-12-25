/**
 * 站内 agent 的会话状态。
 *
 * 抽屉与 `/ask` 共用**这一个 store**，所以在抽屉里聊到一半点「展开」，
 * `/ask` 是接着聊，不是新开一段。
 *
 * 会话只存在浏览器里。这里负责把 SSE 的增量写进当前那段，并**边收边落缓存**
 * ——断线或刷新后回来，看得到已完成的部分。
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { ChatStore, MAX_TEXT, clearChatFor, fitWire, sizeOf, toWire } from '../lib/chatStore'
import type { ChatMessage, Conversation } from '../lib/chatStore'
import { fmtCount } from '../lib/home'
import { SseError, streamSse } from '../lib/sse'
import { useSession } from './session'
import { useToast } from './toast'

/** 一轮流式生成：会话 + 它有没有被删掉（删了就不再存）+ 存到谁的历史里（中途换了人，也只存回提问的人名下）。 */
interface Run {
  conv: Conversation
  dropped: boolean
  store: ChatStore | null
}

export const useAgent = defineStore('agent', () => {
  const session = useSession()
  const toast = useToast()

  const conversation = ref<Conversation | null>(null)
  const history = ref<Conversation[]>([])
  const streaming = ref(false)
  const drawerOpen = ref(false)
  let controller: AbortController | null = null
  /**
   * 正在流式生成的那段会话。用户中途切到别的会话时，流照旧往这一段写、存进这一段；
   * 切回来（select 它的 id）拿到的也是这个活对象，而不是 localStorage 里过时的副本。
   * 这一段被删 / 被清空 / 登出抹掉时标 dropped 并置空，此后这一轮流不再存盘，免得把它又存回来。
   * 每一轮 send 各有各的令牌，stop() 后紧接着又发一轮时，前一轮的收尾不会动到后一轮。
   */
  let live: Run | null = null

  const username = computed(() => session.session?.user_id ?? '')
  const ready = computed(() => session.session?.llm_ready === true)
  const messages = computed<ChatMessage[]>(() => conversation.value?.messages ?? [])

  function store(): ChatStore | null {
    return username.value ? new ChatStore(username.value) : null
  }

  /** 这个 id 若正在流式，就用活对象，别用 localStorage 里过时的副本。 */
  function resolve(id: string, fallback: Conversation | null): Conversation | null {
    return live?.conv.id === id ? live.conv : fallback
  }

  function refresh() {
    history.value = store()?.list() ?? []
  }

  /** 打开界面时叫一次。没有会话就开一段空的，不让人对着空白发呆。 */
  function load() {
    refresh()
    if (!conversation.value) {
      const top = history.value[0]
      conversation.value = (top ? resolve(top.id, top) : null) ?? store()?.create() ?? null
    }
  }

  function start() {
    const fresh = store()?.create()
    if (fresh) conversation.value = fresh
    refresh()
  }

  function select(id: string) {
    const found = resolve(id, store()?.get(id) ?? null)
    if (found) conversation.value = found
  }

  function rename(id: string, title: string) {
    store()?.rename(id, title)
    // 存储里的标题是 rename 处理过的（trim / 空则取首问）；活对象与当前显示的都跟它一致，
    // 否则流式的后续存盘会把改名写回去
    const renamed = store()?.get(id)?.title ?? title
    if (live?.conv.id === id) live.conv.title = renamed
    if (conversation.value?.id === id) conversation.value.title = renamed
    refresh()
  }

  /** 删即清除——服务端本来也没有副本。 */
  function remove(id: string) {
    store()?.remove(id)
    if (live?.conv.id === id) discardLive()
    if (conversation.value?.id === id) conversation.value = null
    refresh()
    if (!conversation.value) load()
  }

  function clearAll() {
    store()?.clear()
    if (live) discardLive()
    conversation.value = null
    refresh()
    load()
  }

  /** 登出时把这个人的历史抹掉。 */
  function wipe(who: string) {
    if (live) discardLive()
    clearChatFor(who)
    forget()
  }

  /** 会话没了：放下内存里的，存在浏览器里的留着——按人分开，同一个人登录回来接着看。 */
  function forget() {
    if (live) {
      // 没答完的那段收个尾再存，免得登录回来它一直显示「思考中…」
      for (const m of live.conv.messages) if (m.pending) m.pending = false
      persist(live.conv, live.store)
      discardLive()
    }
    conversation.value = null
    history.value = []
    drawerOpen.value = false
  }

  /** 流式中的那段被删了：停流，且不再存它。 */
  function discardLive() {
    if (live) live.dropped = true
    live = null
    stop()
  }

  function persist(target: Conversation, to: ChatStore | null) {
    const result = to?.save(target)
    if (result && !result.ok) {
      toast.push('浏览器存不下了，这段没能存进历史（刷新后会丢）。', 'bad')
    } else if (result && result.evicted > 0) {
      toast.push(`本地空间不够，淘汰了最旧的 ${result.evicted} 段历史。`, 'warn')
    }
    refresh()
  }

  function stop() {
    controller?.abort()
    controller = null
    streaming.value = false
  }

  /** 这一条发不发得了。太长的服务端不收：当场说，返回 false——调用的地方别清输入框。 */
  function accepts(text: string): boolean {
    const size = sizeOf(text.trim())
    if (size <= MAX_TEXT) return true
    toast.push(`一条最多 ${fmtCount(MAX_TEXT)} 字，这条有 ${fmtCount(size)} 字，缩短后再发。`, 'warn')
    return false
  }

  async function send(text: string, docContext?: string) {
    const body = text.trim()
    if (!body || streaming.value || !accepts(body)) return
    if (!conversation.value) load()
    const current = conversation.value
    if (!current) return

    current.messages.push({ role: 'user', content: body })
    current.messages.push({ role: 'assistant', content: '', pending: true })
    // **必须拿回数组里的那个代理**，不能继续用刚才那个普通对象。
    // conversation 是个 ref，里面的对象被深度转成了响应式；push 进去之后数组里
    // 存的是代理，而原始引用指向同一份数据。拿原始引用改属性，数据会变、依赖却
    // 收集不到——界面要等到别的响应式写入（streaming = false）才顺带刷一次，
    // 表现就是「不流式」：全部内容在结束那一刻一起冒出来。
    const answer = current.messages[current.messages.length - 1]
    const run: Run = { conv: current, dropped: false, store: store() }
    live = run
    const { messages: wire, cut } = fitWire(toWire(current.messages))
    if (cut) answer.trimmed = true
    persist(current, run.store)

    streaming.value = true
    const mine = (controller = new AbortController())
    try {
      for await (const event of streamSse(
        '/api/agent/ask',
        { messages: wire, doc_context: docContext },
        { signal: mine.signal },
      )) {
        apply(current, answer, event.event, event.data)
        // 边收边落缓存：断线或刷新回来看得到已完成的部分
        if ((event.event === 'tool' || event.event === 'done') && !run.dropped) persist(current, run.store)
      }
    } catch (error) {
      if ((error as Error)?.name === 'AbortError') {
        answer.content = `${answer.content}\n\n（已停止）`
      } else if (error instanceof SseError && error.status === 401) {
        answer.fallback = { reason: '登录已过期', results: [], transport: true }
        // 流不走 api 层，那边的「会话过期」处理轮不到。重取一次会话，让它按同一条路收拾、去登录页
        await session.refresh()
      } else if (!answer.fallback) {
        // 浏览器侧的网络 / 传输失败：借 fallback 把原因摆出来，但打上 transport 标记——它不是「库里缺内容」，
        // 「报缺口」提示条不该认它。服务端已经发过真降级的就保留那一份（带着已检索到的结果），别拿传输错误盖掉
        answer.fallback = {
          reason: error instanceof Error ? error.message : '请求失败',
          results: [],
          transport: true,
        }
      }
    } finally {
      answer.pending = false
      // 只收拾自己的摊子：stop() 之后可能已经开了下一轮，别把人家的 live / 控制器清掉
      if (!run.dropped) persist(current, run.store)
      if (live === run) live = null
      if (controller === mine) {
        streaming.value = false
        controller = null
      }
    }
  }

  return {
    conversation,
    history,
    messages,
    streaming,
    drawerOpen,
    ready,
    load,
    start,
    select,
    rename,
    remove,
    clearAll,
    wipe,
    forget,
    accepts,
    send,
    stop,
  }
})

/** 把一个 SSE 事件写进当前这段会话。 */
function apply(
  conversation: Conversation,
  answer: ChatMessage,
  name: string,
  data: unknown,
): void {
  const payload = (data ?? {}) as Record<string, any>
  switch (name) {
    case 'text':
      answer.content = `${answer.content ?? ''}${payload.delta ?? ''}`
      return
    case 'tool': {
      answer.calls = answer.calls ?? []
      const open = answer.calls.find(
        (c) => c.name === payload.name && c.state === 'start' && payload.state !== 'start',
      )
      if (payload.state === 'start') {
        answer.calls.push({ name: payload.name, args: payload.args ?? {}, state: 'start' })
      } else if (open) {
        open.state = payload.state
        open.detail = payload.detail
        // 工具跑完了才把指针写进历史——跑一半就存，续聊时会重跑一个没结果的调用
        conversation.messages.push({
          role: 'tool',
          tool: payload.name,
          tool_call_id: `t${conversation.messages.length}`,
          args: payload.args ?? {},
        })
      }
      return
    }
    case 'citation':
      answer.citations = [...(answer.citations ?? []), payload as any]
      return
    case 'unsourced':
      answer.unsourced = payload.markers ?? []
      return
    case 'fallback':
      answer.fallback = { reason: payload.reason ?? '', results: payload.results ?? [] }
      return
    case 'compact':
      // 降级要说出来——压缩了几条早期工具结果
      answer.compacted = (answer.compacted ?? 0) + (Number(payload.stubbed) || 0)
      return
    case 'done':
      // 结束方式记在回答上：步数用尽的回答，问答里把「报缺口」亮成提示条（知识缺口）
      if (typeof payload.stop === 'string') answer.stop = payload.stop
      return
    default:
      return
  }
}
