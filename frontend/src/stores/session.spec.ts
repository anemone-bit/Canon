import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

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
