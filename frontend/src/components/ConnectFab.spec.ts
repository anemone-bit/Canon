import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Session } from '../types'

const quickstartToken = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, quickstartToken } }
})

import { ApiError } from '../api'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { useUi } from '../stores/ui'
import ConnectFab from './ConnectFab.vue'

const writeText = vi.fn()

const session: Session = {
  user_id: 'henry',
  roles: ['admin'],
  scopes: [],
  is_admin: true,
  index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
  stale_days: 90,
  llm_ready: true,
}

const mountIt = (attach = false) =>
  mount(ConnectFab, {
    // 要测焦点就得挂进 document；挂进去的测完自己 unmount
    attachTo: attach ? document.body : undefined,
    global: { stubs: { RouterLink: RouterLinkStub } },
  })

beforeEach(() => {
  setActivePinia(createPinia())
  quickstartToken.mockReset()
  writeText.mockReset()
  writeText.mockResolvedValue(undefined)
  // jsdom 没有 navigator.clipboard
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
})

describe('接入球', () => {
  it('没登录不画', () => {
    expect(mountIt().find('.ball').exists()).toBe(false)
  })

  it('问答抽屉开着时让位：球和抽屉的发送键都在右下角', async () => {
    useSession().session = session
    const wrapper = mountIt()
    expect(wrapper.find('.ball').exists()).toBe(true)
    useAgent().drawerOpen = true
    await wrapper.vm.$nextTick()
    expect(wrapper.find('.ball').exists()).toBe(false)
  })

  it('点球：弹出层出来，球上的 aria-expanded 跟着换、名字不换（只有 title 换成「收起」）；弹出层里的「收起」关掉它', async () => {
    useSession().session = session
    const wrapper = mountIt()
    const ball = wrapper.get('.ball')
    expect(ball.attributes('aria-expanded')).toBe('false')
    expect(ball.attributes('aria-label')).toBe('连接到你的 AI 工具')

    await ball.trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
    expect(ball.attributes('aria-expanded')).toBe('true')
    // 从前展开后球也叫「收起」，和面板里那颗撞名；开没开由 aria-expanded 说
    expect(ball.attributes('aria-label')).toBe('连接到你的 AI 工具')
    expect(ball.attributes('title')).toBe('收起')
    expect(wrapper.findAll('[aria-label="收起"]')).toHaveLength(1)

    await wrapper.get('[role="dialog"] [aria-label="收起"]').trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('复制接入提示词：签一次、写进剪贴板；同一页里再点不换 token', async () => {
    useSession().session = session
    quickstartToken.mockResolvedValue({ secret: 'tok-abc', name: '一键接入', rotated: false })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')

    const copy = wrapper.get('.copybtn')
    await copy.trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining('Bearer tok-abc'))
    expect(copy.text()).toBe('再复制一次')

    await copy.trigger('click')
    await flushPromises()
    expect(quickstartToken).toHaveBeenCalledTimes(1)
    expect(writeText).toHaveBeenCalledTimes(2)
  })

  it('签发失败说签发失败的原因，没有可手动复制的东西', async () => {
    useSession().session = session
    quickstartToken.mockRejectedValueOnce(new ApiError(429, 'token 额度用完了'))
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    expect(wrapper.get('.notice-bad').text()).toBe('token 额度用完了')
    expect(wrapper.find('textarea').exists()).toBe(false)
  })

  it('http 站点上没有剪贴板接口：走老办法照样复制成功', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const copied: string[] = []
    document.execCommand = vi.fn(() => {
      copied.push((document.querySelector('body > textarea') as HTMLTextAreaElement).value)
      return true
    })
    useSession().session = session
    quickstartToken.mockResolvedValue({ secret: 'tok-abc', name: '一键接入', rotated: false })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    expect(copied).toEqual([expect.stringContaining('Bearer tok-abc')])
    expect(wrapper.get('.copybtn').text()).toBe('再复制一次')
  })

  it('两条路都复制不了：整段提示词摆出来、已经选中，刚签的 token 不丢；再点一次不重签', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    document.execCommand = vi.fn(() => false)
    useSession().session = session
    quickstartToken.mockResolvedValue({ secret: 'tok-abc', name: '一键接入', rotated: true })
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()

    expect(wrapper.get('.notice-bad').text()).toContain('请手动复制')
    const field = wrapper.get('textarea').element as HTMLTextAreaElement
    expect(field.readOnly).toBe(true)
    expect(field.value).toContain('Bearer tok-abc')
    expect(document.activeElement).toBe(field)
    expect(field.value.slice(field.selectionStart, field.selectionEnd)).toBe(field.value)
    expect(useToast().items).toEqual([])

    // 收起再打开还在；换个法子能复制了，用的仍是同一枚
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.ball').trigger('click')
    expect((wrapper.get('textarea').element as HTMLTextAreaElement).value).toContain('Bearer tok-abc')
    document.execCommand = vi.fn(() => true)
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    expect(quickstartToken).toHaveBeenCalledTimes(1)
    expect(wrapper.find('textarea').exists()).toBe(false)
    expect(wrapper.get('.copybtn').text()).toBe('再复制一次')
    wrapper.unmount()
  })

  it('弹出层里点「token 页」就收起', async () => {
    useSession().session = session
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    await wrapper.getComponent(RouterLinkStub).trigger('click')
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('复制成功的提示会自己消失：弹出层已换成「再复制一次」，这条不必常驻压住顶栏下方的控件', async () => {
    useSession().session = session
    quickstartToken.mockResolvedValue({ secret: 'tok-abc', name: '一键接入', rotated: false })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    const items = useToast().items
    expect(items.map((t) => t.text)).toEqual(['接入提示词已复制。粘给 Claude Code 或 Codex 执行即可。'])
    expect(items[0].sticky).toBe(false)
  })

  it('DOM 里球在前、面板在后：Tab 从球直接走进面板；打开后焦点落在「复制接入提示词」', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    await flushPromises()
    // test-utils 把 <transition> 换成了一层 <transition-stub>，所以比先后而不是数第几个孩子
    const ball = wrapper.get('.ball').element
    const panel = wrapper.get('[role="dialog"]').element
    expect(ball.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(wrapper.get('.ball').attributes('aria-controls')).toBe('connect-panel')
    expect(document.activeElement).toBe(wrapper.get('.copybtn').element)
    wrapper.unmount()
  })

  it('Esc 收起，焦点回到球', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    await flushPromises()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.get('.ball').attributes('aria-controls')).toBeUndefined()
    expect(document.activeElement).toBe(wrapper.get('.ball').element)
    wrapper.unmount()
  })

  it('点面板外面收起；点面板里面不收（从前点外面也不收）', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    ;(wrapper.get('[role="dialog"] .body').element as HTMLElement).click()
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
    document.body.click()
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('点球上的图标：打开后图标被换掉（真浏览器里 Vue 的刷新先于文档级 click），那一下点击仍不算「外面」', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    const ball = wrapper.get('.ball').element
    // jsdom 里 dispatchEvent 期间不会刷新微任务，Vue 换图标的那一步发生在所有监听之后。所以模拟浏览器的次序：
    // 在球里放一个不归 Vue 管的替身图标，点它；球的处理之后、文档级监听之前，把它摘掉（与真浏览器里被换掉的图标同一处境）
    const icon = document.createElement('span')
    ball.appendChild(icon)
    ball.addEventListener('click', () => icon.remove())
    icon.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(useUi().connectOpen).toBe(true)
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('开问答抽屉就把接入面板收掉：Esc 只归抽屉，不会在抽屉关掉后再把面板收一遍、把焦点抢去球上', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    await flushPromises()
    useAgent().drawerOpen = true
    await flushPromises()
    expect(useUi().connectOpen).toBe(false)
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('Esc 时焦点在面板外的输入框里（面板是非模态的）：面板不收、焦点不动', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    const input = document.createElement('input')
    document.body.appendChild(input)
    await wrapper.get('.ball').trigger('click')
    await flushPromises()
    input.focus()
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(useUi().connectOpen).toBe(true)
    expect(document.activeElement).toBe(input)
    input.remove()
    wrapper.unmount()
  })

  it('输入法组字时的 Esc（keyCode 229）不收', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    await flushPromises()
    const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
    Object.defineProperty(ev, 'keyCode', { value: 229 })
    document.activeElement?.dispatchEvent(ev)
    await flushPromises()
    expect(useUi().connectOpen).toBe(true)
    wrapper.unmount()
  })

  it('别的层已经处理过的 Esc（defaultPrevented）不收', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    await wrapper.get('.ball').trigger('click')
    await flushPromises()
    const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })
    ev.preventDefault()
    document.activeElement?.dispatchEvent(ev)
    await flushPromises()
    expect(useUi().connectOpen).toBe(true)
    wrapper.unmount()
  })

  it('手机上从导航抽屉的插头键打开（data-connect-toggle → ui.openConnect()）：那一下点击不算「外面」，开的就是这一个面板', async () => {
    useSession().session = session
    const wrapper = mountIt(true)
    const opener = document.createElement('button')
    opener.setAttribute('data-connect-toggle', '')
    opener.addEventListener('click', () => useUi().openConnect())
    document.body.appendChild(opener)
    opener.click()
    await flushPromises()
    expect(useUi().connectOpen).toBe(true)
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
    expect(document.activeElement).toBe(wrapper.get('.copybtn').element)
    opener.remove()
    wrapper.unmount()
  })
})

