import { describe, expect, it } from 'vitest'

import type { GapItem } from '../types'
import {
  channelsLabel,
  defaultGapDir,
  docLinkOfPath,
  gapDescription,
  qualifiedOpenCount,
  reportLink,
  shouldNudge,
  splitResolved,
  visibleDirsOf,
} from './gaps'

function gap(over: Partial<GapItem> = {}): GapItem {
  return {
    id: 1,
    kind: 'query',
    text: '退款 对账',
    n: 5,
    days: 3,
    channels: ['网页', 'mcp'],
    first_at: '2026-11-01T10:00:00',
    last_at: '2026-11-10T09:30:00',
    status: 'open',
    contribution_id: null,
    note: null,
    handled_by: null,
    handled_at: null,
    resolved: false,
    hits: 0,
    ...over,
  }
}

describe('splitResolved：现在能搜到了的行单独成组', () => {
  it('resolved 为真的归第二组，两组各自保持原有顺序', () => {
    const items = [gap({ id: 1 }), gap({ id: 2, resolved: true, hits: 3 }), gap({ id: 3 }), gap({ id: 4, resolved: true, hits: 1 })]
    const { open, resolved } = splitResolved(items)
    expect(open.map((i) => i.id)).toEqual([1, 3])
    expect(resolved.map((i) => i.id)).toEqual([2, 4])
  })

  it('空输入两组都是空；全是 resolved 时第一组为空', () => {
    expect(splitResolved([])).toEqual({ open: [], resolved: [] })
    const all = splitResolved([gap({ id: 9, resolved: true })])
    expect(all.open).toEqual([])
    expect(all.resolved.map((i) => i.id)).toEqual([9])
  })
})

describe('gapDescription：转成贡献时预填的说明', () => {
  it('整条查询词：「X」累计被搜了 n 次（d 天）没有结果', () => {
    expect(gapDescription(gap({ kind: 'query', text: '退款 对账', n: 5, days: 3 }))).toBe(
      '「退款 对账」累计被搜了 5 次（3 天）没有结果，库里可能缺这部分内容。',
    )
  })

  it('单个词：检索词「X」累计 n 次（d 天）在库里找不到', () => {
    expect(gapDescription(gap({ kind: 'term', text: '对账单', n: 2, days: 2 }))).toBe(
      '检索词「对账单」累计 2 次（2 天）在库里找不到，库里可能缺这部分内容。',
    )
  })
})

describe('channelsLabel：渠道串成一句', () => {
  it('用顿号连起来；mcp 写成 MCP，别的原样', () => {
    expect(channelsLabel(['网页', 'mcp', '问答'])).toBe('网页、MCP、问答')
  })

  it('Lark 渠道（机器人问答的缺口）原样显示', () => {
    expect(channelsLabel(['网页', 'Lark', 'mcp'])).toBe('网页、Lark、MCP')
  })

  it('重复的只写一次；空列表是空串', () => {
    expect(channelsLabel(['网页', '网页'])).toBe('网页')
    expect(channelsLabel([])).toBe('')
  })
})

describe('defaultGapDir：报缺口时默认挂在哪个目录', () => {
  const visible = ['.', 'llm/services', 'program/apis/crm']

  it('取出现最多的那个目录', () => {
    expect(defaultGapDir(['llm/services', 'program/apis/crm', 'program/apis/crm'], visible)).toBe('program/apis/crm')
  })

  it('并列取先出现的', () => {
    expect(defaultGapDir(['program/apis/crm', 'llm/services', 'llm/services', 'program/apis/crm'], visible)).toBe(
      'program/apis/crm',
    )
  })

  it('一篇都没命中：落回根目录', () => {
    expect(defaultGapDir([], visible)).toBe('.')
  })

  it('最多的那个目录不在自己看得见的目录里：落回根目录，不去挑第二名', () => {
    expect(defaultGapDir(['secret', 'secret', 'llm/services'], visible)).toBe('.')
  })

  it('根级文档的目录是空串或 ".": 都当根目录', () => {
    expect(defaultGapDir(['', ''], visible)).toBe('.')
    expect(defaultGapDir(['.', 'llm/services', '.'], visible)).toBe('.')
  })
})

