import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@fontsource-variable/figtree', () => ({}))
vi.mock('@fontsource-variable/noto-sans-sc', () => ({}))
vi.mock('@fontsource/jetbrains-mono/latin-400.css', () => ({}))

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

beforeEach(() => {
  vi.resetModules()
  document.body.innerHTML = '<div id="app"></div>'
  window.scrollTo = (() => {}) as typeof window.scrollTo
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** 等页面画出来：main.ts 牵着整个应用，机器忙的时候第一次导入要好几秒。 */
const shows = (text: string) =>
  vi.waitFor(() => expect(document.querySelector('#app')?.textContent).toContain(text), { timeout: 10_000 })

describe('启动', { timeout: 30_000 }, () => {
  it('第一次取会话就失败（服务在重启、反代 502）：说清楚，给一颗「重试」，不是一张白纸', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.stubGlobal('fetch', async () => json(502, { detail: 'bad gateway' }))
    await import('./main')
    await shows('连不上服务器')
    expect(document.querySelector('#app button')?.textContent?.trim()).toBe('重试')
  })

  it('没登录（401）照常落到登录页', async () => {
    vi.stubGlobal('fetch', async (url: string) =>
      url === '/api/auth/methods'
        ? json(200, { password: true, lark: false, self_provision: false })
        : json(401, { detail: '需要登录' }),
    )
    await import('./main')
    await shows('账号密码登录')
  })

  it('会话换成了另一个人（别的标签页里换了号登录）：上一个人的目录清单当场放下，不等重新登录', async () => {
    // jsdom 不会整页刷新，只往控制台打一行
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const person = (user_id: string) => ({
      user_id, roles: ['dev'], scopes: [], is_admin: false, stale_days: 90, llm_ready: false,
      index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    })
    vi.stubGlobal('fetch', async (url: string) => {
      if (url === '/api/session') return json(200, person('zhangsan'))
      if (url === '/api/nav') return json(200, { docs: [{ basename: '名单', title: '名单', dir: 'secret' }] })
      return json(404, { detail: '不存在' })
    })
    await import('./main')
    const { useNav } = await import('./stores/nav')
    const { useSession } = await import('./stores/session')
    await vi.waitFor(() => expect(useNav().docs).toHaveLength(1), { timeout: 10_000 })
    useSession().session = person('lisi') as never
    expect(useNav().docs).toEqual([])
  })
})
