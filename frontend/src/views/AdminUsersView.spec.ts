import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const adminUsers = vi.hoisted(() => vi.fn())
const adminRoles = vi.hoisted(() => vi.fn())
const adminBots = vi.hoisted(() => vi.fn())
const botUsers = vi.hoisted(() => vi.fn())
const botChats = vi.hoisted(() => vi.fn())
const adminScopesTree = vi.hoisted(() => vi.fn())
const createUser = vi.hoisted(() => vi.fn())
const createRole = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: { ...actual.api, adminUsers, adminRoles, adminBots, botUsers, botChats, adminScopesTree, createUser, createRole },
  }
})

import { NotFound } from '../api'
import AdminAccounts from '../components/admin/AdminAccounts.vue'
import AdminBots from '../components/admin/AdminBots.vue'
import AdminRoles from '../components/admin/AdminRoles.vue'
import { useToast } from '../stores/toast'
import type { AdminPayload, BotItem, BotsPayload, RolesPayload } from '../types'
import AdminUsersView from './AdminUsersView.vue'

function users(): AdminPayload {
  return {
    roles: ['admin', 'dev', 'qa'],
    suggested_password: 'Tq7-random-9x',
    token_max: 5,
    users: [
      {
        username: 'henry',
        display_name: 'henry',
        status: 'active',
        roles: ['admin'],
        created_by: null,
        created_at: '2026-08-01',
        scopes: ['*'],
        tokens: [],
        lark: { bound: false, name: null, bound_at: null, how: null },
        has_password: true,
      },
      {
        username: 'dev1',
        display_name: 'dev1',
        status: 'active',
        roles: ['dev'],
        created_by: 'henry',
        created_at: '2026-08-02',
        scopes: ['llm'],
        tokens: [],
        lark: { bound: false, name: null, bound_at: null, how: null },
        has_password: true,
      },
    ],
  }
}

function roles(): RolesPayload {
  return {
    roles: [
      { role: 'admin', label: '', builtin: true, allow: ['*'], deny: [], doc_count: 821, unrestricted: true, users: 1 },
      { role: 'dev', label: '', builtin: true, allow: ['llm'], deny: [], doc_count: 75, unrestricted: false, users: 1 },
      { role: 'qa', label: '', builtin: true, allow: [], deny: [], doc_count: 0, unrestricted: false, users: 0 },
    ],
    protected: ['admin'],
    reserved: { all: '*', root: '.' },
  }
}

function bot(over: Partial<BotItem> = {}): BotItem {
  return {
    id: 1,
    name: '客服助手',
    platform: 'lark',
    app_id: 'cli_a1b2c3d4',
    has_secret: true,
    roles: ['dev'],
    dead_roles: [],
    enabled: true,
    group_enabled: false,
    link_sources: true,
    keep_context: false,
    idle_minutes: 30,
    help_text: '',
    extra_prompt: '',
    status: { state: 'connected', reason: '', since: '2026-12-09T10:21:00+08:00' },
    visible_docs: 75,
    pending_chats: 0,
    ...over,
  }
}

function bots(over: Partial<BotItem>[] = [{}, { id: 2, name: '研发助手' }]): BotsPayload {
  return {
    state: { enabled: true, runnable: true, missing: [], secret_store: true, writeback: true },
    bots: over.map((o) => bot(o)),
  }
}

const connecting = { status: { state: 'connecting' as const, reason: '', since: null } }

const Blank = defineComponent({ render: () => h('div') })
let wrapper: VueWrapper | null = null

async function mountAt(path = '/admin/users') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/admin/users', name: 'users', component: Blank }],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(AdminUsersView, { attachTo: document.body, global: { plugins: [router] } })
  await flushPromises()
  return { w: wrapper, router }
}

const tab = (w: VueWrapper, label: string) =>
  w.findAll('[role="tab"]').find((t) => t.text().startsWith(label))!
const roleRow = (w: VueWrapper, role: string) =>
  w.findAll('.rolerow').find((r) => r.get('.rname').text() === role)!
const treeBox = (w: VueWrapper, name: string) =>
  w
    .get('.detail')
    .findAll('label.row')
    .find((l) => l.get('.name').text() === name)!
    .get('input')

