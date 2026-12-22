import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import BaselineCard from './BaselineCard.vue'
import type { Provenance } from '../types'

const SHA = 'a5e6f9b0c9d8e7f6a5b4c3d2e1f0a9b8c7d6e5f4'

function provenance(over: Partial<Provenance> = {}): Provenance {
  return {
    layer: 'kb',
    verified: false,
    path: 'llm/services/account.md',
    evidence: null,
    baseline_date: null,
    updated: '2026-08-28',
    commit_sha: SHA,
    stale: false,
    ...over,
  }
}

const mountCard = (p: Provenance, frontmatter: Record<string, unknown> = {}) =>
  mount(BaselineCard, { props: { provenance: p, frontmatter, staleDays: 90 } })

const value = (w: ReturnType<typeof mountCard>, key: string) =>
  w.findAll('.prop').find((p) => p.get('dt').text() === key)!.get('dd')
const labels = (w: ReturnType<typeof mountCard>) => w.findAll('dt').map((d) => d.text())

describe('文档信息', () => {
  it('只列写了的字段；键名挂在 title 上', () => {
    const w = mountCard(provenance({ baseline_date: '2026-08-01' }), { repo: 'shop', branch: 'main', version: '1.2' })
    expect(labels(w)).toEqual(['代码仓库', '分支', '版本', '基线日期', '核对日期', '提交'])
    expect(w.findAll('dt').map((d) => d.attributes('title'))).toEqual([
      'repo', 'branch', 'version', 'baseline_date', 'updated', 'commit',
    ])
    expect(labels(mountCard(provenance()))).toEqual(['核对日期', '提交'])
  })

  it('什么都没写的文档整块不出现', () => {
    expect(mountCard(provenance({ updated: null })).find('.baseline').exists()).toBe(false)
  })

  it('规范要求写核对日期却没写：说「缺失」，并标成过时', () => {
    const w = mountCard(provenance({ updated: null, stale: true }))
    expect(value(w, '核对日期').text()).toBe('缺失')
    expect(w.get('.baseline').classes()).toContain('stale')
  })

  it('commit 只显示前 10 位，完整值挂在 title 上', () => {
    const dd = value(mountCard(provenance()), '提交')
    expect(dd.text()).toBe('a5e6f9b0c9')
    expect(dd.attributes('title')).toBe(SHA)
  })

  it('repo 是数组时压成一行', () => {
    expect(value(mountCard(provenance(), { repo: ['account', 'crm'] }), '代码仓库').text()).toBe('account · crm')
  })

  it('过时：「引用前先核实」只说一遍', () => {
    const w = mountCard(provenance({ stale: true }))
    expect(w.get('.baseline').classes()).toContain('stale')
    expect(w.text().split('引用前先核实').length - 1).toBe(1)
  })

  it('写了依据但没核实才给黄色提示', () => {
    expect(mountCard(provenance({ evidence: '机器提取' })).text()).toContain('没有标为已核实')
    expect(mountCard(provenance()).text()).not.toContain('没有标为已核实')
    expect(mountCard(provenance({ verified: true, evidence: '源码核实——看过' })).text()).not.toContain('没有标为已核实')
  })
})
