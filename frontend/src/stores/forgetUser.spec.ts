import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const nav = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, nav } }
})

import { ChatStore } from '../lib/chatStore'
import type { Session } from '../types'
import { useAgent } from './agent'
import { useFeedback } from './feedback'
import { forgetOnSwitch, forgetUser } from './forgetUser'
import { useNav } from './nav'
import { useSession } from './session'
import { useToast } from './toast'
import { useUi } from './ui'

const person = (user_id: string): Session => ({
  user_id,
  roles: ['dev'],
  scopes: [],
  is_admin: false,
  index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
  stale_days: 90,
  llm_ready: true,
})
const doc = (basename: string, dir: string) => ({ basename, title: basename, dir })

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  nav.mockReset()
})
afterEach(() => {
  vi.unstubAllGlobals()
})

describe('会话结束：换一个人登录时，看不到上一个人的东西', () => {
  it('目录树重新取，问答从自己的历史开始；上一个人的提问不会存到自己名下', async () => {
    const session = useSession()
    session.session = person('zhangsan')
    nav.mockResolvedValueOnce({ docs: [doc('名单', 'secret')] })
    await useNav().load()
    const agent = useAgent()
    agent.load()
    agent.conversation!.messages.push({ role: 'user', content: '只有张三问过的事' })
    new ChatStore('zhangsan').save(agent.conversation!)

    forgetUser()
    expect(session.session).toBeNull()
    expect(useNav().docs).toEqual([])

    session.session = person('lisi')
    nav.mockResolvedValueOnce({ docs: [doc('上手', 'guides')] })
    await useNav().load()
    agent.load()
    expect(useNav().docs.map((d) => d.basename)).toEqual(['上手'])
    expect(agent.messages).toEqual([])
    expect(agent.history).toEqual([])
    // 历史按人存在浏览器里：张三自己登录回来还在
    expect(new ChatStore('zhangsan').list()).toHaveLength(1)
    expect(new ChatStore('lisi').list()).toEqual([])
  })

  it('上一个人的清单请求晚到一步：不收，也不挡下一个人取自己的', async () => {
    let late!: (value: unknown) => void
    nav.mockReturnValueOnce(new Promise((resolve) => (late = resolve)))
    const store = useNav()
    void store.load()

    forgetUser()
    nav.mockResolvedValueOnce({ docs: [doc('上手', 'guides')] })
    await store.load()
    late({ docs: [doc('名单', 'secret')] })
    await flushPromises()
    expect(store.docs.map((d) => d.basename)).toEqual(['上手'])
    expect(store.loading).toBe(false)
  })

  it('开着的面板、反馈对话框、常驻的提示一起收掉；目录树收放是这台浏览器的偏好，不动', () => {
    const ui = useUi()
    ui.toggleTree()
    const open = ui.treeOpen
    ui.openConnect()
    ui.openNavDrawer()
    ui.connectAllowWrite = true
    useAgent().drawerOpen = true
    useFeedback().ask('名单', { quote: '一段原文', section: '' })
    useToast().push('张三的提示', 'warn', true)

    forgetUser()
    expect([ui.connectOpen, ui.navDrawerOpen, ui.connectAllowWrite]).toEqual([false, false, false])
    expect(ui.treeOpen).toBe(open)
    expect(useAgent().drawerOpen).toBe(false)
    expect(useFeedback().request).toBeNull()
    expect(useToast().items).toEqual([])
  })
})

describe('没登出就换了人：别的标签页里换了个号登录，cookie 是共用的，这边重取会话才知道', () => {
  /** 正在答的一轮：说完「前半」就停在那里，中止了才结束。 */
  function answering() {
    vi.stubGlobal('fetch', async (_url: string, init: RequestInit) => {
      const body = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('event: text\ndata: {"delta":"前半"}\n\n'))
          init.signal!.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')))
        },
      })
      return new Response(body, { headers: { 'content-type': 'text/event-stream' } })
    })
  }

  it('都放下、整页刷新；正在答的那一轮停掉，存在提问的人名下，不进新来的人的历史', async () => {
    const reload = vi.fn()
    const session = useSession()
    session.session = person('zhangsan')
    forgetOnSwitch(undefined, reload)
    nav.mockResolvedValueOnce({ docs: [doc('名单', 'secret')] })
    await useNav().load()
    const agent = useAgent()
    agent.load()
    answering()
    const sending = agent.send('只有张三问过的事')
    await vi.waitFor(() => expect(agent.messages[1]?.content).toBe('前半'))

    session.session = person('lisi')
    expect(reload).toHaveBeenCalledOnce()
    expect(session.session?.user_id).toBe('lisi')
    expect(useNav().docs).toEqual([])
    await sending
    expect(agent.streaming).toBe(false)
    expect(agent.messages).toEqual([])
    expect(new ChatStore('lisi').list()).toEqual([])
    const [kept] = new ChatStore('zhangsan').list()
    expect(kept.messages.map((m) => m.content)).toEqual(['只有张三问过的事', '前半'])
    expect(kept.messages[1].pending).toBe(false)
  })

  it('同一个人重取会话、过期、重新登录：都不算换人，不刷新', async () => {
    const reload = vi.fn()
    const session = useSession()
    session.session = person('zhangsan')
    forgetOnSwitch(undefined, reload)
    nav.mockResolvedValue({ docs: [doc('名单', 'secret')] })
    await useNav().load()
    session.session = person('zhangsan')
    expect(useNav().docs).toHaveLength(1)
    forgetUser()
    session.session = person('lisi')
    expect(reload).not.toHaveBeenCalled()
  })
})
