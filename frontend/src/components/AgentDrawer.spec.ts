import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import type { Pinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import AgentDrawer from './AgentDrawer.vue'
import ChatPanel from './ChatPanel.vue'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'
import type { Session } from '../types'

const Blank = defineComponent({ render: () => h('div') })

const session: Session = {
  user_id: 'henry',
  roles: ['admin'],
  scopes: [],
  is_admin: true,
  index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
  stale_days: 90,
  llm_ready: true,
}

let pinia: Pinia
let wrapper: VueWrapper | null = null

/** 带一个输入框的对话面板替身：看打开时焦点给不给输入框（手机上不给，免得一打开就弹出软键盘）。 */
const InputPanel = defineComponent({ render: () => h('textarea', { 'aria-label': '问题' }) })

async function mountAt(path: string, { open = true, login = true, attach = false, input = false } = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: Blank },
      { path: '/doc/:basename(.*)', name: 'doc', component: Blank },
      { path: '/ask', name: 'ask', component: Blank },
    ],
  })
  await router.push(path)
  await router.isReady()
  if (login) useSession(pinia).session = session
  useAgent(pinia).drawerOpen = open
  // 对话面板有自己的测试（ChatPanel.spec.ts）；这里只看抽屉的头与外框
  wrapper = mount(AgentDrawer, {
    // 要测焦点就得挂进 document：游离的节点 focus() 不生效
    attachTo: attach ? document.body : undefined,
    global: { plugins: [pinia, router], stubs: { ChatPanel: input ? InputPanel : true } },
  })
  return { wrapper, router }
}

