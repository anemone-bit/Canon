import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

const authMethods = vi.hoisted(() => vi.fn())
const larkBind = vi.hoisted(() => vi.fn())
const sessionCall = vi.hoisted(() => vi.fn())
const dropLarkPending = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, authMethods, larkBind, session: sessionCall, dropLarkPending } }
})

import { ApiError, setUnauthorizedHandler } from '../api'
import { LARK_MESSAGES } from '../lib/larkLogin'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { AuthMethods, Session } from '../types'
import LarkMoveDialog from './LarkMoveDialog.vue'
import LarkReturn from './LarkReturn.vue'

// jsdom 没实现 <dialog> 的模态行为，只补两个方法（同 PasswordDialog.spec）。
// close() 像真浏览器一样发 `close` 事件（只在开着的时候发）：绑定小框「没成功就关掉」靠这个事件收口。
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    const wasOpen = this.open
    this.open = false
    if (wasOpen) this.dispatchEvent(new Event('close'))
  }
})

const Blank = defineComponent({ render: () => h('div') })
const WITH_PENDING: AuthMethods = {
  password: true,
  lark: true,
  self_provision: false,
  pending: { name: '张三', clash: null, can_provision: false },
}
const kicked = vi.fn()

beforeEach(() => {
  setActivePinia(createPinia())
  authMethods.mockReset()
  authMethods.mockResolvedValue(WITH_PENDING)
  larkBind.mockReset()
  sessionCall.mockReset()
  dropLarkPending.mockReset()
  dropLarkPending.mockResolvedValue(undefined)
  kicked.mockReset()
  setUnauthorizedHandler(kicked)
  useSession().session = {
    user_id: 'zhangsan',
    roles: ['dev', 'qa'],
    scopes: [],
    is_admin: false,
  } as unknown as Session
})

afterEach(() => {
  setUnauthorizedHandler(() => {})
  document.body.innerHTML = ''
})

/** 真路由（内存历史）：「去掉 lark、其余留着」要看 currentRoute 才算数，不看 replace 的参数长什么样。 */
async function mountAt(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:rest(.*)*', component: Blank }],
  })
  await router.push(path)
  await router.isReady()
  const replace = vi.spyOn(router, 'replace')
  const host = document.createElement('div')
  document.body.appendChild(host)
  const w = mount(LarkReturn, { global: { plugins: [router] }, attachTo: host })
  await flushPromises()
  return { w, router, replace }
}

const toasts = () => useToast().items
const dialogOf = (w: VueWrapper, cls: string) => w.get(`dialog.${cls}`).element as HTMLDialogElement

describe('LarkReturn：lark=welcome（刚自动开通）', () => {
  it('页顶一条提示：用户名、角色用顿号连；点「改用老账号」打开改用老账号的小框', async () => {
    const { w } = await mountAt('/doc/a?lark=welcome')
    const banner = w.get('.larkwelcome')
    expect(banner.text()).toContain('已为你开通账号「zhangsan」（角色：dev、qa）。以前就有知识库账号？')
    expect(dialogOf(w, 'lmovedlg').open).toBe(false)
    const move = banner.findAll('button').find((b) => b.text() === '改用老账号')
    expect(move).toBeDefined()
    await move!.trigger('click')
    expect(dialogOf(w, 'lmovedlg').open).toBe(true)
    expect(w.findComponent(LarkMoveDialog).exists()).toBe(true)
  })

  it('提示可以关掉；关了不再回来', async () => {
    const { w } = await mountAt('/?lark=welcome')
    await w.get('.larkwelcome button[aria-label="关闭提示"]').trigger('click')
    expect(w.find('.larkwelcome').exists()).toBe(false)
  })

  it('没有角色时写「无角色」，不留一个空括号', async () => {
    useSession().session = { user_id: 'zhangsan', roles: [], scopes: [], is_admin: false } as unknown as Session
    const { w } = await mountAt('/?lark=welcome')
    expect(w.get('.larkwelcome').text()).toContain('（角色：无角色）')
  })

  it('welcome 不弹 toast，也不去取登录方式', async () => {
    await mountAt('/?lark=welcome')
    expect(toasts()).toEqual([])
    expect(authMethods).not.toHaveBeenCalled()
  })
})

