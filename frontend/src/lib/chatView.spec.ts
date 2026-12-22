import { describe, expect, it } from 'vitest'

import type { ChatCitation, ChatToolCall } from './chatStore'
import { groupCitations, traceSummary } from './chatView'

const call = (
  name: string,
  args: Record<string, unknown> = {},
  state: ChatToolCall['state'] = 'ok',
): ChatToolCall => ({ name, args, state })

describe('groupCitations：出处按篇合并、编号', () => {
  it('同一篇合成一条，小节去重保序；编号按第一次出现的顺序从 1 起', () => {
    const groups = groupCitations([
      { basename: 'account', section: 'API 面', provenance: { evidence: '源码核实' } },
      { basename: 'crm-库表结构', section: null, provenance: {} },
      { basename: 'account', section: '库表', provenance: {} },
      { basename: 'account', section: 'API 面', provenance: {} },
    ])
    expect(groups.map((g) => [g.n, g.basename, g.sections])).toEqual([
      [1, 'account', ['API 面', '库表']],
      [2, 'crm-库表结构', []],
    ])
    // 依据取第一次出现的那条：同一篇的 provenance 不会因为小节不同而变
    expect(groups[0].provenance).toEqual({ evidence: '源码核实' })
  })

  it('篇名原样保留、不转义不改写——显示时走插值，转义是 Vue 的事', () => {
    const [g] = groupCitations([{ basename: '<img src=x onerror=alert(1)>', section: null, provenance: {} }])
    expect(g.basename).toBe('<img src=x onerror=alert(1)>')
  })

  it('没有引用、老记录里缺 provenance，都不报错', () => {
    expect(groupCitations(undefined)).toEqual([])
    const [g] = groupCitations([{ basename: 'a', section: null } as unknown as ChatCitation])
    expect(g.provenance).toEqual({})
  })
})

describe('traceSummary：工具轨迹折起来那行', () => {
  it('检索按次数、读正文按篇数；同一篇读几节算一篇', () => {
    expect(
      traceSummary([
        call('search_kb', { query: 'account' }),
        call('find_api', { path: '/user' }),
        call('get_doc', { basename: 'account' }),
        call('get_doc', { basename: 'account', section: 'API 面' }),
        call('get_doc', { basename: 'crm-库表结构' }),
      ]),
    ).toBe('检索 2 次 · 读了 2 篇')
  })

  it('只有一样就只说一样', () => {
    expect(traceSummary([call('get_index')])).toBe('检索 1 次')
    expect(traceSummary([call('get_doc', { basename: 'account' })])).toBe('读了 1 篇')
  })

  it('读失败的不算「读了」；失败的检索照样算查过', () => {
    expect(
      traceSummary([call('search_kb', {}, 'error'), call('get_doc', { basename: 'nope' }, 'error')]),
    ).toBe('检索 1 次')
  })

  it('只动了手（提案）、或者读全失败了：退回原来的「查了 N 次」', () => {
    expect(traceSummary([call('propose_edit', { basename: 'account' })])).toBe('查了 1 次')
    expect(traceSummary([call('get_doc', { basename: 'x' }, 'error')])).toBe('查了 1 次')
  })

  it('老记录里缺 args 不报错', () => {
    expect(traceSummary([{ name: 'get_doc', state: 'ok' } as unknown as ChatToolCall])).toBe('读了 1 篇')
  })
})
