import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

const push = vi.hoisted(() => vi.fn())
// useRoute：「登录方式」对话框里的绑定链接与改用老账号要读当前路径
vi.mock('vue-router', () => ({ useRouter: () => ({ push }), useRoute: () => ({ fullPath: '/' }) }))

const adminWriteback = vi.hoisted(() => vi.fn())
const logout = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, adminWriteback, logout } }
})

import { ChatStore } from '../lib/chatStore'
import { findDraft, saveDraft } from '../lib/draft'
import { useAgent } from '../stores/agent'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import { useUi } from '../stores/ui'
import SidebarFooter from './SidebarFooter.vue'

// jsdom 没实现 <dialog> 的模态行为（PasswordDialog 用），补两个方法
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

beforeEach(() => {
  setActivePinia(createPinia())
  adminWriteback.mockReset()
  useSession().session = {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: 'a5e6f9b0c9d8', indexed_at: '2026-09-30T10:00:00', age_minutes: 30, behind: false },
    stale_days: 90,
    llm_ready: true,
  }
})

describe('「我的」底部', () => {
  it('桌面上没有插头键：接入球在右下角', () => {
    const w = mount(SidebarFooter)
    expect(w.find('[data-connect-toggle]').exists()).toBe(false)
  })

  it('手机抽屉里多一颗插头键「连接到你的 AI 工具」：点了关抽屉、开接入面板', async () => {
    const ui = useUi()
    ui.openNavDrawer()
    const w = mount(SidebarFooter, { props: { drawer: true } })
    const plug = w.get('[data-connect-toggle]')
    expect(plug.attributes('aria-label')).toBe('连接到你的 AI 工具')
    expect(plug.classes()).toEqual(expect.arrayContaining(['ghost', 'icon']))
    await plug.trigger('click')
    expect(ui.navDrawerOpen).toBe(false)
    expect(ui.connectOpen).toBe(true)
  })

  it('「登录方式」键排在登出旁：点开登录方式对话框（原「修改密码」键）', async () => {
    const w = mount(SidebarFooter)
    const btn = w.get('button[aria-label="登录方式"]')
    expect(btn.attributes('title')).toBe('登录方式')
    expect(btn.classes()).toEqual(expect.arrayContaining(['ghost', 'icon']))
    expect(w.find('button[aria-label="修改密码"]').exists()).toBe(false)
    await btn.trigger('click')
    expect((w.get('dialog.lmdlg').element as HTMLDialogElement).open).toBe(true)
    // 修改密码的对话框是从「登录方式」里再点开的，这一下不该直接弹出来
    expect((w.get('dialog.pwdlg').element as HTMLDialogElement).open).toBe(false)
  })

  it('没有「Lark 通知」键，也没有 Lark 对话框（私信不用了）', () => {
    const w = mount(SidebarFooter)
    expect(w.find('button[aria-label="Lark 通知"]').exists()).toBe(false)
    expect(w.find('dialog.larkdlg').exists()).toBe(false)
    // 其余键的次序不变：导出全部、登录方式、登出
    expect(w.findAll('.me button').map((b) => b.attributes('aria-label'))).toEqual(['导出全部', '登录方式', '登出'])
  })

  it('「导出全部」键只给 admin', async () => {
    const w = mount(SidebarFooter)
    expect(w.find('button[aria-label="导出全部"]').exists()).toBe(true)
    const store = useSession()
    store.session = { ...store.session!, roles: ['product'], is_admin: false }
    await nextTick()
    expect(w.find('button[aria-label="导出全部"]').exists()).toBe(false)
    expect(w.find('button[aria-label="登录方式"]').exists()).toBe(true)
  })

  it('外观开关是三档单选，不挤进用户那一行', () => {
    const w = mount(SidebarFooter)
    expect(w.get('.look [role="radiogroup"]').attributes('aria-label')).toBe('外观')
    expect(w.find('.me [role="radiogroup"]').exists()).toBe(false)
  })

  it('没登录（没有当前用户）也有外观开关', () => {
    useSession().session = null
    const w = mount(SidebarFooter)
    expect(w.find('.me').exists()).toBe(false)
    expect(w.find('.look [role="radiogroup"]').exists()).toBe(true)
  })
})

describe('登出', () => {
  it('把这个人留在浏览器里的都清掉（问答历史、没保存的底稿、目录清单），再去登录页', async () => {
    logout.mockResolvedValue(undefined)
    useNav().docs = [{ basename: '名单', title: '名单', dir: 'secret' }] as never
    const agent = useAgent()
    agent.load()
    agent.conversation!.messages.push({ role: 'user', content: '问过的事' })
    new ChatStore('henry').save(agent.conversation!)
    agent.drawerOpen = true
    saveDraft('henry', { what: 'edit:名单', base: 'v1', content: '写了一半', previous: null, extra: {} })

    const w = mount(SidebarFooter)
    await w.get('button[aria-label="登出"]').trigger('click')
    await flushPromises()
    expect(logout).toHaveBeenCalledOnce()
    expect(new ChatStore('henry').list()).toEqual([])
    expect(findDraft('henry', 'edit:名单')).toBeNull()
    expect(agent.conversation).toBeNull()
    expect(agent.drawerOpen).toBe(false)
    expect(useNav().docs).toEqual([])
    expect(useSession().session).toBeNull()
    expect(push).toHaveBeenCalledWith({ name: 'login' })
  })
})

describe('「我的」底部的写回状态', () => {
  const BLOCKED = { enabled: true, ready: false, reason: '工作树不干净，维护请改 /srv/canon-edit' }
  const STATUS = {
    enabled: true,
    ready: true,
    reason: null,
    unpushed: 2,
    last_sync_at: null,
    last_sync_error: null,
    triage: { queued: 0, failed: 0 },
  }

  it('写回开着但没就绪：写权限者看到一行原因；读者不看（他们本来就写不了）', async () => {
    const store = useSession()
    store.session = { ...store.session!, is_admin: false, can_write_any: true, writeback: BLOCKED }
    const w = mount(SidebarFooter)
    expect(w.get('.wbline').text()).toBe('写回暂停：工作树不干净，维护请改 /srv/canon-edit')
    store.session = { ...store.session!, can_write_any: false }
    await nextTick()
    expect(w.find('.wbline').exists()).toBe(false)
    expect(adminWriteback).not.toHaveBeenCalled()
  })

  it('admin：未推送的提交数，也告诉外面（「我的」上要亮点）', async () => {
    adminWriteback.mockResolvedValue(STATUS)
    const store = useSession()
    store.session = { ...store.session!, writeback: { enabled: true, ready: true, reason: null } }
    const w = mount(SidebarFooter)
    await flushPromises()
    expect(adminWriteback).toHaveBeenCalledTimes(1)
    expect(w.get('.wbline').text()).toBe('2 个提交未推送')
    expect(w.emitted('unpushed')).toEqual([[2]])
  })

  it('写回关着：admin 也不去取写回状态', async () => {
    mount(SidebarFooter)
    await flushPromises()
    expect(adminWriteback).not.toHaveBeenCalled()
  })
})