beforeEach(() => {
  setActivePinia(createPinia())
  window.history.replaceState(null, '', '/')
  for (const fn of [adminUsers, adminRoles, adminBots, botUsers, botChats, adminScopesTree, createUser, createRole]) {
    fn.mockReset()
  }
  adminUsers.mockResolvedValue(users())
  adminRoles.mockResolvedValue(roles())
  adminBots.mockResolvedValue(bots())
  botUsers.mockResolvedValue({ days: 30, users: [] })
  botChats.mockResolvedValue({ chats: [] })
  adminScopesTree.mockResolvedValue({
    role: null,
    dirs: [
      { dir: 'llm', docs: 75, tier: 'L1' },
      { dir: 'sensitive', docs: 1, tier: 'L3' },
    ],
  })
  createUser.mockResolvedValue({ username: 'newbie', secret: 'pw-once', secret_kind: 'password' })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  vi.useRealTimers()
})

describe('访问管理', () => {
  it('下划线页签与面板配对：#admin-panel 是 tabpanel，被当前页签标注', async () => {
    const { w } = await mountAt()
    const panel = w.get('#admin-panel')
    expect(panel.attributes('role')).toBe('tabpanel')
    expect(panel.attributes('aria-labelledby')).toBe(tab(w, '账号').attributes('id'))
    await tab(w, '角色与可见范围').trigger('click')
    expect(panel.attributes('aria-labelledby')).toBe(tab(w, '角色与可见范围').attributes('id'))
  })

  it('角色第一次没拉到（账号拉到了）：角色页签里的红色 callout 带「重试」，点了只重拉角色', async () => {
    adminRoles.mockReset().mockRejectedValueOnce(new Error('角色服务 502')).mockResolvedValue(roles())
    const { w } = await mountAt()
    await tab(w, '角色与可见范围').trigger('click')
    expect(w.get('.rolespending [role="alert"]').text()).toBe('角色服务 502')
    await w.get('.rolespending button.retry').trigger('click')
    await flushPromises()
    expect(adminRoles).toHaveBeenCalledTimes(2)
    expect(adminUsers).toHaveBeenCalledTimes(1)
    expect(w.findComponent(AdminRoles).exists()).toBe(true)
  })

  it('两个下划线页签带计数；切到角色页，账号页藏起来但不卸载', async () => {
    const { w } = await mountAt()
    expect(tab(w, '账号').get('.n').text()).toBe('2')
    expect(tab(w, '角色与可见范围').get('.n').text()).toBe('3')
    expect(w.findComponent(AdminAccounts).isVisible()).toBe(true)
    await tab(w, '角色与可见范围').trigger('click')
    expect(w.findComponent(AdminRoles).isVisible()).toBe(true)
    expect(w.findComponent(AdminAccounts).exists()).toBe(true)
    expect(w.findComponent(AdminAccounts).isVisible()).toBe(false)
  })

  it('建号后签出的一次性明文：重拉列表的过程中不回骨架屏，切页签再回来也还在（Review Focus）', async () => {
    let release: () => void = () => {}
    adminUsers
      .mockResolvedValueOnce(users())
      .mockImplementationOnce(() => new Promise((ok) => (release = () => ok(users()))))
    const { w } = await mountAt()
    await w.get('input[placeholder="拼音或英文"]').setValue('newbie')
    await w.get('form').trigger('submit')
    await flushPromises()
    // 第二次拉账号列表还没回来：页面不回骨架屏，明文已经显示
    expect(adminUsers).toHaveBeenCalledTimes(2)
    expect(w.find('.loading').exists()).toBe(false)
    expect(w.get('.secret code').text()).toBe('pw-once')
    release()
    await flushPromises()
    await tab(w, '角色与可见范围').trigger('click')
    await tab(w, '账号').trigger('click')
    expect(w.get('.secret code').text()).toBe('pw-once')
  })

  it('重拉失败（5xx）时不进错误态：一次性明文和两页都还在，报一条 toast（Review Focus；A-8）', async () => {
    adminUsers.mockResolvedValueOnce(users()).mockRejectedValueOnce(new Error('502 Bad Gateway'))
    const { w } = await mountAt()
    await w.get('input[placeholder="拼音或英文"]').setValue('newbie')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(adminUsers).toHaveBeenCalledTimes(2)
    // AsyncBlock 的错误态是 .state：重拉失败不该出现它
    expect(w.find('.state').exists()).toBe(false)
    expect(w.get('.secret code').text()).toBe('pw-once')
    expect(w.findComponent(AdminAccounts).exists()).toBe(true)
    expect(w.findComponent(AdminRoles).exists()).toBe(true)
    expect(useToast().items.map((t) => t.text)).toEqual(['502 Bad Gateway'])
  })

  it('账号和角色的重拉一起失败（网关 5xx）：只报一条 toast，明文与两页都还在（A-8）', async () => {
    adminUsers.mockResolvedValueOnce(users()).mockRejectedValueOnce(new Error('502 Bad Gateway'))
    // 两边不在同一个 tick 里失败：监听 error 的写法会各报一次
    adminRoles
      .mockResolvedValueOnce(roles())
      .mockImplementationOnce(() => new Promise((_, no) => setTimeout(() => no(new Error('roles 502')), 20)))
    const { w } = await mountAt()
    await w.get('input[placeholder="拼音或英文"]').setValue('newbie')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(adminUsers).toHaveBeenCalledTimes(2)
    await new Promise((r) => setTimeout(r, 40))
    await flushPromises()
    expect(adminRoles).toHaveBeenCalledTimes(2)
    expect(useToast().items).toHaveLength(1)
    expect(w.get('.secret code').text()).toBe('pw-once')
    expect(w.findComponent(AdminAccounts).exists()).toBe(true)
    expect(w.findComponent(AdminRoles).exists()).toBe(true)
  })

  it('新建角色后保持选中它：右栏是新角色、地址栏写 role=新角色', async () => {
    const after = roles()
    after.roles.push({ role: 'analyst', label: '', builtin: false, allow: ['llm'], deny: [], doc_count: 75, unrestricted: false, users: 0 })
    adminRoles.mockResolvedValueOnce(roles()).mockResolvedValueOnce(after)
    createRole.mockResolvedValue(after.roles[3])
    const { w } = await mountAt('/admin/users?tab=roles&role=dev')
    await w.get('button.newrole').trigger('click')
    await w.get('input[placeholder="小写字母开头，如 analyst"]').setValue('analyst')
    await w.get('.newform').trigger('submit')
    await flushPromises()
    expect(createRole).toHaveBeenCalledTimes(1)
    expect(adminRoles).toHaveBeenCalledTimes(2)
    expect(w.get('.detail h2').text()).toBe('analyst')
    expect(window.location.search).toBe('?tab=roles&role=analyst')
  })

  it('首次加载失败点「重试」：账号和角色一起重拉', async () => {
    adminUsers.mockReset().mockRejectedValueOnce(new Error('502')).mockResolvedValue(users())
    adminRoles.mockReset().mockRejectedValueOnce(new Error('502')).mockResolvedValue(roles())
    const { w } = await mountAt()
    await w.get('.state button').trigger('click')
    await flushPromises()
    expect(adminUsers).toHaveBeenCalledTimes(2)
    expect(adminRoles).toHaveBeenCalledTimes(2)
    expect(w.findComponent(AdminRoles).exists()).toBe(true)
  })

  it('角色页勾出的草稿：切到账号页签再回来，仍勾着、仍挂「未保存」', async () => {
    const { w } = await mountAt('/admin/users?tab=roles&role=dev')
    await treeBox(w, 'sensitive').trigger('change')
    expect(roleRow(w, 'dev').find('.badge-warn').exists()).toBe(true)
    await tab(w, '账号').trigger('click')
    await tab(w, '角色与可见范围').trigger('click')
    expect((treeBox(w, 'sensitive').element as HTMLInputElement).checked).toBe(true)
    expect(roleRow(w, 'dev').get('.badge-warn').text()).toBe('未保存')
  })

  it('深链 ?tab=roles&role=dev：打开就在角色页、选中 dev；换角色、换页签写回地址栏，但不发生导航（A-7）', async () => {
    const { w, router } = await mountAt('/admin/users?tab=roles&role=dev')
    expect(tab(w, '角色与可见范围').attributes('aria-selected')).toBe('true')
    expect(w.get('.detail h2').text()).toBe('dev')

    await roleRow(w, 'qa').trigger('click')
    expect(window.location.pathname).toBe('/admin/users')
    expect(window.location.search).toBe('?tab=roles&role=qa')
    // vue-router 离开本页时拿它改写这条历史：必须跟着改，不然「后退」回来是旧地址
    expect(window.history.state.current).toBe('/admin/users?tab=roles&role=qa')
    // 没有导航：路由还停在打开时的地址，全站「导航后滚回顶部」不会被触发
    expect(router.currentRoute.value.fullPath).toBe('/admin/users?tab=roles&role=dev')

    await tab(w, '账号').trigger('click')
    expect(window.location.search).toBe('')
  })

  it('深链里的角色不存在：落回第一个角色，地址栏也改成它，不留着 role=nope', async () => {
    const { w } = await mountAt('/admin/users?tab=roles&role=nope')
    expect(w.get('.detail h2').text()).toBe('admin')
    expect(window.location.search).toBe('?tab=roles&role=admin')
  })

  it('深链打开后又点侧栏「访问管理」（真导航，组件是复用的）：按新地址回到账号页签（A-7）', async () => {
    const { w, router } = await mountAt('/admin/users?tab=roles&role=dev')
    expect(tab(w, '角色与可见范围').attributes('aria-selected')).toBe('true')
    await router.push('/admin/users')
    await flushPromises()
    expect(tab(w, '账号').attributes('aria-selected')).toBe('true')
    expect(w.findComponent(AdminAccounts).isVisible()).toBe(true)
    expect(w.findComponent(AdminRoles).isVisible()).toBe(false)
  })
})

