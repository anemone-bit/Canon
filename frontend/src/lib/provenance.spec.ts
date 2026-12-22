import { describe, expect, it } from 'vitest'

import { badgeFor, evidenceCategory, staleNote } from './provenance'
import type { Provenance } from '../types'

function provenance(over: Partial<Provenance> = {}): Provenance {
  return {
    layer: 'kb',
    verified: false,
    path: 'program/apis/crm-x.md',
    evidence: null,
    baseline_date: null,
    updated: '2026-08-01',
    commit_sha: null,
    stale: false,
    ...over,
  }
}

describe('evidence 分档', () => {
  it('绿不绿只听后端的 verified，不自己认写法', () => {
    expect(badgeFor(provenance({ evidence: '实测', verified: true }))).toMatchObject({ level: 'ok', label: '实测' })
    expect(badgeFor(provenance({ evidence: '源码核实', verified: false })).level).toBe('warn')
  })

  it('写了依据但没核实是黄的，并且必须把「引用前先核对」说出来', () => {
    const badge = badgeFor(provenance({ evidence: '机器提取——控制器扫描' }))
    expect(badge).toMatchObject({ level: 'warn', label: '机器提取' })
    expect(badge.hint).toContain('引用前先核对')
  })

  it('没写依据是灰的，不是绿的', () => {
    expect(badgeFor(provenance({ evidence: null })).level).toBe('unknown')
    expect(badgeFor(provenance({ evidence: '', verified: true })).level).toBe('unknown')
  })

  it('分档只看破折号前那一截', () => {
    expect(evidenceCategory('源码核实——2026-08 复核')).toBe('源码核实')
  })
})

describe('可能过时的提示', () => {
  it('没超期就不提示', () => {
    expect(staleNote(provenance(), 90)).toBeNull()
  })

  it('超期要说清天数门槛', () => {
    expect(staleNote(provenance({ stale: true }), 90)).toContain('90 天')
  })

  it('连 updated 都没有时要点出来', () => {
    expect(staleNote(provenance({ stale: true, updated: null }), 90)).toContain('没写核对日期（updated）')
  })
})
