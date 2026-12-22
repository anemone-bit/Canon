import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const replace = vi.hoisted(() => vi.fn())
// 可变的当前路由：每个用例按需改 query（整页打开 /login?error=… 就是这么来的）。
const route = vi.hoisted(() => ({ query: {} as Record<string, unknown> }))

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRouter: () => ({ replace }),
  useRoute: () => route,
}))

const login = vi.hoisted(() => vi.fn())
const authMethods = vi.hoisted(() => vi.fn())
const larkProvision = vi.hoisted(() => vi.fn())
const dropLarkPending = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, login, authMethods, larkProvision, dropLarkPending } }
})

import { ApiError, NotFound } from '../api'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { AuthMethods } from '../types'
import LoginView from './LoginView.vue'

const PLAIN: AuthMethods = { password: true, lark: false, self_provision: false }
const WITH_LARK: AuthMethods = { password: true, lark: true, self_provision: false }

beforeEach(() => {
  setActivePinia(createPinia())
  route.query = { next: '/doc/account' }
  replace.mockReset()
  replace.mockResolvedValue(undefined)
  login.mockReset()
  authMethods.mockReset()
  authMethods.mockResolvedValue(PLAIN)
  larkProvision.mockReset()
  dropLarkPending.mockReset()
  dropLarkPending.mockResolvedValue(undefined)
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function mounted(methods: AuthMethods = PLAIN) {
  authMethods.mockResolvedValue(methods)
  const w = mount(LoginView)
  await flushPromises()
  return w
}

/** 要看焦点落在哪的用例：挂进 document，afterEach 统一卸掉。 */
let attached: VueWrapper | null = null
async function mountedAttached(methods: AuthMethods) {
  authMethods.mockResolvedValue(methods)
  attached = mount(LoginView, { attachTo: document.body })
  await flushPromises()
  return attached
}

afterEach(() => {
  attached?.unmount()
  attached = null
})

async function fillAndSubmit(w: VueWrapper) {
  // 取登录方式回来之前不画卡片，先等它落地再找输入框
  await flushPromises()
  await w.get('input[autocomplete="username"]').setValue('henry')
  await w.get('input[type="password"]').setValue('pw')
  await w.get('form').trigger('submit')
  await flushPromises()
}

const buttonTexts = (w: VueWrapper) => w.findAll('button').map((b) => b.text())

describe('登录页', () => {
  it('登录成功回到 next 指的那一页', async () => {
    login.mockResolvedValue({ user_id: 'henry' })
    const w = mount(LoginView)
    await fillAndSubmit(w)
    expect(login).toHaveBeenCalledWith('henry', 'pw')
    expect(replace).toHaveBeenCalledWith('/doc/account')
  })

  it('失败只说后端给的那一句（不区分用户名错还是密码错），按钮恢复可点', async () => {
    login.mockRejectedValue(new ApiError(401, '用户名或密码不对'))
    const w = mount(LoginView)
    await fillAndSubmit(w)
    expect(w.get('[role="alert"]').text()).toBe('用户名或密码不对')
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    expect(replace).not.toHaveBeenCalled()
  })

  it('左右分栏：左半品牌名 + 口号，右半留一个只给读屏的页标题「登录」', () => {
    const w = mount(LoginView)
    expect(w.get('.brandside').text()).toContain('Canon 知识库')
    expect(w.get('.slogan').text()).toBe('一份 Markdown，人和 AI 都从这里读。')
    expect(w.get('h1.sr-only').text()).toBe('登录')
  })

  it('methods 回来前不画卡片（免得先闪一张密码卡再换成 Lark 卡），回来后才画', async () => {
    let resolve!: (m: AuthMethods) => void
    authMethods.mockReturnValue(new Promise<AuthMethods>((r) => (resolve = r)))
    const w = mount(LoginView)
    await flushPromises()
    expect(w.find('.logincard').exists()).toBe(false)
    expect(w.get('h1.sr-only').text()).toBe('登录')
    resolve(WITH_LARK)
    await flushPromises()
    expect(w.findAll('.logincard')).toHaveLength(2)
    expect(w.get('.logincard.lark').classes()).toContain('front')
  })

  it('登录前一个字的数据都不露：进页面只发一个取登录方式的请求（Lark 登录），左半只有 logo 和固定的口号', async () => {
    const actual = await vi.importActual<typeof import('../api')>('../api')
    authMethods.mockImplementation(actual.api.authMethods)
    const fetchSpy = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(PLAIN), { status: 200, headers: { 'content-type': 'application/json' } }),
    )
    vi.stubGlobal('fetch', fetchSpy)
    const w = mount(LoginView)
    await flushPromises()
    expect(fetchSpy).toHaveBeenCalledOnce()
    expect(fetchSpy.mock.calls[0][0]).toBe('/api/auth/methods')
    expect(w.get('.brandside').text().replace(/\s+/g, '')).toBe('Canon知识库一份Markdown，人和AI都从这里读。')
  })
})

