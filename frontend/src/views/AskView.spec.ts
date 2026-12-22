import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import type { Conversation } from '../lib/chatStore'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'
import AskView from './AskView.vue'

// jsdom 没实现 <dialog> 的模态行为，只补上两个方法（照 AskDialog.spec.ts）。
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

const convo = (id: string, title: string, updated_at: number): Conversation => ({
  id,
  title,
  created_at: updated_at,
  updated_at,
  messages: [
    { role: 'user', content: title },
    { role: 'assistant', content: '答' },
  ],
})

function seed(conversations: Conversation[]) {
  localStorage.setItem('canon:chat:henry', JSON.stringify(conversations))
}

let wrapper: VueWrapper | null = null

function mountIt() {
  wrapper = mount(AskView, {
    attachTo: document.body,
    // 对话面板有自己的测试（ChatPanel.spec.ts）；这里只看历史栏
    global: { stubs: { ChatPanel: true, RouterLink: RouterLinkStub } },
  })
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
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

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('问答页的历史栏', () => {
  it('有对话时页面有一个只给读屏器的 h1「问答」', () => {
    seed([convo('a', '第一段', 1000)])
    const h1 = mountIt().findAll('h1')
    expect(h1.map((h) => h.text())).toEqual(['问答'])
    expect(h1[0].classes()).toContain('sr-only')
  })

  // 护栏：对话面板在这里是替身，「问问知识库」是 h1 那一半由 ChatPanel.spec 的空会话用例钉住
  it('空会话不加这个 h1：那时对话面板里的「问问知识库」就是页面的 h1', () => {
    expect(mountIt().find('h1').exists()).toBe(false)
  })

  it('手机上的「历史」折叠键：默认收起，aria-expanded 跟着点击换、控制 #ask-history', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000)])
    const view = mountIt()
    const toggle = view.get('button.histoggle')
    expect(toggle.text()).toContain('历史')
    expect(toggle.get('.count').text()).toBe('2')
    expect(toggle.attributes('aria-controls')).toBe('ask-history')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(view.get('#ask-history').classes()).not.toContain('open')
    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect(view.get('#ask-history').classes()).toContain('open')
    // 折叠只是手机上的样子：历史行一直在 DOM 里，桌面照常能点
    expect(view.findAll('#ask-history .list li')).toHaveLength(2)
    // 在展开的历史里选了一段就收起：对话别被展开的列表推到下面
    await view.findAll('#ask-history .pick')[1].trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('false')
  })

  it('手机上在展开的历史里点选一段：历史收起后焦点落到「历史 N」折叠键，不掉到 body', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000)])
    // jsdom 没有 checkVisibility：补一个，收起的历史里的东西算看不见（桌面上历史常开，不走这条）
    const proto = HTMLElement.prototype as { checkVisibility?: () => boolean }
    proto.checkVisibility = function (this: HTMLElement) {
      return !this.closest('.histbody:not(.open)')
    }
    try {
      const view = mountIt()
      const toggle = view.get('button.histoggle')
      await toggle.trigger('click')
      const pick = view.findAll('#ask-history .pick')[1].element as HTMLElement
      pick.focus()
      await view.findAll('#ask-history .pick')[1].trigger('click')
      await flushPromises()
      expect(document.activeElement).toBe(toggle.element)
    } finally {
      delete proto.checkVisibility
    }
  })

  it('按更新时间倒序；当前那段高亮、标 aria-current；标题放不下时 title 给全名', () => {
    const long = 'account服务目前已知的坑有哪些以及怎么绕过去比较稳妥…'
    seed([convo('a', '第一段', 1000), convo('b', long, 2000)])
    const rows = mountIt().findAll('.list li')
    expect(rows.map((r) => r.get('.title').text())).toEqual([long, '第一段'])
    expect(rows[0].classes()).toContain('on')
    expect(rows[0].get('.pick').attributes('aria-current')).toBe('true')
    expect(rows[1].get('.pick').attributes('aria-current')).toBeUndefined()
    expect(rows[0].get('.pick').attributes('title')).toBe(long)
  })

  it('点一段就切过去', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000)])
    const view = mountIt()
    await view.findAll('.list .pick')[1].trigger('click')
    expect(useAgent().conversation?.id).toBe('a')
    expect(view.findAll('.list li')[1].classes()).toContain('on')
  })

  it('「新会话」换成一段空的', async () => {
    seed([convo('a', '第一段', 1000)])
    const view = mountIt()
    await view.get('button.newchat').trigger('click')
    const agent = useAgent()
    expect(agent.conversation?.id).not.toBe('a')
    expect(agent.messages).toHaveLength(0)
  })

  it('改名、删除是带 aria-label 的图标按钮', () => {
    seed([convo('a', '第一段', 1000)])
    const row = mountIt().get('.list li')
    expect(row.find('.acts button[aria-label="改名"]').exists()).toBe(true)
    expect(row.find('.acts button[aria-label="删除"]').exists()).toBe(true)
  })

  it('删除要先确认；确认框里的删除键整颗变红；确认后从历史里拿掉', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000)])
    const view = mountIt()
    await view.findAll('.list li')[0].get('button[aria-label="删除"]').trigger('click')
    await flushPromises()

    const submit = view.get('dialog button[type="submit"]')
    expect(submit.text()).toBe('删除')
    expect(submit.classes()).toEqual(expect.arrayContaining(['primary', 'danger']))

    await view.get('dialog form').trigger('submit')
    await flushPromises()
    expect(view.findAll('.list li').map((r) => r.get('.title').text())).toEqual(['第一段'])
  })

  it('对话框开着时这一行标成 pending（两颗按钮不藏，取消 / Esc 时焦点还得回来）；关掉就撤', async () => {
    seed([convo('a', '第一段', 1000)])
    const view = mountIt()
    await view.get('.list li button[aria-label="改名"]').trigger('click')
    await flushPromises()
    expect(view.get('.list li').classes()).toContain('pending')

    await view.get('dialog footer button.ghost').trigger('click')
    await flushPromises()
    expect(view.get('.list li').classes()).not.toContain('pending')
  })

  it('确认删除后焦点落到顶上来的那一行；删到一行不剩落到「新会话」', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000)])
    const view = mountIt()
    await view.findAll('.list li')[0].get('button[aria-label="删除"]').trigger('click')
    await flushPromises()
    await view.get('dialog form').trigger('submit')
    await flushPromises()
    expect(document.activeElement).toBe(view.get('.list .pick').element)

    await view.get('.list li button[aria-label="删除"]').trigger('click')
    await flushPromises()
    await view.get('dialog form').trigger('submit')
    await flushPromises()
    expect(document.activeElement).toBe(view.get('button.newchat').element)
  })

  it('删的是最后一行：焦点落到新的最后一行', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000), convo('c', '第三段', 3000)])
    const view = mountIt()
    await view.findAll('.list li')[2].get('button[aria-label="删除"]').trigger('click')
    await flushPromises()
    await view.get('dialog form').trigger('submit')
    await flushPromises()
    const picks = view.findAll('.list .pick')
    expect(picks).toHaveLength(2)
    expect(document.activeElement).toBe(picks[1].element)
  })

  it('删除确认期间历史被重排：焦点按确认那一刻该行的位置算，不按点删除时的位置', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000), convo('c', '第三段', 3000)])
    const view = mountIt()
    // 顺序是 c b a；点 b（下标 1）的删除
    await view.findAll('.list li')[1].get('button[aria-label="删除"]').trigger('click')
    await flushPromises()
    // 对话框开着，流式保存把 b 顶到最前：b c a
    const history = useAgent().history
    history.unshift(history.splice(1, 1)[0])
    await view.get('dialog form').trigger('submit')
    await flushPromises()
    // 删掉 b 后剩 c a；b 确认时在下标 0 → 焦点落 c（按点击时的下标 1 会落到 a）
    const picks = view.findAll('.list .pick')
    expect(picks.map((p) => p.get('.title').text())).toEqual(['第三段', '第一段'])
    expect(document.activeElement).toBe(picks[0].element)
  })

  it('清空全部：确认后焦点落到「新会话」', async () => {
    seed([convo('a', '第一段', 1000), convo('b', '第二段', 2000)])
    const view = mountIt()
    const clear = view.findAll('button').find((b) => b.text() === '清空全部')!
    await clear.trigger('click')
    await flushPromises()
    await view.get('dialog form').trigger('submit')
    await flushPromises()
    expect(view.find('.list').exists()).toBe(false)
    expect(document.activeElement).toBe(view.get('button.newchat').element)
  })

  it('一段历史都没有：说「还没有会话。」，不给「清空全部」', () => {
    const view = mountIt()
    expect(view.get('.none').text()).toBe('还没有会话。')
    expect(view.findAll('button').some((b) => b.text() === '清空全部')).toBe(false)
  })
})