describe('LarkReturn：lark=bind（已登录、要密码确认才绑）', () => {
  async function open() {
    const mounted = await mountAt('/?lark=bind&next=1')
    return mounted
  }

  it('弹小框：显示待绑定的 Lark 名字与当前用户名，名字取自 /api/auth/methods', async () => {
    const { w } = await open()
    expect(authMethods).toHaveBeenCalledTimes(1)
    expect(dialogOf(w, 'larkbind').open).toBe(true)
    expect(w.get('dialog.larkbind').text()).toContain('把 Lark 账号「张三」绑定到 zhangsan')
    expect(w.get('dialog.larkbind input').attributes('type')).toBe('password')
  })

  it('提交调 larkBind(密码)；成功：关框、toast「已绑定 Lark 登录」、重取会话', async () => {
    larkBind.mockResolvedValue({ lark_bind: 'bound', name: '张三' })
    sessionCall.mockResolvedValue({
      user_id: 'zhangsan',
      roles: ['dev'],
      scopes: [],
      is_admin: false,
      lark: { available: true, bound: true, name: '张三', has_password: true },
    })
    const { w } = await open()
    await w.get('dialog.larkbind input').setValue('pw')
    await w.get('dialog.larkbind form').trigger('submit')
    await flushPromises()
    expect(larkBind).toHaveBeenCalledWith('pw')
    expect(dialogOf(w, 'larkbind').open).toBe(false)
    expect(toasts().map((t) => [t.text, t.tone])).toEqual([['已绑定 Lark 登录', 'ok']])
    expect(sessionCall).toHaveBeenCalledTimes(1)
    expect(useSession().session?.lark?.bound).toBe(true)
  })

  it('403：框内说「密码不对」、框不关、清空密码；不触发全局 401、不动会话、没有 toast', async () => {
    larkBind.mockRejectedValue(new ApiError(403, '密码不对'))
    const { w } = await open()
    await w.get('dialog.larkbind input').setValue('wrong')
    await w.get('dialog.larkbind form').trigger('submit')
    await flushPromises()
    expect(w.get('dialog.larkbind [role="alert"]').text()).toBe('密码不对')
    expect(dialogOf(w, 'larkbind').open).toBe(true)
    expect((w.get('dialog.larkbind input').element as HTMLInputElement).value).toBe('')
    expect(kicked).not.toHaveBeenCalled()
    expect(useSession().session?.user_id).toBe('zhangsan')
    expect(sessionCall).not.toHaveBeenCalled()
    expect(toasts()).toEqual([])
  })

  it.each([
    [409, '这个账号已经绑定了另一个 Lark 账号；要换绑请找管理员解绑'],
    [429, '试错太多次了，10 分钟后再试。'],
  ])('%i：框内显示后端原句', async (status, sentence) => {
    larkBind.mockRejectedValue(new ApiError(status, sentence))
    const { w } = await open()
    await w.get('dialog.larkbind input').setValue('pw')
    await w.get('dialog.larkbind form').trigger('submit')
    await flushPromises()
    expect(w.get('dialog.larkbind [role="alert"]').text()).toBe(sentence)
    expect(dialogOf(w, 'larkbind').open).toBe(true)
    expect(toasts()).toEqual([])
  })

  it('404（待绑定口令过期）：框内说绑定已过期，别说「不存在」', async () => {
    const { NotFound } = await import('../api')
    larkBind.mockRejectedValue(new NotFound('绑定已过期，请重新用 Lark 登录'))
    const { w } = await open()
    await w.get('dialog.larkbind input').setValue('pw')
    await w.get('dialog.larkbind form').trigger('submit')
    await flushPromises()
    expect(w.get('dialog.larkbind [role="alert"]').text()).toBe('绑定已过期，请重新绑定 Lark 登录')
  })

  it('取不到待绑定（口令过期了）：不弹框，toast 提示重新绑定', async () => {
    authMethods.mockResolvedValue({ password: true, lark: true, self_provision: false })
    const { w, router } = await open()
    expect(dialogOf(w, 'larkbind').open).toBe(false)
    expect(toasts().map((t) => [t.text, t.tone])).toEqual([['绑定已过期，请重新绑定 Lark 登录', 'bad']])
    expect(router.currentRoute.value.query).toEqual({ next: '1' })
  })

  it('取登录方式失败（断网）：不弹框，toast 说原因', async () => {
    authMethods.mockRejectedValue(new ApiError(0, '连不上服务器，检查网络后重试。'))
    const { w } = await open()
    expect(dialogOf(w, 'larkbind').open).toBe(false)
    expect(toasts().map((t) => [t.text, t.tone])).toEqual([['连不上服务器，检查网络后重试。', 'bad']])
  })

  it('取消只关框，不绑定（不发 larkBind）', async () => {
    const { w } = await open()
    const cancel = w.findAll('dialog.larkbind button').find((b) => b.text() === '取消')
    await cancel!.trigger('click')
    expect(dialogOf(w, 'larkbind').open).toBe(false)
    expect(larkBind).not.toHaveBeenCalled()
  })

  describe('没绑成就关掉小框：把待绑定删掉（否则这个浏览器里下一个输对密码的账号会被绑上这个 Lark）', () => {
    it('点「取消」：调 dropLarkPending 一次', async () => {
      const { w } = await open()
      expect(dropLarkPending).not.toHaveBeenCalled()
      const cancel = w.findAll('dialog.larkbind button').find((b) => b.text() === '取消')
      await cancel!.trigger('click')
      await flushPromises()
      expect(dropLarkPending).toHaveBeenCalledTimes(1)
      expect(larkBind).not.toHaveBeenCalled()
    })

    it('按 Esc（cancel 事件）：同样调 dropLarkPending', async () => {
      const { w } = await open()
      await w.get('dialog.larkbind').trigger('cancel')
      await flushPromises()
      expect(dialogOf(w, 'larkbind').open).toBe(false)
      expect(dropLarkPending).toHaveBeenCalledTimes(1)
    })

    it('提交成功：框也关了，但没调 dropLarkPending（成功路径记录已经取走）', async () => {
      larkBind.mockResolvedValue({ lark_bind: 'bound', name: '张三' })
      sessionCall.mockResolvedValue({ user_id: 'zhangsan', roles: ['dev'], scopes: [], is_admin: false })
      const { w } = await open()
      await w.get('dialog.larkbind input').setValue('pw')
      await w.get('dialog.larkbind form').trigger('submit')
      await flushPromises()
      expect(dialogOf(w, 'larkbind').open).toBe(false)
      expect(dropLarkPending).not.toHaveBeenCalled()
    })

    it('密码错（框还开着）：不调 dropLarkPending，还能再试', async () => {
      larkBind.mockRejectedValue(new ApiError(403, '密码不对'))
      const { w } = await open()
      await w.get('dialog.larkbind input').setValue('wrong')
      await w.get('dialog.larkbind form').trigger('submit')
      await flushPromises()
      expect(dialogOf(w, 'larkbind').open).toBe(true)
      expect(dropLarkPending).not.toHaveBeenCalled()
    })

    it('删除失败（404 记录已过期、断网都算）：吞掉，不弹 toast', async () => {
      const { NotFound } = await import('../api')
      dropLarkPending.mockRejectedValue(new NotFound('绑定已过期，请重新用 Lark 登录'))
      const { w } = await open()
      const cancel = w.findAll('dialog.larkbind button').find((b) => b.text() === '取消')
      await cancel!.trigger('click')
      await flushPromises()
      expect(dropLarkPending).toHaveBeenCalledTimes(1)
      expect(dialogOf(w, 'larkbind').open).toBe(false)
      expect(toasts()).toEqual([])
    })

    it('取消后再来一次绑定、这回绑成：不会因为上一次取消而误删', async () => {
      larkBind.mockResolvedValue({ lark_bind: 'bound', name: '张三' })
      sessionCall.mockResolvedValue({ user_id: 'zhangsan', roles: ['dev'], scopes: [], is_admin: false })
      const { w, router } = await open()
      await w.findAll('dialog.larkbind button').find((b) => b.text() === '取消')!.trigger('click')
      await flushPromises()
      expect(dropLarkPending).toHaveBeenCalledTimes(1)
      await router.push('/?lark=bind')
      await flushPromises()
      expect(dialogOf(w, 'larkbind').open).toBe(true)
      await w.get('dialog.larkbind input').setValue('pw')
      await w.get('dialog.larkbind form').trigger('submit')
      await flushPromises()
      expect(dialogOf(w, 'larkbind').open).toBe(false)
      expect(dropLarkPending).toHaveBeenCalledTimes(1)
    })
  })
})