describe('用 Lark 登录', () => {
  it('Lark 没开：只有密码卡（标题、说明句、主按钮「登录」），没有露边与切换，光标在用户名框', async () => {
    const w = await mountedAttached(PLAIN)
    expect(w.findAll('.logincard')).toHaveLength(1)
    const card = w.get('.logincard.password')
    expect(card.classes()).toContain('front')
    expect(card.get('h2').text()).toBe('账号密码登录')
    expect(card.text()).toContain('账号由管理员开设，忘了密码请找管理员重置。')
    expect(w.find('a[href^="/api/auth/lark/start"]').exists()).toBe(false)
    expect(w.find('.peek').exists()).toBe(false)
    expect(buttonTexts(w)).not.toContain('← 用 Lark 登录')
    expect(w.get('button[type="submit"]').classes()).toContain('primary')
    expect(document.activeElement).toBe(w.get('input[autocomplete="username"]').element)
  })

  it('取登录方式失败：当成只有密码登录，页面照常能登', async () => {
    authMethods.mockRejectedValue(new ApiError(0, '连不上服务器，检查网络后重试。'))
    login.mockResolvedValue({ user_id: 'henry' })
    const w = mount(LoginView)
    await flushPromises()
    expect(w.find('a[href^="/api/auth/lark/start"]').exists()).toBe(false)
    expect(w.find('[role="alert"]').exists()).toBe(false)
    await fillAndSubmit(w)
    expect(replace).toHaveBeenCalledWith('/doc/account')
  })

  it('Lark 生效：Lark 卡在前，带 next 的「用 Lark 登录」链接，后面是密码卡', async () => {
    const w = await mounted(WITH_LARK)
    const lark = w.get('.logincard.lark.front')
    const link = lark.get('a[href="/api/auth/lark/start?next=%2Fdoc%2Faccount"]')
    expect(link.text()).toBe('用 Lark 登录')
    expect(link.classes()).toContain('primary')
    expect(lark.get('h2').text()).toBe('用 Lark 登录')
    expect(lark.text()).toContain('用 Lark 账号一键进入，不用记密码。')
    expect(w.get('.logincard.password').attributes('inert')).toBeDefined()
    expect(w.get('.peek').text()).toBe('↑ 账号密码登录')
    expect(w.find('.divider').exists()).toBe(false)
    const submit = w.get('button[type="submit"]')
    expect(submit.text()).toBe('登录')
    expect(submit.classes()).toContain('primary')
  })

  it('Lark 生效：不抢焦点（光标不落进藏在后面的密码卡）', async () => {
    await mountedAttached(WITH_LARK)
    expect(document.activeElement).toBe(document.body)
  })

  it('点「用账号密码登录 →」换到密码卡；再点「← 用 Lark 登录」换回', async () => {
    const w = await mounted(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '用账号密码登录 →')!.trigger('click')
    expect(w.get('.logincard.password').classes()).toContain('front')
    expect(w.get('.logincard.password').attributes('inert')).toBeUndefined()
    expect(w.get('.logincard.lark').attributes('inert')).toBeDefined()
    expect(w.get('.peek').text()).toBe('↑ 用 Lark 登录')
    await w.findAll('button').find((b) => b.text() === '← 用 Lark 登录')!.trigger('click')
    expect(w.get('.logincard.lark').classes()).toContain('front')
    expect(w.get('.logincard.password').attributes('inert')).toBeDefined()
  })

  it('密码登录失败：错误句留在密码卡上，卡还在前面', async () => {
    login.mockRejectedValue(new ApiError(401, '用户名或密码不正确'))
    const w = await mounted(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '用账号密码登录 →')!.trigger('click')
    await fillAndSubmit(w)
    const card = w.get('.logincard.password')
    expect(card.get('[role="alert"]').text()).toBe('用户名或密码不正确')
    expect(card.classes()).toContain('front')
    expect(w.get('.logincard.lark').find('[role="alert"]').exists()).toBe(false)
  })

  it('没有 next：回首页；next 不是站内路径：也当首页', async () => {
    route.query = {}
    let w = await mounted(WITH_LARK)
    expect(w.get('a.primary').attributes('href')).toBe('/api/auth/lark/start?next=%2F')

    route.query = { next: '//evil.example/x' }
    w = await mounted(WITH_LARK)
    expect(w.get('a.primary').attributes('href')).toBe('/api/auth/lark/start?next=%2F')
  })

  it('自助开通开着：Lark 卡小字「第一次登录会自动为你开通账号」', async () => {
    const w = await mounted({ ...WITH_LARK, self_provision: true })
    expect(w.get('.logincard.lark .note').text()).toBe('第一次登录会自动为你开通账号')
  })

  it('没开自助开通：Lark 卡小字「还没有知识库账号的，请先找管理员开通」', async () => {
    const w = await mounted(WITH_LARK)
    expect(w.get('.logincard.lark .note').text()).toBe('还没有知识库账号的，请先找管理员开通')
  })
})