describe('一键接入的「允许写入」', () => {
  it('有写权限（这里是 admin）：面板里有「允许写入」，默认不勾；不勾签只读、提示词说只读', async () => {
    useSession().session = session
    quickstartToken.mockResolvedValue({ secret: 'tok-ro', name: '一键接入', rotated: false })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    const box = wrapper.get('label.writeopt input[type="checkbox"]')
    expect((box.element as HTMLInputElement).checked).toBe(false)
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    expect(quickstartToken).toHaveBeenCalledWith(false)
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining('只读'))
  })

  it('勾了再复制：重签一枚可写的（固定槽位只有一个），提示词说可写；按钮回到「复制接入提示词」', async () => {
    useSession().session = session
    quickstartToken
      .mockResolvedValueOnce({ secret: 'tok-ro', name: '一键接入', rotated: false })
      .mockResolvedValueOnce({ secret: 'tok-rw', name: '一键接入', rotated: true })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    await wrapper.get('label.writeopt input').setValue(true)
    expect(wrapper.get('.copybtn').text()).toBe('复制接入提示词')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    expect(quickstartToken).toHaveBeenLastCalledWith(true)
    const text = writeText.mock.calls.at(-1)![0] as string
    expect(text).toContain('Bearer tok-rw')
    expect(text).toContain('这枚 token **可写**')
    expect(text).not.toContain('git clone')
  })

  it('quickstart 回了 skill_install：复制出去的文本含它原文，不再有 git clone', async () => {
    useSession().session = session
    quickstartToken.mockResolvedValue({
      secret: 'tok-ro',
      name: '一键接入',
      rotated: false,
      skill_install: '请从技能区装 my-notes：http://x/api/skills/dl/ticket-123',
    })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    const text = writeText.mock.calls.at(-1)![0] as string
    expect(text).toContain('请从技能区装 my-notes：http://x/api/skills/dl/ticket-123')
    expect(text).toContain('装配套技能')
    expect(text).not.toContain('git clone')
  })

  it('没有写权限：没有「允许写入」，签的一律只读', async () => {
    useSession().session = { ...session, is_admin: false, can_write_any: false }
    quickstartToken.mockResolvedValue({ secret: 'tok-ro', name: '一键接入', rotated: false })
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    expect(wrapper.find('label.writeopt').exists()).toBe(false)
    await wrapper.get('.copybtn').trigger('click')
    await flushPromises()
    expect(quickstartToken).toHaveBeenCalledWith(false)
  })

  it('正文不再说「九个工具」（工具已经不止九个）', async () => {
    useSession().session = session
    const wrapper = mountIt()
    await wrapper.get('.ball').trigger('click')
    expect(wrapper.get('.body').text()).not.toContain('九个工具')
    expect(wrapper.get('.body').text()).toContain('还能反馈问题')
  })
})
