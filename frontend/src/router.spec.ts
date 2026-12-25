import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const sessionApi = vi.hoisted(() => vi.fn())

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return { ...actual, api: { ...actual.api, session: sessionApi } }
})

import { router } from './router'
import { useSession } from './stores/session'
import type { Session } from './types'

const ON = { enabled: true, ready: true, reason: null }

// 下面几组是真的导航：会走 router.ts 的 scrollBehavior → window.scrollTo，jsdom 没实现它，每次导航都打一行
// 「Not implemented: window.scrollTo」（不算失败，只是噪音）。这份 spec 自己的 jsdom，换成空函数即可。
window.scrollTo = (() => {}) as typeof window.scrollTo

/** 路由守卫读的是 store 里已经拿到的会话：直接放一份进去，标成 ready，不走网络。 */
function signIn(over: Partial<Session> = {}): Session {
  setActivePinia(createPinia())
  const s: Session = {
    user_id: 'lisi',
    roles: ['dev'],
    scopes: [],
    is_admin: false,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
    writeback: ON,
    can_write_any: false,
    counts: { review: 0, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 },
    ...over,
  }
  const store = useSession()
  store.session = s
  store.ready = true
  sessionApi.mockReset().mockResolvedValue(s)
  return s
}

describe('路由表：私有区已移除', () => {
  it('老书签 /private 落到「不存在」，路由表里也不再有 private 这个名字', () => {
    expect(router.resolve('/private').name).toBe('notfound')
    expect(router.hasRoute('private')).toBe(false)
  })
})

describe('路由表：侧栏只听使用者自己的偏好', () => {
  it('关系图页不再自动把侧栏收成图标轨', () => {
    // 路由上不再带 canvas 标记；侧栏在每个页面都只跟 ui.sidebarOpen 走。
    expect(router.resolve('/graph').meta.canvas).toBeUndefined()
  })
})

describe('路由表：铺满页', () => {
  it('/ask 带 meta.bleed——桌面上 AppShell 据此清掉内容区内边距；首页不带', () => {
    expect(router.resolve('/ask').meta.bleed).toBe(true)
    expect(router.resolve('/').meta.bleed).toBeUndefined()
  })
})

describe('路由表：关系图整页画布', () => {
  it('/graph 带 meta.bleed——和 /ask 同一个铺满机制，桌面上 AppShell 清掉内容区内边距', () => {
    expect(router.resolve('/graph').meta.bleed).toBe(true)
  })
})

describe('路由表：修改历史', () => {
  it('/history/<basename> 是独立的一页，不受写回开关影响；basename 里的斜杠整段保留', () => {
    expect(router.resolve('/history/crm-Foo').name).toBe('history')
    expect(router.resolve('/history/crm-Foo').meta.writeback).toBeUndefined()
    expect(router.resolve('/history/program/apis/crm-Foo').params.basename).toBe('program/apis/crm-Foo')
  })
})

describe('路由表与守卫：使用与审计', () => {
  it('/admin/activity 是 activity，带 meta.admin；页签与筛选都是查询串，不另起路由', () => {
    const r = router.resolve('/admin/activity?tab=audit&actor=zhangsan')
    expect(r.name).toBe('activity')
    expect(r.meta.admin).toBe(true)
    expect(r.query).toEqual({ tab: 'audit', actor: 'zhangsan' })
  })

  it('admin 进得去；非 admin 是「不存在」（与后端 404 同一口径），写回开不开都一样', async () => {
    signIn({ is_admin: true, writeback: { ...ON, enabled: false } })
    await router.push('/search')
    await router.push('/admin/activity')
    expect(router.currentRoute.value.name).toBe('activity')
    signIn({ is_admin: false })
    await router.push('/search')
    await router.push('/admin/activity?tab=audit')
    expect(router.currentRoute.value.name).toBe('notfound')
  })
})

describe('路由表与守卫：系统设置', () => {
  it('/admin/settings 是 settings，带 meta.admin', () => {
    const r = router.resolve('/admin/settings')
    expect(r.name).toBe('settings')
    expect(r.meta.admin).toBe(true)
  })

  it('admin 进得去（不看写回开关）；非 admin 是「不存在」', async () => {
    signIn({ is_admin: true, writeback: { ...ON, enabled: false } })
    await router.push('/search')
    await router.push('/admin/settings')
    expect(router.currentRoute.value.name).toBe('settings')
    signIn({ is_admin: false })
    await router.push('/search')
    await router.push('/admin/settings')
    expect(router.currentRoute.value.name).toBe('notfound')
  })
})