describe('Lark 回跳带来的失败提示（?error=）', () => {
  it('?error=no_access：显示固定文案，并把 error 从地址栏去掉、只留 next', async () => {
    route.query = { error: 'no_access', next: '/doc/account' }
    const w = await mounted(WITH_LARK)
    expect(w.get('[role="alert"]').text()).toBe('这个 Lark 账号不能登录知识库，请联系管理员')
    expect(replace).toHaveBeenCalledWith({ query: { next: '/doc/account' } })
  })

  it('?error= 显示在 Lark 卡上（前卡）；密码卡上没有', async () => {
    route.query = { error: 'no_access', next: '/doc/account' }
    const w = await mounted(WITH_LARK)
    const lark = w.get('.logincard.lark')
    expect(lark.classes()).toContain('front')
    expect(lark.get('[role="alert"]').text()).toBe('这个 Lark 账号不能登录知识库，请联系管理员')
    expect(w.get('.logincard.password').find('[role="alert"]').exists()).toBe(false)
  })

  it('Lark 没开（只有密码卡）时 ?error= 也显示在密码卡上', async () => {
    route.query = { error: 'state' }
    const w = await mounted(PLAIN)
    expect(w.get('.logincard.password [role="alert"]').text()).toBe('登录超时了，请再点一次')
  })

  it('没有 next 时去掉 error 后查询串是空的', async () => {
    route.query = { error: 'state' }
    const w = await mounted(WITH_LARK)
    expect(w.get('[role="alert"]').text()).toBe('登录超时了，请再点一次')
    expect(replace).toHaveBeenCalledWith({ query: {} })
  })

  it('不认识的代码不显示（也不会拿到对象原型上的东西）', async () => {
    for (const code of ['xyz', 'constructor', '__proto__', 'toString']) {
      route.query = { error: code, next: '/doc/account' }
      const w = await mounted(WITH_LARK)
      expect(w.find('[role="alert"]').exists()).toBe(false)
    }
  })

  it('error 不是单个字符串（重复参数）：不显示', async () => {
    route.query = { error: ['state', 'lark'] }
    const w = await mounted(WITH_LARK)
    expect(w.find('[role="alert"]').exists()).toBe(false)
  })

  it('再提交一次，旧的提示让位给这次的结果', async () => {
    route.query = { error: 'denied' }
    login.mockRejectedValue(new ApiError(401, '用户名或密码不对'))
    const w = await mounted(WITH_LARK)
    expect(w.get('[role="alert"]').text()).toBe('你取消了 Lark 授权')
    await fillAndSubmit(w)
    expect(w.findAll('[role="alert"]')).toHaveLength(1)
    expect(w.get('[role="alert"]').text()).toBe('用户名或密码不对')
  })
})