beforeEach(() => {
  pinia = createPinia()
  localStorage.clear()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('问答抽屉', () => {
  it('关着不画', async () => {
    const { wrapper } = await mountAt('/', { open: false })
    expect(wrapper.find('aside').exists()).toBe(false)
  })

  it('没登录不画', async () => {
    const { wrapper } = await mountAt('/', { login: false })
    expect(wrapper.find('aside').exists()).toBe(false)
  })

  it('在文档页：头部写「就「account」提问」，篇名交给对话面板', async () => {
    const { wrapper } = await mountAt('/doc/account')
    expect(wrapper.get('header .title').text()).toBe('问答')
    expect(wrapper.get('header .sub').text()).toBe('就「account」提问')
    const panel = wrapper.getComponent(ChatPanel)
    expect(panel.props('docContext')).toBe('account')
    expect(panel.props('compact')).toBe(true)
  })

  it('不在文档页：没有副标题，也不带篇名', async () => {
    const { wrapper } = await mountAt('/')
    expect(wrapper.find('header .sub').exists()).toBe(false)
    expect(wrapper.getComponent(ChatPanel).props('docContext')).toBeNull()
  })

  it('「展开」关掉抽屉、到 /ask 接着聊', async () => {
    const { wrapper, router } = await mountAt('/doc/account')
    await wrapper.get('header [aria-label="展开"]').trigger('click')
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(false)
    expect(router.currentRoute.value.name).toBe('ask')
  })

  it('「新会话」换成一段空的；「关闭」关掉抽屉', async () => {
    const { wrapper } = await mountAt('/')
    const agent = useAgent(pinia)
    await wrapper.get('header [aria-label="新会话"]').trigger('click')
    expect(agent.conversation?.messages).toEqual([])
    await wrapper.get('header [aria-label="关闭"]').trigger('click')
    expect(agent.drawerOpen).toBe(false)
  })

  it('默认 440 宽；拖过、存下来的宽度照旧', async () => {
    const first = await mountAt('/')
    expect((first.wrapper.get('aside').element as HTMLElement).style.width).toBe('min(440px, 92vw)')
    first.wrapper.unmount()
    wrapper = null

    localStorage.setItem('canon:drawer:width', '600')
    pinia = createPinia()
    const second = await mountAt('/')
    expect((second.wrapper.get('aside').element as HTMLElement).style.width).toBe('min(600px, 92vw)')
  })

  it('键盘打开：焦点进抽屉（对话面板没有输入框时给「关闭」）；Esc 关上，焦点回到打开它的那颗键', async () => {
    const opener = document.createElement('button')
    document.body.appendChild(opener)
    opener.focus()
    const { wrapper } = await mountAt('/', { open: false, attach: true })
    useAgent(pinia).drawerOpen = true
    await flushPromises()
    expect(document.activeElement).toBe(wrapper.get('header [aria-label="关闭"]').element)
    await wrapper.get('aside').trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(false)
    expect(document.activeElement).toBe(opener)
    opener.remove()
  })

  it('Esc 已经被抽屉里的输入框用掉（翻历史时 preventDefault）：抽屉不关', async () => {
    const { wrapper } = await mountAt('/', { attach: true })
    // 输入框自己的 keydown 先跑、先 preventDefault：在抽屉根上挂一个捕获阶段的监听来模拟它
    wrapper.get('aside').element.addEventListener('keydown', (e) => e.preventDefault(), { capture: true })
    await wrapper.get('header [aria-label="关闭"]').trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(true)
  })

  it('点了抽屉里不可聚焦的地方（焦点在 body）也能 Esc 关；Safari 结束组字的那一下（keyCode 229）不关', async () => {
    await mountAt('/', { attach: true })
    ;(document.activeElement as HTMLElement | null)?.blur()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', keyCode: 229, bubbles: true }))
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(true)
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(false)
  })

  it('上面压着模态浮层（导航抽屉 aria-modal、确认框 <dialog open>）时，焦点在 body 按 Esc 不关问答抽屉', async () => {
    await mountAt('/', { attach: true })
    ;(document.activeElement as HTMLElement | null)?.blur()
    const nav = document.createElement('div')
    nav.setAttribute('aria-modal', 'true')
    document.body.appendChild(nav)
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(true)
    nav.remove()

    const dlg = document.createElement('dialog')
    dlg.setAttribute('open', '')
    document.body.appendChild(dlg)
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(useAgent(pinia).drawerOpen).toBe(true)
    dlg.remove()
  })

  it('打开它的键没了（打开后换了页面）：关上时焦点落到顶栏的「问答」，而不是 body', async () => {
    const top = document.createElement('header')
    top.className = 'topbar'
    const ask = document.createElement('button')
    ask.className = 'ask'
    top.appendChild(ask)
    document.body.appendChild(top)
    const opener = document.createElement('button')
    document.body.appendChild(opener)
    opener.focus()
    await mountAt('/', { open: false, attach: true })
    useAgent(pinia).drawerOpen = true
    await flushPromises()
    opener.remove()
    ;(document.activeElement as HTMLElement | null)?.blur()
    useAgent(pinia).drawerOpen = false
    await flushPromises()
    expect(document.activeElement).toBe(ask)
    top.remove()
  })

  it('打开时焦点给输入框；手机上（窄屏或触屏）改给「关闭」——一聚焦输入框就弹出软键盘、盖住半屏', async () => {
    const desk = await mountAt('/', { open: false, attach: true, input: true })
    useAgent(pinia).drawerOpen = true
    await flushPromises()
    expect(document.activeElement).toBe(desk.wrapper.get('textarea').element)
    desk.wrapper.unmount()

    // jsdom 没有 matchMedia（组件里没有它时当桌面）：这里临时给一个「匹配」的
    window.matchMedia = (() => ({ matches: true })) as unknown as typeof window.matchMedia
    try {
      const phone = await mountAt('/', { open: false, attach: true, input: true })
      useAgent(pinia).drawerOpen = true
      await flushPromises()
      expect(document.activeElement).toBe(phone.wrapper.get('header [aria-label="关闭"]').element)
    } finally {
      delete (window as { matchMedia?: unknown }).matchMedia
    }
  })
})
