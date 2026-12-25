import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Conversation } from '../lib/chatStore'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import ChatPanel from './ChatPanel.vue'

// jsdom 没有 Element.scrollTo；面板切会话、发送时都会滚到底。
beforeAll(() => {
  Element.prototype.scrollTo = vi.fn() as unknown as typeof Element.prototype.scrollTo
  // jsdom 没实现 <dialog> 的模态行为（报缺口的对话框用）
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

function login(ready: boolean) {
  useSession().session = {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: ready,
  }
}

/** 往这个人的历史里塞几段会话——store 在面板挂载时读它（lib/chatStore.ts 的 key 规则）。 */
function seed(conversations: Conversation[]) {
  localStorage.setItem('canon:chat:henry', JSON.stringify(conversations))
}

const answered = (content = '答过的'): Conversation => ({
  id: 'a',
  title: '旧的',
  created_at: 1,
  updated_at: 1,
  messages: [
    { role: 'user', content: '问过的' },
    { role: 'assistant', content },
  ],
})

const mountIt = (props: { docContext?: string | null; compact?: boolean } = {}) =>
  mount(ChatPanel, { props, global: { stubs: { RouterLink: RouterLinkStub } } })

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
})

describe('对话面板', () => {
  it('有回复时根上挂 hasnav：右下角的回复跳转小卡占着地方，消息列给它让位', () => {
    login(true)
    seed([answered()])
    expect(mountIt().get('.chat').classes()).toContain('hasnav')
  })

  it('空会话：大瓦片、「问问知识库」、两张说明卡；「去签一枚 token」链到 /tokens', () => {
    login(true)
    const wrapper = mountIt()
    expect(wrapper.find('.hello .hero').exists()).toBe(true)
    expect(wrapper.get('h1').text()).toBe('问问知识库')
    expect(wrapper.findAll('.tip .tip-title').map((t) => t.text())).toEqual([
      '只基于知识库里已有的内容',
      '要读代码、跑命令、动手改？',
    ])
    const tokens = wrapper.findAllComponents(RouterLinkStub).find((l) => l.text() === '去签一枚 token')
    expect(tokens?.props('to')).toBe('/tokens')
  })

  it('抽屉里（compact）标题降成 h2——页面上已经有自己的 h1', () => {
    login(true)
    const wrapper = mountIt({ compact: true })
    expect(wrapper.find('h1').exists()).toBe(false)
    expect(wrapper.get('h2').text()).toBe('问问知识库')
  })

  it('模型没配：说清楚为什么，输入框与发送都灰掉，不出说明卡', () => {
    login(false)
    const wrapper = mountIt()
    expect(wrapper.get('h1').text()).toBe('问问知识库')
    expect(wrapper.get('.notready').text()).toContain('服务端没有配置模型。')
    expect(wrapper.find('.tip').exists()).toBe(false)
    expect(wrapper.get('textarea').attributes('disabled')).toBeDefined()
    expect(wrapper.get('button.send').attributes('disabled')).toBeDefined()
  })

  it('模型没配：文本里没有环境变量名；admin 有指向 /admin/settings 的链接，普通人没有、改成请管理员去配', () => {
    login(false)
    const admin = mountIt()
    const note = admin.get('.notready')
    expect(note.text()).not.toContain('CANON_')
    expect(note.text()).toBe(
      '服务端没有配置模型。 检索、阅读都不受影响，只是问答发不出去——到系统设置里配置模型。',
    )
    const link = admin.findAllComponents(RouterLinkStub).find((l) => l.text() === '系统设置')
    expect(link?.props('to')).toBe('/admin/settings')
    admin.unmount()

    login(false)
    useSession().session!.is_admin = false
    const plain = mountIt()
    const text = plain.get('.notready').text()
    expect(text).not.toContain('CANON_')
    expect(text).toContain('请管理员在「系统设置」里配置模型。')
    expect(plain.findAllComponents(RouterLinkStub).find((l) => l.props('to') === '/admin/settings')).toBeUndefined()
  })

  it('模型没配但有旧历史：提示顶在最上面，消息照常画出来', () => {
    seed([answered()])
    login(false)
    const wrapper = mountIt()
    expect(wrapper.find('.hello').exists()).toBe(false)
    expect(wrapper.get('.content').element.firstElementChild?.classList.contains('notready')).toBe(true)
    expect(wrapper.findAll('.msg')).toHaveLength(2)
  })

  it('没字发不出去；Enter 发出去、带上文档名，输入框清空', async () => {
    login(true)
    const agent = useAgent()
    const send = vi.spyOn(agent, 'send').mockResolvedValue(undefined)
    const wrapper = mountIt({ docContext: 'account' })
    const button = wrapper.get('button.send')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('aria-label')).toBe('发送')

    const box = wrapper.get('textarea')
    await box.setValue('account 有哪些坑')
    expect(wrapper.get('button.send').attributes('disabled')).toBeUndefined()
    await box.trigger('keydown', { key: 'Enter' })
    expect(send).toHaveBeenCalledWith('account 有哪些坑', 'account')
    expect((box.element as HTMLTextAreaElement).value).toBe('')
  })

  it('一条太长服务端不收：提示一声，字还在输入框里，不进会话', async () => {
    login(true)
    const agent = useAgent()
    const wrapper = mountIt()
    const box = wrapper.get('textarea')
    const long = '长'.repeat(20_001)
    await box.setValue(long)
    await box.trigger('keydown', { key: 'Enter' })
    expect((box.element as HTMLTextAreaElement).value).toBe(long)
    expect(agent.messages).toEqual([])
    expect(useToast().items[0].text).toContain('缩短后再发')
  })

  it('Shift+Enter 是换行，不发送', async () => {
    login(true)
    const send = vi.spyOn(useAgent(), 'send').mockResolvedValue(undefined)
    const wrapper = mountIt()
    const box = wrapper.get('textarea')
    await box.setValue('第一行')
    await box.trigger('keydown', { key: 'Enter', shiftKey: true })
    expect(send).not.toHaveBeenCalled()
    expect((box.element as HTMLTextAreaElement).value).toBe('第一行')
  })

  it('输入法用回车上屏候选词（Chrome 标 isComposing；Safari 那一下 keyCode 229）：不发送（与 C34 同一个坑）', async () => {
    login(true)
    const send = vi.spyOn(useAgent(), 'send').mockResolvedValue(undefined)
    const wrapper = mountIt()
    const box = wrapper.get('textarea')
    await box.setValue('账号')
    await box.trigger('keydown', { key: 'Enter', isComposing: true })
    await box.trigger('keydown', { key: 'Enter', keyCode: 229 })
    expect(send).not.toHaveBeenCalled()
    expect((box.element as HTMLTextAreaElement).value).toBe('账号')
  })

  it('生成中：发送键就地换成停止，点了就停', async () => {
    login(true)
    const agent = useAgent()
    const stop = vi.spyOn(agent, 'stop')
    agent.streaming = true
    const wrapper = mountIt()
    const button = wrapper.get('button.send')
    expect(button.attributes('aria-label')).toBe('停止')
    expect(button.classes()).toContain('stop')
    expect(button.attributes('disabled')).toBeUndefined()
    await wrapper.get('form').trigger('submit')
    expect(stop).toHaveBeenCalled()
  })

  it('带着当前文档：输入框里一枚 chip，占位符也换成就这一篇问', () => {
    login(true)
    const wrapper = mountIt({ docContext: 'account' })
    expect(wrapper.get('.ctx').text()).toBe('带着 account')
    expect(wrapper.get('textarea').attributes('placeholder')).toBe('就「account」问点什么…')
  })

  it('说明卡里「点右下角的球」那半句单独包一层：手机上球不浮在页面上，它藏起来，字一个不改', () => {
    login(true)
    const hint = mountIt().get('.tip .fabhint')
    expect(hint.text()).toBe('，或者点右下角的「一键接入」球，把整段接入提示词复制走')
  })
})