describe('待绑定（Lark 认得是谁，知识库还没有对应的账号）', () => {
  it('撞名：问「是你的吗」，用户名框预填撞上的那个，按钮是「登录并绑定」，可以用别的用户名开通', async () => {
    const w = await mounted({
      ...WITH_LARK,
      self_provision: true,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    const box = w.get('.pending')
    expect(box.text()).toContain('用户名「henry」已经有人用了，是你的吗？')
    expect(box.text()).toContain('是：输入它的密码，Lark 账号「张三」就绑到它上面。')
    expect((w.get('input[autocomplete="username"]').element as HTMLInputElement).value).toBe('henry')
    expect(w.get('button[type="submit"]').text()).toBe('登录并绑定')
    expect(buttonTexts(w)).toContain('用别的用户名开通')
    expect(buttonTexts(w)).not.toContain('不绑了')
    // 已经在待绑定里，不再摆「用 Lark 登录」
    expect(w.find('a[href^="/api/auth/lark/start"]').exists()).toBe(false)
  })

  it('待绑定时只有密码卡：没有 Lark 卡、没有露边、没有切换', async () => {
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    expect(w.findAll('.logincard')).toHaveLength(1)
    const card = w.get('.logincard.password')
    expect(card.classes()).toContain('front')
    expect(card.text()).toContain('是你的吗')
    expect(card.text()).toContain('登录并绑定')
    expect(w.find('.peek').exists()).toBe(false)
    expect(buttonTexts(w)).not.toContain('← 用 Lark 登录')
    // 待绑定时说明句让位给待绑定提示块
    expect(card.text()).not.toContain('账号由管理员开设')
    expect(card.get('button[type="submit"]').classes()).toContain('primary')
  })

  it('撞名预填后光标在密码框（不在用户名框）', async () => {
    const w = await mountedAttached({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    expect(document.activeElement).toBe(w.get('input[type="password"]').element)
  })

  it('撞上的用户名带大写：原样预填，不转小写', async () => {
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'Henry.Ford', can_provision: true },
    })
    expect((w.get('input[autocomplete="username"]').element as HTMLInputElement).value).toBe('Henry.Ford')
    expect(w.get('.pending').text()).toContain('用户名「Henry.Ford」已经有人用了')
  })

  it('撞名后点「用别的用户名开通」：调 larkProvision、会话换成新号、带着 lark=welcome 回到 next', async () => {
    larkProvision.mockResolvedValue({ user_id: 'henry-2', roles: ['dev'] })
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    const btn = w.findAll('button').find((b) => b.text() === '用别的用户名开通')!
    await btn.trigger('click')
    await flushPromises()
    expect(larkProvision).toHaveBeenCalledOnce()
    const store = useSession()
    expect(store.session?.user_id).toBe('henry-2')
    expect(store.ready).toBe(true)
    expect(replace).toHaveBeenCalledWith('/doc/account?lark=welcome')
    // 点它不是密码登录
    expect(login).not.toHaveBeenCalled()
  })

  it('next 本来就带查询串：lark=welcome 拼在后面', async () => {
    route.query = { next: '/search?q=a#top' }
    larkProvision.mockResolvedValue({ user_id: 'henry-2' })
    const w = await mounted({ ...WITH_LARK, pending: { name: '张三', clash: 'henry', can_provision: true } })
    await w.findAll('button').find((b) => b.text() === '用别的用户名开通')!.trigger('click')
    await flushPromises()
    expect(replace).toHaveBeenCalledWith('/search?q=a&lark=welcome#top')
  })

  it('开通失败：说后端那一句，页面不动；409 之后重取登录方式（待绑定口令已被服务端清掉）', async () => {
    larkProvision.mockRejectedValue(new ApiError(409, '开通不了，请联系管理员'))
    const w = await mountedAttached({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    authMethods.mockResolvedValue(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '用别的用户名开通')!.trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toBe('开通不了，请联系管理员')
    expect(replace).not.toHaveBeenCalled()
    expect(authMethods).toHaveBeenCalledTimes(2)
    expect(w.find('.pending').exists()).toBe(false)
    // 回到叠放后密码卡成了后面那张（看不见、读屏也读不到）：提示得在前面的 Lark 卡上，焦点接到「用 Lark 登录」
    expect(w.get('.logincard.lark.front [role="alert"]').text()).toBe('开通不了，请联系管理员')
    expect(w.get('.logincard.password').find('[role="alert"]').exists()).toBe(false)
    expect(document.activeElement).toBe(w.get('.logincard.lark a[href^="/api/auth/lark/start"]').element)
  })

  it('开通失败后重取回来仍是待绑定：只有密码卡，提示留在密码卡上', async () => {
    larkProvision.mockRejectedValue(new ApiError(409, '开通不了，请联系管理员'))
    const pending = { name: '张三', clash: 'henry', can_provision: true }
    const w = await mounted({ ...WITH_LARK, pending })
    // 重取回来待绑定还在（比如只是名字被占了）
    authMethods.mockResolvedValue({ ...WITH_LARK, pending })
    await w.findAll('button').find((b) => b.text() === '用别的用户名开通')!.trigger('click')
    await flushPromises()
    expect(authMethods).toHaveBeenCalledTimes(2)
    expect(w.findAll('.logincard')).toHaveLength(1)
    expect(w.get('.logincard.password [role="alert"]').text()).toBe('开通不了，请联系管理员')
    expect(w.find('.pending').exists()).toBe(true)
  })

  it('开通时待绑定已过期（404）：提示后重取登录方式，待绑定那块消失', async () => {
    // 真接口的 404 是 NotFound（message 固定「不存在」）；页面不靠它的 message，用固定的过期提示
    larkProvision.mockRejectedValue(new NotFound('绑定已过期，请重新用 Lark 登录'))
    const w = await mountedAttached({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    authMethods.mockResolvedValue(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '用别的用户名开通')!.trigger('click')
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toBe('绑定已过期，请重新用 Lark 登录')
    expect(w.find('.pending').exists()).toBe(false)
    expect(w.find('a[href^="/api/auth/lark/start"]').exists()).toBe(true)
    // 提示在前面的 Lark 卡上（不在退到后面的密码卡里），焦点在「用 Lark 登录」链接上
    expect(w.get('.logincard.lark.front [role="alert"]').text()).toBe('绑定已过期，请重新用 Lark 登录')
    expect(w.get('.logincard.password').find('[role="alert"]').exists()).toBe(false)
    expect(document.activeElement).toBe(w.get('.logincard.lark a[href^="/api/auth/lark/start"]').element)
  })

  it('没撞名且开通不了：说「没有账号请联系管理员开通」，用户名框空着，没有「用别的用户名开通」，换成「不绑了」', async () => {
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: null, can_provision: false },
    })
    expect(w.get('.pending').text()).toContain(
      'Lark 账号「张三」还没有对应的知识库账号。已经有账号：用用户名密码登录一次就绑好了；没有账号请联系管理员开通。',
    )
    expect((w.get('input[autocomplete="username"]').element as HTMLInputElement).value).toBe('')
    expect(w.get('button[type="submit"]').text()).toBe('登录并绑定')
    expect(buttonTexts(w)).toContain('不绑了')
    expect(buttonTexts(w)).not.toContain('用别的用户名开通')
  })

  it('撞名但开通已经不可用（管理员中途关了自助开通）：还是问「是你的吗」，给「不绑了」', async () => {
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: false },
    })
    expect(w.get('.pending').text()).toContain('用户名「henry」已经有人用了，是你的吗？')
    expect(buttonTexts(w)).toContain('不绑了')
    expect(buttonTexts(w)).not.toContain('用别的用户名开通')
  })

  it('点「不绑了」：调 dropLarkPending，重取登录方式，待绑定那块收起来、「用 Lark 登录」回来', async () => {
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: null, can_provision: false },
    })
    authMethods.mockResolvedValue(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '不绑了')!.trigger('click')
    await flushPromises()
    expect(dropLarkPending).toHaveBeenCalledOnce()
    expect(authMethods).toHaveBeenCalledTimes(2)
    expect(w.find('.pending').exists()).toBe(false)
    expect(w.find('a[href^="/api/auth/lark/start"]').exists()).toBe(true)
  })

  it('不绑了以后回到叠放：Lark 卡在前，密码卡退到后面', async () => {
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: null, can_provision: false },
    })
    authMethods.mockResolvedValue(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '不绑了')!.trigger('click')
    await flushPromises()
    expect(w.findAll('.logincard')).toHaveLength(2)
    expect(w.get('.logincard.lark').classes()).toContain('front')
    expect(w.get('.logincard.password').attributes('inert')).toBeDefined()
    expect(w.find('.peek').exists()).toBe(true)
  })

  it('不绑了以后焦点落到「用 Lark 登录」链接（密码卡退到后面成了 inert，不能让焦点掉回页面顶）', async () => {
    const w = await mountedAttached({
      ...WITH_LARK,
      pending: { name: '张三', clash: null, can_provision: false },
    })
    authMethods.mockResolvedValue(WITH_LARK)
    await w.findAll('button').find((b) => b.text() === '不绑了')!.trigger('click')
    await flushPromises()
    expect(document.activeElement).toBe(w.get('.logincard.lark a[href^="/api/auth/lark/start"]').element)
  })

  it('待绑定里输密码登录：照常调 login，成功后回 next', async () => {
    login.mockResolvedValue({ user_id: 'henry', lark_bind: 'bound' })
    const w = await mounted({
      ...WITH_LARK,
      pending: { name: '张三', clash: 'henry', can_provision: true },
    })
    await w.get('input[type="password"]').setValue('pw')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(login).toHaveBeenCalledWith('henry', 'pw')
    expect(replace).toHaveBeenCalledWith('/doc/account')
  })
})

