import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

// 当前页：「绑定 Lark 登录」的链接要带它回来（编码后进 next）
const route = vi.hoisted(() => ({ fullPath: '/doc/a b?x=1&y=2#sec' }))

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRoute: () => route,
}))

const larkUnbindMe = vi.hoisted(() => vi.fn())
const sessionCall = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, larkUnbindMe, session: sessionCall } }
})

import { ApiError, NotFound } from '../api'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { LarkState, Session } from '../types'
import LoginMethodsDialog from './LoginMethodsDialog.vue'

// jsdom 没实现 <dialog> 的模态行为，只补两个方法（同 PasswordDialog.spec）
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

const NO_PASSWORD_SENTENCE = '你的账号是用 Lark 开通的，没有密码；需要密码请找管理员重置'

function sessionWith(lark?: LarkState): Session {
  return { user_id: 'zhangsan', roles: ['dev'], scopes: [], is_admin: false, ...(lark ? { lark } : {}) } as unknown as Session
}

beforeEach(() => {
  setActivePinia(createPinia())
  larkUnbindMe.mockReset()
  sessionCall.mockReset()
})

afterEach(() => {
  document.body.innerHTML = ''
})

/** 只挂上、不打开：会话由调用方定（可以没有 lark 键，模拟单页内刚登录的样子）。 */
function mountClosed(session: Session) {
  useSession().session = session
  const host = document.createElement('div')
  document.body.appendChild(host)
  return mount(LoginMethodsDialog, { attachTo: host })
}

const openDialog = (w: VueWrapper) => (w.vm as unknown as { open: () => void }).open()

function mountDialog(lark?: LarkState) {
  // open() 会顺手重取一遍会话（见下面「打开时重取会话」）：这里让重取回的就是当前这一份，画面不变，
  // 并且这一次不算进各用例要数的 sessionCall 次数里——后面用 mockResolvedValue 改的是之后那几次重取的回复。
  sessionCall.mockResolvedValue(sessionWith(lark))
  const w = mountClosed(sessionWith(lark))
  openDialog(w)
  sessionCall.mockClear()
  return w
}

const main = (w: VueWrapper) => w.get('dialog.lmdlg')
const isOpen = (w: VueWrapper, cls: string) => (w.get(`dialog.${cls}`).element as HTMLDialogElement).open
const buttonByText = (w: VueWrapper, text: string) => main(w).findAll('button').find((b) => b.text() === text)

const BOUND: LarkState = { available: true, bound: true, name: '张三', has_password: true }
const BOUND_NO_PASSWORD: LarkState = { available: true, bound: true, name: '张三', has_password: false }
const UNBOUND: LarkState = { available: true, bound: false, name: null, has_password: true }