describe('LarkReturn：already / taken / 失败代码 → toast 固定文案', () => {
  it('already 是好消息（ok），文案取 LARK_MESSAGES', async () => {
    await mountAt('/?lark=already')
    expect(toasts().map((t) => [t.text, t.tone])).toEqual([[LARK_MESSAGES.already, 'ok']])
    expect(LARK_MESSAGES.already).toBe('你已经绑定过这个 Lark 账号了')
  })

  it('taken 用 bad', async () => {
    await mountAt('/?lark=taken')
    expect(toasts().map((t) => [t.text, t.tone])).toEqual([[LARK_MESSAGES.taken, 'bad']])
    expect(LARK_MESSAGES.taken).toBe('这个 Lark 账号已经绑定了另一个知识库账号；要换绑请找管理员解绑')
  })

  it.each(['state', 'denied', 'lark', 'no_access'])('失败代码 %s 用 bad', async (code) => {
    await mountAt(`/?lark=${code}`)
    expect(toasts().map((t) => [t.text, t.tone])).toEqual([[LARK_MESSAGES[code], 'bad']])
  })

  it.each(['pending', 'constructor', '__proto__', 'nope'])('不认识的值 %s：不弹 toast', async (code) => {
    await mountAt(`/?lark=${code}`)
    expect(toasts()).toEqual([])
  })
})