describe('登录时顺手绑定的结果（lark_bind）', () => {
  const toasts = () => useToast().items.map((t) => [t.text, t.tone])

  it('bound：提示「已绑定 Lark 登录」', async () => {
    login.mockResolvedValue({ user_id: 'henry', lark_bind: 'bound' })
    const w = await mounted(WITH_LARK)
    await fillAndSubmit(w)
    expect(toasts()).toEqual([['已绑定 Lark 登录', 'ok']])
    expect(replace).toHaveBeenCalledWith('/doc/account')
  })

  it('conflict：提示「要换绑请找管理员解绑」那句，用 bad 档；仍然登录成功回 next', async () => {
    login.mockResolvedValue({ user_id: 'henry', lark_bind: 'conflict' })
    const w = await mounted(WITH_LARK)
    await fillAndSubmit(w)
    expect(toasts()).toEqual([['这个账号已经绑定了另一个 Lark 账号；要换绑请找管理员解绑', 'bad']])
    expect(replace).toHaveBeenCalledWith('/doc/account')
  })

  it('响应里没有 lark_bind（平常的密码登录）：不弹任何提示', async () => {
    login.mockResolvedValue({ user_id: 'henry' })
    const w = await mounted(PLAIN)
    await fillAndSubmit(w)
    expect(toasts()).toEqual([])
  })
})
