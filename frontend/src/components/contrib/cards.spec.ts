import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { Proposal } from '../../types'
import ContributionBody from './ContributionBody.vue'
import ContributionTimeline from './ContributionTimeline.vue'
import GateReport from './GateReport.vue'
import ProposalCard from './ProposalCard.vue'

const GATE = { gate: 'links_resolve', ok: false, level: 'error', message: '[[crm-Bar]] 解析不到' }

describe('GateReport：按文件分组的闸门报告', () => {
  it('多个文件：每组一个路径小标题 + GateList', () => {
    const w = mount(GateReport, {
      props: {
        report: [
          { path: 'llm/a.md', results: [GATE] },
          { path: 'llm/b.md', results: [{ ...GATE, ok: true, level: 'info', message: '都能解析' }] },
        ],
      },
    })
    expect(w.findAll('h4.gpath').map((h) => h.text())).toEqual(['llm/a.md', 'llm/b.md'])
    expect(w.findAll('ul.gates li')).toHaveLength(2)
  })

  it('只有一个文件、或者路径为空（提案那种平铺的一串）：不画小标题', () => {
    expect(mount(GateReport, { props: { report: [{ path: 'llm/a.md', results: [GATE] }] } }).find('h4').exists()).toBe(false)
    expect(mount(GateReport, { props: { report: [{ path: '', results: [GATE] }] } }).find('h4').exists()).toBe(false)
  })
})

describe('ContributionBody：贡献原文', () => {
  const C = {
    quote: '状态 3 是已取消',
    quote_section: '订单 > 状态',
    quote_found: true,
    description: '其实是已退款',
    suggestion: '状态 3：已退款',
    evidence_refs: [{ kind: 'source', value: 'acme.crm@3f9c OrderStatus.java:18' }],
  }

  it('引文（带小节）、说明、建议的写法、依据，都按字面显示', () => {
    const w = mount(ContributionBody, { props: { c: C } })
    expect(w.get('.quote blockquote').text()).toBe('状态 3 是已取消')
    expect(w.get('.quote figcaption').text()).toContain('订单 > 状态')
    expect(w.get('.desc').text()).toBe('其实是已退款')
    expect(w.get('.sugg').text()).toBe('状态 3：已退款')
    expect(w.get('.refs').text()).toBe('source: acme.crm@3f9c OrderStatus.java:18')
    expect(w.find('.notice-warn').exists()).toBe(false)
  })

  it('引文在当前版本里找不到：标出来（不拒收）；没有引文、建议、依据就不画那几块', () => {
    expect(mount(ContributionBody, { props: { c: { ...C, quote_found: false } } }).get('.notice-warn').text()).toBe(
      '引文在当前版本里没找到',
    )
    const bare = mount(ContributionBody, {
      props: { c: { ...C, quote: null, quote_section: null, quote_found: null, suggestion: null, evidence_refs: [] } },
    })
    expect(bare.find('.quote').exists()).toBe(false)
    expect(bare.find('.sugg').exists()).toBe(false)
    expect(bare.find('.refs').exists()).toBe(false)
  })

  it('说明里像 HTML 的字按字面显示', () => {
    const w = mount(ContributionBody, { props: { c: { ...C, description: '<img src=x onerror=alert(1)>' } } })
    expect(w.find('.desc img').exists()).toBe(false)
    expect(w.get('.desc').text()).toBe('<img src=x onerror=alert(1)>')
  })
})

describe('ContributionTimeline：时间线', () => {
  it('一条一行：事件中文名 · 谁，时间到分钟；预处理与系统写成中文；有备注就带上', () => {
    const w = mount(ContributionTimeline, {
      props: {
        events: [
          { id: 1, ts: '2026-09-30T09:00:00', actor: 'zhangsan', action: 'submit', detail: {} },
          { id: 2, ts: '2026-09-30T09:01:10', actor: 'canon-triage', action: 'triage_done', detail: {} },
          { id: 3, ts: '2026-09-30T10:00:00', actor: 'lisi', action: 'reject', detail: { note: '核实后库里是对的' } },
          { id: 4, ts: '2026-10-07T10:00:00', actor: 'system', action: 'expire', detail: {} },
        ],
      },
    })
    const rows = w.findAll('ol.timeline li')
    expect(rows.map((r) => r.get('.what').text())).toEqual([
      '提交 · zhangsan',
      '预处理完成 · 预处理',
      '驳回 · lisi',
      '认领到期，自动释放 · 系统',
    ])
    expect(rows[1].get('time').text()).toBe('2026-09-30 09:01')
    expect(rows[1].get('time').attributes('datetime')).toBe('2026-09-30T09:01:10')
    expect(rows[2].get('.note').text()).toBe('核实后库里是对的')
    expect(rows[0].find('.note').exists()).toBe(false)
  })
})

describe('ProposalCard：一份删除 / 移动提案', () => {
  function proposal(over: Partial<Proposal> = {}): Proposal {
    return {
      id: 12,
      created_at: '2026-09-30T10:00:00',
      author: 'lisi',
      author_kind: 'human',
      agent_name: null,
      kind: 'move',
      target: 'crm-Old',
      target_zone: 'program',
      target_dir: 'apis/crm',
      target_path: 'program/apis/crm/crm-New.md',
      rationale: '名字和内容对不上',
      evidence_refs: [],
      base_commit: null,
      status: 'pending',
      gate_report: [{ gate: 'inbound_links', ok: true, level: 'info', message: '反链已一并改写' }],
      review_note: null,
      reviewed_by: null,
      commit_sha: null,
      content: '',
      diff: 'rename from program/apis/crm/crm-Old.md\nrename to program/apis/crm/crm-New.md\n',
      rewrite_links: true,
      ...over,
    }
  }

  it('标题：编号 + 动作 + 状态；落点、理由、闸门、改动都在', () => {
    const w = mount(ProposalCard, { props: { p: proposal() } })
    expect(w.get('h2.ptitle').text()).toBe('提案 #12移动 / 改名待审核')
    expect(w.get('.target').text()).toBe('crm-Old → program/apis/crm/crm-New.md')
    expect(w.get('.rationale').text()).toBe('名字和内容对不上')
    expect(w.text()).toContain('改名时一起改写指向它的链接（同一个 commit）。')
    expect(w.findAll('ul.gates li')).toHaveLength(1)
    expect(w.get('.diffview .dhead .path').text()).toBe('program/apis/crm/crm-Old.md → program/apis/crm/crm-New.md')
  })

  it('没落成盘、审核意见：原话显示（沿用原审核台的两句）', () => {
    const w = mount(ProposalCard, {
      props: { p: proposal({ status: 'approved_pending_push', publish_error: '推不上去', review_note: '可以', reviewed_by: 'henry' }) },
    })
    expect(w.get('.notice-warn').text()).toBe('已通过，但没落成盘：推不上去')
    expect(w.get('.review').text()).toBe('审核意见：可以（henry）')
  })
})