describe('访问管理 · 可写范围用的「受保护」', () => {
  it('另取 admin 那一棵写树：writable: false 的目录交给角色页锁住', async () => {
    adminScopesTree.mockImplementation(async (role?: string, kind?: string) =>
      kind === 'write'
        ? { role, kind, dirs: [{ dir: 'llm', docs: 75, tier: 'L1', writable: true }, { dir: 'sensitive', docs: 1, tier: 'L3', writable: false }] }
        : { role: null, kind: 'read', dirs: [{ dir: 'llm', docs: 75, tier: 'L1' }, { dir: 'sensitive', docs: 1, tier: 'L3' }] },
    )
    const { w } = await mountAt('/admin/users?tab=roles&role=dev')
    expect(adminScopesTree).toHaveBeenCalledWith('admin', 'write')
    expect(w.findComponent(AdminRoles).props('blocked')).toEqual(['sensitive'])
  })
})

describe('访问管理 · 第三个页签「机器人」', () => {
  it('第三个页签「机器人 N」；?tab=bots&bot=2 直达并选中；换机器人写回地址栏，切走页签清掉', async () => {
    const { w } = await mountAt('/admin/users?tab=bots&bot=2')
    expect(tab(w, '机器人').get('.n').text()).toBe('2')
    expect(tab(w, '机器人').attributes('aria-selected')).toBe('true')
    expect(w.findComponent(AdminBots).isVisible()).toBe(true)
    expect(w.findComponent(AdminAccounts).isVisible()).toBe(false)
    expect(w.get('.bots .detail h2').text()).toBe('研发助手')
    expect(window.location.search).toBe('?tab=bots&bot=2')

    await w.findAll('.botrow')[0].trigger('click')
    expect(w.get('.bots .detail h2').text()).toBe('客服助手')
    expect(window.location.search).toBe('?tab=bots&bot=1')
    expect(window.history.state.current).toBe('/admin/users?tab=bots&bot=1')

    await tab(w, '账号').trigger('click')
    expect(window.location.search).toBe('')
    await tab(w, '机器人').trigger('click')
    expect(window.location.search).toBe('?tab=bots&bot=1')
  })

  it('三个页签并存：账号 / 角色页不受影响；页签面板 aria-labelledby 跟着走', async () => {
    const { w } = await mountAt()
    // 角色页里还有自己的一组页签（可见范围 / 可写范围），这里只看页面顶上那一组
    const tablist = w.get('[role="tablist"][aria-label="访问管理"]')
    expect(tablist.findAll('[role="tab"]').map((t) => t.text().replace(/\d+$/, ''))).toEqual(['账号', '角色与可见范围', '机器人'])
    expect(tab(w, '机器人').attributes('aria-selected')).toBe('false')
    await tab(w, '机器人').trigger('click')
    expect(w.get('#admin-panel').attributes('aria-labelledby')).toBe(tab(w, '机器人').attributes('id'))
    expect(w.findComponent(AdminRoles).exists()).toBe(true)
    expect(w.findComponent(AdminAccounts).exists()).toBe(true)
  })

  it('深链里的机器人不存在：落回第一个，地址栏也改成它', async () => {
    const { w } = await mountAt('/admin/users?tab=bots&bot=99')
    expect(w.get('.bots .detail h2').text()).toBe('客服助手')
    expect(window.location.search).toBe('?tab=bots&bot=1')
  })

  it('bot 不是数字：当没带；深链打开后又点侧栏（真导航）按新地址回到账号页签', async () => {
    const { w, router } = await mountAt('/admin/users?tab=bots&bot=abc')
    expect(w.get('.bots .detail h2').text()).toBe('客服助手')
    await router.push('/admin/users')
    await flushPromises()
    expect(tab(w, '账号').attributes('aria-selected')).toBe('true')
    expect(w.findComponent(AdminBots).isVisible()).toBe(false)
    await router.push('/admin/users?tab=bots&bot=2')
    await flushPromises()
    expect(tab(w, '机器人').attributes('aria-selected')).toBe('true')
    expect(w.get('.bots .detail h2').text()).toBe('研发助手')
  })

  it('接口拉不到（404 / 报错）：页签照出、里面是错误条，账号与角色页照常；「重试」只重拉机器人', async () => {
    adminBots.mockReset().mockRejectedValueOnce(new NotFound()).mockResolvedValue(bots())
    const { w } = await mountAt('/admin/users?tab=bots')
    expect(tab(w, '机器人').attributes('aria-selected')).toBe('true')
    expect(tab(w, '机器人').find('.n').exists()).toBe(false)
    expect(w.get('.botspending [role="alert"]').text()).toBe('不存在')
    expect(w.findComponent(AdminAccounts).exists()).toBe(true)
    expect(w.findComponent(AdminRoles).exists()).toBe(true)
    await w.get('.botspending button.retry').trigger('click')
    await flushPromises()
    expect(adminBots).toHaveBeenCalledTimes(2)
    expect(adminUsers).toHaveBeenCalledTimes(1)
    expect(w.findComponent(AdminBots).exists()).toBe(true)
    expect(tab(w, '机器人').get('.n').text()).toBe('2')
  })

  it('页签藏着时 AdminBots 不去拉使用者；切到机器人页签才拉', async () => {
    const { w } = await mountAt('/admin/users')
    expect(botUsers).not.toHaveBeenCalled()
    await tab(w, '机器人').trigger('click')
    await flushPromises()
    expect(botUsers).toHaveBeenCalledWith(1, 30)
  })

  it('账号 / 角色页重拉时机器人那份也悄悄重拉（改可见范围会动「可见 N 篇」），不多报错', async () => {
    adminBots.mockReset().mockResolvedValueOnce(bots()).mockRejectedValue(new Error('502'))
    createRole.mockResolvedValue({ role: 'qa2', label: '', builtin: false, allow: [], deny: [], doc_count: 0, unrestricted: false, users: 0 })
    const { w } = await mountAt('/admin/users?tab=roles&role=dev')
    await w.get('button.newrole').trigger('click')
    await w.get('input[placeholder="小写字母开头，如 analyst"]').setValue('qa2')
    await w.get('.newform').trigger('submit')
    await flushPromises()
    expect(createRole).toHaveBeenCalledTimes(1)
    expect(adminBots).toHaveBeenCalledTimes(2)
    // 机器人那次失败了：不在这里报，也不拆掉机器人页
    expect(useToast().items.filter((t) => t.tone === 'bad')).toHaveLength(0)
    expect(w.findComponent(AdminBots).exists()).toBe(true)
  })

  it('机器人重拉失败：页面不卸载，报一条 toast', async () => {
    adminBots.mockReset().mockResolvedValueOnce(bots()).mockRejectedValueOnce(new Error('502 Bad Gateway'))
    const { w } = await mountAt('/admin/users?tab=bots')
    await (w.findComponent(AdminBots).props('refresh') as () => Promise<void>)()
    await flushPromises()
    expect(w.findComponent(AdminBots).exists()).toBe(true)
    expect(w.find('.botspending').exists()).toBe(false)
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['502 Bad Gateway', 'bad']])
  })
})

