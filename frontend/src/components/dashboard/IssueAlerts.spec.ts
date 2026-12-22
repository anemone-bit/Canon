import { mount, RouterLinkStub } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import IssueAlerts from './IssueAlerts.vue'

type Counts = { broken?: number; orphan?: number; frontmatter?: number; stale?: number }

const mountWith = (n: Counts = {}) =>
  mount(IssueAlerts, {
    props: { broken: 0, orphan: 0, frontmatter: 0, stale: 0, staleDays: 90, ...n },
    global: { stubs: { RouterLink: RouterLinkStub } },
  })

describe('首页「需要处理」', () => {
  it('四项各链到库健康页对应的锚点', () => {
    const tos = mountWith().findAllComponents(RouterLinkStub).map((l) => l.props('to'))
    expect(tos).toEqual(['/health#broken', '/health#orphan', '/health#frontmatter', '/health#stale'])
  })

  it('不是 0 的排前面；是 0 的标成 quiet', () => {
    const rows = mountWith({ orphan: 9, stale: 2 }).findAll('.alert')
    expect(rows.map((r) => r.text())).toEqual(['孤立页面9', '可能过时2', '断链0', 'frontmatter 问题0'])
    expect(rows.map((r) => r.classes().includes('quiet'))).toEqual([false, false, true, true])
  })

  it('每项什么意思写在 title 里，陈旧天数跟着后端走', () => {
    const titles = mountWith().findAll('.alert').map((r) => r.attributes('title'))
    expect(titles[0]).toBe('指向不存在的文档')
    expect(titles[3]).toBe('超过 90 天没有核对')
  })
})
