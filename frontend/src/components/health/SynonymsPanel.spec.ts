import { RouterLinkStub, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { SynonymOverview } from '../../types'
import SynonymsPanel from './SynonymsPanel.vue'

function overview(over: Partial<SynonymOverview> = {}): SynonymOverview {
  return {
    path: '00-检索同义词表.md',
    basename: '00-检索同义词表',
    exists: true,
    groups: 3,
    terms: 9,
    issues: [],
    ...over,
  }
}

const mountPanel = (o: SynonymOverview) =>
  mount(SynonymsPanel, {
    props: { overview: o, empty: '词表没有问题' },
    global: { stubs: { RouterLink: RouterLinkStub } },
  })

describe('库健康的「同义词表」一栏', () => {
  it('有词表：一句概况与词表文档的链接；没有问题时不出清单', () => {
    const w = mountPanel(overview())
    expect(w.text()).toContain('共 3 组、9 个词')
    expect(w.findAllComponents(RouterLinkStub).map((l) => l.props('to'))).toContain('/doc/00-检索同义词表')
    expect(w.find('table').exists()).toBe(false)
    expect(w.text()).toContain('词表没有问题')
  })

  it('有问题：清单里一行一条——第几张表第几行、哪个词、什么问题', () => {
    const problem = '已在第 1 张表第 1 行的等价词里，这里忽略（一个词只能属于一组；要合并就把两行并成一行）'
    const w = mountPanel(
      overview({
        issues: [
          { table: 1, row: 2, term: '提现', problem },
          { table: 2, row: 5, term: '', problem: '这一行没有可用的等价词，整行忽略' },
        ],
      }),
    )
    const rows = w.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('第 1 张表第 2 行')
    expect(rows[0].text()).toContain('提现')
    expect(rows[0].text()).toContain(problem)
    expect(rows[1].text()).toContain('第 2 张表第 5 行')
    expect(w.text()).not.toContain('词表没有问题')
  })

  it('整篇解析失败那条（表、行都是 0，词是空串）显示成「整篇」，不印「第 0 张表第 0 行」', () => {
    const w = mountPanel(
      overview({
        groups: 0,
        terms: 0,
        issues: [{ table: 0, row: 0, term: '', problem: '整篇解析失败（ValueError），这一版按没有词表处理；检查表格的写法' }],
      }),
    )
    const row = w.get('tbody tr')
    expect(row.text()).toContain('整篇')
    expect(row.text()).toContain('整篇解析失败')
    expect(w.text()).not.toContain('第 0 张表')
  })

  it('还没有词表：说清楚，并写出它该放的位置', () => {
    const w = mountPanel(overview({ exists: false, groups: 0, terms: 0 }))
    expect(w.text()).toContain('还没有同义词表')
    expect(w.text()).toContain('00-检索同义词表.md')
    expect(w.text()).not.toContain('共 0 组')
    expect(w.findAllComponents(RouterLinkStub)).toHaveLength(0)
  })
})