describe('LoginMethodsDialog：侧栏「登录方式」', () => {
  it('open() 打开模态框，标题「登录方式」', () => {
    const w = mountDialog(UNBOUND)
    expect(isOpen(w, 'lmdlg')).toBe(true)
    expect(main(w).get('h2').text()).toBe('登录方式')
  })

  it('available 为假：没有 Lark 块，只剩「密码」块', () => {
    const w = mountDialog({ available: false, bound: false, name: null, has_password: true })
    expect(w.find('.larkblock').exists()).toBe(false)
    expect(main(w).text()).not.toContain('Lark 登录')
    expect(buttonByText(w, '修改密码')).toBeDefined()
  })

  it('会话里没有 lark 字段（老后端）：同样没有 Lark 块，按有密码处理', () => {
    const w = mountDialog()
    expect(w.find('.larkblock').exists()).toBe(false)
    expect(buttonByText(w, '修改密码')).toBeDefined()
  })

  describe('打开时重取会话（单页内登录拿到的会话载荷不带 lark 键）', () => {
    it('会话里没有 lark 键时 open()：框先开着，重取回来后出现「绑定 Lark 登录」链接', async () => {
      sessionCall.mockResolvedValue(sessionWith(UNBOUND))
      const w = mountClosed(sessionWith())
      openDialog(w)
      // 不阻塞：框立刻开了，这时候还没有 Lark 块
      expect(isOpen(w, 'lmdlg')).toBe(true)
      expect(w.find('.larkblock').exists()).toBe(false)
      expect(sessionCall).toHaveBeenCalledTimes(1)
      await flushPromises()
      expect(useSession().session?.lark).toEqual(UNBOUND)
      const link = w.get('.larkblock a')
      expect(link.text()).toBe('绑定 Lark 登录')
      expect(link.attributes('href')).toBe('/api/auth/lark/start?next=' + encodeURIComponent('/doc/a b?x=1&y=2#sec'))
    })

    it('会话里没有 lark 键、重取回来是无密码账号：出现无密码原句，不再是「修改密码」', async () => {
      sessionCall.mockResolvedValue(sessionWith(BOUND_NO_PASSWORD))
      const w = mountClosed(sessionWith())
      openDialog(w)
      // 重取回来之前按老口径：有密码
      expect(buttonByText(w, '修改密码')).toBeDefined()
      await flushPromises()
      expect(main(w).text()).toContain(NO_PASSWORD_SENTENCE)
      expect(buttonByText(w, '修改密码')).toBeUndefined()
      expect(buttonByText(w, '改用已有的知识库账号')).toBeDefined()
    })

    it('重取失败（断网等）：不弹错、不弹 toast，画面保持现有数据', async () => {
      sessionCall.mockRejectedValue(new ApiError(0, '连不上服务器，检查网络后重试。'))
      const w = mountClosed(sessionWith(BOUND))
      openDialog(w)
      await flushPromises()
      expect(sessionCall).toHaveBeenCalledTimes(1)
      expect(main(w).find('[role="alert"]').exists()).toBe(false)
      expect(useToast().items).toEqual([])
      expect(isOpen(w, 'lmdlg')).toBe(true)
      expect(w.get('.larkblock').text()).toContain('已绑定 Lark 账号「张三」')
    })
  })

  describe('已绑定', () => {
    it('有密码：显示「已绑定 Lark 账号「张三」」和「解绑」；点了调 larkUnbindMe、重取会话、toast「已解绑」并关框', async () => {
      larkUnbindMe.mockResolvedValue(undefined)
      const w = mountDialog(BOUND)
      sessionCall.mockResolvedValue(sessionWith({ available: true, bound: false, name: null, has_password: true }))
      expect(w.get('.larkblock').text()).toContain('已绑定 Lark 账号「张三」')
      const unbind = buttonByText(w, '解绑')
      expect(unbind).toBeDefined()
      await unbind!.trigger('click')
      await flushPromises()
      expect(larkUnbindMe).toHaveBeenCalledTimes(1)
      expect(sessionCall).toHaveBeenCalledTimes(1)
      expect(useSession().session?.lark?.bound).toBe(false)
      expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['已解绑', 'ok']])
      expect(isOpen(w, 'lmdlg')).toBe(false)
    })

    it('解绑被后端拒（409 等）：框内显示后端原句，不弹「已解绑」，不重取会话', async () => {
      larkUnbindMe.mockRejectedValue(new ApiError(409, '你的账号没有密码，解绑后就登不进来了；请找管理员'))
      const w = mountDialog(BOUND)
      await buttonByText(w, '解绑')!.trigger('click')
      await flushPromises()
      expect(main(w).get('[role="alert"]').text()).toBe('你的账号没有密码，解绑后就登不进来了；请找管理员')
      expect(useToast().items).toEqual([])
      expect(sessionCall).not.toHaveBeenCalled()
      expect(isOpen(w, 'lmdlg')).toBe(true)
    })

    it('解绑时 404（刚被管理员解掉了）：重取会话，框里就变成「绑定 Lark 登录」', async () => {
      larkUnbindMe.mockRejectedValue(new NotFound('这个账号没有绑定 Lark'))
      const w = mountDialog(BOUND)
      sessionCall.mockResolvedValue(sessionWith(UNBOUND))
      await buttonByText(w, '解绑')!.trigger('click')
      await flushPromises()
      expect(sessionCall).toHaveBeenCalledTimes(1)
      expect(main(w).find('.larkblock a').exists()).toBe(true)
      expect(useToast().items).toEqual([])
    })

    it('没有密码：没有「解绑」，没有「修改密码」；有无密码原句和「改用已有的知识库账号」', async () => {
      const w = mountDialog(BOUND_NO_PASSWORD)
      expect(w.get('.larkblock').text()).toContain('已绑定 Lark 账号「张三」')
      expect(buttonByText(w, '解绑')).toBeUndefined()
      expect(buttonByText(w, '修改密码')).toBeUndefined()
      expect(main(w).text()).toContain(NO_PASSWORD_SENTENCE)
      const move = buttonByText(w, '改用已有的知识库账号')
      expect(move).toBeDefined()
      // 点了打开自己的「改用老账号」小框
      expect(isOpen(w, 'lmovedlg')).toBe(false)
      await move!.trigger('click')
      expect(isOpen(w, 'lmovedlg')).toBe(true)
    })
  })

  describe('未绑定', () => {
    it('「绑定 Lark 登录」是链接：href 带编码后的当前路径，整页走后端起点', () => {
      const w = mountDialog(UNBOUND)
      const link = w.get('.larkblock a')
      expect(link.text()).toBe('绑定 Lark 登录')
      expect(link.attributes('href')).toBe('/api/auth/lark/start?next=' + encodeURIComponent('/doc/a b?x=1&y=2#sec'))
      expect(buttonByText(w, '解绑')).toBeUndefined()
    })

    it('没绑、也没有密码：没有「绑定 Lark 登录」链接（绑定要输密码，没密码绑不了）', () => {
      const w = mountDialog({ available: true, bound: false, name: null, has_password: false })
      expect(main(w).text()).not.toContain('绑定 Lark 登录')
      expect(main(w).find('a').exists()).toBe(false)
      expect(main(w).text()).toContain(NO_PASSWORD_SENTENCE)
    })
  })

  describe('密码块', () => {
    it('Lark 登录没开（available 为假）的无密码账号：有无密码原句，没有「改用已有的知识库账号」（点了只会 404）', () => {
      const w = mountDialog({ available: false, bound: false, name: null, has_password: false })
      expect(main(w).text()).toContain(NO_PASSWORD_SENTENCE)
      expect(buttonByText(w, '改用已有的知识库账号')).toBeUndefined()
      expect(buttonByText(w, '修改密码')).toBeUndefined()
    })

    it('有密码：「修改密码」按钮打开现有的 PasswordDialog；没有无密码原句', async () => {
      const w = mountDialog(UNBOUND)
      expect(main(w).text()).not.toContain(NO_PASSWORD_SENTENCE)
      expect(buttonByText(w, '改用已有的知识库账号')).toBeUndefined()
      expect(isOpen(w, 'pwdlg')).toBe(false)
      await buttonByText(w, '修改密码')!.trigger('click')
      expect(isOpen(w, 'pwdlg')).toBe(true)
    })
  })

  it('再次打开时清掉上一次的错误', async () => {
    larkUnbindMe.mockRejectedValue(new ApiError(409, '请找管理员'))
    const w = mountDialog(BOUND)
    await buttonByText(w, '解绑')!.trigger('click')
    await flushPromises()
    expect(main(w).find('[role="alert"]').exists()).toBe(true)
    ;(w.vm as unknown as { open: () => void }).open()
    await flushPromises()
    expect(main(w).find('[role="alert"]').exists()).toBe(false)
  })

  it('「关闭」键关框', async () => {
    const w = mountDialog(UNBOUND)
    await buttonByText(w, '关闭')!.trigger('click')
    expect(isOpen(w, 'lmdlg')).toBe(false)
  })
})
