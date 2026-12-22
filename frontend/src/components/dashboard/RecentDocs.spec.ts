import { mount, RouterLinkStub } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { setLayout } from '../../lib/layout'
import type { DocSummary } from '../../types'
import RecentDocs from './RecentDocs.vue'

function doc(path: string, zone = 'llm', updated: string | null = '2026-08-28'): DocSummary {
  const basename = path.split('/').pop()!.replace(/\.md$/, '')
  return {
    basename,
    title: `${basename} 服务档案（v2）`,
    zone,
    service: null,
    provenance: {
      layer: 'kb',
      verified: false,
      path,
      evidence: null,
      baseline_date: null,
      updated,
      commit_sha: null,
      stale: false,
    },
  }
}

const mountWith = (docs: DocSummary[]) =>
  mount(RecentDocs, { props: { docs }, global: { stubs: { RouterLink: RouterLinkStub } } })

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(2026, 8, 24))
  setLayout({ name: '', sections: [{ path: 'llm', label: '服务档案', kind: 'service', declared: true, protected: false }] })
})
afterEach(() => {
  vi.useRealTimers()
  setLayout(null)
})

describe('首页「最近更新」', () => {
  it('后端给 15 条，这里画 8 条', () => {
    const docs = Array.from({ length: 15 }, (_, i) => doc(`llm/services/s${i}.md`))
    expect(mountWith(docs).findAll('li')).toHaveLength(8)
  })

  it('一行：标题、分区的显示名、短日期；整行链到文档页', () => {
    const wrapper = mountWith([doc('llm/services/account.md')])
    expect(wrapper.get('.title').text()).toBe('account 服务档案（v2）')
    expect(wrapper.get('.zone').text()).toBe('服务档案')
    expect(wrapper.get('.date').text()).toBe('08-28')
    const link = wrapper.getComponent(RouterLinkStub)
    expect(link.props('to')).toBe('/doc/account')
    expect(link.attributes('title')).toBe('account 服务档案（v2）')
  })

  it('有 git 里的改动日期就用它；两个都没有写「缺失」', () => {
    expect(mountWith([{ ...doc('llm/a.md', 'llm', null), changed: '2026-08-01' }]).get('.date').text()).toBe('08-01')
    expect(mountWith([doc('llm/a.md', 'llm', null)]).get('.date').text()).toBe('缺失')
  })

  it('一条可见文档都没有时说一句，不留一块空白', () => {
    expect(mountWith([]).text()).toContain('还没有你可见的文档。')
  })
})