describe('访问管理 · 机器人页签：有机器人在连接中就每 5 秒重拉', () => {
  // 只换掉定时器：flushPromises 用的 setImmediate、Vue 的微任务都不动
  const fakeInterval = () => vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
  const tick = async (ms: number) => {
    vi.advanceTimersByTime(ms)
    await flushPromises()
  }

  it('有机器人在连接中时每 5 秒重拉，离开页签就停，回来又拉；连上了就不再拉', async () => {
    fakeInterval()
    adminBots.mockResolvedValue(bots([connecting, { id: 2 }]))
    const { w } = await mountAt('/admin/users?tab=bots')
    expect(adminBots).toHaveBeenCalledTimes(1)
    await tick(4999)
    expect(adminBots).toHaveBeenCalledTimes(1)
    await tick(1)
    expect(adminBots).toHaveBeenCalledTimes(2)
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(3)

    // 离开页签：停
    await tab(w, '账号').trigger('click')
    await tick(30000)
    expect(adminBots).toHaveBeenCalledTimes(3)

    // 回来：接着拉
    await tab(w, '机器人').trigger('click')
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(4)

    // 这一次拉回来的是已连接：不再拉
    adminBots.mockResolvedValue(bots())
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(5)
    await tick(30000)
    expect(adminBots).toHaveBeenCalledTimes(5)
  })

  it('没有机器人在连接中：不拉；页签不开着也不拉', async () => {
    fakeInterval()
    await mountAt('/admin/users?tab=bots')
    await tick(30000)
    expect(adminBots).toHaveBeenCalledTimes(1)
    wrapper?.unmount()

    adminBots.mockResolvedValue(bots([connecting]))
    const { w } = await mountAt('/admin/users')
    await tick(30000)
    expect(adminBots).toHaveBeenCalledTimes(2)
    // 点到机器人页签才开始
    await tab(w, '机器人').trigger('click')
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(3)
  })

  it('上一次还没回来就不再叠一个请求', async () => {
    fakeInterval()
    let release: (v: BotsPayload) => void = () => {}
    adminBots
      .mockResolvedValueOnce(bots([connecting]))
      .mockImplementationOnce(() => new Promise<BotsPayload>((ok) => (release = ok)))
      .mockResolvedValue(bots([connecting]))
    await mountAt('/admin/users?tab=bots')
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(2)
    await tick(15000)
    expect(adminBots).toHaveBeenCalledTimes(2)
    release(bots([connecting]))
    await flushPromises()
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(3)
  })

  it('卸载时清掉定时器', async () => {
    fakeInterval()
    adminBots.mockResolvedValue(bots([connecting]))
    await mountAt('/admin/users?tab=bots')
    expect(vi.getTimerCount()).toBe(1)
    wrapper?.unmount()
    wrapper = null
    expect(vi.getTimerCount()).toBe(0)
    await tick(30000)
    expect(adminBots).toHaveBeenCalledTimes(1)
  })

  it('轮询那几次拉失败：静默，页面和上一份数据都还在', async () => {
    fakeInterval()
    adminBots.mockResolvedValueOnce(bots([connecting])).mockRejectedValueOnce(new Error('502')).mockResolvedValue(bots([connecting]))
    const { w } = await mountAt('/admin/users?tab=bots')
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(2)
    expect(w.findComponent(AdminBots).exists()).toBe(true)
    expect(w.find('.botspending').exists()).toBe(false)
    expect(useToast().items).toHaveLength(0)
    await tick(5000)
    expect(adminBots).toHaveBeenCalledTimes(3)
  })
})