describe('路由表与守卫：技能区', () => {
  const SKILLS_ON = { enabled: true, updates: 0, pending_review: 0 }

  it('五个路由名都在，都带 meta.skills；/skills/upload 匹配 skill-upload 而不是 skill', () => {
    const names = ['skills', 'skill-upload', 'skill', 'skill-new-version', 'skill-review']
    for (const name of names) {
      expect(router.hasRoute(name), name).toBe(true)
    }
    expect(router.resolve('/skills').name).toBe('skills')
    expect(router.resolve('/skills/upload').name).toBe('skill-upload')
    expect(router.resolve('/skills/my-kb').name).toBe('skill')
    expect(router.resolve('/skills/my-kb').params.name).toBe('my-kb')
    expect(router.resolve('/skills/my-kb/upload').name).toBe('skill-new-version')
    const review = router.resolve('/skills/my-kb/review/1.2.0')
    expect(review.name).toBe('skill-review')
    expect(review.params).toMatchObject({ name: 'my-kb', version: '1.2.0' })
    expect(review.meta.admin).toBe(true)
    for (const path of ['/skills', '/skills/upload', '/skills/x', '/skills/x/upload', '/skills/x/review/1.0.0']) {
      expect(router.resolve(path).meta.skills, path).toBe(true)
    }
    expect(router.resolve('/skills').meta.counts).toBe(true)
  })

  it('技能区开着：列表与上传页照常进', async () => {
    signIn({ skills: SKILLS_ON })
    await router.push('/search')
    await router.push('/skills')
    expect(router.currentRoute.value.name).toBe('skills')
    await router.push('/skills/upload')
    expect(router.currentRoute.value.name).toBe('skill-upload')
  })

  it('技能区关着、或会话里没有技能字段：五页一律是「不存在」', async () => {
    for (const over of [{ skills: { ...SKILLS_ON, enabled: false } }, {}]) {
      signIn({ is_admin: true, ...over })
      await router.push('/search')
      for (const path of ['/skills', '/skills/upload', '/skills/x', '/skills/x/upload', '/skills/x/review/1.0.0']) {
        await router.push(path)
        expect(router.currentRoute.value.name, path).toBe('notfound')
        await router.push('/search')
      }
    }
  })

  it('审核页只给 admin：非 admin 是「不存在」', async () => {
    signIn({ skills: SKILLS_ON })
    await router.push('/search')
    await router.push('/skills/x/review/1.0.0')
    expect(router.currentRoute.value.name).toBe('notfound')
  })

  it('从别处进技能列表：先重取一次会话（角标与页签数是新的）', async () => {
    signIn({ skills: SKILLS_ON })
    await router.push('/search')
    sessionApi.mockClear()
    await router.push('/skills')
    expect(sessionApi).toHaveBeenCalledTimes(1)
  })
})

describe('路由守卫：写回开关', () => {
  beforeEach(async () => {
    signIn()
    await router.push('/search')
  })

  it('写回开着：/contributions 与它的子页面照常进', async () => {
    await router.push('/contributions')
    expect(router.currentRoute.value.name).toBe('contributions')
    await router.push('/contributions/57')
    expect(router.currentRoute.value.name).toBe('contribution')
    expect(router.currentRoute.value.params.id).toBe('57')
  })

  it('写回关着：/contributions 是「不存在」——与后端整组 404 同一口径（Review Focus）', async () => {
    signIn({ writeback: { ...ON, enabled: false } })
    await router.push('/contributions')
    expect(router.currentRoute.value.name).toBe('notfound')
  })

  it('旧地址 /proposals（我的提案）落到我的贡献', async () => {
    await router.push('/proposals')
    expect(router.currentRoute.value.path).toBe('/contributions')
  })
})

describe('路由守卫：登录页', () => {
  it('登录着的人进不去，送回首页；正在登出的放行（会话随后才断）', async () => {
    signIn()
    await router.push('/search')
    await router.push('/login')
    expect(router.currentRoute.value.name).toBe('home')
    useSession().leaving = true
    await router.push('/login')
    expect(router.currentRoute.value.name).toBe('login')
  })
})

describe('路由守卫：角标重取与提案表单', () => {
  beforeEach(async () => {
    signIn({ can_write_any: true })
    await router.push('/search')
    sessionApi.mockClear()
  })

  it('从别处进审核台：先重取一次会话（页签与侧栏角标是新的）；在审核台里换条目不再取', async () => {
    await router.push('/review')
    expect(sessionApi).toHaveBeenCalledTimes(1)
    await router.push('/review/c/57')
    expect(sessionApi).toHaveBeenCalledTimes(1)
  })

  it('/propose：有写权限才进得去；没有写权限、或写回关着，都是「不存在」', async () => {
    await router.push('/propose?basename=crm-Foo&kind=delete')
    expect(router.currentRoute.value.name).toBe('propose')
    signIn()
    await router.push('/propose?basename=crm-Foo&kind=move')
    expect(router.currentRoute.value.name).toBe('notfound')
    signIn({ is_admin: true, writeback: { ...ON, enabled: false } })
    await router.push('/propose?kind=edit')
    expect(router.currentRoute.value.name).toBe('notfound')
  })
})