describe('对话面板里的「报缺口」（知识缺口）', () => {
  function loginWithWriteback(on: boolean) {
    login(true)
    useSession().session!.writeback = { enabled: on, ready: on, reason: null }
  }

  const twoRounds = (): Conversation => ({
    id: 'b',
    title: '两轮',
    created_at: 1,
    updated_at: 1,
    messages: [
      { role: 'user', content: '第一个问题' },
      { role: 'assistant', content: '第一个回答', stop: 'end_turn' },
      { role: 'tool', tool: 'search_kb', tool_call_id: 't2', args: {} },
      { role: 'user', content: '第二个问题：退款怎么对账？' },
      { role: 'assistant', content: '第二个回答', stop: 'end_turn' },
    ],
  })

  it('每条回答各有一个入口；点第二条的，对话框里预填的是它前面那条用户问题（不是第一个，也不是工具指针）', async () => {
    loginWithWriteback(true)
    seed([twoRounds()])
    const wrapper = mountIt()
    const entries = wrapper.findAll('.gapentry button')
    expect(entries).toHaveLength(2)
    await entries[1].trigger('click')
    await flushPromises()
    expect((wrapper.get('dialog textarea').element as HTMLTextAreaElement).value).toBe('第二个问题：退款怎么对账？')
    wrapper.unmount()
  })

  it('第一条回答对应第一个问题', async () => {
    loginWithWriteback(true)
    seed([twoRounds()])
    const wrapper = mountIt()
    await wrapper.findAll('.gapentry button')[0].trigger('click')
    await flushPromises()
    expect((wrapper.get('dialog textarea').element as HTMLTextAreaElement).value).toBe('第一个问题')
    wrapper.unmount()
  })

  it('写回没开：一个入口都没有', () => {
    loginWithWriteback(false)
    seed([twoRounds()])
    const wrapper = mountIt()
    expect(wrapper.find('.gapentry').exists()).toBe(false)
  })
})