describe('shouldNudge：哪些回答把「报缺口」亮成提示条', () => {
  const fine = { sources: 2, toolCalls: 2, unsourced: false, stop: 'end_turn', degraded: false }

  it('有出处、没有对不上的引用、正常结束、没降级：不亮', () => {
    expect(shouldNudge(fine)).toBe(false)
    expect(shouldNudge({ ...fine, stop: null })).toBe(false)
  })

  it('查了（至少调过一次工具）却一篇出处都没有', () => {
    expect(shouldNudge({ ...fine, sources: 0 })).toBe(true)
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 1 })).toBe(true)
  })

  it('压根没去查（一次工具都没调）：没有出处不算数——寒暄、反问、不用查的回答不该说「没找到依据」', () => {
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 0 })).toBe(false)
  })

  it('有对不上的引用（没调工具也算）', () => {
    expect(shouldNudge({ ...fine, unsourced: true })).toBe(true)
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 0, unsourced: true })).toBe(true)
  })

  it('步数用尽（没调工具也算）', () => {
    expect(shouldNudge({ ...fine, stop: 'max_steps' })).toBe(true)
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 0, stop: 'max_steps' })).toBe(true)
  })

  it('降级成结果列表（没调工具也算）', () => {
    expect(shouldNudge({ ...fine, degraded: true })).toBe(true)
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 0, degraded: true })).toBe(true)
  })

  it('流被传输层打断（网络 / 浏览器侧失败）：「查了却没出处」是从「没写完」推出来的，不算数；没传 interrupted 就是没被打断', () => {
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 2, interrupted: true })).toBe(false)
    expect(shouldNudge({ ...fine, interrupted: true })).toBe(false)
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 2, interrupted: false })).toBe(true)
    expect(shouldNudge({ ...fine, sources: 0, toolCalls: 2 })).toBe(true)
  })

  it('被打断之前服务端明说过的信号照样算（对不上的引用、步数用尽、真降级）', () => {
    expect(shouldNudge({ ...fine, interrupted: true, unsourced: true })).toBe(true)
    expect(shouldNudge({ ...fine, interrupted: true, stop: 'max_steps' })).toBe(true)
    expect(shouldNudge({ ...fine, interrupted: true, degraded: true })).toBe(true)
  })
})

describe('qualifiedOpenCount：卡片上「搜不到的词」那一份数字', () => {
  it('够格（n ≥ 2 或 days ≥ 2）且还没解决的才算；单次的、已解决的不算', () => {
    const items = [
      gap({ id: 1, n: 5, days: 3 }),
      gap({ id: 2, n: 2, days: 1 }),
      gap({ id: 3, n: 1, days: 2 }),
      gap({ id: 4, n: 1, days: 1 }),
      gap({ id: 5, n: 9, days: 9, resolved: true }),
    ]
    expect(qualifiedOpenCount(items)).toBe(3)
  })

  it('空清单是 0', () => {
    expect(qualifiedOpenCount([])).toBe(0)
  })
})

describe('visibleDirsOf：「挂在哪个目录」的候选', () => {
  it('从侧栏的文档清单里去重排序；根级（空串）写成 ".", 且根目录总在候选里', () => {
    const docs = [{ dir: 'llm/services' }, { dir: 'program/apis/crm' }, { dir: 'llm/services' }, { dir: '' }]
    expect(visibleDirsOf(docs)).toEqual(['.', 'llm/services', 'program/apis/crm'])
  })

  it('一篇都没有也有根目录', () => {
    expect(visibleDirsOf([])).toEqual(['.'])
  })
})

describe('docLinkOfPath：来源文档的路径 → 站内文档链接', () => {
  it('basename 是文件名去掉 .md（与索引同口径）', () => {
    expect(docLinkOfPath('program/apis/crm/crm-Foo.md')).toBe('/doc/crm-Foo')
    expect(docLinkOfPath('README.md')).toBe('/doc/README')
  })

  it('中文与特殊字符逐段编码', () => {
    expect(docLinkOfPath('llm/库表结构 #1.md')).toBe(`/doc/${encodeURIComponent('库表结构 #1')}`)
  })
})

describe('reportLink：用户报的缺失点进哪里', () => {
  it('能审的人进审核台；提交人自己进「我的贡献」', () => {
    expect(reportLink({ id: 12, author: 'zhangsan' }, 'lisi', true)).toBe('/review/c/12')
    expect(reportLink({ id: 12, author: 'zhangsan' }, 'zhangsan', false)).toBe('/contributions/12')
  })

  it('既不能审、又不是自己的：没有链接（只显示编号）', () => {
    expect(reportLink({ id: 12, author: 'zhangsan' }, 'lisi', false)).toBeNull()
  })

  it('提交人自己同时也是审核人（在别的目录有写权限）：仍进「我的贡献」——审核台视角没有「撤回」，也消不掉自己的未读', () => {
    expect(reportLink({ id: 12, author: 'zhangsan' }, 'zhangsan', true)).toBe('/contributions/12')
  })

  it('别人提交的、我能审：进审核台；还没拿到自己的身份（me 为空）时按能审的算', () => {
    expect(reportLink({ id: 12, author: 'zhangsan' }, 'lisi', true)).toBe('/review/c/12')
    expect(reportLink({ id: 12, author: 'zhangsan' }, null, true)).toBe('/review/c/12')
    expect(reportLink({ id: 12, author: 'zhangsan' }, null, false)).toBeNull()
  })
})
