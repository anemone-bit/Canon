import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

// 当前路由：改用老账号成功后整页刷新回「现在这一页」，要带上查询串
const route = vi.hoisted(() => ({ fullPath: '/doc/account?x=1' }))

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route,
}))

const larkMove = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, larkMove } }
})

import { ApiError, setUnauthorizedHandler } from '../api'
import { useSession } from '../stores/session'
import type { Session } from '../types'
import LarkMoveDialog from './LarkMoveDialog.vue'

// jsdom 没实现 <dialog> 的模态行为，只补两个方法（同 PasswordDialog.spec）
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

const OLD_SESSION = { user_id: 'henry', roles: ['admin'], scopes: [], is_admin: true } as unknown as Session
const assign = vi.fn()
const kicked = vi.fn()

beforeEach(() => {
  setActivePinia(createPinia())
  larkMove.mockReset()
  assign.mockReset()
  kicked.mockReset()
  setUnauthorizedHandler(kicked)
  vi.stubGlobal('location', { assign })
  useSession().session = { user_id: 'zhangsan', roles: ['dev'], scopes: [], is_admin: false } as unknown as Session
})

afterEach(() => {
  vi.unstubAllGlobals()
  setUnauthorizedHandler(() => {})
  document.body.innerHTML = ''
})

function mountDialog() {
  // 焦点断言需要真的在 document 里
  const host = document.createElement('div')
  document.body.appendChild(host)
  const w = mount(LarkMoveDialog, { attachTo: host })
  ;(w.vm as unknown as { open: () => void }).open()
  return w
}

async function fillAndSubmit(w: VueWrapper, username = 'henry', password = 'pw') {
  await w.get('input[autocomplete="username"]').setValue(username)
  await w.get('input[type="password"]').setValue(password)
  await w.get('form').trigger('submit')
  await flushPromises()
}

describe('LarkMoveDialog：改用老账号', () => {
  it('open() 打开模态框：用户名、密码两个框，密码遮明文', () => {
    const w = mountDialog()
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(true)
    expect(w.findAll('input').length).toBe(2)
    expect(w.find('input[type="password"]').exists()).toBe(true)
  })

  it('提交调 larkMove(用户名, 密码)；成功后收下老账号的会话并整页跳到当前路径', async () => {
    larkMove.mockResolvedValue(OLD_SESSION)
    const w = mountDialog()
    await fillAndSubmit(w)
    expect(larkMove).toHaveBeenCalledWith('henry', 'pw')
    expect(useSession().session?.user_id).toBe('henry')
    expect(assign).toHaveBeenCalledWith('/doc/account?x=1')
  })

  it('成功后提交键保持禁用（整页正在跳走，不能在跳转前再点一次）；失败后提交键恢复', async () => {
    larkMove.mockResolvedValue(OLD_SESSION)
    const w = mountDialog()
    await fillAndSubmit(w)
    expect(assign).toHaveBeenCalledTimes(1)
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    // 再提交也发不出第二个请求
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(larkMove).toHaveBeenCalledTimes(1)

    // 失败路径照旧：409 之后提交键又能点了（框里的用户名、密码都还在）
    larkMove.mockReset()
    larkMove.mockRejectedValue(new ApiError(409, '这个账号已经绑定了另一个 Lark 账号；要换绑请找管理员解绑'))
    const w2 = mountDialog()
    await fillAndSubmit(w2)
    expect(w2.find('[role="alert"]').exists()).toBe(true)
    expect(w2.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
  })

  it('整页跳转的目标过 safeNext：//evil.example 这种协议相对地址一律回 /', async () => {
    larkMove.mockResolvedValue(OLD_SESSION)
    route.fullPath = '//evil.example/x'
    try {
      const w = mountDialog()
      await fillAndSubmit(w)
      expect(assign).toHaveBeenCalledWith('/')
    } finally {
      route.fullPath = '/doc/account?x=1'
    }
  })

  it('403：就地说「用户名或密码不正确，或账号已停用。」；不跳转、不触发全局 401、会话不动、密码清空', async () => {
    larkMove.mockRejectedValue(new ApiError(403, '用户名或密码不对'))
    const w = mountDialog()
    await fillAndSubmit(w, 'henry', 'wrong')
    expect(w.get('[role="alert"]').text()).toBe('用户名或密码不正确，或账号已停用。')
    expect(assign).not.toHaveBeenCalled()
    expect(kicked).not.toHaveBeenCalled()
    expect(useSession().session?.user_id).toBe('zhangsan')
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(true)
    expect((w.get('input[type="password"]').element as HTMLInputElement).value).toBe('')
    expect((w.get('input[autocomplete="username"]').element as HTMLInputElement).value).toBe('henry')
  })

  it.each([
    [409, '只有用 Lark 自助开通、还没有密码的账号才能改用老账号'],
    [429, '试错太多次了，10 分钟后再试。'],
  ])('%i：显示后端原句', async (status, sentence) => {
    larkMove.mockRejectedValue(new ApiError(status, sentence))
    const w = mountDialog()
    await fillAndSubmit(w)
    expect(w.get('[role="alert"]').text()).toBe(sentence)
    expect(assign).not.toHaveBeenCalled()
  })

  it('断网等非 ApiError 的失败：说「操作失败」，不白屏', async () => {
    larkMove.mockRejectedValue(new Error('boom'))
    const w = mountDialog()
    await fillAndSubmit(w)
    expect(w.get('[role="alert"]').text()).toBe('操作失败')
  })

  it('用户名或密码没填不能提交；提交中不能重复点', async () => {
    let finish: (value: Session) => void = () => {}
    larkMove.mockReturnValue(new Promise<Session>((resolve) => (finish = resolve)))
    const w = mountDialog()
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    await w.get('input[autocomplete="username"]').setValue('henry')
    await w.get('input[type="password"]').setValue('pw')
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    await w.get('form').trigger('submit')
    await w.get('form').trigger('submit')
    expect(larkMove).toHaveBeenCalledTimes(1)
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()
    finish(OLD_SESSION)
    await flushPromises()
  })

  it('再次打开从头来：上次的输入与错误都不留', async () => {
    larkMove.mockRejectedValue(new ApiError(403, 'x'))
    const w = mountDialog()
    await fillAndSubmit(w)
    expect(w.find('[role="alert"]').exists()).toBe(true)
    ;(w.vm as unknown as { open: () => void }).open()
    await flushPromises()
    expect(w.find('[role="alert"]').exists()).toBe(false)
    expect((w.get('input[autocomplete="username"]').element as HTMLInputElement).value).toBe('')
  })

  it('取消只关框，不发请求', async () => {
    const w = mountDialog()
    await w.get('button[type="button"]').trigger('click')
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(false)
    expect(larkMove).not.toHaveBeenCalled()
  })
})
