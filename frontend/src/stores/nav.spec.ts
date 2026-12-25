import { flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const nav = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, nav } }
})

import { ApiError } from '../api'
import type { Session } from '../types'
import { useNav } from './nav'
import { useSession } from './session'

const list = (...names: string[]) => ({ docs: names.map((n) => ({ basename: n, title: n, dir: 'guides' })) })
const names = () => useNav().docs.map((d) => d.basename)

/** 索引换一版，建立时间一定变；库是 git 仓库时 commit 也变，不是时一直是空的。 */
const at = (indexed_at: string, commit_sha: string | null = indexed_at): Session => ({
  user_id: 'lisi',
  roles: ['dev'],
  scopes: [],
  is_admin: false,
  index: { commit_sha, indexed_at, age_minutes: null, behind: false },
  stale_days: 90,
  llm_ready: false,
})

beforeEach(() => {
  setActivePinia(createPinia())
  nav.mockReset()
})

describe('侧栏清单的后台重取', () => {
  it('取到了才换：等的时候旧清单还在，不闪骨架', async () => {
    const store = useNav()
    nav.mockResolvedValueOnce(list('甲', '乙'))
    await store.load()

    let give!: (value: unknown) => void
    nav.mockReturnValueOnce(new Promise((resolve) => (give = resolve)))
    const done = store.refresh()
    expect(names()).toEqual(['甲', '乙'])
    expect(store.loading).toBe(false)
    give(list('甲'))
    await done
    expect(names()).toEqual(['甲'])
  })

  it('没取到：留着旧清单，不抛', async () => {
    const store = useNav()
    nav.mockResolvedValueOnce(list('甲'))
    await store.load()
    nav.mockRejectedValueOnce(new ApiError(502, 'bad gateway'))
    await expect(store.refresh()).resolves.toBeUndefined()
    expect(names()).toEqual(['甲'])
  })

  it('先发的后到：不盖掉新的那份', async () => {
    const store = useNav()
    let slow!: (value: unknown) => void
    nav.mockReturnValueOnce(new Promise((resolve) => (slow = resolve)))
    const first = store.refresh()
    nav.mockResolvedValueOnce(list('新'))
    await store.refresh()
    slow(list('旧'))
    await first
    expect(names()).toEqual(['新'])
  })

  it('会话里的索引版本变了（自己或别人刚改过库）：自动重取一次', async () => {
    const session = useSession()
    session.session = at('aaa')
    const store = useNav()
    nav.mockResolvedValue(list('甲'))
    await store.load()
    expect(nav).toHaveBeenCalledTimes(1)

    session.session = at('aaa')
    await flushPromises()
    expect(nav).toHaveBeenCalledTimes(1)

    nav.mockResolvedValue(list('甲', '别人刚写的'))
    session.session = at('bbb')
    await flushPromises()
    expect(names()).toEqual(['甲', '别人刚写的'])
  })

  it('库不是 git 仓库、没有 commit 的，也一样会重取', async () => {
    const session = useSession()
    session.session = at('2026-12-01T10:00:00', null)
    const store = useNav()
    nav.mockResolvedValue(list('甲', '乙'))
    await store.load()
    nav.mockResolvedValue(list('甲'))
    session.session = at('2026-12-01T10:05:00', null)
    await flushPromises()
    expect(names()).toEqual(['甲'])
  })

  it('刚登录、会话没了都不算版本变化：清单由 load() 取', async () => {
    const session = useSession()
    useNav()
    session.session = at('aaa')
    await flushPromises()
    session.session = null
    await flushPromises()
    expect(nav).not.toHaveBeenCalled()
  })
})
