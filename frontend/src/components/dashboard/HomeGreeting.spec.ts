import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Session } from '../../types'
import { useSession } from '../../stores/session'
import HomeGreeting from './HomeGreeting.vue'

function mountWith(user_id: string | null, ageMinutes: number | null) {
  useSession().session = {
    user_id,
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: true,
  } as Session
  return mount(HomeGreeting, { props: { docs: 821, services: 75, ageMinutes } })
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 8, 24, 15, 0))
})
afterEach(() => {
  vi.useRealTimers()
})

describe('首页问候', () => {
  it('按时段问好并带上用户名，下面一句概况', () => {
    const wrapper = mountWith('henry', 19 * 24 * 60)
    expect(wrapper.get('h1').text()).toBe('下午好，henry')
    expect(wrapper.get('.line').text()).toBe('821 篇文档、75 个服务，索引 19 天前更新。')
  })

  it('没有用户名只问好；不知道索引什么时候建的就不提', () => {
    const wrapper = mountWith(null, null)
    expect(wrapper.get('h1').text()).toBe('下午好')
    expect(wrapper.get('.line').text()).toBe('821 篇文档、75 个服务。')
  })
})