describe('LarkReturn：处理完把 lark 从地址栏去掉，其余原样', () => {
  it.each(['welcome', 'bind', 'already', 'taken', 'state', 'pending', 'nope'])(
    'lark=%s：只去掉 lark，别的 query、路径、# 片段都留着',
    async (code) => {
      const { router, replace } = await mountAt(`/doc/a?x=1&lark=${code}&y=2&y=3#sec`)
      expect(replace).toHaveBeenCalledTimes(1)
      const now = router.currentRoute.value
      expect(now.path).toBe('/doc/a')
      expect(now.query).toEqual({ x: '1', y: ['2', '3'] })
      expect(now.hash).toBe('#sec')
    },
  )

  it('lark 出现多次（数组）：不认，也照样去掉', async () => {
    const { router } = await mountAt('/?lark=taken&lark=already')
    expect(toasts()).toEqual([])
    expect(router.currentRoute.value.query).toEqual({})
  })

  it('没有 lark：什么都不做（不 replace、不弹、不取登录方式）', async () => {
    const { replace } = await mountAt('/doc/a?x=1')
    expect(replace).not.toHaveBeenCalled()
    expect(toasts()).toEqual([])
    expect(authMethods).not.toHaveBeenCalled()
  })

  it('挂载之后 query.lark 才出现（站内再跳一次）也处理，且只处理一次', async () => {
    const { router } = await mountAt('/doc/a')
    await router.push('/doc/a?lark=taken&x=1')
    await flushPromises()
    expect(toasts().map((t) => t.text)).toEqual([LARK_MESSAGES.taken])
    expect(router.currentRoute.value.query).toEqual({ x: '1' })
  })
})
