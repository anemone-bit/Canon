import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const session = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, session } }
})

import { ApiError, Unauthorized } from '../api'
import type { Session } from '../types'
import { useSession } from './session'

const ME: Session = {
  user_id: 'lisi',
  roles: ['dev'],
  scopes: [],
  is_admin: false,
  index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
  stale_days: 90,
  llm_ready: false,
}

beforeEach(() => {
  setActivePinia(createPinia())
  session.mockReset()
})

describe('重取会话（角标跟着变）', () => {
  it('拿到新的就换上', async () => {
    const store = useSession()
    store.session = ME
    session.mockResolvedValue({ ...ME, counts: { review: 2, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 } })
    await store.refresh()
    expect(store.session?.counts?.review).toBe(2)
    expect(store.ready).toBe(true)
  })

  it('连不上：留着上一份、不抛——角标晚一点更新，不值得让一次导航失败', async () => {
    const store = useSession()
    store.session = ME
    session.mockRejectedValue(new ApiError(0, '连不上服务器，检查网络后重试。'))
    await expect(store.refresh()).resolves.toBeUndefined()
    expect(store.session).toEqual(ME)
  })

  it('401：会话清掉（api 层已经去跳登录页了）', async () => {
    const store = useSession()
    store.session = ME
    session.mockRejectedValue(new Unauthorized())
    await store.refresh()
    expect(store.session).toBeNull()
  })
})

describe('重取还没回来就换了人', () => {
  it('上一个人的会话晚到：不收，不会把他又摆回来', async () => {
    const store = useSession()
    store.session = ME
    let late!: (value: Session) => void
    session.mockReturnValueOnce(new Promise((resolve) => (late = resolve)))
    const pending = store.refresh()
    store.clear()
    late(ME)
    await pending
    expect(store.session).toBeNull()
  })

  it('旧请求晚到的 401 也不把刚登录的人清掉', async () => {
    const store = useSession()
    store.session = ME
    let fail!: (reason: unknown) => void
    session.mockReturnValueOnce(new Promise((_, reject) => (fail = reject)))
    const pending = store.refresh()
    store.adopt({ ...ME, user_id: 'wangwu' })
    fail(new Unauthorized())
    await pending
    expect(store.session?.user_id).toBe('wangwu')
  })
})

describe('第一次取会话', () => {
  it('连不上：抛出去，不当成「没登录」——下一次还会再取', async () => {
    const store = useSession()
    session.mockRejectedValueOnce(new ApiError(502, 'bad gateway'))
    await expect(store.load()).rejects.toThrow('bad gateway')
    expect(store.ready).toBe(false)
    session.mockResolvedValue(ME)
    expect(await store.load()).toEqual(ME)
  })

  it('401：就是没登录，不再反复取', async () => {
    const store = useSession()
    session.mockRejectedValue(new Unauthorized())
    expect(await store.load()).toBeNull()
    expect(await store.load()).toBeNull()
    expect(session).toHaveBeenCalledTimes(1)
  })
})

describe('一直开着的标签页', () => {
  afterEach(() => vi.useRealTimers())

  it('会话放久了，换页时在后台重取一次；刚取过的不取', async () => {
    vi.useFakeTimers()
    const store = useSession()
    session.mockResolvedValue(ME)
    await store.load()
    store.refreshIfOld()
    expect(session).toHaveBeenCalledTimes(1)

    vi.advanceTimersByTime(61_000)
    store.refreshIfOld()
    store.refreshIfOld()
    expect(session).toHaveBeenCalledTimes(2)
  })

  it('没登录不取', async () => {
    vi.useFakeTimers()
    const store = useSession()
    session.mockRejectedValue(new Unauthorized())
    await store.load()
    vi.advanceTimersByTime(61_000)
    store.refreshIfOld()
    expect(session).toHaveBeenCalledTimes(1)
  })
})
