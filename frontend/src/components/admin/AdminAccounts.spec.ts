import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const createUser = vi.hoisted(() => vi.fn())
const setRoles = vi.hoisted(() => vi.fn())
const issueToken = vi.hoisted(() => vi.fn())
const setStatus = vi.hoisted(() => vi.fn())
const setPassword = vi.hoisted(() => vi.fn())
const adminUnbindLark = vi.hoisted(() => vi.fn())
const askDialog = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return {
    ...actual,
    api: { ...actual.api, createUser, setRoles, issueToken, setStatus, setPassword, adminUnbindLark },
  }
})

import { defineComponent, h } from 'vue'

import { ApiError } from '../../api'
import { useToast } from '../../stores/toast'
import type { AdminPayload } from '../../types'
import AdminAccounts from './AdminAccounts.vue'

// AskDialog 换成 stub：ask 返回 askDialog 的结果（true / false）
const AskStub = defineComponent({
  setup(_, { expose }) {
    expose({ ask: askDialog })
    return () => h('div', { class: 'askstub' })
  },
})

function payload(): AdminPayload {
  return {
    roles: ['admin', 'dev', 'qa'],
    suggested_password: 'Tq7-random-9x',
    token_max: 5,
    users: [
      {
        username: 'henry',
        display_name: 'Henry',
        status: 'active',
        roles: ['admin'],
        created_by: null,
        created_at: '2026-08-01',
        scopes: ['*', 'llm'],
        tokens: [],
        lark: { bound: false, name: null, bound_at: null, how: null },
        has_password: true,
      },
      {
        username: 'smoketest',
        display_name: 'smoketest',
        status: 'disabled',
        roles: [],
        created_by: 'henry',
        created_at: '2026-08-02',
        scopes: [],
        tokens: [
          { hash: 'h1', short: 'abc123abc123', name: 'ci', created_at: '2026-09-01T00:00:00', last_used: null, can_write: false },
        ],
        lark: { bound: false, name: null, bound_at: null, how: null },
        has_password: true,
      },
    ],
  }
}

let refresh: ReturnType<typeof vi.fn>

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [createUser, setRoles, issueToken, setStatus, setPassword, adminUnbindLark, askDialog]) fn.mockReset()
  setRoles.mockResolvedValue(undefined)
  setStatus.mockResolvedValue(undefined)
  askDialog.mockResolvedValue(true)
  refresh = vi.fn().mockResolvedValue(undefined)
})

const mountWith = (data: AdminPayload) =>
  mount(AdminAccounts, { props: { data, refresh }, global: { stubs: { AskDialog: AskStub } } })
const mountAccounts = () => mountWith(payload())
const openDrawer = async (w: ReturnType<typeof mountAccounts>) => {
  await w.findAll('button').find((b) => b.text() === '管理')!.trigger('click')
  return w.get('tr.drawer')
}

describe('访问管理 · 账号', () => {
  it('表头是中文，token 那一列写成「MCP token」，不再是小写的 token', () => {
    expect(mountAccounts().findAll('table.users th').map((t) => t.text())).toEqual([
      '用户',
      '状态',
      '角色',
      '可见范围',
      'MCP token',
      '',
    ])
  })

  it('每行：头像圆写用户名首字母；停用的账号整行弱化；token 用量写成 n / 上限', () => {
    const w = mountAccounts()
    expect(w.findAll('.avatar').map((a) => a.text())).toEqual(['H', 'S'])
    const rows = w.findAll('table.users tbody tr')
    expect(rows[1].classes()).toContain('off')
    expect(rows[1].text()).toContain('1 / 5')
    expect(rows[0].get('.sub').text()).toBe('Henry')
    expect(rows[1].find('.sub').exists()).toBe(false)
  })

  it('重置密码：一次性明文面板带上「TA 的 N 个会话已下线」（与 CLI 同口径）', async () => {
    setPassword.mockResolvedValue({
      username: 'shelly',
      secret: 'Rk3-new-pw-9x',
      secret_kind: 'password',
      sessions_revoked: 2,
    })
    const w = mountAccounts()
    const drawer = await openDrawer(w)
    const box = drawer.get('input.mono')
    await box.setValue('Rk3-new-pw-9x')
    const reset = w.findAll('button').find((b) => b.text() === '重置密码')!
    await reset.trigger('click')
    await flushPromises()
    const secret = w.get('.secret')
    expect(secret.get('code').text()).toBe('Rk3-new-pw-9x')
    expect(secret.text()).toContain('TA 的 2 个会话已下线，需要重新登录')
    expect(refresh).toHaveBeenCalled()
  })

  it('建号：三个输入框三等分，密码留空就用建议的那串；一次性明文进黄色 callout，两边一起重拉', async () => {
    createUser.mockResolvedValue({ username: 'newbie', secret: 'Tq7-random-9x', secret_kind: 'password' })
    const w = mountAccounts()
    expect(w.get('form.formcard h2').text()).toBe('新建账号')
    expect(w.findAll('form .formgrid .formfield')).toHaveLength(3)
    // 播报区一直在、先是空的：明文插进去时读屏才会念（A-12）
    const live = w.get('.secretslot')
    expect(live.attributes('role')).toBe('status')
    expect(live.text()).toBe('')
    await w.get('input[placeholder="拼音或英文"]').setValue('newbie')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(createUser).toHaveBeenCalledWith({
      username: 'newbie',
      display_name: '',
      password: 'Tq7-random-9x',
      roles: [],
    })
    const secret = w.get('.secret')
    expect(secret.classes()).toEqual(expect.arrayContaining(['notice', 'notice-warn', 'has-icon']))
    expect(secret.get('code').text()).toBe('Tq7-random-9x')
    expect(secret.text()).toContain('newbie 的新密码')
    expect(w.get('.secretslot').find('.secret').exists()).toBe(true)
    expect(refresh).toHaveBeenCalledTimes(1)
    // http 站点上没有剪贴板接口，也要复制得走
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const copied: string[] = []
    document.execCommand = vi.fn(() => {
      copied.push((document.querySelector('body > textarea') as HTMLTextAreaElement).value)
      return true
    })
    await secret.findAll('button').find((b) => b.text() === '复制')!.trigger('click')
    await flushPromises()
    expect(copied).toEqual(['Tq7-random-9x'])
    expect(useToast().items.map((t) => t.text)).toEqual(['已复制到剪贴板'])

    const done = secret.findAll('button').find((b) => b.text() === '知道了')!
    // 普通小号次按钮（白底），不是幽灵按钮：正文色落在 --warn-bg 上这一对不在 tokens.spec 里（A-12）
    expect(done.classes()).not.toContain('ghost')
    await done.trigger('click')
    expect(w.find('.secret').exists()).toBe(false)
  })

  it('签发 token：带着备注调接口，明文标题写「henry 的新 MCP token」，两边一起重拉（A-21）', async () => {
    issueToken.mockResolvedValue({ username: 'henry', secret: 'canon_tok_once', secret_kind: 'token' })
    const w = mountAccounts()
    const drawer = await openDrawer(w)
    await drawer.get('input[placeholder="备注，如 claude-code"]').setValue('claude-code')
    await drawer.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(issueToken).toHaveBeenCalledWith('henry', 'claude-code', false)
    expect(w.get('.secret strong').text()).toBe('henry 的新 MCP token')
    expect(w.get('.secret code').text()).toBe('canon_tok_once')
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('停用：调接口，toast 原话说清会话与 token 全部作废（A-21）', async () => {
    const w = mountAccounts()
    const drawer = await openDrawer(w)
    await drawer.findAll('button').find((b) => b.text() === '停用')!.trigger('click')
    await flushPromises()
    expect(setStatus).toHaveBeenCalledWith('henry', 'disabled')
    expect(useToast().items.map((t) => t.text)).toEqual(['henry 已停用，会话与 token 全部作废'])
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('角色是带边框的复选 chip，勾上变浅蓝', async () => {
    const w = mountAccounts()
    const chip = w.get('form').findAll('label.checkchip').find((l) => l.text() === 'dev')!
    expect(chip.classes()).not.toContain('on')
    await chip.get('input').setValue(true)
    expect(chip.classes()).toContain('on')
  })

  it('「管理」展开这一行的抽屉；在里面勾一个角色立刻保存并重拉', async () => {
    const w = mountAccounts()
    const manage = w.findAll('button').find((b) => b.text() === '管理')!
    await manage.trigger('click')
    expect(manage.attributes('aria-expanded')).toBe('true')
    const drawer = w.get('tr.drawer')
    await drawer
      .findAll('label.checkchip')
      .find((l) => l.text() === 'dev')!
      .get('input')
      .setValue(true)
    await flushPromises()
    expect(setRoles).toHaveBeenCalledWith('henry', ['admin', 'dev'])
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('没有一个漏写 type 的输入框——新建账号卡与抽屉里的都算', async () => {
    const w = mountAccounts()
    await w.findAll('button').find((b) => b.text() === '管理')!.trigger('click')
    expect(w.findAll('input').length).toBeGreaterThan(5)
    expect(w.findAll('input:not([type])')).toHaveLength(0)
    expect(w.get('input[placeholder="拼音或英文"]').attributes('autocomplete')).toBe('off')
  })

  it('抽屉里是角色 / 密码与状态 / Lark 登录 / MCP token 四块，没有「Lark 邮箱」（不用私信了）', async () => {
    const w = mountAccounts()
    const drawer = await openDrawer(w)
    expect(drawer.findAll('h3').map((h) => h.text())).toEqual(['角色', '密码与状态', 'Lark 登录', 'MCP token'])
    expect(drawer.text()).not.toContain('Lark 邮箱')
    expect(drawer.find('input[aria-label="Lark 邮箱"]').exists()).toBe(false)
  })
})

describe('管理员代签可写 token', () => {
  it('抽屉里有「允许写入」，勾了就签可写的；签完复位', async () => {
    issueToken.mockResolvedValue({ username: 'henry', secret: 'canon_tok_once', secret_kind: 'token' })
    const w = mountAccounts()
    const drawer = await openDrawer(w)
    const box = drawer.get('label.writechip input[type="checkbox"]')
    await box.setValue(true)
    await drawer.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(issueToken).toHaveBeenCalledWith('henry', '', true)
    expect((w.get('tr.drawer label.writechip input').element as HTMLInputElement).checked).toBe(false)
  })

  it('token 行带「可写 / 只读」徽章；字段缺了当只读', async () => {
    const data = payload()
    data.users[0].tokens = [
      { hash: 'h9', short: 'fff000fff000', name: '写库用', created_at: '2026-09-30T00:00:00', last_used: null, can_write: true },
      { hash: 'h8', short: 'eee000eee000', name: '', created_at: '2026-09-29T00:00:00', last_used: null },
    ]
    const w = mount(AdminAccounts, { props: { data, refresh } })
    const drawer = await openDrawer(w)
    expect(drawer.findAll('.tokens li .badge').map((b) => b.text())).toEqual(['可写', '只读'])
  })

  it('只读 token 改东西（403，detail 是字符串 ADMIN_READ_ONLY）：原话进 bad 提示，备注与勾选留着、不重拉', async () => {
    const said = '正在用只读 token：管理后台只能查看，改动要用网页登录或可写 token'
    issueToken.mockRejectedValue(new ApiError(403, said, said))
    const w = mountAccounts()
    const drawer = await openDrawer(w)
    await drawer.get('input[placeholder="备注，如 claude-code"]').setValue('ci')
    await drawer.get('label.writechip input').setValue(true)
    await drawer.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([[said, 'bad']])
    expect((drawer.get('input[placeholder="备注，如 claude-code"]').element as HTMLInputElement).value).toBe('ci')
    expect((drawer.get('label.writechip input').element as HTMLInputElement).checked).toBe(true)
    expect(refresh).not.toHaveBeenCalled()
  })
})

describe('Lark 登录', () => {
  type Row = AdminPayload['users'][number]
  const BOUND = { bound: true, name: '张三', bound_at: '2026-12-11T10:05:30+08:00', how: 'login' }
  const UNBOUND = { bound: false, name: null, bound_at: null, how: null }
  const user = (username: string, over: Partial<Row> = {}): Row => ({
    username,
    display_name: username,
    status: 'active',
    roles: ['dev'],
    created_by: 'henry',
    created_at: '2026-12-11',
    scopes: [],
    tokens: [],
    lark: UNBOUND,
    has_password: true,
    ...over,
  })
  const withUsers = (...users: Row[]): AdminPayload => ({ ...payload(), users })
  const openFirst = async (w: ReturnType<typeof mountWith>) => {
    await w.findAll('button').find((b) => b.text() === '管理')!.trigger('click')
    return w.get('tr.drawer')
  }
  type Drawer = Awaited<ReturnType<typeof openFirst>>
  const larkSection = (drawer: Drawer) => drawer.findAll('section').find((s) => s.get('h3').text() === 'Lark 登录')!
  const unbindBtn = (drawer: Drawer) => larkSection(drawer).findAll('button').find((b) => b.text() === '解绑')

  it('行上：已绑定的有「Lark」小标记，没绑的没有', () => {
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND }), user('lisi')))
    const rows = w.findAll('table.users tbody tr')
    expect(rows[0].get('.larkmark').text()).toBe('Lark')
    expect(rows[1].find('.larkmark').exists()).toBe(false)
  })

  it('行上的标记：created_by 是 lark 的写「Lark 自助开通」，别人建的已绑定账号写「Lark」（好找出自助开通遗留的重复账号）', () => {
    const w = mountWith(
      withUsers(
        user('zhangsan', { lark: BOUND, created_by: 'lark' }),
        user('lisi', { lark: BOUND, created_by: 'admin' }),
        user('wang', { lark: BOUND, created_by: null }),
        user('zhao', { created_by: 'lark' }),
      ),
    )
    const rows = w.findAll('table.users tbody tr')
    expect(rows[0].get('.larkmark').text()).toBe('Lark 自助开通')
    expect(rows[1].get('.larkmark').text()).toBe('Lark')
    expect(rows[2].get('.larkmark').text()).toBe('Lark')
    expect(rows[3].find('.larkmark').exists()).toBe(false)
  })

  it('created_by 是 lark：「创建人」写「Lark 自助开通」；别人建的写用户名；没有就不写', async () => {
    const w = mountWith(
      withUsers(user('zhangsan', { created_by: 'lark' }), user('lisi', { created_by: 'henry' }), user('wang', { created_by: null })),
    )
    const manage = w.findAll('button').filter((b) => b.text() === '管理')
    await manage[0].trigger('click')
    expect(w.get('tr.drawer .createdby').text()).toBe('创建人：Lark 自助开通')
    await manage[0].trigger('click') // 收起
    await manage[1].trigger('click')
    expect(w.get('tr.drawer .createdby').text()).toBe('创建人：henry')
    await manage[1].trigger('click')
    await manage[2].trigger('click')
    expect(w.find('tr.drawer .createdby').exists()).toBe(false)
  })

  it('没有密码：「密码与状态」里标「无密码（Lark 开通）」；有密码的没有；重置密码照常可用', async () => {
    const w = mountWith(withUsers(user('zhangsan', { has_password: false, lark: BOUND, created_by: 'lark' })))
    const drawer = await openFirst(w)
    expect(drawer.get('.nopw').text()).toBe('无密码（Lark 开通）')
    const pwSection = drawer.findAll('section').find((s) => s.get('h3').text() === '密码与状态')!
    expect(pwSection.find('.nopw').exists()).toBe(true)
    expect(pwSection.findAll('button').map((b) => b.text())).toContain('重置密码')
    const w2 = mountWith(withUsers(user('lisi')))
    expect((await openFirst(w2)).find('.nopw').exists()).toBe(false)
  })

  it('抽屉「Lark 登录」一节：已绑定显示 Lark 名字、绑定时间、方式，有「解绑」；没绑显示「未绑定」、没有解绑', async () => {
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const section = larkSection(await openFirst(w))
    expect(section.text()).toContain('张三')
    expect(section.text()).toContain('2026-12-11 10:05')
    expect(section.text()).toContain('登录页绑定')
    expect(section.text()).not.toContain('未绑定')
    expect(unbindBtn(w.get('tr.drawer'))).toBeTruthy()

    const w2 = mountWith(withUsers(user('lisi')))
    const section2 = larkSection(await openFirst(w2))
    expect(section2.text()).toContain('未绑定')
    expect(section2.findAll('button')).toHaveLength(0)
  })

  it.each([
    ['login', '登录页绑定'],
    ['session', '已登录时绑定'],
    ['provision', '自助开通'],
    ['move', '改用老账号'],
  ])('绑定方式 %s 写成「%s」', async (how, label) => {
    const w = mountWith(withUsers(user('zhangsan', { lark: { ...BOUND, how } })))
    const section = larkSection(await openFirst(w))
    expect(section.get('.larkhow').text()).toBe(label)
  })

  it('方式不认识或缺失：只不写方式这一段，名字与时间照常', async () => {
    const w = mountWith(withUsers(user('zhangsan', { lark: { ...BOUND, how: null } })))
    const section = larkSection(await openFirst(w))
    expect(section.find('.larkhow').exists()).toBe(false)
    expect(section.text()).toContain('张三')
    expect(section.text()).toContain('2026-12-11 10:05')
    const w2 = mountWith(withUsers(user('zhangsan', { lark: { ...BOUND, how: 'alien' } })))
    expect(larkSection(await openFirst(w2)).find('.larkhow').exists()).toBe(false)
  })

  it('有密码的账号点「解绑」：不用确认，直接调 adminUnbindLark、提示、重拉', async () => {
    adminUnbindLark.mockResolvedValue({ username: 'zhangsan', unbound: true })
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await unbindBtn(drawer)!.trigger('click')
    await flushPromises()
    expect(askDialog).not.toHaveBeenCalled()
    expect(adminUnbindLark).toHaveBeenCalledWith('zhangsan')
    expect(useToast().items.map((t) => t.text)).toContain('zhangsan 的 Lark 已解绑')
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('勾上「同时解绑 Lark」后改点单独的「解绑」成功：勾选复位（以后重新绑定，别带着勾出现）', async () => {
    adminUnbindLark.mockResolvedValue({ username: 'zhangsan', unbound: true })
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await drawer.get('label.unbindchip input').setValue(true)
    expect((drawer.get('label.unbindchip input').element as HTMLInputElement).checked).toBe(true)
    await unbindBtn(drawer)!.trigger('click')
    await flushPromises()
    expect(adminUnbindLark).toHaveBeenCalledWith('zhangsan')
    expect(refresh).toHaveBeenCalledTimes(1)
    // refresh 是桩，行还是「已绑定」，勾选框还在：它该是没勾
    expect((w.get('tr.drawer label.unbindchip input').element as HTMLInputElement).checked).toBe(false)
  })

  it('单独「解绑」失败：勾选留着（没解成，下次接着用）', async () => {
    adminUnbindLark.mockRejectedValue(new ApiError(404, '这个账号没有绑定 Lark', { reason: '这个账号没有绑定 Lark' }))
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await drawer.get('label.unbindchip input').setValue(true)
    await unbindBtn(drawer)!.trigger('click')
    await flushPromises()
    expect((w.get('tr.drawer label.unbindchip input').element as HTMLInputElement).checked).toBe(true)
  })

  it('没有密码的账号点「解绑」：先弹确认，原句说清后果；确认后才调 adminUnbindLark', async () => {
    adminUnbindLark.mockResolvedValue({ username: 'zhangsan', unbound: true })
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND, has_password: false })))
    const drawer = await openFirst(w)
    await unbindBtn(drawer)!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(1)
    expect(askDialog.mock.calls[0][0].message).toBe('解绑后这个人登录不了，除非你给他重置一个密码')
    expect(askDialog.mock.calls[0][0].danger).toBe(true)
    expect(adminUnbindLark).toHaveBeenCalledWith('zhangsan')
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('没有密码的账号：确认框里点取消，什么都不发', async () => {
    askDialog.mockResolvedValue(false)
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND, has_password: false })))
    const drawer = await openFirst(w)
    await unbindBtn(drawer)!.trigger('click')
    await flushPromises()
    expect(askDialog).toHaveBeenCalledTimes(1)
    expect(adminUnbindLark).not.toHaveBeenCalled()
    expect(refresh).not.toHaveBeenCalled()
  })

  it('解绑失败：原因进 bad 提示，不重拉', async () => {
    adminUnbindLark.mockRejectedValue(new ApiError(404, '这个账号没有绑定 Lark', { reason: '这个账号没有绑定 Lark' }))
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await unbindBtn(drawer)!.trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['这个账号没有绑定 Lark', 'bad']])
    expect(refresh).not.toHaveBeenCalled()
  })

  it('已绑定的：重置密码旁有「同时解绑 Lark（怀疑账号被盗时勾上）」，默认不勾；没绑的没有', async () => {
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    const chip = drawer.get('label.unbindchip')
    expect(chip.text()).toBe('同时解绑 Lark（怀疑账号被盗时勾上）')
    expect((chip.get('input').element as HTMLInputElement).checked).toBe(false)
    const w2 = mountWith(withUsers(user('lisi')))
    expect((await openFirst(w2)).find('label.unbindchip').exists()).toBe(false)
  })

  it('不勾：重置密码调 setPassword(用户, 密码, false)', async () => {
    setPassword.mockResolvedValue({ username: 'zhangsan', secret: 'Rk3-new-pw-9x', secret_kind: 'password', sessions_revoked: 1 })
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await drawer.get('input.mono').setValue('Rk3-new-pw-9x')
    await drawer.findAll('button').find((b) => b.text() === '重置密码')!.trigger('click')
    await flushPromises()
    expect(setPassword).toHaveBeenCalledWith('zhangsan', 'Rk3-new-pw-9x', false)
    expect(useToast().items.map((t) => t.text)).not.toContain('已同时解绑 Lark')
  })

  it('勾上「同时解绑 Lark」：重置密码调 setPassword(用户, 密码, true)，提示已解绑；之后勾选复位', async () => {
    setPassword.mockResolvedValue({
      username: 'zhangsan',
      secret: 'Rk3-new-pw-9x',
      secret_kind: 'password',
      sessions_revoked: 1,
      lark_unbound: true,
    })
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await drawer.get('input.mono').setValue('Rk3-new-pw-9x')
    await drawer.get('label.unbindchip input').setValue(true)
    expect(drawer.get('label.unbindchip').classes()).toContain('on')
    await drawer.findAll('button').find((b) => b.text() === '重置密码')!.trigger('click')
    await flushPromises()
    expect(setPassword).toHaveBeenCalledWith('zhangsan', 'Rk3-new-pw-9x', true)
    expect(w.get('.secret code').text()).toBe('Rk3-new-pw-9x')
    expect(useToast().items.map((t) => t.text)).toContain('已同时解绑 Lark')
    expect(refresh).toHaveBeenCalledTimes(1)
    expect((w.get('tr.drawer label.unbindchip input').element as HTMLInputElement).checked).toBe(false)
  })

  it('重置密码失败：勾选留着，下次接着用', async () => {
    setPassword.mockRejectedValue(new ApiError(422, '密码太短', { reason: '密码太短' }))
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    const drawer = await openFirst(w)
    await drawer.get('label.unbindchip input').setValue(true)
    await drawer.findAll('button').find((b) => b.text() === '重置密码')!.trigger('click')
    await flushPromises()
    expect((drawer.get('label.unbindchip input').element as HTMLInputElement).checked).toBe(true)
  })

  it('没有漏写 type 的输入框：新加的勾选框也带 type', async () => {
    const w = mountWith(withUsers(user('zhangsan', { lark: BOUND })))
    await openFirst(w)
    expect(w.findAll('input:not([type])')).toHaveLength(0)
  })
})
